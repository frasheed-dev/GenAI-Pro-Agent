"""Tier 1 (optional): text-only Gemini authors a bespoke animated HTML/SVG card.

Uses only text generation (free-tier eligible). Output is validated before use;
any failure simply falls through to the deterministic templates.
"""

from __future__ import annotations

import re

from visuals.models import CARD_HEIGHT, CARD_WIDTH, VisualPayload

_FORBIDDEN = re.compile(r"<script[^>]+src=|<link[^>]+href=\s*[\"']https?:|@import|fetch\(|XMLHttpRequest|<iframe", re.I)

PROMPT = """You are an editorial information designer (minimalist diagram-design style: 1px hairlines,
one accent colour #F4B41A on deep navy #0B1E2D, generous whitespace, no drop shadows).
Create ONE self-contained HTML document, exactly {w}x{h}px, for this news card.

Headline: {headline}
Category: {category}
Key points: {points}

HARD RULES:
- Inline CSS + inline SVG only. No external fonts, images, scripts, or network requests.
- Define `window.setProgress(t)` (t in [0,1)) that deterministically sets the animation state:
  reveal elements during t in [0,0.55], hold until 0.88, fade everything out 0.88-1.0 (seamless loop).
  Do NOT use CSS animations, setTimeout, or requestAnimationFrame. Call window.setProgress(0) at load.
- Include a diagram (flow, comparison or stat visual) that explains the story, not decoration.
- Output ONLY the HTML document, no markdown fences, no commentary."""


def validate_html(doc: str) -> bool:
    """Accept only self-contained documents that expose the progress hook."""
    return (
        "<html" in doc.lower()
        and "window.setProgress" in doc
        and not _FORBIDDEN.search(doc)
        and "requestAnimationFrame" not in doc
    )


def author_html(payload: VisualPayload) -> str | None:
    """Ask Gemini for a bespoke card. Returns validated HTML, or None to fall back."""
    from core.config import get_settings

    if not get_settings().gemini_api_key:
        return None
    try:
        from core.llm_processor import extract_text, generate_with_retry

        prompt = PROMPT.format(
            w=CARD_WIDTH,
            h=CARD_HEIGHT,
            headline=payload.headline.replace("*", ""),
            category=payload.category,
            points="; ".join(payload.bullets) or payload.question,
        )
        text = extract_text(generate_with_retry(prompt, max_retries=1)).strip()
        text = re.sub(r"^```(?:html)?\s*|\s*```$", "", text, flags=re.I).strip()
        return text if validate_html(text) else None
    except Exception as exc:  # noqa: BLE001 - any failure must fall back to templates
        print(f"[Visuals] Agentic tier unavailable: {exc}")
        return None
