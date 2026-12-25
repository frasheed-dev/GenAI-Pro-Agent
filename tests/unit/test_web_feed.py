"""Unit tests for longer-form web article drafting and unified published_feed.json export."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core import llm_processor
from core.web_feed import (
    build_feed_entry,
    estimate_read_minutes,
    load_web_feed,
    publish_to_web_feed,
    save_web_media,
    slugify,
)


def test_slugify_and_read_minutes() -> None:
    assert slugify("OpenAI Ships Atlas-2: 1M Context!") == "openai-ships-atlas-2-1m-context"
    assert estimate_read_minutes({"title": "Short", "sections": [{"heading": "A", "body": "word " * 400}]}) == 2


def test_draft_web_article_parses_llm_json_and_strips_foreign_links(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_json = json.dumps({
        "title": "**Anthropic** Ships Agent Eval Suite",
        "dek": "New tooling checks grounding at https://evil.example/phish.",
        "category": "ai agents",
        "tags": ["#Agents", "Evals"],
        "sections": [
            {"heading": "What Happened", "body": "Anthropic released an eval harness."},
            {"heading": "Technical Breakdown", "body": "Supports 12k trajectories."},
        ],
        "takeaways": ["Open license", "Fast offline checks"],
        "analyst_note": "Grounding checks are becoming mandatory.",
    })
    monkeypatch.setattr(llm_processor, "generate_with_retry", lambda _p: llm_processor.LLMResponseWrapper(fake_json))

    article = llm_processor.draft_web_article(
        [{"title": "Anthropic Eval", "source": "Anthropic", "summary": "Eval suite", "link": "https://anthropic.com/evals"}],
        fetch_context=False,
    )
    assert article["title"] == "Anthropic Ships Agent Eval Suite"
    assert "**" not in article["title"]
    assert "evil.example" not in article["dek"] and "[link removed]" in article["dek"]
    assert article["category"] == "AI AGENTS"
    assert article["tags"] == ["Agents", "Evals"]


def test_draft_web_article_deterministic_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        llm_processor,
        "generate_with_retry",
        lambda _p: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    article = llm_processor.draft_web_article(
        [
            {
                "title": "NVIDIA Launches Rubin Accelerator",
                "source": "Wired AI",
                "summary": "288 GB HBM3e per GPU. Cuts latency by 40%.",
                "link": "https://wired.com/rubin",
            },
            {
                "title": "WebsiteBench",
                "source": "Hugging Face Papers",
                "summary": "Agents fail 89.7% of stateful workflows. In a separate experiment providing traces increases its mean per-site",
                "link": "https://huggingface.co/papers/1",
            },
        ],
        fetch_context=False,
    )
    assert article["title"] == "NVIDIA Launches Rubin Accelerator"
    assert article["is_tier3_fallback"] is True
    assert article["lead"]
    assert "Enterprise AI adoption increasingly rewards" not in str(article)
    assert "increases its mean per-site" not in article["sections"][-1]["body"]
    assert article["sections"][-1]["body"].endswith("stateful workflows.")
    assert len(article["takeaways"]) >= 1


def test_publish_to_web_feed_deduplicates_and_caps(tmp_path: Path) -> None:
    feed_file = tmp_path / "published_feed.json"
    curated = [{"title": "Story 1", "source": "OpenAI", "link": "https://openai.com/1"}]
    web_art = {
        "title": "Story 1",
        "dek": "Summary",
        "category": "FOUNDATIONAL MODELS",
        "tags": ["LLM"],
        "sections": [{"heading": "What Happened", "body": "Details."}],
        "takeaways": ["Point 1"],
        "analyst_note": "Note.",
    }
    e1 = build_feed_entry(web_art, curated, published_at="2026-12-11T10:00:00+00:00")
    publish_to_web_feed(e1, feed_file)
    # Publishing same source URL again replaces instead of duplicating
    publish_to_web_feed(e1, feed_file)
    assert len(load_web_feed(feed_file)["articles"]) == 1

    e2 = build_feed_entry(
        {**web_art, "title": "Story 2"},
        [{"title": "Story 2", "source": "Google AI", "link": "https://blog.research.google/2"}],
        published_at="2026-12-12T10:00:00+00:00",
    )
    publish_to_web_feed(e2, feed_file, max_items=1)
    loaded = load_web_feed(feed_file)
    assert len(loaded["articles"]) == 1
    assert loaded["articles"][0]["title"] == "Story 2"


def test_save_web_media_converts_and_keeps_square_aspect(tmp_path: Path) -> None:
    from PIL import Image

    src = tmp_path / "clean_bg.png"
    Image.new("RGB", (1024, 1024), color=(18, 24, 38)).save(src)

    media_dir = tmp_path / "media"
    media = save_web_media(src, "test-slug", alt="Clean art", media_dir=media_dir)
    assert media is not None
    assert media["type"] == "image"
    assert media["alt"] == "Clean art"
    assert media["url"].endswith("/test-slug.jpg")

    saved = media_dir / "test-slug.jpg"
    assert saved.exists()
    with Image.open(saved) as out_img:
        assert out_img.size == (960, 960)


def test_autonomous_quality_gate_skips_tier3_web_stub(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from types import SimpleNamespace

    import main as agent_main

    img_file = tmp_path / "card.png"
    img_file.write_bytes(b"fake")
    webhook_calls: list[str] = []

    fake_cfg = SimpleNamespace(
        otel_exporter="none",
        otel_service_name="test",
        visual_engine="legacy",
        agentic_visuals=False,
        generate_carousel=False,
        generate_video=False,
        allow_tier3_web_publish=False,
        validate_for_runtime=lambda **_kw: None,
    )
    monkeypatch.setattr(agent_main, "get_settings", lambda: fake_cfg)
    monkeypatch.setattr(
        agent_main,
        "fetch_latest_news",
        lambda **_kw: [{"title": "Story", "summary": "Short.", "link": "https://openai.com/s", "source": "OpenAI"}],
    )
    monkeypatch.setattr(agent_main, "curate_articles", lambda arts: arts)
    monkeypatch.setattr(
        agent_main,
        "generate_image_metadata",
        lambda _s: {"headline": "Story", "image_prompt": "abstract geometry", "category": "AI"},
    )
    monkeypatch.setattr(agent_main, "create_news_image", lambda **_kw: str(img_file))
    monkeypatch.setattr(
        agent_main,
        "draft_web_article",
        lambda _c: {"title": "Stub", "lead": "Stub", "sections": [], "is_tier3_fallback": True},
    )
    monkeypatch.setattr(agent_main, "post_to_make", lambda **kw: webhook_calls.append(kw["platform"]) or True)

    agent_main._run_pipeline(selected_platforms=["LinkedIn"], is_autonomous=True)
    assert webhook_calls == []

