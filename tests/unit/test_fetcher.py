"""Unit tests for credible RSS feed normalization, HF Daily Papers, and source diversity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from core import fetcher


def test_normalize_feed_entry_cleans_google_news_publisher_suffix() -> None:
    entry = SimpleNamespace(
        title="NVIDIA Announces Vera Rubin Rack Architecture - Reuters",
        source={"title": "Reuters"},
        summary='<a href="https://example.com">NVIDIA Announces Vera Rubin</a> <font color="#6f6f6f">Reuters</font>',
    )
    publisher, title, summary = fetcher._normalize_feed_entry(
        "Reuters", entry, is_google_news=True
    )
    assert publisher == "Reuters"
    assert title == "NVIDIA Announces Vera Rubin Rack Architecture"
    assert "<a " not in summary and "<font" not in summary


def test_apply_source_diversity_caps_single_outlet_and_prioritizes_primary_labs() -> None:
    now = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    articles = [
        {"source": "TechCrunch AI", "title": "TC 1", "published_date": now},
        {"source": "TechCrunch AI", "title": "TC 2", "published_date": now - timedelta(minutes=5)},
        {"source": "TechCrunch AI", "title": "TC 3", "published_date": now - timedelta(minutes=10)},
        {"source": "TechCrunch AI", "title": "TC 4", "published_date": now - timedelta(minutes=15)},
        {"source": "Reuters", "title": "Reuters Story", "published_date": now - timedelta(hours=2)},
        {"source": "OpenAI", "title": "OpenAI Release", "published_date": now - timedelta(hours=3)},
    ]
    diversified = fetcher.apply_source_diversity(articles, max_per_source=2)
    sources = [a["source"] for a in diversified]
    assert sources[0] == "OpenAI"
    assert sources[1] == "Reuters"
    assert sources.count("TechCrunch AI") == 2
    assert len(diversified) == 4


def test_fetch_hf_daily_papers_sorts_by_upvotes_and_filters_old(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC)
    old = (now - timedelta(days=10)).isoformat()
    recent_low = (now - timedelta(hours=4)).isoformat()
    recent_high = (now - timedelta(hours=8)).isoformat()

    payload = [
        {"paper": {"id": "2512.00001", "title": "Old Paper", "publishedAt": old, "upvotes": 999, "summary": "Old."}},
        {"paper": {"id": "2512.00002", "title": "Low Vote Paper", "publishedAt": recent_low, "upvotes": 12, "summary": "Low."}},
        {"paper": {"id": "2512.00003", "title": "Top Paper", "publishedAt": recent_high, "upvotes": 140, "ai_summary": "High signal."}},
    ]

    class FakeResp:
        status_code = 200

        def json(self):
            return payload

    monkeypatch.setattr(fetcher.requests, "get", lambda *a, **k: FakeResp())
    papers = fetcher.fetch_hf_daily_papers(hours_ago=72, limit=3)
    assert [p["title"] for p in papers] == ["Top Paper", "Low Vote Paper"]
    assert papers[0]["source"] == "Hugging Face Papers"
    assert papers[0]["link"] == "https://huggingface.co/papers/2512.00003"


def test_topic_dedup_blocks_cross_outlet_repeats_without_false_positives() -> None:
    recent_topics = [
        "AWS adds Claude Opus 5.6 and Sonnet 5.6 to Bedrock, raising the bar for hosting",
        "OpenAI launches GPT-Live-1.2 with real-time video and voice",
        "OpenAI's Skydive and Google's Gemini Agent debut as AI-powered desktop assistants",
    ]
    candidates = [
        {
            "source": "Simon Willison",
            "title": "Quoting Artificial Analysis",
            "summary": "Anthropic has released Claude Opus 5.6 and Claude Sonnet 5.6, taking #1 on the index.",
        },
        {
            "source": "The Verge AI",
            "title": "OpenAI rolls out GPT-Live-1.2 with full-duplex video for ChatGPT",
            "summary": "ChatGPT adds full-duplex video.",
        },
        {
            "source": "The Decoder",
            "title": "OpenAI launches Skydive for real-time desktop control",
            "summary": "Desktop assistant.",
        },
        {
            "source": "AWS ML Blog",
            "title": "Zuora Refines Agentic RL with Bedrock AgentCore and SageMaker",
            "summary": "Reinforcement learning case study.",
        },
        {
            "source": "Reuters",
            "title": "OpenAI pauses autonomous agent test amid safety audit",
            "summary": "Safety review update.",
        },
    ]

    kept = fetcher.filter_duplicate_topics(candidates, recent_topics)
    assert [a["title"] for a in kept] == [
        "Zuora Refines Agentic RL with Bedrock AgentCore and SageMaker",
        "OpenAI pauses autonomous agent test amid safety audit",
    ]
