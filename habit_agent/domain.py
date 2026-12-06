"""Domain objects deliberately independent from devices and remote services."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
from typing import Dict, Optional
from uuid import uuid4


@dataclass(frozen=True)
class Activity:
    """One deliberate period spent with a material.

    `event_id` belongs to the source.  Replaying the same source event is safe;
    a distinct activity should receive a new ID even if its title is the same.
    """

    occurred_at: datetime
    duration_minutes: int
    title: str
    category: str
    device: str
    event_id: str = field(default_factory=lambda: str(uuid4()))
    url: Optional[str] = None
    notes: Optional[str] = None
    source: str = "manual"
    external_id: Optional[str] = None
    metadata: Dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.occurred_at.tzinfo is None:
            raise ValueError("occurred_at must be timezone-aware")
        if self.duration_minutes <= 0:
            raise ValueError("duration_minutes must be positive")
        if not self.title.strip():
            raise ValueError("title cannot be empty")
        if not self.category.strip():
            raise ValueError("category cannot be empty")
        if not self.device.strip():
            raise ValueError("device cannot be empty")
        if not isinstance(self.event_id, str) or not self.event_id.strip():
            raise ValueError("event_id cannot be empty")


@dataclass(frozen=True)
class CategoryTotal:
    category: str
    minutes: int


@dataclass(frozen=True)
class DailySummary:
    date: str
    total_minutes: int
    activity_count: int
    by_category: tuple[CategoryTotal, ...]
    by_device: tuple[CategoryTotal, ...]

    @property
    def total_hours(self) -> float:
        return round(self.total_minutes / 60, 1)


@dataclass(frozen=True)
class LprmCell:
    """One non-empty material cell observed in the LPRM daily grid.

    An observation is intentionally not an ``Activity``: a sheet cell has no
    trustworthy duration, device, or category on its own.
    """

    source_key: str
    sheet_id: str
    cell: str
    local_date: str
    display_text: str
    content_hash: str
    url: Optional[str] = None


def lprm_content_hash(local_date: str, display_text: str, url: Optional[str]) -> str:
    """Create the stable fingerprint shared by LPRM reads and agent writes."""

    return hashlib.sha256(
        json.dumps(
            {"date": local_date, "text": display_text, "url": url},
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


@dataclass(frozen=True)
class LprmMonitorResult:
    """Counts from one reconciliation pass, without exposing material titles."""

    observed_at: datetime
    baseline_cells: int = 0
    added: int = 0
    updated: int = 0
    removed: int = 0
    conflicts: int = 0
    event_triggers_processed: int = 0

    @property
    def change_count(self) -> int:
        return self.added + self.updated + self.removed + self.conflicts

    @property
    def has_changes(self) -> bool:
        return bool(self.change_count)


@dataclass(frozen=True)
class LprmNotification:
    """One durable, privacy-preserving LPRM update awaiting delivery."""

    notification_id: int
    result: LprmMonitorResult


@dataclass(frozen=True)
class LprmLinkEnrichmentSummary:
    """Aggregate local view of inferred linked-resource types.

    This carries no title, URL, domain, sheet reference, page text, or claim
    about time spent.  Its colour is a local legend key, not Feishu formatting.
    """

    status: str
    resource_type: Optional[str]
    color: Optional[str]
    confidence: str
    method: str
    observation_count: int
