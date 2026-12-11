"""OpenTelemetry tracing for the pipeline (fetch -> curate -> draft -> visuals -> publish).

Exporter is chosen with OTEL_EXPORTER (default `none` = zero overhead, no network):
  none     no export (spans are still created, cheap no-ops)
  console  print spans to stdout (local debugging)
  otlp     OTLP/HTTP to OTEL_EXPORTER_OTLP_ENDPOINT (Arize Phoenix, Grafana, any collector)
  gcp      Google Cloud Trace (needs the `gcp` extra and application default credentials)

Prompts and post text are never recorded as attributes (only sizes/counts/outcomes).
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SimpleSpanProcessor
from opentelemetry.trace import Status, StatusCode

TRACER_NAME = "genai-pro-agent"
_provider: TracerProvider | None = None


def _build_exporter(kind: str):
    if kind == "console":
        return SimpleSpanProcessor(ConsoleSpanExporter())
    if kind == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        return BatchSpanProcessor(OTLPSpanExporter())  # endpoint/headers from standard OTEL_* env vars
    if kind == "gcp":
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

        return BatchSpanProcessor(CloudTraceSpanExporter())
    return None


def setup_tracing(exporter: str = "none", service_name: str = "genai-pro-agent") -> TracerProvider | None:
    """Configure the global tracer provider once. Safe to call repeatedly."""
    global _provider
    if _provider is not None:
        return _provider
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    try:
        processor = _build_exporter(exporter)
    except Exception as exc:  # noqa: BLE001 - telemetry must never break the pipeline
        print(f"[Telemetry] exporter '{exporter}' unavailable ({exc}); tracing disabled")
        processor = None
    if processor is not None:
        provider.add_span_processor(processor)
        trace.set_tracer_provider(provider)
    _provider = provider
    return provider


def shutdown_tracing() -> None:
    """Flush pending spans (important for short-lived Cloud Run Jobs / GitHub Actions)."""
    if _provider is not None:
        _provider.shutdown()


def get_tracer() -> trace.Tracer:
    return trace.get_tracer(TRACER_NAME)


def set_attrs(**attributes: Any) -> None:
    """Set attributes on the currently active span (no-op if none is recording)."""
    current = trace.get_current_span()
    for key, value in attributes.items():
        if value is not None:
            current.set_attribute(key, value)


@contextmanager
def span(name: str, **attributes: Any) -> Iterator[trace.Span]:
    """Start a span, set non-None attributes, and record exceptions without swallowing them."""
    with get_tracer().start_as_current_span(name) as sp:
        for key, value in attributes.items():
            if value is not None:
                sp.set_attribute(key, value)
        try:
            yield sp
        except Exception as exc:
            sp.record_exception(exc)
            sp.set_status(Status(StatusCode.ERROR, str(exc)[:200]))
            raise


def traced(name: str | None = None) -> Callable:
    """Decorator form of `span` for plain functions."""

    def decorator(fn: Callable) -> Callable:
        span_name = name or f"{fn.__module__.rsplit('.', 1)[-1]}.{fn.__name__}"

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            with span(span_name):
                return fn(*args, **kwargs)

        return wrapper

    return decorator
