"""LLM-as-a-Judge grounding check: is every factual claim in the post supported by the source text?"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field

JUDGE_PROMPT = """You are a strict fact-checking judge. Compare a social media POST against its SOURCE.

A claim is SUPPORTED only if the SOURCE states it or it follows directly from the SOURCE.
Numbers, dates, product names, benchmarks and company names must match the SOURCE exactly.
General framing or opinion in the closing analyst sentence is allowed if it does not assert new facts.

Return ONLY a JSON object:
{{"score": <1-5 integer, 5 = every claim supported>, "unsupported_claims": ["..."], "verdict": "pass" or "fail"}}
Use "fail" if any specific number, name or fact is not supported by the SOURCE.

SOURCE:
<source>
{source}
</source>

POST:
<post>
{post}
</post>
"""


@dataclass
class JudgeResult:
    score: int
    verdict: str
    unsupported_claims: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.verdict == "pass" and self.score >= 4


def parse_judge_output(raw: str) -> JudgeResult:
    """Parse the judge's JSON, tolerating fences or chatter. Unparseable output counts as a failure."""
    text = raw.replace("```json", "").replace("```", "")
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return JudgeResult(score=1, verdict="fail", unsupported_claims=["judge returned no JSON"])
    try:
        data = json.loads(match.group(0))
        return JudgeResult(
            score=int(data.get("score", 1)),
            verdict=str(data.get("verdict", "fail")).lower(),
            unsupported_claims=[str(c) for c in data.get("unsupported_claims", [])],
        )
    except (ValueError, TypeError):
        return JudgeResult(score=1, verdict="fail", unsupported_claims=["judge returned invalid JSON"])


def default_llm_call(prompt: str) -> str:
    from core.config import get_settings
    from core.llm_processor import _openai_compatible_chat, extract_text, generate_with_retry

    cfg = get_settings()
    if cfg.local_llm_base_url and cfg.local_llm_model:
        endpoint = f"{cfg.local_llm_base_url.rstrip('/')}/chat/completions"
        res = _openai_compatible_chat(endpoint, cfg.local_llm_api_key, cfg.local_llm_model, prompt)
        return extract_text(res) if res else ""

    return extract_text(generate_with_retry(prompt, max_retries=2))


def judge_grounding(
    source_text: str, post: str, llm_call: Callable[[str], str] | None = None
) -> JudgeResult:
    """Ask the judge model whether `post` is grounded in `source_text`."""
    call = llm_call or default_llm_call
    # Strip the transparency footer so the judge only sees the editorial content.
    editorial = post.split("\n---\n")[0]
    return parse_judge_output(call(JUDGE_PROMPT.format(source=source_text, post=editorial)))
