"""Unit tests for JSON article state manager and deduplication."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from core import state_manager


def test_state_manager_add_dedup_and_publish(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    state_file = tmp_path / "articles_state.json"
    monkeypatch.setattr(state_manager, "STATE_FILE", str(state_file))

    articles = [
        {
            "title": "Story One",
            "link": "https://example.com/1",
            "source": "OpenAI",
            "published_date": datetime(2026, 12, 11, 12, 0, tzinfo=UTC),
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
