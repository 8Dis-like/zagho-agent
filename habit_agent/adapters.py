"""Ports for external systems.

Implementing a new device collector, sheet provider, or messenger only requires
one of these small interfaces; the core ledger is intentionally untouched.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Protocol, Tuple

from .domain import Activity, LprmCell


@dataclass(frozen=True)
class SheetRow:
    values: Mapping[str, Any]
    category_color: str


class SheetWriter(Protocol):
    destination: str

    def append(self, row: SheetRow) -> str:
        """Append one row and return a remote reference."""


class Notifier(Protocol):
    def send(self, text: str) -> None:
        """Deliver an update to the owner."""


class ActivitySource(Protocol):
    """A pull-based device or service collector.

    The opaque cursor belongs to the source, so collectors can use a timestamp,
    a history record ID, or a vendor continuation token without changing core
    storage.
    """

    name: str

    def collect(self, cursor: Optional[str]) -> Tuple[tuple[Activity, ...], Optional[str]]:
        """Return activities since cursor and the next committed cursor."""


class LprmReader(Protocol):
    """Read a full LPRM daily-grid snapshot without writing to Feishu."""

    destination: str
    file_token: str

    def scan(self) -> Mapping[str, Tuple[LprmCell, ...]]:
        """Return material cells grouped by configured sheet/tab ID."""

    def source_for_sheet(self, sheet_id: str) -> str:
        """Return a stable local cursor namespace for a sheet/tab."""


def project_activity(
    activity: Activity,
    *,
    category_display_name: str,
    category_color: str,
) -> SheetRow:
    """Project canonical activity data without assuming a provider's API."""

    return SheetRow(
        values={
            "occurred_at": activity.occurred_at.isoformat(timespec="minutes"),
            "title": activity.title,
            "url": activity.url or "",
            "duration_minutes": str(activity.duration_minutes),
            "category": category_display_name,
            "device": activity.device,
            "notes": activity.notes or "",
            "event_id": activity.event_id,
        },
        category_color=category_color,
    )
