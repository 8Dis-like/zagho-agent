"""Local ledger and delivery receipts.

The ledger is the dependable source of sync state.  Feishu remains the
human-facing journal, so a failed network call can always be retried safely.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import hashlib
import time
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import List, Optional, Sequence, Union

from .domain import (
    Activity,
    CategoryTotal,
    DailySummary,
    LprmCell,
    LprmLinkEnrichmentSummary,
    LprmMonitorResult,
    LprmNotification,
)


_LPRM_HISTORY_RETENTION = timedelta(days=30)
_SQLITE_BATCH_SIZE = 500


class ActivityStore:
    def __init__(self, database_path: Union[Path, str]) -> None:
        path = Path(database_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self._connection.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._initialize()

    def _initialize(self) -> None:
        self._connection.execute("PRAGMA busy_timeout = 5000")
        self._connection.execute("PRAGMA journal_mode = WAL")
        with self._connection:
            self._connection.executescript(
                """
                PRAGMA foreign_keys = ON;
                CREATE TABLE IF NOT EXISTS activities (
                    event_id TEXT PRIMARY KEY,
                    occurred_at TEXT NOT NULL,
                    duration_minutes INTEGER NOT NULL CHECK (duration_minutes > 0),
                    title TEXT NOT NULL,
                    url TEXT,
                    category TEXT NOT NULL,
                    device TEXT NOT NULL,
                    notes TEXT,
                    source TEXT NOT NULL,
                    external_id TEXT UNIQUE,
                    metadata_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_activities_occurred_at
                    ON activities(occurred_at);
                CREATE TABLE IF NOT EXISTS deliveries (
                    event_id TEXT NOT NULL REFERENCES activities(event_id) ON DELETE CASCADE,
                    destination TEXT NOT NULL,
                    remote_reference TEXT,
                    expected_content_hash TEXT NOT NULL DEFAULT '',
                    delivered_at TEXT NOT NULL,
                    PRIMARY KEY (event_id, destination)
                );
                CREATE TABLE IF NOT EXISTS source_cursors (
                    source TEXT PRIMARY KEY,
                    cursor TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS lprm_cells (
                    source_key TEXT PRIMARY KEY,
                    source TEXT NOT NULL DEFAULT '',
                    sheet_id TEXT NOT NULL,
                    cell TEXT NOT NULL,
                    local_date TEXT NOT NULL,
                    display_text TEXT NOT NULL,
                    url TEXT,
                    content_hash TEXT NOT NULL,
                    origin TEXT NOT NULL CHECK (origin IN ('manual', 'agent')),
                    state TEXT NOT NULL CHECK (state IN ('active', 'removed', 'conflict', 'conflict_removed')),
                    activity_event_id TEXT,
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS color_samples (
                    month TEXT NOT NULL,
                    local_date TEXT NOT NULL,
                    cell TEXT NOT NULL,
                    title TEXT NOT NULL,
                    color TEXT NOT NULL,
                    PRIMARY KEY (month, cell)
                );
                CREATE TABLE IF NOT EXISTS color_choices (
                    title_key TEXT NOT NULL,
                    topic_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    topics TEXT NOT NULL,
                    color TEXT NOT NULL,
                    PRIMARY KEY (title_key, topic_key)
                );
                CREATE TABLE IF NOT EXISTS lprm_scan_state (
                    source TEXT PRIMARY KEY,
                    initialized_at TEXT NOT NULL,
                    last_scanned_at TEXT NOT NULL,
                    snapshot_hash TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS lprm_event_triggers (
                    event_id TEXT PRIMARY KEY,
                    file_token TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    processed_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_lprm_events_pending
                    ON lprm_event_triggers(file_token, processed_at, received_at);
                CREATE TABLE IF NOT EXISTS lprm_notification_outbox (
                    notification_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    added INTEGER NOT NULL DEFAULT 0,
                    updated INTEGER NOT NULL DEFAULT 0,
                    removed INTEGER NOT NULL DEFAULT 0,
                    conflicts INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_attempt_at TEXT,
                    last_error TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_lprm_notifications_pending
                    ON lprm_notification_outbox(delivered_at, notification_id);
                CREATE TABLE IF NOT EXISTS lprm_link_enrichments (
                    source_key TEXT NOT NULL REFERENCES lprm_cells(source_key) ON DELETE CASCADE,
                    content_hash TEXT NOT NULL,
                    classifier_version TEXT NOT NULL,
                    url_hash TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('classified', 'unknown', 'blocked', 'failed')),
                    resource_type TEXT,
                    color TEXT,
                    confidence TEXT NOT NULL CHECK (confidence IN ('high', 'medium', 'low', 'none')),
                    method TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 1,
                    attempted_at TEXT NOT NULL,
                    completed_at TEXT,
                    next_retry_at TEXT,
                    expires_at TEXT NOT NULL,
                    failure_code TEXT,
                    PRIMARY KEY (source_key, content_hash, classifier_version)
                );
                CREATE INDEX IF NOT EXISTS idx_lprm_enrichments_status
                    ON lprm_link_enrichments(status, next_retry_at, expires_at);
                CREATE TABLE IF NOT EXISTS lprm_link_enrichment_attempts (
                    attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    attempted_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_lprm_enrichment_attempts_at
                    ON lprm_link_enrichment_attempts(attempted_at);
                CREATE TABLE IF NOT EXISTS remote_operation_locks (
                    lock_name TEXT PRIMARY KEY,
                    holder TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_deliveries_remote_reference
                    ON deliveries(destination, remote_reference);
                """
            )
            self._add_column_if_missing(
                "deliveries", "expected_content_hash", "TEXT NOT NULL DEFAULT ''"
            )
            self._add_column_if_missing(
                "lprm_cells", "source", "TEXT NOT NULL DEFAULT ''"
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_lprm_cells_source_sheet_state "
                "ON lprm_cells(source, sheet_id, state)"
            )

    def _add_column_if_missing(self, table: str, column: str, definition: str) -> None:
        columns = {
            str(row["name"])
            for row in self._connection.execute("PRAGMA table_info(%s)" % table).fetchall()
        }
        if column not in columns:
            self._connection.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, definition))

    def add(self, activity: Activity) -> bool:
        """Store an event exactly once.  Returns whether a new row was created."""

        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                INSERT OR IGNORE INTO activities (
                    event_id, occurred_at, duration_minutes, title, url, category, device,
                    notes, source, external_id, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    activity.event_id,
                    activity.occurred_at.isoformat(),
                    activity.duration_minutes,
                    activity.title,
                    activity.url,
                    activity.category,
                    activity.device,
                    activity.notes,
                    activity.source,
                    activity.external_id,
                    json.dumps(activity.metadata, ensure_ascii=False, sort_keys=True),
                    datetime.now(activity.occurred_at.tzinfo).isoformat(),
                ),
            )
            return cursor.rowcount == 1

    def get(self, event_id: str) -> Optional[Activity]:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM activities WHERE event_id = ?", (event_id,)
            ).fetchone()
        return self._activity_from_row(row) if row else None

    def get_by_external_id(self, external_id: str) -> Optional[Activity]:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM activities WHERE external_id = ?", (external_id,)
            ).fetchone()
        return self._activity_from_row(row) if row else None

    def all(self) -> List[Activity]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM activities ORDER BY occurred_at ASC, event_id ASC"
            ).fetchall()
        return [self._activity_from_row(row) for row in rows]

    def for_day(self, local_day: date, timezone) -> List[Activity]:
        return [
            activity
            for activity in self.all()
            if activity.occurred_at.astimezone(timezone).date() == local_day
        ]

    def undelivered(self, destination: str) -> List[Activity]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT a.* FROM activities a
                LEFT JOIN deliveries d
                    ON d.event_id = a.event_id AND d.destination = ?
                WHERE d.event_id IS NULL
                ORDER BY a.occurred_at ASC, a.event_id ASC
                """,
                (destination,),
            ).fetchall()
        return [self._activity_from_row(row) for row in rows]

    def mark_delivered(
        self,
        event_id: str,
        destination: str,
        remote_reference: str = "",
        expected_content_hash: str = "",
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT OR IGNORE INTO deliveries(
                    event_id, destination, remote_reference, expected_content_hash, delivered_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    destination,
                    remote_reference,
                    expected_content_hash,
                    datetime.utcnow().isoformat() + "Z",
                ),
            )

    def is_delivered(self, event_id: str, destination: str) -> bool:
        with self._lock:
            row = self._connection.execute(
                "SELECT 1 FROM deliveries WHERE event_id = ? AND destination = ?",
                (event_id, destination),
            ).fetchone()
        return row is not None

    def get_cursor(self, source: str) -> Optional[str]:
        with self._lock:
            row = self._connection.execute(
                "SELECT cursor FROM source_cursors WHERE source = ?", (source,)
            ).fetchone()
        return str(row["cursor"]) if row else None

    def set_cursor(self, source: str, cursor: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO source_cursors(source, cursor, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(source) DO UPDATE SET cursor = excluded.cursor, updated_at = excluded.updated_at
                """,
                (source, cursor, datetime.utcnow().isoformat() + "Z"),
            )

    def record_lprm_event(self, event_id: str, file_token: str, received_at: datetime) -> bool:
        """Durably de-duplicate an at-least-once Feishu edit event."""

        if not event_id.strip():
            raise ValueError("LPRM event ID cannot be empty")
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                INSERT OR IGNORE INTO lprm_event_triggers(event_id, file_token, received_at)
                VALUES (?, ?, ?)
                """,
                (event_id, file_token, received_at.isoformat()),
            )
        return cursor.rowcount == 1

    def pending_lprm_events(self, file_token: str) -> List[tuple[str, datetime]]:
        """Return pending webhook IDs with their receipt time for debouncing."""

        with self._lock:
            rows = self._connection.execute(
                """
                SELECT event_id, received_at FROM lprm_event_triggers
                WHERE file_token = ? AND processed_at IS NULL
                ORDER BY received_at ASC, event_id ASC
                """,
                (file_token,),
            ).fetchall()
        return [
            (str(row["event_id"]), datetime.fromisoformat(str(row["received_at"])))
            for row in rows
        ]

    def pending_lprm_event_ids(self, file_token: str) -> List[str]:
        return [event_id for event_id, _received_at in self.pending_lprm_events(file_token)]

    def mark_lprm_events_processed(self, event_ids: Sequence[str], processed_at: datetime) -> int:
        """Mark only the queued events included in a successful reconciliation."""

        event_ids = tuple(event_id for event_id in event_ids if event_id)
        if not event_ids:
            return 0
        updated = 0
        with self._lock, self._connection:
            for start in range(0, len(event_ids), _SQLITE_BATCH_SIZE):
                batch = event_ids[start : start + _SQLITE_BATCH_SIZE]
                placeholders = ", ".join("?" for _ in batch)
                cursor = self._connection.execute(
                    "UPDATE lprm_event_triggers SET processed_at = ? "
                    "WHERE processed_at IS NULL AND event_id IN (%s)" % placeholders,
                    (processed_at.isoformat(), *batch),
                )
                updated += cursor.rowcount
            self._prune_lprm_history_locked(processed_at)
        return updated

    def pending_lprm_notifications(self, limit: int = 100) -> List[LprmNotification]:
        """Return unsent aggregate LPRM updates in delivery order."""

        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM lprm_notification_outbox
                WHERE delivered_at IS NULL
                ORDER BY notification_id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            LprmNotification(
                notification_id=int(row["notification_id"]),
                result=LprmMonitorResult(
                    observed_at=datetime.fromisoformat(str(row["observed_at"])),
                    added=int(row["added"]),
                    updated=int(row["updated"]),
                    removed=int(row["removed"]),
                    conflicts=int(row["conflicts"]),
                ),
            )
            for row in rows
        ]

    def mark_lprm_notification_delivered(
        self, notification_id: int, delivered_at: datetime
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                UPDATE lprm_notification_outbox
                SET delivered_at = ?, attempts = attempts + 1, last_attempt_at = ?, last_error = NULL
                WHERE notification_id = ? AND delivered_at IS NULL
                """,
                (delivered_at.isoformat(), delivered_at.isoformat(), notification_id),
            )
            self._prune_lprm_history_locked(delivered_at)

    def record_lprm_notification_failure(
        self, notification_id: int, attempted_at: datetime, error: str
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                UPDATE lprm_notification_outbox
                SET attempts = attempts + 1, last_attempt_at = ?, last_error = ?
                WHERE notification_id = ? AND delivered_at IS NULL
                """,
                (attempted_at.isoformat(), error[:500], notification_id),
            )

    def try_acquire_remote_lock(
        self, lock_name: str, holder: str, *, lease_seconds: int = 300
    ) -> bool:
        """Claim a short SQLite-backed lease for a remote sheet operation."""

        if lease_seconds < 1:
            raise ValueError("Remote lock lease must be positive")
        now = time.time()
        expires_at = now + lease_seconds
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                INSERT INTO remote_operation_locks(lock_name, holder, expires_at)
                VALUES (?, ?, ?)
                ON CONFLICT(lock_name) DO UPDATE SET
                    holder = excluded.holder,
                    expires_at = excluded.expires_at
                WHERE remote_operation_locks.expires_at < ?
                   OR remote_operation_locks.holder = ?
                """,
                (lock_name, holder, expires_at, now, holder),
            )
        return cursor.rowcount == 1

    def release_remote_lock(self, lock_name: str, holder: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "DELETE FROM remote_operation_locks WHERE lock_name = ? AND holder = ?",
                (lock_name, holder),
            )

    def _prune_lprm_history_locked(self, observed_at: datetime) -> None:
        """Keep a bounded replay/debug window without touching pending work."""

        cutoff = (observed_at - _LPRM_HISTORY_RETENTION).isoformat()
        self._connection.execute(
            "DELETE FROM lprm_event_triggers "
            "WHERE processed_at IS NOT NULL AND julianday(processed_at) < julianday(?)",
            (cutoff,),
        )
        self._connection.execute(
            "DELETE FROM lprm_notification_outbox "
            "WHERE delivered_at IS NOT NULL AND julianday(delivered_at) < julianday(?)",
            (cutoff,),
        )

    def reconcile_lprm_cells(
        self,
        *,
        source: str,
        sheet_id: str,
        cells: Sequence[LprmCell],
        destination: str,
        observed_at: datetime,
    ) -> LprmMonitorResult:
        """Persist one sheet snapshot without turning its cells into activities.

        The initial scan is deliberately a baseline. Subsequent scans report
        additions, edits, removals, and manual changes to agent-owned cells.
        """

        unique_cells = {cell.source_key: cell for cell in cells}
        if len(unique_cells) != len(cells):
            raise ValueError("LPRM snapshot contains duplicate cell keys")
        if any(cell.sheet_id != sheet_id for cell in cells):
            raise ValueError("LPRM snapshot contains a cell from another sheet")

        observed_text = observed_at.isoformat()
        snapshot_hash = hashlib.sha256(
            "\n".join(
                "%s:%s" % (key, unique_cells[key].content_hash)
                for key in sorted(unique_cells)
            ).encode("utf-8")
        ).hexdigest()
        counts = {"baseline_cells": 0, "added": 0, "updated": 0, "removed": 0, "conflicts": 0}

        with self._lock, self._connection:
            state = self._connection.execute(
                "SELECT 1 FROM lprm_scan_state WHERE source = ?", (source,)
            ).fetchone()
            is_baseline = state is None
            existing_rows = self._connection.execute(
                "SELECT * FROM lprm_cells WHERE source = ? AND sheet_id = ?", (source, sheet_id)
            ).fetchall()
            existing = {str(row["source_key"]): row for row in existing_rows}

            for source_key, cell in unique_cells.items():
                legacy_reference = "%s!%s" % (cell.sheet_id, cell.cell)
                delivery = self._connection.execute(
                    """
                    SELECT event_id, expected_content_hash FROM deliveries
                    WHERE destination = ? AND remote_reference IN (?, ?)
                    ORDER BY delivered_at DESC LIMIT 1
                    """,
                    (destination, source_key, legacy_reference),
                ).fetchone()
                known_agent_event = str(delivery["event_id"]) if delivery else None
                expected_content_hash = str(delivery["expected_content_hash"] or "") if delivery else ""
                expected_agent_content = bool(
                    known_agent_event and expected_content_hash == cell.content_hash
                )
                desired_origin = "agent" if known_agent_event else "manual"
                prior = existing.get(source_key)

                if prior is None:
                    next_state = (
                        "conflict"
                        if known_agent_event and expected_content_hash and not expected_agent_content
                        else "active"
                    )
                    self._connection.execute(
                        """
                        INSERT INTO lprm_cells(
                            source_key, source, sheet_id, cell, local_date, display_text, url,
                            content_hash, origin, state, activity_event_id, first_seen_at,
                            last_seen_at, revision
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                        """,
                        (
                            cell.source_key,
                            source,
                            cell.sheet_id,
                            cell.cell,
                            cell.local_date,
                            cell.display_text,
                            cell.url,
                            cell.content_hash,
                            desired_origin,
                            next_state,
                            known_agent_event,
                            observed_text,
                            observed_text,
                        ),
                    )
                    if is_baseline:
                        counts["baseline_cells"] += 1
                    elif next_state == "conflict":
                        counts["conflicts"] += 1
                    elif desired_origin == "manual":
                        counts["added"] += 1
                    continue

                was_agent_owned = prior["origin"] == "agent"
                content_changed = str(prior["content_hash"]) != cell.content_hash
                prior_display_text = str(prior["display_text"])
                legacy_rich_text_serialization = (
                    prior_display_text.lstrip().startswith("[{")
                    and "'text':" in prior_display_text
                    and ("'link':" in prior_display_text or "'url':" in prior_display_text)
                )
                link_metadata_recovered = bool(
                    content_changed
                    and not str(prior["url"] or "").strip()
                    and cell.url
                    and (
                        prior_display_text == cell.display_text
                        or legacy_rich_text_serialization
                    )
                )
                was_removed = str(prior["state"]) in {"removed", "conflict_removed"}
                origin = "agent" if known_agent_event or was_agent_owned else "manual"
                activity_event_id = known_agent_event or prior["activity_event_id"]
                prior_state = str(prior["state"])
                next_state = "active"
                if expected_agent_content:
                    # The sync writer may legitimately reuse a cell that was
                    # previously empty, removed, or conflicted. Its recorded
                    # expected fingerprint proves this was not a human edit.
                    origin = "agent"
                    activity_event_id = known_agent_event
                elif content_changed and was_agent_owned:
                    next_state = "conflict"
                    if not is_baseline:
                        counts["conflicts"] += 1
                elif was_agent_owned and prior_state in {"conflict", "conflict_removed"}:
                    # Keep a manual edit/delete of an agent-owned cell visible
                    # until a future explicit resolution workflow exists.
                    next_state = "conflict"
                elif link_metadata_recovered:
                    # A reader upgrade can recover a previously invisible
                    # hyperlink while the visible material label is unchanged.
                    # Store the new private metadata without reporting a
                    # flood of false manual edits to the user.
                    pass
                elif content_changed or was_removed:
                    if not is_baseline:
                        counts["updated"] += 1

                if content_changed or next_state != "active":
                    # A derived label belongs to exactly one observed content
                    # fingerprint.  Never let an edit or conflict inherit it.
                    self._connection.execute(
                        "DELETE FROM lprm_link_enrichments WHERE source_key = ?",
                        (source_key,),
                    )

                self._connection.execute(
                    """
                    UPDATE lprm_cells
                    SET local_date = ?, display_text = ?, url = ?, content_hash = ?,
                        origin = ?, state = ?, activity_event_id = ?, last_seen_at = ?,
                        revision = revision + ?
                    WHERE source_key = ?
                    """,
                    (
                        cell.local_date,
                        cell.display_text,
                        cell.url,
                        cell.content_hash,
                        origin,
                        next_state,
                        activity_event_id,
                        observed_text,
                        1 if content_changed or was_removed or prior_state != next_state else 0,
                        source_key,
                    ),
                )

            for source_key, prior in existing.items():
                if source_key in unique_cells or str(prior["state"]) in {"removed", "conflict_removed"}:
                    continue
                was_agent_owned = prior["origin"] == "agent"
                next_state = "conflict_removed" if was_agent_owned else "removed"
                self._connection.execute(
                    """
                    UPDATE lprm_cells
                    SET state = ?, last_seen_at = ?, revision = revision + 1
                    WHERE source_key = ?
                    """,
                    (next_state, observed_text, source_key),
                )
                self._connection.execute(
                    "DELETE FROM lprm_link_enrichments WHERE source_key = ?",
                    (source_key,),
                )
                if is_baseline:
                    continue
                if was_agent_owned:
                    counts["conflicts"] += 1
                else:
                    counts["removed"] += 1

            self._connection.execute(
                """
                INSERT INTO lprm_scan_state(source, initialized_at, last_scanned_at, snapshot_hash)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(source) DO UPDATE SET
                    last_scanned_at = excluded.last_scanned_at,
                    snapshot_hash = excluded.snapshot_hash
                """,
                (source, observed_text, observed_text, snapshot_hash),
            )

            result = LprmMonitorResult(observed_at=observed_at, **counts)
            if result.has_changes:
                self._connection.execute(
                    """
                    INSERT INTO lprm_notification_outbox(
                        source, observed_at, added, updated, removed, conflicts, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        source,
                        observed_text,
                        result.added,
                        result.updated,
                        result.removed,
                        result.conflicts,
                        observed_text,
                    ),
                )

        return result

    def replace_color_month(self, month: str, rows: Sequence[tuple[str, str, str, str]]) -> None:
        """Replace one complete style snapshot atomically, including recolors and removals."""
        if len({row[1] for row in rows}) != len(rows):
            raise ValueError("Duplicate cell in color snapshot")
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM color_samples WHERE month = ?", (month,))
            self._connection.executemany(
                "INSERT INTO color_samples(month, local_date, cell, title, color) VALUES (?, ?, ?, ?, ?)",
                ((month, *row) for row in rows),
            )

    def save_color_choice(self, title: str, topics: str, color: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO color_choices(title_key, topic_key, title, topics, color)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(title_key, topic_key) DO UPDATE SET
                    title = excluded.title, topics = excluded.topics, color = excluded.color
                """,
                (title.casefold(), topics.casefold(), title, topics, color),
            )

    def forget_color_choice(self, title: str, topics: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "DELETE FROM color_choices WHERE title_key = ? AND topic_key = ?",
                (title.casefold(), topics.casefold()),
            )

    def color_examples(self) -> List[tuple[str, str, str, bool]]:
        """One consistent read of the private palette, including provenance."""
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT title, topics, color, 1 FROM color_choices
                UNION ALL
                SELECT title, '', color, 0 FROM color_samples
                ORDER BY 1, 2, 3
                """
            ).fetchall()
        return [(row[0], row[1], row[2], bool(row[3])) for row in rows]

    def pending_lprm_link_enrichments(
        self,
        *,
        classifier_version: str,
        now: datetime,
        limit: int,
        month: Optional[str] = None,
    ) -> List[LprmCell]:
        """Return private active cells whose derived link label needs a refresh.

        No enrichment result exposes a title, URL, or page text outside this
        local SQLite process.  A retry is allowed only after its stored delay,
        and a result naturally becomes eligible again after its retention TTL.
        """

        if limit < 1:
            return []
        clauses = [
            "c.state = 'active'",
            "c.url IS NOT NULL",
            "trim(c.url) <> ''",
            "(e.source_key IS NULL OR e.expires_at <= ? OR (e.status = 'failed' AND e.next_retry_at <= ?))",
        ]
        values: List[object] = [classifier_version, now.isoformat(), now.isoformat()]
        if month:
            clauses.append("c.local_date LIKE ?")
            values.append(month + "-%")
        values.append(limit)
        query = """
            SELECT c.*
            FROM lprm_cells c
            LEFT JOIN lprm_link_enrichments e
                ON e.source_key = c.source_key
               AND e.content_hash = c.content_hash
               AND e.classifier_version = ?
            WHERE %s
            ORDER BY c.last_seen_at ASC, c.source_key ASC
            LIMIT ?
        """ % " AND ".join(clauses)
        with self._lock:
            rows = self._connection.execute(query, values).fetchall()
        return [
            LprmCell(
                source_key=str(row["source_key"]),
                sheet_id=str(row["sheet_id"]),
                cell=str(row["cell"]),
                local_date=str(row["local_date"]),
                display_text=str(row["display_text"]),
                url=str(row["url"]),
                content_hash=str(row["content_hash"]),
            )
            for row in rows
        ]

    def pending_lprm_link_enrichment_count(
        self,
        *,
        classifier_version: str,
        now: datetime,
        month: Optional[str] = None,
    ) -> int:
        """Count candidates without reading their private material content."""

        clauses = [
            "c.state = 'active'",
            "c.url IS NOT NULL",
            "trim(c.url) <> ''",
            "(e.source_key IS NULL OR e.expires_at <= ? OR (e.status = 'failed' AND e.next_retry_at <= ?))",
        ]
        values: List[object] = [classifier_version, now.isoformat(), now.isoformat()]
        if month:
            clauses.append("c.local_date LIKE ?")
            values.append(month + "-%")
        query = """
            SELECT COUNT(*) AS candidate_count
            FROM lprm_cells c
            LEFT JOIN lprm_link_enrichments e
                ON e.source_key = c.source_key
               AND e.content_hash = c.content_hash
               AND e.classifier_version = ?
            WHERE %s
        """ % " AND ".join(clauses)
        with self._lock:
            row = self._connection.execute(query, values).fetchone()
        return int(row["candidate_count"])

    def lprm_link_enrichment_attempts_since(self, since: datetime) -> int:
        """Return a privacy-neutral rate-limit counter for enrichment requests."""

        with self._lock:
            row = self._connection.execute(
                "SELECT COUNT(*) AS attempt_count FROM lprm_link_enrichment_attempts WHERE attempted_at >= ?",
                (since.isoformat(),),
            ).fetchone()
        return int(row["attempt_count"])

    def record_lprm_link_enrichment(
        self,
        *,
        cell: LprmCell,
        classifier_version: str,
        status: str,
        resource_type: Optional[str],
        color: Optional[str],
        confidence: str,
        method: str,
        attempted_at: datetime,
        retention_days: int,
        retry_delay_seconds: int,
        failure_code: Optional[str] = None,
    ) -> None:
        """Persist only an aggregate-friendly local label, never fetched text."""

        allowed_statuses = {"classified", "unknown", "blocked", "failed"}
        allowed_confidence = {"high", "medium", "low", "none"}
        if status not in allowed_statuses:
            raise ValueError("Unknown enrichment status: %s" % status)
        if confidence not in allowed_confidence:
            raise ValueError("Unknown enrichment confidence: %s" % confidence)
        if retention_days < 1 or retry_delay_seconds < 1:
            raise ValueError("Enrichment retention and retry delay must be positive")
        if status == "classified" and not resource_type:
            raise ValueError("A classified enrichment needs a resource type")
        if status != "classified" and resource_type:
            raise ValueError("Only classified enrichments may carry a resource type")
        attempted_text = attempted_at.isoformat()
        expires_at = (attempted_at + timedelta(days=retention_days)).isoformat()
        next_retry_at = (
            (attempted_at + timedelta(seconds=retry_delay_seconds)).isoformat()
            if status == "failed"
            else None
        )
        completed_at = attempted_text if status != "failed" else None
        url_hash = hashlib.sha256(str(cell.url or "").encode("utf-8")).hexdigest()
        safe_failure = (failure_code or "")[:80] or None

        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO lprm_link_enrichments(
                    source_key, content_hash, classifier_version, url_hash, status,
                    resource_type, color, confidence, method, attempts, attempted_at,
                    completed_at, next_retry_at, expires_at, failure_code
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
                ON CONFLICT(source_key, content_hash, classifier_version) DO UPDATE SET
                    url_hash = excluded.url_hash,
                    status = excluded.status,
                    resource_type = excluded.resource_type,
                    color = excluded.color,
                    confidence = excluded.confidence,
                    method = excluded.method,
                    attempts = lprm_link_enrichments.attempts + 1,
                    attempted_at = excluded.attempted_at,
                    completed_at = excluded.completed_at,
                    next_retry_at = excluded.next_retry_at,
                    expires_at = excluded.expires_at,
                    failure_code = excluded.failure_code
                """,
                (
                    cell.source_key,
                    cell.content_hash,
                    classifier_version,
                    url_hash,
                    status,
                    resource_type,
                    color,
                    confidence,
                    method[:80],
                    attempted_text,
                    completed_at,
                    next_retry_at,
                    expires_at,
                    safe_failure,
                ),
            )
            self._connection.execute(
                "INSERT INTO lprm_link_enrichment_attempts(attempted_at) VALUES (?)",
                (attempted_text,),
            )
            self._connection.execute(
                "DELETE FROM lprm_link_enrichment_attempts WHERE attempted_at < ?",
                ((attempted_at - timedelta(days=2)).isoformat(),),
            )

    def lprm_link_enrichment_summary(
        self,
        *,
        classifier_version: str,
        now: datetime,
        month: Optional[str] = None,
    ) -> List[LprmLinkEnrichmentSummary]:
        """Return only aggregate, local classification counts for active cells."""

        clauses = [
            "c.state = 'active'",
            "e.classifier_version = ?",
            "e.content_hash = c.content_hash",
            "e.expires_at > ?",
        ]
        values: List[object] = [classifier_version, now.isoformat()]
        if month:
            clauses.append("c.local_date LIKE ?")
            values.append(month + "-%")
        query = """
            SELECT e.status, e.resource_type, e.color, e.confidence, e.method,
                   COUNT(*) AS observation_count
            FROM lprm_link_enrichments e
            JOIN lprm_cells c ON c.source_key = e.source_key
            WHERE %s
            GROUP BY e.status, e.resource_type, e.color, e.confidence, e.method
            ORDER BY observation_count DESC, e.resource_type ASC, e.status ASC
        """ % " AND ".join(clauses)
        with self._lock:
            rows = self._connection.execute(query, values).fetchall()
        return [
            LprmLinkEnrichmentSummary(
                status=str(row["status"]),
                resource_type=str(row["resource_type"]) if row["resource_type"] else None,
                color=str(row["color"]) if row["color"] else None,
                confidence=str(row["confidence"]),
                method=str(row["method"]),
                observation_count=int(row["observation_count"]),
            )
            for row in rows
        ]

    def purge_lprm_link_enrichments(
        self, *, now: datetime, all_rows: bool = False, blocked_only: bool = False
    ) -> int:
        """Purge derived classifications only; never touch journal observations."""

        if all_rows and blocked_only:
            raise ValueError("Choose either all enrichment rows or blocked rows, not both")
        with self._lock, self._connection:
            if all_rows:
                cursor = self._connection.execute("DELETE FROM lprm_link_enrichments")
            elif blocked_only:
                cursor = self._connection.execute(
                    "DELETE FROM lprm_link_enrichments WHERE status = 'blocked'"
                )
            else:
                cursor = self._connection.execute(
                    """
                    DELETE FROM lprm_link_enrichments
                    WHERE expires_at <= ?
                       OR source_key IN (
                           SELECT source_key FROM lprm_cells WHERE state != 'active'
                       )
                    """,
                    (now.isoformat(),),
                )
        return cursor.rowcount

    def summarize(self, local_day: date, timezone) -> DailySummary:
        activities = self.for_day(local_day, timezone)
        category_minutes = Counter()
        device_minutes = Counter()
        for activity in activities:
            category_minutes[activity.category] += activity.duration_minutes
            device_minutes[activity.device] += activity.duration_minutes

        def totals(counter: Counter) -> tuple[CategoryTotal, ...]:
            return tuple(
                CategoryTotal(name, minutes)
                for name, minutes in sorted(counter.items(), key=lambda item: (-item[1], item[0]))
            )

        return DailySummary(
            date=local_day.isoformat(),
            total_minutes=sum(activity.duration_minutes for activity in activities),
            activity_count=len(activities),
            by_category=totals(category_minutes),
            by_device=totals(device_minutes),
        )

    def active_lprm_observation_counts(self, month: str) -> List[tuple[str, int]]:
        """Return aggregate active LPRM-cell counts by local day.

        This intentionally exposes neither the material text nor its URL.  It
        is used by the durable Markdown evidence exporter, where an LPRM cell
        remains an observation rather than a timed activity.
        """

        with self._lock:
            rows = self._connection.execute(
                """
                SELECT local_date, COUNT(*) AS observation_count
                FROM lprm_cells
                WHERE state = 'active' AND local_date LIKE ?
                GROUP BY local_date
                ORDER BY local_date ASC
                """,
                (month + "-%",),
            ).fetchall()
        return [(str(row["local_date"]), int(row["observation_count"])) for row in rows]

    def last_lprm_coverage_at(self, sources: Sequence[str]) -> Optional[datetime]:
        """Return the oldest last-successful scan among all configured tabs."""

        with self._lock:
            scans = {
                row["source"]: row["last_scanned_at"]
                for row in self._connection.execute(
                    "SELECT source, last_scanned_at FROM lprm_scan_state"
                )
            }
        if not sources or any(source not in scans for source in sources):
            return None
        return min(datetime.fromisoformat(scans[source]) for source in sources)

    def lprm_observation_months(self) -> List[str]:
        """Return month labels for every retained LPRM observation, without text."""

        with self._lock:
            rows = self._connection.execute(
                """
                SELECT DISTINCT substr(local_date, 1, 7) AS month
                FROM lprm_cells
                WHERE length(local_date) >= 7
                ORDER BY month ASC
                """
            ).fetchall()
        return [str(row["month"]) for row in rows]

    def lprm_change_counts(self, month: str) -> dict[str, int]:
        """Return aggregate reconciliation changes recorded during a month."""

        with self._lock:
            row = self._connection.execute(
                """
                SELECT
                    COALESCE(SUM(added), 0) AS added,
                    COALESCE(SUM(updated), 0) AS updated,
                    COALESCE(SUM(removed), 0) AS removed,
                    COALESCE(SUM(conflicts), 0) AS conflicts
                FROM lprm_notification_outbox
                WHERE observed_at LIKE ?
                """,
                (month + "-%",),
            ).fetchone()
        return {
            "added": int(row["added"]),
            "updated": int(row["updated"]),
            "removed": int(row["removed"]),
            "conflicts": int(row["conflicts"]),
        }

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def __enter__(self) -> "ActivityStore":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    @staticmethod
    def _activity_from_row(row: sqlite3.Row) -> Activity:
        return Activity(
            event_id=row["event_id"],
            occurred_at=datetime.fromisoformat(row["occurred_at"]),
            duration_minutes=row["duration_minutes"],
            title=row["title"],
            url=row["url"],
            category=row["category"],
            device=row["device"],
            notes=row["notes"],
            source=row["source"],
            external_id=row["external_id"],
            metadata=json.loads(row["metadata_json"]),
        )
