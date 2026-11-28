"""Human-friendly text intake used by the command line and a future chat bot."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Mapping, Optional
from urllib.parse import urlparse

from .classify import infer_category
from .config import CategoryDefinition
from .domain import Activity


_URL_RE = re.compile(r"https?://[^\s)]+", re.IGNORECASE)
_HOURS_AND_MINUTES_RE = re.compile(
    r"(?<!\w)(?:(?P<hours>\d+(?:\.\d+)?)\s*h(?:ours?)?)(?:\s*(?P<minutes>\d+)\s*m(?:in(?:utes?)?)?)?(?!\w)",
    re.IGNORECASE,
)
_MINUTES_RE = re.compile(r"(?<!\w)(?P<minutes>\d+)\s*m(?:in(?:utes?)?)?(?!\w)", re.IGNORECASE)


class IntakeError(ValueError):
    pass


def _extract_duration(text: str) -> tuple[int, str]:
    match = _HOURS_AND_MINUTES_RE.search(text)
    if match:
        minutes = round(float(match.group("hours")) * 60) + int(match.group("minutes") or 0)
        return minutes, text[: match.start()] + text[match.end() :]
    match = _MINUTES_RE.search(text)
    if match:
        return int(match.group("minutes")), text[: match.start()] + text[match.end() :]
    raise IntakeError("Include a duration such as '25m' or '1h 15m'.")


def parse_quick_log(
    text: str,
    *,
    occurred_at: datetime,
    categories: Mapping[str, CategoryDefinition],
    default_category: str,
    default_device: str,
    source: str = "chat",
) -> Activity:
    """Parse e.g. ``log 25m Systems design https://example.com #reading on iPad``."""

    clean = text.strip()
    if clean.lower().startswith("log "):
        clean = clean[4:].strip()
    duration_minutes, remainder = _extract_duration(clean)

    urls = _URL_RE.findall(remainder)
    url = urls[0] if urls else None
    for found in urls:
        remainder = remainder.replace(found, " ")

    explicit_category = None
    for candidate in categories:
        tag = "#" + candidate.lower()
        if tag in remainder.lower():
            explicit_category = candidate
            remainder = re.sub(re.escape(tag), " ", remainder, flags=re.IGNORECASE)
            break

    device = default_device
    device_match = re.search(r"\bon\s+([A-Za-z][A-Za-z0-9 _-]{0,30})\s*$", remainder, re.IGNORECASE)
    if device_match:
        device = device_match.group(1).strip()
        remainder = remainder[: device_match.start()]

    title = re.sub(r"\s+", " ", remainder).strip(" -—:;")
    if not title:
        title = urlparse(url).netloc if url else "Untitled activity"

    category = explicit_category or infer_category(title, url, categories, default_category)
    return Activity(
        occurred_at=occurred_at,
        duration_minutes=duration_minutes,
        title=title,
        url=url,
        category=category,
        device=device,
        source=source,
    )
