"""Aggregate-only durable evidence for long-lived habit reflection.

The SQLite ledger is deliberately private and can contain titles, links, notes,
and identifiers.  This module turns it into small, deterministic Markdown
evidence files that are safe to commit to a *private* Git repository and easy
for a short-lived Cloud task to pick up again.

It never renders individual material text, URLs, event IDs, notes, metadata,
or Feishu cell references.  In particular, LPRM grid cells remain material
observations, not estimated durations or activities.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
import re
from pathlib import Path
from typing import Iterable, Optional, Sequence
from zoneinfo import ZoneInfo

from .domain import Activity
from .store import ActivityStore


_MONTH_PATTERN = re.compile(r"^([0-9]{4})-([0-9]{2})$")


@dataclass(frozen=True)
class EvidenceExportResult:
    """Outcome of a single aggregate evidence export."""

    month: str
    path: Path
    changed: bool
    activity_count: int
    lprm_observations: int


@dataclass(frozen=True)
class _TimedDay:
    local_date: date
    activity_count: int
    minutes: int


def validate_month(value: str) -> str:
    """Validate a calendar month without accepting ambiguous date strings."""

    match = _MONTH_PATTERN.fullmatch(value)
    if not match:
        raise ValueError("month must use YYYY-MM, for example 2026-12")
    year, month = int(match.group(1)), int(match.group(2))
    if year < 1 or not 1 <= month <= 12:
        raise ValueError("month must use YYYY-MM, for example 2026-12")
    date(year, month, 1)
    return value


def current_month(timezone: ZoneInfo) -> str:
    """Return the local calendar month for a configured user timezone."""

    from datetime import datetime

    return datetime.now(timezone).strftime("%Y-%m")


def known_months(store: ActivityStore, timezone: ZoneInfo, *, include: str = "") -> tuple[str, ...]:
    """Return every local month that has aggregate source evidence.

    Exporting all known months lets a scheduled job correct a prior month when
    a late activity is logged or an older LPRM cell is reconciled.  The method
    returns month labels only; it does not expose activity or cell content.
    """

    months = set(store.lprm_observation_months())
    months.update(activity.occurred_at.astimezone(timezone).strftime("%Y-%m") for activity in store.all())
    if include:
        months.add(validate_month(include))
    return tuple(sorted(month for month in months if _MONTH_PATTERN.fullmatch(month)))


def export_monthly_evidence(
    store: ActivityStore,
    *,
    timezone: ZoneInfo,
    timezone_name: str,
    month: str,
    output_dir: Path,
    write: bool = True,
) -> EvidenceExportResult:
    """Render one month of deterministic, aggregate-only Markdown evidence.

    When ``write`` is false, the function simply reports whether the target
    file would change.  That makes it suitable for safe scheduled jobs and
    CI-style freshness checks.
    """

    month = validate_month(month)
    target = output_dir / "evidence" / (month + ".md")
    content, activity_count, lprm_observations = render_monthly_evidence(
        store,
        timezone=timezone,
        timezone_name=timezone_name,
        month=month,
    )
    changed = save_markdown_if_changed(target, content, write=write)
    return EvidenceExportResult(
        month=month,
        path=target,
        changed=changed,
        activity_count=activity_count,
        lprm_observations=lprm_observations,
    )


def save_markdown_if_changed(target: Path, content: str, *, write: bool) -> bool:
    previous = target.read_text(encoding="utf-8") if target.exists() else None
    if previous == content:
        return False
    if write:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return True


def render_collector_status(
    coverage_at: Optional[datetime], timezone: ZoneInfo, poll_interval_seconds: int
) -> str:
    coverage = "Waiting for a successful scan of every configured tab."
    if coverage_at is not None:
        timestamp = coverage_at.astimezone(timezone).isoformat(timespec="seconds")
        coverage = f"Every configured tab was last scanned at or after **{timestamp}**."
    return (
        "# LPRM collector\n\n"
        f"{coverage}\n\n"
        f"Times use {timezone.key}. The configured poll interval is {poll_interval_seconds} seconds. "
        "The six-hour export refreshes this page with the latest scan timestamp.\n"
    )


def render_monthly_evidence(
    store: ActivityStore,
    *,
    timezone: ZoneInfo,
    timezone_name: str,
    month: str,
) -> tuple[str, int, int]:
    """Return Markdown and source counts without emitting private raw fields."""

    month = validate_month(month)
    activities = tuple(
        activity
        for activity in store.all()
        if activity.occurred_at.astimezone(timezone).strftime("%Y-%m") == month
    )
    timed_days = _timed_days(activities, timezone)
    week_totals = _weekly_totals(timed_days)
    category_totals = _named_totals(activities, "category")
    device_totals = _named_totals(activities, "device")
    hour_totals = _hour_totals(activities, timezone)
    lprm_day_counts = store.active_lprm_observation_counts(month)
    lprm_changes = store.lprm_change_counts(month)
    lprm_observations = sum(count for _day, count in lprm_day_counts)

    lines = [
        "---",
        "format: zagho-habit-evidence/v1",
        "month: %s" % month,
        "timezone: %s" % _inline(timezone_name),
        "privacy: aggregate-only",
        "---",
        "",
        "# Habit evidence — %s" % month,
        "",
        "This deterministic local export contains aggregate evidence only. It excludes material titles, URLs, notes, event IDs, Feishu cell references, and metadata.",
        "",
        "## Coverage",
        "",
        "| Signal | Value |",
        "| --- | ---: |",
        "| Explicit timed activities | %s |" % len(activities),
        "| Explicit timed minutes | %s |" % sum(activity.duration_minutes for activity in activities),
        "| Days with explicit timed activity | %s |" % len(timed_days),
        "| Active LPRM material observations | %s |" % lprm_observations,
        "",
        "LPRM observations count non-empty journal cells. They are not time records and do not establish category, device, or duration.",
        "",
        "## Explicit time by local day",
        "",
    ]
    if timed_days:
        lines.extend(
            [
                "| Local date | Timed activities | Minutes |",
                "| --- | ---: | ---: |",
                *[
                    "| %s | %s | %s |"
                    % (day.local_date.isoformat(), day.activity_count, day.minutes)
                    for day in timed_days
                ],
            ]
        )
    else:
        lines.append("No explicit timed activity was recorded in this month.")

    lines.extend(["", "## Explicit time by ISO week", ""])
    if week_totals:
        lines.extend(
            [
                "| ISO week | Timed activities | Minutes |",
                "| --- | ---: | ---: |",
                *["| %s | %s | %s |" % item for item in week_totals],
            ]
        )
    else:
        lines.append("No explicit timed activity was recorded in this month.")

    lines.extend(["", "## Explicit time by category", ""])
    lines.extend(_render_named_totals(category_totals))
    lines.extend(["", "## Explicit time by device", ""])
    lines.extend(_render_named_totals(device_totals))
    lines.extend(["", "## Explicit time by local hour", ""])
    if hour_totals:
        lines.extend(
            [
                "| Local hour | Timed activities | Minutes |",
                "| --- | ---: | ---: |",
                *["| %02d:00 | %s | %s |" % item for item in hour_totals],
            ]
        )
    else:
        lines.append("No explicit timed activity was recorded in this month.")

    lines.extend(["", "## LPRM material observations by local day", ""])
    if lprm_day_counts:
        lines.extend(
            [
                "| Local date | Material observations |",
                "| --- | ---: |",
                *["| %s | %s |" % (day, count) for day, count in lprm_day_counts],
            ]
        )
    else:
        lines.append("No active LPRM material observations were recorded in this month.")

    lines.extend(
        [
            "",
            "## LPRM reconciliation changes",
            "",
            "| Added | Updated | Removed | Conflicts |",
            "| ---: | ---: | ---: | ---: |",
            "| %(added)s | %(updated)s | %(removed)s | %(conflicts)s |" % lprm_changes,
            "",
            "These are reconciliation events, not a count of time spent or content consumed.",
            "",
        ]
    )
    return "\n".join(lines), len(activities), lprm_observations


def _timed_days(activities: Sequence[Activity], timezone: ZoneInfo) -> tuple[_TimedDay, ...]:
    counts: Counter[date] = Counter()
    minutes: Counter[date] = Counter()
    for activity in activities:
        local_day = activity.occurred_at.astimezone(timezone).date()
        counts[local_day] += 1
        minutes[local_day] += activity.duration_minutes
    return tuple(
        _TimedDay(local_date=local_day, activity_count=counts[local_day], minutes=minutes[local_day])
        for local_day in sorted(counts)
    )


def _weekly_totals(days: Iterable[_TimedDay]) -> tuple[tuple[str, int, int], ...]:
    counts: Counter[str] = Counter()
    minutes: Counter[str] = Counter()
    for day in days:
        iso_year, iso_week, _weekday = day.local_date.isocalendar()
        label = "%04d-W%02d" % (iso_year, iso_week)
        counts[label] += day.activity_count
        minutes[label] += day.minutes
    return tuple((label, counts[label], minutes[label]) for label in sorted(counts))


def _named_totals(
    activities: Sequence[Activity], attribute: str
) -> tuple[tuple[str, int, int], ...]:
    counts: Counter[str] = Counter()
    minutes: Counter[str] = Counter()
    for activity in activities:
        name = str(getattr(activity, attribute))
        counts[name] += 1
        minutes[name] += activity.duration_minutes
    return tuple(
        (name, counts[name], minutes[name])
        for name in sorted(counts, key=lambda item: (-minutes[item], item.casefold()))
    )


def _hour_totals(
    activities: Sequence[Activity], timezone: ZoneInfo
) -> tuple[tuple[int, int, int], ...]:
    counts: Counter[int] = Counter()
    minutes: Counter[int] = Counter()
    for activity in activities:
        hour = activity.occurred_at.astimezone(timezone).hour
        counts[hour] += 1
        minutes[hour] += activity.duration_minutes
    return tuple((hour, counts[hour], minutes[hour]) for hour in sorted(counts))


def _render_named_totals(totals: Sequence[tuple[str, int, int]]) -> list[str]:
    if not totals:
        return ["No explicit timed activity was recorded in this month."]
    return [
        "| Name | Timed activities | Minutes |",
        "| --- | ---: | ---: |",
        *["| %s | %s | %s |" % (_inline(name), count, minutes) for name, count, minutes in totals],
    ]


def _inline(value: str) -> str:
    """Keep dynamic aggregate labels on one Markdown table line."""

    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\r", " ")
        .replace("\n", " ")
        .strip()
    )
