"""Local ledger and delivery receipts.

The ledger is the dependable source of sync state.  Feishu remains the
human-facing journal, so a failed network call can always be retried safely.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import List, Optional, Union

from .domain import Activity, CategoryTotal, DailySummary


class ActivityStore:
    def __init__(self, database_path: Union[Path, str]) -> None:
        path = Path(database_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(str(path), check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._initialize()

    def _initialize(self) -> None:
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
                    delivered_at TEXT NOT NULL,
                    PRIMARY KEY (event_id, destination)
                );
                CREATE TABLE IF NOT EXISTS source_cursors (
                    source TEXT PRIMARY KEY,
                    cursor TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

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

    def mark_delivered(self, event_id: str, destination: str, remote_reference: str = "") -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT OR IGNORE INTO deliveries(event_id, destination, remote_reference, delivered_at)
                VALUES (?, ?, ?, ?)
                """,
                (event_id, destination, remote_reference, datetime.utcnow().isoformat() + "Z"),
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
