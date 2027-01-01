"""Unit test for G1: per-channel delivery state & retry only failed channels."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# Ensure repo root is importable for `main.py`
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import main as pipeline_main  # noqa: E402
from core import state_manager, web_feed  # noqa: E402


def test_g1_retry_only_failed_channel_no_duplicate_facebook_or_web_feed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Mock Facebook success + LinkedIn failure -> restart -> retries LinkedIn ONLY, 1 web feed entry."""
    state_file = tmp_path / "articles_state.json"
    feed_file = tmp_path / "published_feed.json"
    media_dir = tmp_path / "media"
    img_file = tmp_path / "news_image_universal.png"
    clean_file = tmp_path / "news_bg_clean.png"

    from PIL import Image

    Image.new("RGB", (64, 64), (11, 15, 23)).save(img_file)
    Image.new("RGB", (64, 64), (11, 15, 23)).save(clean_file)

    monkeypatch.setattr(state_manager, "STATE_FILE", str(state_file))
    monkeypatch.setattr(state_manager, "_store_override", None)
    monkeypatch.setattr(web_feed, "DEFAULT_FEED_PATH", feed_file)
    monkeypatch.setattr(web_feed, "DEFAULT_MEDIA_DIR", media_dir)

    sample_article = {
        "title": "Anthropic ships MCP 2.0",
        "summary": "Model Context Protocol 2.0 adds streaming tool schemas.",
        "source": "Anthropic",
        "link": "https://anthropic.com/news/mcp-2",
        "published_date": "2027-01-01T00:00:00+00:00",
    }
    state_manager.add_articles([sample_article])

    # Avoid real sleeps or config validation issues
    monkeypatch.setattr(pipeline_main.time, "sleep", lambda *_: None)
    monkeypatch.setattr(pipeline_main, "is_gemini_disabled", lambda: True)
    monkeypatch.setattr(pipeline_main, "fetch_latest_news", lambda hours_ago=72: [sample_article])
    monkeypatch.setattr(pipeline_main, "curate_articles", lambda arts: arts[:1])
    monkeypatch.setattr(
        pipeline_main,
        "generate_image_metadata",
        lambda summary: {"image_prompt": "geometric circuit", "headline": "Anthropic *MCP 2.0*"},
    )
    monkeypatch.setattr(
        pipeline_main,
        "create_news_image",
        lambda **kwargs: str(img_file),
    )
    monkeypatch.setattr(
        pipeline_main,
        "draft_web_article",
        lambda curated: {
            "title": "Anthropic ships MCP 2.0",
            "dek": "Streaming tool schemas land in MCP 2.0.",
            "lead": "Anthropic released MCP 2.0 today.",
            "category": "AI AGENTS",
            "tags": ["MCP", "Agents"],
            "sections": [{"heading": "What changed", "body": "Streaming tool calls."}],
            "takeaways": ["MCP 2.0 supports streaming schemas."],
            "analyst_note": "Strong step for tool interoperability.",
            "is_tier3_fallback": False,
        },
    )
    monkeypatch.setattr(pipeline_main, "fetch_pexels_photo", lambda *a, **k: None)
    monkeypatch.setattr(
        pipeline_main,
        "save_web_media",
        lambda src, slug, **kw: web_feed.save_web_media(src, slug, media_dir=media_dir, **kw),
    )
    monkeypatch.setattr(
        pipeline_main,
        "publish_to_web_feed",
        lambda entry, feed_path=feed_file, **kw: web_feed.publish_to_web_feed(entry, feed_path=feed_file, **kw),
    )
    monkeypatch.setattr(
        pipeline_main,
        "draft_social_post",
        lambda platform, curated, web_article_url=None: f"[{platform}] MCP 2.0 brief: {web_article_url}",
    )

    class FakeCfg:
        visual_engine = "legacy"
        generate_carousel = False
        generate_video = False
        allow_tier3_web_publish = False

        def validate_for_runtime(self, **kwargs):
            return None

    monkeypatch.setattr(pipeline_main, "get_settings", lambda: FakeCfg())

    # --- RUN 1: Facebook succeeds, LinkedIn fails ---
    calls_run1: list[str] = []

    def fake_post_run1(*, platform: str, text: str, image_path: str) -> bool:
        calls_run1.append(platform)
        return platform == "Facebook"

    monkeypatch.setattr(pipeline_main, "post_to_make", fake_post_run1)

    with pytest.raises(SystemExit) as exc:
        pipeline_main._run_pipeline(["Facebook", "LinkedIn"], is_autonomous=True)
    assert exc.value.code == 1
    assert calls_run1 == ["Facebook", "LinkedIn"]

    # Web feed persisted exactly once
    feed_after_1 = json.loads(feed_file.read_text(encoding="utf-8"))
    assert len(feed_after_1["articles"]) == 1

    # Pending deliveries ledger tracks Facebook webhook_accepted and LinkedIn failed
    pending = state_manager.get_pending_deliveries(["Facebook", "LinkedIn"])
    assert len(pending) == 1
    assert pending[0]["retry_platforms"] == ["linkedin"]
    assert pending[0]["deliveries"]["facebook"]["state"] == "webhook_accepted"
    assert pending[0]["deliveries"]["linkedin"]["state"] == "failed"

    # Article record distinguishes webhook_accepted vs confirmed_published
    rec = state_manager.get_article_by_link(sample_article["link"])
    assert rec is not None
    assert rec["delivery_states"]["facebook"]["state"] == "webhook_accepted"
    assert "linkedin" not in rec["delivery_states"]

    # --- RUN 2 (Restart): LinkedIn now succeeds; Facebook MUST NOT be called again ---
    calls_run2: list[str] = []

    def fake_post_run2(*, platform: str, text: str, image_path: str) -> bool:
        calls_run2.append(platform)
        return True

    monkeypatch.setattr(pipeline_main, "post_to_make", fake_post_run2)

    pipeline_main._run_pipeline(["Facebook", "LinkedIn"], is_autonomous=True)
    assert calls_run2 == ["LinkedIn"]  # Zero duplicate Facebook sends!

    # Pending deliveries cleared and web feed still has exactly 1 entry
    assert state_manager.get_pending_deliveries(["Facebook", "LinkedIn"]) == []
    feed_after_2 = json.loads(feed_file.read_text(encoding="utf-8"))
    assert len(feed_after_2["articles"]) == 1

    rec2 = state_manager.get_article_by_link(sample_article["link"])
    assert rec2 is not None
    assert rec2["delivery_states"]["linkedin"]["state"] == "webhook_accepted"
