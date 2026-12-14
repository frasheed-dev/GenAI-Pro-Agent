"""Offline unit tests for the animated visual engine (no browser or FFmpeg needed)."""

from __future__ import annotations

from pathlib import Path

import pytest

from visuals import engine
from visuals.agentic import validate_html
from visuals.models import (
    TEMPLATE_COMPARISON,
    TEMPLATE_FLOW,
    TEMPLATE_QUOTE,
    TEMPLATE_STAT,
    TEMPLATES,
    VisualPayload,
    payload_from_metadata,
)
from visuals.templates import render_template_html


def test_selects_stat_template_and_uses_bullet_as_caption() -> None:
    p = payload_from_metadata({
        "headline": "NVIDIA Ships *Blackwell* With 288 GB HBM3e",
        "carousel_bullets": ["Memory per GPU doubles", "Latency drops", "Ships Q1"],
    })
    assert p.template == TEMPLATE_STAT
    assert "288" in p.stat_value
    assert p.stat_label == "Memory per GPU doubles"


def test_selects_comparison_template() -> None:
    p = payload_from_metadata({"headline": "Open *Llama* vs Closed GPT", "carousel_bullets": ["a", "b", "c"]})
    assert p.template == TEMPLATE_COMPARISON
    assert p.left_title == "Open Llama" and p.right_title == "Closed GPT"


def test_selects_flow_then_quote() -> None:
    flow = payload_from_metadata({"headline": "Agents rewire coding", "carousel_bullets": ["one", "two", "three"]})
    quote = payload_from_metadata({"headline": "Regulators weigh rules", "discussion_question": "Label AI posts?"})
    assert flow.template == TEMPLATE_FLOW
    assert quote.template == TEMPLATE_QUOTE


@pytest.mark.parametrize("template", TEMPLATES)
def test_every_template_exposes_progress_hook_and_escapes_html(template: str) -> None:
    p = VisualPayload(
        headline="Evil <script>alert(1)</script> *Title*",
        template=template,
        bullets=["<b>x</b>", "y", "z"],
        stat_value="42%",
        stat_label="label",
        left_title="L",
        right_title="R",
        left_points=["p"],
        right_points=["q"],
    )
    doc = render_template_html(p)
    assert "window.setProgress = function" in doc
    assert "<script>alert(1)</script>" not in doc
    assert "&lt;b&gt;x&lt;/b&gt;" in doc or template in (TEMPLATE_COMPARISON, TEMPLATE_QUOTE)
    assert '<span class="hl">Title</span>' in doc


def test_validate_html_rejects_unsafe_or_incomplete_documents() -> None:
    good = "<html><body><script>window.setProgress = function(t){};</script></body></html>"
    assert validate_html(good)
    assert not validate_html("<html><body>no hook</body></html>")
    assert not validate_html(good.replace("<script>", '<script src="https://evil.example/x.js">'))
    assert not validate_html(good.replace("function(t){}", "function(t){requestAnimationFrame(()=>{})}"))


def test_engine_falls_back_from_agentic_to_template(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("visuals.agentic.author_html", lambda _p: None)
    monkeypatch.setattr(engine, "_render", lambda *_a, **_k: {"png": tmp_path / "v.png"})
    result = engine.generate_visual(VisualPayload(headline="x"), tmp_path, use_agentic=True)
    assert result.tier == "template"
    assert any("agentic" in n for n in result.notes)


def test_engine_falls_back_to_pillow_when_rendering_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def boom(*_a, **_k):
        raise RuntimeError("no chromium")

    fake_png = tmp_path / "legacy.png"
    monkeypatch.setattr(engine, "_render", boom)
    monkeypatch.setattr("core.image_generator.create_news_image", lambda **_k: str(fake_png))
    result = engine.generate_visual(VisualPayload(headline="x"), tmp_path)
    assert result.tier == "pillow"
    assert result.png == fake_png
    assert any("template render failed" in n for n in result.notes)


def test_templates_use_obsidian_gold_palette_and_static_chrome() -> None:
    doc = render_template_html(
        VisualPayload(
            headline="How *Agents* Route Calls",
            template=TEMPLATE_FLOW,
            bullets=["Step 1", "Step 2", "Step 3"],
        )
    )
    assert "#0D1117" in doc and "#F5B82E" in doc
    assert '<header class="top">' in doc
    assert '<h1 class="headline">' in doc
    assert '<footer class="foot">' in doc
    assert 'data-step="1"' in doc and 'data-grow="1"' in doc
