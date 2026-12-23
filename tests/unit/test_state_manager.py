"""Unit tests for JSON article state manager and deduplication."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core import state_manager


def test_state_manager_add_dedup_and_publish(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    state_file = tmp_path / "articles_state.json"
    monkeypatch.setattr(state_manager, "STATE_FILE", str(state_file))

    now = datetime.now(UTC)
    articles = [
        {
            "title": "Story One",
            "link": "https://example.com/1",
            "source": "OpenAI",
            "published_date": now,
        }
    ]

    assert state_manager.add_articles(articles) == 1
    assert state_manager.add_articles(articles) == 0  # deduplicated

    pending = state_manager.get_pending_articles()
    assert len(pending) == 1
    assert pending[0]["link"] == "https://example.com/1"

    assert state_manager.mark_as_published("https://example.com/1", "linkedin") is True
    assert state_manager.get_pending_articles() == []

    record = state_manager.get_article_by_link("https://example.com/1")
    assert record is not None
    assert record["status"] == "PUBLISHED"
    assert "linkedin" in record["publish_history"]
    assert state_manager.get_recent_published_titles(days=7) == ["Story One"]


def test_state_manager_prunes_entries_older_than_retention_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_file = tmp_path / "articles_state.json"
    monkeypatch.setattr(state_manager, "STATE_FILE", str(state_file))

    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    stale_ts = (now - timedelta(days=20)).isoformat()
    fresh_ts = (now - timedelta(days=3)).isoformat()

    state_manager.save_state({
        "https://example.com/old": {
            "title": "Old Story",
            "source": "TechCrunch AI",
            "published_date": stale_ts,
            "discovered_at": stale_ts,
            "status": "PENDING",
        },
        "https://example.com/recent": {
            "title": "Recent Story",
            "source": "OpenAI",
            "published_date": fresh_ts,
            "discovered_at": fresh_ts,
            "status": "PUBLISHED",
        },
    })

    removed = state_manager.prune_state(max_age_days=15, now=now)
    assert removed == 1
    remaining = state_manager.load_state()
    assert list(remaining.keys()) == ["https://example.com/recent"]
