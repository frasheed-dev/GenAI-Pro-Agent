"""Data models for the animated visual engine."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

CARD_WIDTH = 1080
CARD_HEIGHT = 1350

TEMPLATE_STAT = "stat_card"
TEMPLATE_COMPARISON = "comparison"
TEMPLATE_FLOW = "flow_diagram"
TEMPLATE_QUOTE = "editorial_quote"
TEMPLATES = (TEMPLATE_STAT, TEMPLATE_COMPARISON, TEMPLATE_FLOW, TEMPLATE_QUOTE)


@dataclass
class VisualPayload:
    """Content for one editorial visual (a card that animates over progress t in [0, 1])."""

    headline: str  # *word* wraps accent-highlighted keywords
    category: str = "MARKET INTELLIGENCE"
    template: str = TEMPLATE_QUOTE
    bullets: list[str] = field(default_factory=list)
    question: str = ""
    source_label: str = "genai-pro.com"
    stat_value: str = ""  # e.g. "288 GB"
    stat_label: str = ""
    left_title: str = ""
    right_title: str = ""
    left_points: list[str] = field(default_factory=list)
    right_points: list[str] = field(default_factory=list)


@dataclass
class VisualResult:
    """Rendered assets and which cascade tier produced them."""

    tier: str  # "agentic" | "template" | "pillow"
    png: Path | None = None
    gif: Path | None = None
    mp4: Path | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def primary_image(self) -> Path | None:
        return self.png


_NUMBER_RE = re.compile(r"(\$?\d[\d,.]*\s?(?:%|x|X|GB|TB|MB|B|M|K|ms|k|billion|million)?)")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("*", "")).strip()


def payload_from_metadata(meta: dict) -> VisualPayload:
    """Map the LLM/heuristic image metadata dict into a payload and choose a template."""
    headline = meta.get("headline") or "Generative AI Industry Development"
    bullets = [_clean(b) for b in (meta.get("carousel_bullets") or []) if b][:3]
    payload = VisualPayload(
        headline=headline,
        category=(meta.get("category") or "MARKET INTELLIGENCE").upper(),
        bullets=bullets,
        question=meta.get("discussion_question") or "",
    )

    plain = _clean(headline)
    vs = re.split(r"\s+(?:vs\.?|versus)\s+", plain, maxsplit=1, flags=re.IGNORECASE)
    if len(vs) == 2:
        payload.template = TEMPLATE_COMPARISON
        payload.left_title, payload.right_title = vs[0][:28], vs[1][:28]
        payload.left_points = bullets[:2]
        payload.right_points = bullets[2:3] or bullets[:1]
        return payload

    for text in [plain, *bullets]:
        match = _NUMBER_RE.search(text)
        if match and any(ch.isdigit() for ch in match.group(1)) and len(match.group(1).strip()) >= 2:
            payload.template = TEMPLATE_STAT
            payload.stat_value = match.group(1).strip().rstrip(".,")
            if text is plain and len(bullets) > 1:
                # Headline already states the stat; use the first bullet as the caption.
                payload.stat_label = bullets[0][:70]
                payload.bullets = bullets[1:]
            else:
                payload.stat_label = _clean(text.replace(match.group(1), "", 1))[:70] or plain[:70]
            return payload

    if len(bullets) >= 3:
        payload.template = TEMPLATE_FLOW
    else:
        payload.template = TEMPLATE_QUOTE
    return payload
