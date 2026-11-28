"""Application orchestration for ingestion, sync, and concise updates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional
from zoneinfo import ZoneInfo

from .adapters import ActivitySource, Notifier, SheetWriter, project_activity
from .config import AgentSettings
from .domain import Activity, DailySummary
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
        pending = self.store.undelivered(writer.destination)
        delivered = 0
        for activity in pending:
            category = self.settings.categories[activity.category]
            remote_reference = writer.append(
                project_activity(
                    activity,
                    category_display_name=category.display_name,
                    category_color=category.color,
                )
            )
            self.store.mark_delivered(activity.event_id, writer.destination, remote_reference)
            delivered += 1
        return SyncResult(delivered=delivered, pending=len(pending) - delivered)
