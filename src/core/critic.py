"""Runtime agentic do-and-judge self-critique and bounded single-pass revision."""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from core.telemetry import set_attrs, span
from evals.graders import (
    BANNED_PHRASES,
    check_151_format,
    check_banned_phrases,
    check_no_markdown_bold,
    check_no_preamble,
    check_source_link,
)
from evals.judge import judge_grounding

WEB_SLOP_PHRASES: tuple[str, ...] = BANNED_PHRASES + (
    "deployment calculus",
    "strategic implications",
    "in today's fast-paced",
    "it remains to be seen",
    "it is worth noting",
)

_INCONCLUSIVE_JUDGE_ERRORS = frozenset({"judge returned no JSON", "judge returned invalid JSON"})


def _run_grounding_check(source_text: str, draft_text: str, llm_call: Callable[[str], str] | None) -> str | None:
    """Ask the LLM judge to flag concrete unsupported factual claims; fail open on transport/mock gaps."""
    if not llm_call or not source_text.strip():
        return None
    try:
        verdict = judge_grounding(source_text, draft_text, llm_call=llm_call)
    except Exception:
        return None

    claims = [c for c in verdict.unsupported_claims if c not in _INCONCLUSIVE_JUDGE_ERRORS]
    if not verdict.passed and claims:
        return "Unsupported factual claims: " + "; ".join(claims)
    return None


def critique_social_post(
    platform: str,
    draft: str,
    source_text: str,
    allowed_links: list[str],
    *,
    llm_call: Callable[[str], str] | None = None,
) -> list[str]:
    """Return concrete quality/grounding issues for a social post (`[]` if acceptable)."""
    issues: list[str] = []
    for check in (
        check_banned_phrases(draft),
        check_no_markdown_bold(draft),
        check_no_preamble(draft),
    ):
        if not check.passed:
            issues.append(f"{check.name}: {check.detail}".strip(": "))

    if platform.lower() == "linkedin":
        fmt = check_151_format(draft)
        if not fmt.passed:
            issues.append(f"{fmt.name}: {fmt.detail}".strip(": "))
        if allowed_links:
            src = check_source_link(draft, allowed_links)
            if not src.passed:
                issues.append(f"{src.name}: {src.detail}".strip(": "))

    if not issues:
        grounding_issue = _run_grounding_check(source_text, draft, llm_call)
        if grounding_issue:
            issues.append(grounding_issue)
    return issues


def critique_web_article(
    article: dict,
    source_text: str,
    *,
    llm_call: Callable[[str], str] | None = None,
) -> list[str]:
    """Return concrete editorial/grounding issues for a drafted web brief (`[]` if acceptable)."""
    issues: list[str] = []
    title = str(article.get("title", "")).strip()
    lead = str(article.get("lead", "")).strip()
    sections = [s for s in article.get("sections", []) if isinstance(s, dict) and str(s.get("body", "")).strip()]

    if not title:
        issues.append("missing headline")
    if not lead and not sections:
        issues.append("missing article lead and body sections")

    parts = [
        title,
        str(article.get("dek", "")),
        lead,
        " ".join(str(t) for t in article.get("takeaways", [])),
        " ".join(f"{s.get('heading', '')} {s.get('body', '')}" for s in sections),
    ]
    full_text = "\n".join(p for p in parts if p.strip())

    slop_hits = [p for p in WEB_SLOP_PHRASES if p in full_text.lower()]
    if slop_hits:
        issues.append(f"banned AI-slop phrases: {', '.join(slop_hits)}")
    if "**" in full_text:
        issues.append("contains disallowed markdown bold (**)")

    if not issues:
        grounding_issue = _run_grounding_check(source_text, full_text, llm_call)
        if grounding_issue:
            issues.append(grounding_issue)
    return issues


def revise_social_post_if_needed(
    platform: str,
    draft: str,
    source_text: str,
    allowed_links: list[str],
    *,
    llm_call: Callable[[str], str],
    postprocess: Callable[[str], str],
) -> tuple[str, bool]:
    """Critique a drafted social post and execute at most one bounded revision pass."""
    with span("agent.self_critique", **{"critique.target": "social", "critique.platform": platform}):
        issues = critique_social_post(platform, draft, source_text, allowed_links, llm_call=llm_call)
        set_attrs(**{"critique.issues_count": len(issues)})
        if not issues:
            set_attrs(**{"critique.revised": False})
            return draft, False

        revise_prompt = (
            f"Revise this {platform} post to fix ALL listed issues while staying strictly faithful to SOURCE.\n"
            "Do NOT include any preamble ('Here is...', 'Sure:'), markdown bold (**), or invented facts/URLs.\n\n"
            "ISSUES TO FIX:\n"
            + "\n".join(f"- {issue}" for issue in issues)
            + f"\n\nSOURCE:\n<source>\n{source_text}\n</source>\n\n"
            + f"DRAFT:\n<draft>\n{draft}\n</draft>\n\n"
            "Return ONLY the final revised post text."
        )
        try:
            revised_raw = llm_call(revise_prompt)
            revised = postprocess(revised_raw or "").strip()
            if revised:
                set_attrs(**{"critique.revised": True})
                return revised, True
        except Exception as ex:
            print(f"[Critic] Bounded social revision skipped cleanly: {ex}")

        set_attrs(**{"critique.revised": False})
        return draft, False


def revise_web_article_if_needed(
    article: dict,
    source_text: str,
    *,
    llm_call: Callable[[str], str],
    parse_and_sanitize: Callable[[str], dict | None],
) -> tuple[dict, bool]:
    """Critique a drafted web article dict and execute at most one bounded JSON revision pass."""
    with span("agent.self_critique", **{"critique.target": "web_article"}):
        issues = critique_web_article(article, source_text, llm_call=llm_call)
        set_attrs(**{"critique.issues_count": len(issues)})
        if not issues:
            set_attrs(**{"critique.revised": False})
            return article, False

        revise_prompt = (
            "Revise this JSON article brief to fix ALL listed issues while staying 100% grounded in SOURCE.\n"
            "Preserve the exact JSON schema keys (`title`, `dek`, `lead`, `category`, `tags`, `takeaways`, `sections`, `image_query`).\n"
            "Never use markdown bold (**) or invent claims missing from SOURCE.\n\n"
            "ISSUES TO FIX:\n"
            + "\n".join(f"- {issue}" for issue in issues)
            + f"\n\nSOURCE:\n<source>\n{source_text}\n</source>\n\n"
            + f"DRAFT JSON:\n{json.dumps(article, ensure_ascii=False)}\n\n"
            "Return STRICTLY the valid revised JSON object."
        )
        try:
            revised_raw = llm_call(revise_prompt) or ""
            match = re.search(r"\{.*\}", revised_raw.replace("```json", "").replace("```", ""), re.DOTALL)
            candidate_raw = match.group(0) if match else revised_raw
            parsed = parse_and_sanitize(candidate_raw)
            if isinstance(parsed, dict) and parsed.get("title") and (parsed.get("lead") or parsed.get("sections")):
                set_attrs(**{"critique.revised": True})
                return parsed, True
        except Exception as ex:
            print(f"[Critic] Bounded web revision skipped cleanly: {ex}")

        set_attrs(**{"critique.revised": False})
        return article, False
