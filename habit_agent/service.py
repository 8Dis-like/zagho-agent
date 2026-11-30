"""Application orchestration for ingestion, sync, and concise updates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional, Sequence
from uuid import uuid4
from zoneinfo import ZoneInfo

from .adapters import ActivitySource, LprmReader, Notifier, SheetWriter, project_activity
from .config import AgentSettings
from .domain import Activity, DailySummary, LprmMonitorResult
from .intake import parse_quick_log
from .store import ActivityStore


@dataclass(frozen=True)
class SyncResult:
    delivered: int
    pending: int


@dataclass(frozen=True)
class CollectionResult:
    accepted: int
    seen: int
    next_cursor: Optional[str]


class HabitAgent:
    def __init__(self, settings: AgentSettings, store: Optional[ActivityStore] = None) -> None:
        self.settings = settings
        self.timezone = ZoneInfo(settings.timezone)
        self.store = store or ActivityStore(settings.database_path)

    def ingest(self, activity: Activity) -> bool:
        if activity.category not in self.settings.categories:
            raise ValueError("Unknown category: %s" % activity.category)
        return self.store.add(activity)

    def ingest_text(self, text: str, *, occurred_at: Optional[datetime] = None, source: str = "chat") -> Activity:
        occurred_at = occurred_at or datetime.now(self.timezone)
        activity = parse_quick_log(
            text,
            occurred_at=occurred_at,
            categories=self.settings.categories,
            default_category=self.settings.default_category,
            default_device=self.settings.default_device,
            source=source,
        )
        self.ingest(activity)
        return activity

    def daily_summary(self, local_day: Optional[date] = None) -> DailySummary:
        return self.store.summarize(local_day or datetime.now(self.timezone).date(), self.timezone)

    def collect(self, source: ActivitySource) -> CollectionResult:
        """Run a collector once and commit its cursor only after all ingestion."""

        activities, next_cursor = source.collect(self.store.get_cursor(source.name))
        accepted = sum(1 for activity in activities if self.ingest(activity))
        if next_cursor is not None:
            self.store.set_cursor(source.name, next_cursor)
        return CollectionResult(accepted=accepted, seen=len(activities), next_cursor=next_cursor)

    def render_digest(self, local_day: Optional[date] = None) -> str:
        summary = self.daily_summary(local_day)
        if not summary.activity_count:
            return "No reading or watching logged for %s yet." % summary.date
        category_line = " · ".join(
            "%s %sm" % (self.settings.categories.get(total.category, None).display_name if total.category in self.settings.categories else total.category.title(), total.minutes)
            for total in summary.by_category
        )
        device_line = " · ".join("%s %sm" % (total.category, total.minutes) for total in summary.by_device)
        return (
            "%s — %s across %s material%s (%sh).\n%s\n%s"
            % (
                summary.date,
                "%sm" % summary.total_minutes,
                summary.activity_count,
                "" if summary.activity_count == 1 else "s",
                summary.total_hours,
                category_line,
                "Devices: " + device_line,
            )
        )

    def send_digest(self, notifier: Notifier, local_day: Optional[date] = None) -> str:
        message = self.render_digest(local_day)
        notifier.send(message)
        return message

    def sync_sheet(self, writer: SheetWriter) -> SyncResult:
        lock_name = self._remote_lock_name(writer.destination)
        holder = uuid4().hex
        if not self.store.try_acquire_remote_lock(lock_name, holder):
            raise RuntimeError("Another operation is using this Feishu workbook; retry shortly.")
        try:
            pending = self.store.undelivered(writer.destination)
            delivered = 0
            for activity in pending:
                if not self.store.try_acquire_remote_lock(lock_name, holder):
                    raise RuntimeError("Lost the Feishu workbook lock while syncing; retry safely.")
                category = self.settings.categories[activity.category]
                row = project_activity(
                    activity,
                    category_display_name=category.display_name,
                    category_color=category.color,
                )
                remote_reference = writer.append(row)
                expected_hash = self._expected_lprm_content_hash(writer, row, remote_reference)
                self.store.mark_delivered(
                    activity.event_id,
                    writer.destination,
                    remote_reference,
                    expected_content_hash=expected_hash,
                )
                delivered += 1
            return SyncResult(delivered=delivered, pending=len(pending) - delivered)
        finally:
            self.store.release_remote_lock(lock_name, holder)

    def reconcile_lprm(
        self,
        reader: LprmReader,
        *,
        event_ids: Sequence[str] = (),
    ) -> LprmMonitorResult:
        """Reconcile direct LPRM edits as observations, never guessed activities."""

        lock_name = self._remote_lock_name(reader.destination)
        holder = uuid4().hex
        if not self.store.try_acquire_remote_lock(lock_name, holder):
            raise RuntimeError("Another operation is using this Feishu workbook; retry shortly.")
        try:
            observed_at = datetime.now(self.timezone)
            totals = {
                "baseline_cells": 0,
                "added": 0,
                "updated": 0,
                "removed": 0,
                "conflicts": 0,
            }
            snapshots = reader.scan()
            for sheet_id, cells in snapshots.items():
                result = self.store.reconcile_lprm_cells(
                    source=reader.source_for_sheet(sheet_id),
                    sheet_id=sheet_id,
                    cells=cells,
                    destination=reader.destination,
                    observed_at=observed_at,
                )
                for field in totals:
                    totals[field] += getattr(result, field)
            processed = self.store.mark_lprm_events_processed(event_ids, observed_at)
            return LprmMonitorResult(
                observed_at=observed_at,
                event_triggers_processed=processed,
                **totals,
            )
        finally:
            self.store.release_remote_lock(lock_name, holder)

    def render_lprm_monitor_update(self, result: LprmMonitorResult) -> str:
        """Render privacy-preserving monitoring status for logs or mobile alerts."""

        timestamp = self._timezone_timestamp(result.observed_at)
        if result.baseline_cells and not result.has_changes:
            return (
                "LPRM monitor baseline — %s\n"
                "%s existing material cells recorded as observations; no time estimates were inferred."
                % (timestamp, result.baseline_cells)
            )
        if not result.has_changes:
            return "LPRM monitor — %s\nNo new direct sheet changes detected." % timestamp
        lines = ["LPRM changed — %s" % timestamp]
        if result.added:
            lines.append("New manual items: %s" % result.added)
        if result.updated:
            lines.append("Edited manual items: %s" % result.updated)
        if result.removed:
            lines.append("Removed manual items: %s" % result.removed)
        if result.conflicts:
            lines.append("Agent-owned cells changed manually: %s" % result.conflicts)
        if result.event_triggers_processed:
            lines.append("Feishu edit events reconciled: %s" % result.event_triggers_processed)
        return "\n".join(lines)

    def _timezone_timestamp(self, value: datetime) -> str:
        offset = value.utcoffset() or timedelta()
        sign = "+" if offset >= timedelta() else "-"
        total_minutes = abs(int(offset.total_seconds() // 60))
        return "%s %s (UTC%s%02d:%02d)" % (
            value.strftime("%Y-%m-%d %H:%M:%S"),
            self.settings.timezone,
            sign,
            total_minutes // 60,
            total_minutes % 60,
        )

    @staticmethod
    def _remote_lock_name(destination: str) -> str:
        return "feishu-workbook:%s" % destination

    @staticmethod
    def _expected_lprm_content_hash(writer: SheetWriter, row, remote_reference: str) -> str:
        expected_hash = getattr(writer, "expected_lprm_content_hash", None)
        if not callable(expected_hash):
            return ""
        value = expected_hash(row, remote_reference)
        return str(value or "")
