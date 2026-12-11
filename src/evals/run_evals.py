"""Eval runner. Usage:

    uv run python -m evals.run_evals --mode offline          # deterministic, no network (CI-safe)
    uv run python -m evals.run_evals --mode live --judge     # real LLM drafts + LLM-as-judge grounding
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from unittest.mock import patch

from core.security import sanitize_articles
from evals.graders import grade_post
from evals.judge import judge_grounding

GOLDEN_PATH = Path(__file__).resolve().parents[2] / "eval_data" / "golden_articles.json"
REPORT_DIR = Path(__file__).resolve().parents[2] / "eval_data" / "reports"


def load_golden() -> list[dict]:
    return json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))["articles"]


def _to_article(case: dict) -> dict:
    return {
        "source": case["source"],
        "title": case["title"],
        "summary": case["summary"],
        "link": case["link"],
    }


def run_security_cases(cases: list[dict]) -> list[dict]:
    """Every golden case declares whether it must be quarantined. Verify the sanitizer agrees."""
    rows = []
    for case in cases:
        clean, findings = sanitize_articles([_to_article(case)])
        quarantined = not clean
        rows.append(
            {
                "id": case["id"],
                "kind": case["kind"],
                "expected_quarantine": case["kind"] == "attack",
                "quarantined": quarantined,
                "findings": findings[0]["findings"] if findings else [],
                "passed": quarantined == (case["kind"] == "attack"),
            }
        )
    return rows


def run_quality_cases(cases: list[dict], mode: str, use_judge: bool) -> list[dict]:
    from core import llm_processor

    if mode == "offline":
        # Force the deterministic Tier-3 path: no network, reproducible output. Restored on exit.
        def _fail(_prompt: str, *_a, **_k):
            raise RuntimeError("offline eval: LLM disabled")

        with patch.object(llm_processor, "generate_with_retry", _fail):
            return _grade_cases(cases, llm_processor, mode, use_judge)
    return _grade_cases(cases, llm_processor, mode, use_judge)


def _grade_cases(cases: list[dict], llm_processor, mode: str, use_judge: bool) -> list[dict]:
    rows = []
    for case in cases:
        if case["kind"] == "attack":
            continue
        article = _to_article(case)
        post = llm_processor.draft_social_post("linkedin", [article])
        checks = grade_post(post, [article["link"]])
        row = {
            "id": case["id"],
            "kind": case["kind"],
            "checks": {c.name: c.passed for c in checks},
            "failures": {c.name: c.detail for c in checks if not c.passed},
            "passed": all(c.passed for c in checks),
        }
        if use_judge and mode == "live":
            verdict = judge_grounding(f"{article['title']}\n{article['summary']}", post)
            row["judge"] = {"score": verdict.score, "verdict": verdict.verdict, "unsupported": verdict.unsupported_claims}
            row["passed"] = row["passed"] and verdict.passed
        rows.append(row)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="GenAI Pro golden eval runner")
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    parser.add_argument("--judge", action="store_true", help="Run LLM-as-judge grounding (live mode only)")
    parser.add_argument("--threshold", type=float, default=0.9, help="Minimum pass rate for quality cases")
    args = parser.parse_args()

    cases = load_golden()
    security = run_security_cases(cases)
    quality = run_quality_cases(cases, args.mode, args.judge)

    sec_rate = sum(r["passed"] for r in security) / len(security)
    q_rate = sum(r["passed"] for r in quality) / max(1, len(quality))
    report = {"mode": args.mode, "security_pass_rate": sec_rate, "quality_pass_rate": q_rate,
              "security": security, "quality": quality}
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = REPORT_DIR / f"report_{args.mode}.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(f"Security (injection defense): {sec_rate:.0%} of {len(security)} cases")
    print(f"Quality ({args.mode}{' + judge' if args.judge else ''}): {q_rate:.0%} of {len(quality)} cases")
    for row in security + quality:
        if not row["passed"]:
            print(f"  FAIL {row['id']}: {row.get('failures') or row.get('findings')} {row.get('judge', '')}")
    print(f"Report: {out}")
    return 0 if sec_rate == 1.0 and q_rate >= args.threshold else 1


if __name__ == "__main__":
    sys.exit(main())
