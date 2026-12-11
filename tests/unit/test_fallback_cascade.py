"""Unit tests for the 3-tier self-healing LLM fallback cascade."""

from __future__ import annotations

import pytest

from core import llm_processor


@pytest.mark.parametrize(
    "err",
    [
        "429 ResourceExhausted: prepayment credits depleted",
        "401 Unauthorized: API_KEY_INVALID",
        "403 Forbidden: ACCESS_TOKEN_TYPE_UNSUPPORTED",
        "API key not valid. Please pass a valid API key.",
    ],
)
def test_is_unretryable_gemini_error_detects_auth_and_quota(err: str) -> None:
    assert llm_processor.is_unretryable_gemini_error(err) is True


def test_generate_with_retry_fast_fails_to_hf_without_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep_calls: list[int] = []
    gemini_calls = 0

    def fake_call_gemini(_prompt: str):
        nonlocal gemini_calls
        gemini_calls += 1
        raise RuntimeError("429 ResourceExhausted: prepayment credits depleted")

    def fake_hf_fallback(_prompt: str):
        return llm_processor.LLMResponseWrapper("HF fallback answer")

    monkeypatch.setattr(llm_processor, "_call_gemini", fake_call_gemini)
    monkeypatch.setattr(llm_processor, "generate_with_hf_fallback", fake_hf_fallback)
    monkeypatch.setattr(llm_processor.time, "sleep", lambda s: sleep_calls.append(s))

    result = llm_processor.generate_with_retry("Test prompt")
    assert result.text == "HF fallback answer"
    assert gemini_calls == 1
    assert sleep_calls == []


def test_draft_social_post_falls_back_to_tier3_deterministic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        llm_processor,
        "generate_with_retry",
        lambda _prompt: (_ for _ in ()).throw(RuntimeError("All cloud LLMs unavailable")),
    )

    articles = [
        {
            "title": "Anthropic Launches Enterprise Eval Suite",
            "summary": "New tooling measures grounding accuracy. Latency stays under 200ms.",
            "link": "https://anthropic.com/news/evals",
            "source": "Anthropic",
        }
    ]
    post = llm_processor.draft_social_post("linkedin", articles)
    assert "@[Anthropic](urn:li:organization:7936402)" in post
    assert post.count("• ") == 5
    assert "https://anthropic.com/news/evals" in post
