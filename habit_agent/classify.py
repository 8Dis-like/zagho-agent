"""Transparent category inference; it can later be replaced with an AI adapter."""

from __future__ import annotations

from typing import Mapping, Optional

from .config import CategoryDefinition


def infer_category(
    title: str,
    url: Optional[str],
    categories: Mapping[str, CategoryDefinition],
    fallback: str,
) -> str:
    haystack = " ".join(part for part in (title, url or "") if part).lower()
    ranked = []
    for name, definition in categories.items():
        matches = sum(1 for keyword in definition.keywords if keyword in haystack)
        if matches:
            ranked.append((matches, name))
    return max(ranked)[1] if ranked else fallback
