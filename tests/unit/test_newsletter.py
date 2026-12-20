"""Unit tests for the automated weekly newsletter compiler and Resend broadcaster."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core import newsletter


def test_select_digest_articles_filters_window_and_falls_back(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    feed_file = tmp_path / "published_feed.json"
    articles = [
        {"slug": "new-1", "title": "New Brief 1", "published_at": (now - timedelta(days=1)).isoformat()},
        {"slug": "new-2", "title": "New Brief 2", "published_at": (now - timedelta(days=3)).isoformat()},
        {"slug": "old-1", "title": "Old Brief 1", "published_at": (now - timedelta(days=20)).isoformat()},
    ]
    feed_file.write_text(json.dumps({"articles": articles}), encoding="utf-8")

    selected = newsletter.select_digest_articles(feed_file, days=7, limit=5)
    assert [a["slug"] for a in selected] == ["new-1", "new-2"]

    # If fewer than 2 articles fall in the 7-day window, fall back cleanly to latest entries
    feed_file.write_text(json.dumps({"articles": articles[2:]}), encoding="utf-8")
    fallback = newsletter.select_digest_articles(feed_file, days=7, limit=5)
    assert [a["slug"] for a in fallback] == ["old-1"]


def test_render_digest_html_escapes_markup_and_links_articles() -> None:
    articles = [
        {
            "slug": "xss-safe-brief",
            "title": "<script>alert(1)</script> OpenAI Ships Benchmarks",
            "category": "FOUNDATIONAL MODELS",
            "dek": "Benchmark accuracy rose 12% across coding tasks.",
            "takeaways": ["12% higher pass rate", "Lower inference latency"],
        }
    ]
    subject, html_body, text_body = newsletter.render_digest_html(articles, issue_date="Dec 14, 2026")
    assert "Dec 14, 2026" in subject
    assert "<script>" not in html_body
    assert "&lt;script&gt;" in html_body
    assert "https://www.genai-pro.com/articles/xss-safe-brief" in html_body
    assert "{{{RESEND_UNSUBSCRIBE_URL}}}" in html_body
    assert "https://www.genai-pro.com/articles/xss-safe-brief" in text_body


def test_send_digest_via_resend_skips_without_keys_and_sends_when_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (
        newsletter.send_digest_via_resend(
            "Sub", "<html/>", "txt", api_key=None, segment_id=None
        )
        is False
    )

    calls: list[tuple[str, dict]] = []

    class FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

    def fake_post(url: str, json=None, **_kwargs):
        calls.append((url, json or {}))
        return FakeResp(200, {"id": "bc_123"})

    monkeypatch.setattr(newsletter.requests, "post", fake_post)
    sent = newsletter.send_digest_via_resend(
        "Weekly Subject",
        "<html/>",
        "Plain text",
        api_key="re_test_key",
        segment_id="seg_123",
        from_email="",
    )
    assert sent is True
    assert len(calls) == 1
    assert calls[0][0] == "https://api.resend.com/broadcasts"
    assert calls[0][1]["segment_id"] == "seg_123"
    assert calls[0][1]["from"] == "GenAI Pro <briefing@genai-pro.com>"
    assert calls[0][1]["send"] is True


def test_blank_newsletter_from_env_falls_back_to_default() -> None:
    from core.config import Settings

    cfg = Settings(_env_file=None, NEWSLETTER_FROM_EMAIL="   ")
    assert cfg.newsletter_from_email == "GenAI Pro <briefing@genai-pro.com>"
