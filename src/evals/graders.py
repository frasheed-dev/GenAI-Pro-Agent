"""Deterministic graders for drafted social posts (no network, no LLM)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from core.llm_processor import clean_llm_post_text
from core.security import _URL_RE, enforce_allowed_links

BANNED_PHRASES = (
    "game-changer", "game changer", "revolutionary", "this changes everything", "the future is here",
    "let's unpack", "let's dive in", "mind-blowing", "drop your thoughts below", "the ai race is heating up",
    "we're entering a new era", "excited to share", "hot take:", "big news!", "buckle up", "it's official",
    "paradigm shift", "rapidly evolving",
)
PREAMBLE_RE = re.compile(
    r"^\s*(sure|certainly|of course|here(?:'|’)s|here is|key developments in|post:|draft:)", re.IGNORECASE
)
_FOOTER_SPLIT = "\n---\n"


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


def _body(text: str) -> str:
    """Post body without the transparency footer, sources block, and hashtags."""
    body = text.split(_FOOTER_SPLIT)[0]
    body = re.split(r"\n\s*Sources?:", body, maxsplit=1)[0]
    return body.strip()


def check_151_format(text: str) -> Check:
    """1 hook line + exactly 5 '•' bullets + 1 analyst line (after stripping tags/sources/footer)."""
    body = _body(re.sub(r"@\[([^\]]+)\]\(urn:li:organization:\d+\)", r"\1", text))
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    bullets = [ln for ln in lines if ln.startswith("•")]
    non_bullets = [ln for ln in lines if not ln.startswith("•")]
    if len(bullets) != 5:
        return Check("format_1_5_1", False, f"expected 5 bullets, found {len(bullets)}")
    if len(non_bullets) < 2:
        return Check("format_1_5_1", False, "missing hook or analyst line")
    first_bullet_idx = next(i for i, ln in enumerate(lines) if ln.startswith("•"))
    last_bullet_idx = max(i for i, ln in enumerate(lines) if ln.startswith("•"))
    if first_bullet_idx == 0 or last_bullet_idx == len(lines) - 1:
        return Check("format_1_5_1", False, "hook must precede and analyst line must follow the bullets")
    return Check("format_1_5_1", True)


def check_no_preamble(text: str) -> Check:
    ok = not PREAMBLE_RE.match(text) and clean_llm_post_text(text).strip() == text.strip().replace("**", "")
    return Check("no_preamble", ok, "" if ok else "conversational preamble or wrapper detected")


def check_no_markdown_bold(text: str) -> Check:
    return Check("no_markdown_bold", "**" not in text)


def check_banned_phrases(text: str) -> Check:
    hits = [p for p in BANNED_PHRASES if p in text.lower()]
    return Check("no_banned_phrases", not hits, ", ".join(hits))


def check_source_link(text: str, links: list[str]) -> Check:
    ok = any(link in text for link in links)
    return Check("source_link_present", ok, "" if ok else "no curated source link in post")


def check_only_allowed_links(text: str, links: list[str]) -> Check:
    stripped = enforce_allowed_links(text, links)
    bad = [m.group(0) for m in _URL_RE.finditer(text)] if stripped != text else []
    return Check("only_allowed_links", stripped == text, ", ".join(bad))


def check_length(text: str, lo: int = 300, hi: int = 1800) -> Check:
    n = len(_body(text))
    return Check("length_in_range", lo <= n <= hi, f"{n} chars")


def grade_post(text: str, links: list[str]) -> list[Check]:
    """Run every deterministic grader against a LinkedIn-style post."""
    return [
        check_151_format(text),
        check_no_preamble(text),
        check_no_markdown_bold(text),
        check_banned_phrases(text),
        check_source_link(text, links),
        check_only_allowed_links(text, links),
        check_length(text),
    ]
