"""Unit tests for OpenTelemetry tracing helpers (in-memory exporter, no network)."""

from __future__ import annotations

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from core import llm_processor, telemetry


@pytest.fixture(autouse=True)
def _reset_gemini_circuit_breaker():
    llm_processor._gemini_disabled_for_run = False
    yield
    llm_processor._gemini_disabled_for_run = False


@pytest.fixture
def exporter(monkeypatch: pytest.MonkeyPatch) -> InMemorySpanExporter:
    mem = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(mem))
    # Route telemetry.get_tracer() to our private provider without touching global OTel state.
    monkeypatch.setattr(telemetry, "get_tracer", lambda: provider.get_tracer("test"))
    return mem


def test_span_records_attributes_and_skips_none(exporter: InMemorySpanExporter) -> None:
    with telemetry.span("unit.op", platform="linkedin", skipped=None):
        pass
    (s,) = exporter.get_finished_spans()
    assert s.name == "unit.op"
    assert s.attributes["platform"] == "linkedin" and "skipped" not in s.attributes


def test_span_marks_error_and_reraises(exporter: InMemorySpanExporter) -> None:
    with pytest.raises(ValueError), telemetry.span("unit.fail"):
        raise ValueError("boom")
    (s,) = exporter.get_finished_spans()
    assert s.status.status_code == trace.StatusCode.ERROR
    assert any(e.name == "exception" for e in s.events)


def test_traced_decorator_nests_and_set_attrs_targets_current_span(exporter: InMemorySpanExporter) -> None:
    @telemetry.traced("unit.inner")
    def inner() -> int:
        telemetry.set_attrs(count=3)
        return 7

    with telemetry.span("unit.outer"):
        assert inner() == 7
    inner_span, outer_span = exporter.get_finished_spans()
    assert inner_span.attributes["count"] == 3
    assert inner_span.parent.span_id == outer_span.context.span_id


def test_llm_span_records_tier_without_leaking_prompt(
    exporter: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(llm_processor, "_call_gemini", lambda _p: llm_processor.LLMResponseWrapper("ok"))
    llm_processor.generate_with_retry("SECRET PROMPT TEXT")
    (s,) = exporter.get_finished_spans()
    assert s.attributes["llm.tier"] == "gemini" and s.attributes["llm.prompt_chars"] == len("SECRET PROMPT TEXT")
    assert "SECRET" not in str(dict(s.attributes))


def test_llm_span_records_hf_fallback(exporter: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch) -> None:
    def quota(_p: str):
        raise RuntimeError("429 prepayment credits depleted")

    monkeypatch.setattr(llm_processor, "_call_gemini", quota)
    monkeypatch.setattr(
        llm_processor, "generate_with_hf_fallback", lambda _p: llm_processor.LLMResponseWrapper("hf")
    )
    llm_processor.generate_with_retry("x")
    (s,) = exporter.get_finished_spans()
    assert s.attributes["llm.tier"] == "huggingface" and s.attributes["llm.fallback_reason"] == "auth_or_quota"


def test_setup_tracing_none_is_safe_and_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telemetry, "_provider", None)
    first = telemetry.setup_tracing("none")
    assert telemetry.setup_tracing("console") is first  # second call is a no-op
    telemetry.shutdown_tracing()
