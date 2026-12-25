"""Unit tests for the 3-tier self-healing LLM fallback cascade."""

from __future__ import annotations

import pytest

from core import llm_processor


@pytest.fixture(autouse=True)
def _reset_gemini_circuit_breaker():
    llm_processor._gemini_disabled_for_run = False
    yield
    llm_processor._gemini_disabled_for_run = False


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


def test_generate_with_retry_skips_gemini_after_unretryable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    gemini_calls = 0
    hf_calls = 0

    def fake_call_gemini(_prompt: str):
        nonlocal gemini_calls
        gemini_calls += 1
        raise RuntimeError("402 Payment Required: prepayment credits depleted")

    def fake_hf_fallback(_prompt: str):
        nonlocal hf_calls
        hf_calls += 1
        return llm_processor.LLMResponseWrapper(f"fallback-{hf_calls}")

    monkeypatch.setattr(llm_processor, "_call_gemini", fake_call_gemini)
    monkeypatch.setattr(llm_processor, "generate_with_hf_fallback", fake_hf_fallback)

    first = llm_processor.generate_with_retry("First prompt")
    second = llm_processor.generate_with_retry("Second prompt")
    assert first.text == "fallback-1"
    assert second.text == "fallback-2"
    assert gemini_calls == 1
    assert hf_calls == 2


def test_openai_compatible_chat_raises_on_empty_body(monkeypatch: pytest.MonkeyPatch) -> None:
    import requests

    class EmptyResponse:
        status_code = 200
        text = ""

        def json(self):
            raise ValueError("should not parse empty body")

    monkeypatch.setattr(requests, "post", lambda *args, **kwargs: EmptyResponse())
    with pytest.raises(RuntimeError, match="Empty response body"):
        llm_processor._openai_compatible_chat(
            "https://models.github.ai/inference/chat/completions",
            "dummy-token",
            "openai/gpt-4.1-mini",
            "hello",
        )


def test_curate_articles_fallback_prioritizes_ai_over_gadget_news(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        llm_processor,
        "generate_with_retry",
        lambda _prompt: (_ for _ in ()).throw(RuntimeError("All LLMs down")),
    )
    articles = [
        {
            "title": "In 2027, Apple could launch smart glasses and so many iPhones",
            "summary": "Smartphones and consumer hardware timeline for the 20-year anniversary.",
            "link": "https://example.com/iphone",
            "source": "TechCrunch",
        },
        {
            "title": "Claude users' biggest request is AI safety",
            "summary": "Anthropic surveyed Claude Code developers on LLM evaluation and model safety.",
            "link": "https://example.com/claude-safety",
            "source": "TechCrunch",
        },
        {
            "title": "OpenAI ships new reasoning benchmark for enterprise agents",
            "summary": "Focuses on coding accuracy and agentic inference cost.",
            "link": "https://example.com/openai-eval",
            "source": "TechCrunch",
        },
    ]
    curated = llm_processor.curate_articles(articles)
    titles = [a["title"] for a in curated]
    assert "In 2027, Apple could launch smart glasses and so many iPhones" not in titles
    assert len(curated) == 2


def test_model_candidates_prepends_override_without_duplicates() -> None:
    defaults = ("openai/gpt-4.1-mini", "openai/gpt-4o-mini")
    assert llm_processor._model_candidates(None, defaults) == defaults
    assert llm_processor._model_candidates("openai/gpt-4o-mini", defaults) == (
        "openai/gpt-4o-mini",
        "openai/gpt-4.1-mini",
    )
    assert llm_processor._model_candidates("custom/model-x", defaults) == (
        "custom/model-x",
        "openai/gpt-4.1-mini",
        "openai/gpt-4o-mini",
    )


def test_generate_with_hf_fallback_uses_nvidia_nim_with_override(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    calls: list[tuple[str, str, str]] = []
    fake_cfg = SimpleNamespace(
        github_token=None,
        github_model=None,
        groq_api_key=None,
        groq_model=None,
        nvidia_api_key="nv-test-key",
        nvidia_model="custom/nemotron-test",
        openrouter_api_key=None,
        openrouter_model=None,
        hf_token=None,
        hf_model=None,
    )

    def fake_chat(url: str, token: str, model_id: str, _prompt: str, **_kwargs):
        calls.append((url, token, model_id))
        return llm_processor.LLMResponseWrapper("NVIDIA NIM response")

    monkeypatch.setattr(llm_processor, "get_settings", lambda: fake_cfg)
    monkeypatch.setattr(llm_processor, "_openai_compatible_chat", fake_chat)

    res = llm_processor.generate_with_hf_fallback("hello")
    assert res is not None and res.text == "NVIDIA NIM response"
    assert calls == [
        ("https://integrate.api.nvidia.com/v1/chat/completions", "nv-test-key", "custom/nemotron-test")
    ]


def test_extract_text_strips_reasoning_think_blocks() -> None:
    wrapped = llm_processor.LLMResponseWrapper('<think>\ninternal reasoning\n</think>\n{"ok": true}')
    assert llm_processor.extract_text(wrapped) == '{"ok": true}'

    unclosed = llm_processor.LLMResponseWrapper('{"ok": true}<think>truncated reasoning')
    assert llm_processor.extract_text(unclosed) == '{"ok": true}'


def test_generate_with_hf_fallback_rejects_truncated_json_and_advances(monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    from types import SimpleNamespace

    calls: list[str] = []
    fake_cfg = SimpleNamespace(
        github_token="gh-test",
        github_model="openai/gpt-4.1-mini",
        groq_api_key="groq-test",
        groq_model="llama-3.3-70b-versatile",
        nvidia_api_key=None,
        nvidia_model=None,
        openrouter_api_key=None,
        openrouter_model=None,
        hf_token=None,
        hf_model=None,
    )

    def fake_chat(_url: str, _token: str, model_id: str, _prompt: str, **_kwargs):
        calls.append(model_id)
        if model_id != "llama-3.3-70b-versatile":
            return llm_processor.LLMResponseWrapper('{"title": "Truncated mid-json')
        return llm_processor.LLMResponseWrapper('{"title": "Complete JSON"}')

    monkeypatch.setattr(llm_processor, "get_settings", lambda: fake_cfg)
    monkeypatch.setattr(llm_processor, "_openai_compatible_chat", fake_chat)

    res = llm_processor.generate_with_hf_fallback(
        "draft json",
        validator=lambda raw: isinstance(json.loads(raw), dict) and "title" in json.loads(raw),
    )
    assert res is not None
    assert json.loads(llm_processor.extract_text(res))["title"] == "Complete JSON"
    assert "llama-3.3-70b-versatile" in calls
    assert len(calls) == 4  # 3 GitHub model candidates rejected -> succeeded on Groq primary
