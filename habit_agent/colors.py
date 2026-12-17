"""Personal, example-based guidance for LPRM material fills."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from functools import lru_cache
from typing import Optional

from .color_import import read_month
from .memory import validate_month


def _text(value: str, limit: int = 500) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError("Use text of at most %d characters" % limit)
    return " ".join(unicodedata.normalize("NFKC", value).split())


def _context(title: str, topics: str) -> tuple[str, str]:
    title = _text(title)
    if not title:
        raise ValueError("Enter a title")
    return title, _text(topics, 250)


def _terms(text: str) -> set[str]:
    # Keep subject words and Chinese bigrams. Episode numbers alone are weak evidence.
    text = re.sub(r"(?i)s\d+e\d+\b", " ", text)
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text).casefold()
    terms = set()
    for word in re.findall(r"[\u3400-\u9fff]+|[^\W\d_\u3400-\u9fff]+", text):
        if "\u3400" <= word[0] <= "\u9fff":
            terms.update(word[i:i + 2] for i in range(len(word) - 1))
        elif len(word) > 1 and word not in {"the", "and", "for", "of", "in", "to", "on", "with"}:
            terms.add(word)
    return terms


@lru_cache(maxsize=256)
def _oklab(color: str) -> tuple[float, float, float]:
    """Perceptual lightness and two chromatic axes for an sRGB swatch."""
    def linear(start):
        value = int(color[start:start + 2], 16) / 255
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    r, g, b = linear(1), linear(3), linear(5)
    l_root = (0.41222147 * r + 0.53633254 * g + 0.05144599 * b) ** (1 / 3)
    m_root = (0.21190350 * r + 0.68069955 * g + 0.10739696 * b) ** (1 / 3)
    s_root = (0.08830246 * r + 0.28171884 * g + 0.62997870 * b) ** (1 / 3)
    return (
        0.21045426 * l_root + 0.79361779 * m_root - 0.00407205 * s_root,
        1.97799850 * l_root - 2.42859221 * m_root + 0.45059371 * s_root,
        0.02590404 * l_root + 0.78277177 * m_root - 0.80867577 * s_root,
    )


def _features(title, topics):
    # Topic hints get extra weight in the cosine overlap between two judgments.
    features = dict.fromkeys(_terms(title), 1)
    features.update(dict.fromkeys(_terms(topics), 2))
    return features


def _rank(examples, title, topics):
    """Find distinct related judgments, with extra weight for personal topic hints."""
    query_key = (title.casefold(), topics.casefold())
    unique = {}
    for name, hint, color, chosen in examples:
        name = " ".join(unicodedata.normalize("NFKC", name).split())
        key = (name.casefold(), hint.casefold())
        if chosen or (key, color) not in unique:
            unique[key, color] = (name, hint, chosen)
    confirmed = {key for (key, _), (_, _, chosen) in unique.items() if chosen}
    left = _features(title, topics)
    norm = math.sqrt(sum(x * x for x in left.values()))
    matches = []
    exact_matches = []
    for (key, color), (name, hint, chosen) in unique.items():
        if not chosen and key in confirmed:
            continue
        label = f"{name} ({hint})" if hint else name
        exact = key == query_key
        if exact and chosen:
            return [(1.0, color, label, True)]
        if exact:
            exact_matches.append((1.0, color, label, False))
            continue
        right = _features(name, hint)
        numerator = sum(left[k] * right[k] for k in left.keys() & right.keys())
        scale = norm * math.sqrt(sum(x * x for x in right.values()))
        score = numerator / scale if scale else 0
        if score >= 0.25:
            matches.append((score * (1.5 if chosen else 1), color, label, False))
    return exact_matches or sorted(matches, reverse=True)


def suggest(examples, title: str, topics: str = "") -> dict:
    """Only human choices and observed fills can be candidates. Queries never teach."""
    title, topics = _context(title, topics)
    matches = _rank(examples, title, topics)
    if not matches:
        return dict(status="unknown", color=None, choices=[],
                    reason="No close examples yet. Add a topic hint or teach a color.")
    best = matches[0][0]
    groups = defaultdict(list)
    for score, color, name, _ in matches:
        if score < best * 0.6:
            break
        groups[color].append((score, name))
    # Keep real swatches, including distinct light/dark choices for the same topic.
    weights = {color: sum(score for score, _ in rows[:4]) for color, rows in groups.items()}
    ranked = sorted(groups, key=weights.get, reverse=True)
    choices = [
        dict(color=color, support=len(groups[color]), lightness=round(_oklab(color)[0] * 100),
             examples=[name for _, name in groups[color][:3]])
        for color in ranked[:4]
    ]
    winner = ranked[0]
    if matches[0][3]:
        status, reason = "confirmed", "You chose this shade for this title and topic."
    elif len(ranked) > 1 and weights[winner] < 1.6 * sum(weights[c] for c in ranked[1:]):
        status = "ambiguous"
        reason = "Similar entries have different fills. Which fits this topic?"
        first, second = map(_oklab, ranked[:2])
        if abs(first[0] - second[0]) > 0.08 and math.dist(first[1:], second[1:]) < 0.08:
            reason = "Similar entries differ mainly in lightness. Which shade fits this time?"
        winner = None
    elif len(groups[winner]) < 2 or best < 0.4:
        status, reason = "tentative", "Limited evidence. Check the nearest example before choosing."
    else:
        status, reason = "suggested", "Several similar entries support this shade."
    return dict(status=status, color=winner, choices=choices, reason=reason)


class ColorGuide:
    """One palette per private ledger. No access to the sheet writer or notifications."""

    def __init__(self, agent):
        self.sheet = agent.settings.sheet
        self.store = agent.store

    def status(self) -> dict:
        examples = self.store.color_examples()
        palette = Counter(row[2] for row in examples)
        confirmed = sum(chosen for _, _, _, chosen in examples)
        return dict(confirmed=confirmed, imported=len(examples) - confirmed,
                    feishu=self.sheet.enabled and self.sheet.layout == "daily_grid",
                    palette=[dict(color=c, count=n) for c, n in palette.most_common()])

    def suggest(self, title: str, topics: str = "") -> dict:
        return suggest(self.store.color_examples(), title, topics)

    def learn(self, title: str, topics: str, color: str) -> dict:
        title, topics = _context(title, topics)
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
            raise ValueError("Choose a color in #RRGGBB format")
        self.store.save_color_choice(title, topics, color.upper())
        return self.status()

    def forget(self, title: str, topics: str = "") -> dict:
        self.store.forget_color_choice(*_context(title, topics))
        return self.status()

    def import_month(self, month: str, workbook, tab: Optional[str] = None) -> dict:
        validate_month(month)
        if workbook is None:
            from .color_export import export_workbook

            workbook = export_workbook(self.sheet)
        rows = read_month(workbook, self.sheet, month, tab)
        if not rows:
            raise ValueError("No explicit RGB fills found in C–T. Previous examples were kept.")
        self.store.replace_color_month(month, rows)
        return dict(self.status(), received=len(rows))
