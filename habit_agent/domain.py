"""Domain objects deliberately independent from devices and remote services."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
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
