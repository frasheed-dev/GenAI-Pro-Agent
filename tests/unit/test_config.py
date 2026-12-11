"""Unit tests for typed pydantic-settings configuration."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from core.config import RSS_FEEDS, Settings


def test_settings_defaults_without_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "GEMINI_API_KEY",
        "MAKE_WEBHOOK_URL",
        "IMGBB_API_KEY",
        "IMAGE_HOST",
        "AUTONOMOUS_MODE",
        "GENERATE_VIDEO",
    ):
        monkeypatch.delenv(key, raising=False)

    cfg = Settings(_env_file=None)
    assert cfg.autonomous_mode is False
    assert cfg.generate_video is False
    assert cfg.image_host == "imgbb"
    assert cfg.gemini_model == "gemini-3.1-flash-lite"
    assert len(RSS_FEEDS) >= 9


def test_settings_normalizes_image_host() -> None:
    cfg = Settings(_env_file=None, IMAGE_HOST="  DROPBOX ")
    assert cfg.image_host == "dropbox"


def test_settings_rejects_invalid_image_host() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, IMAGE_HOST="unknown_host")


def test_validate_for_runtime_fail_fast_autonomous() -> None:
    cfg = Settings(_env_file=None, AUTONOMOUS_MODE=True, MAKE_WEBHOOK_URL=None)
    with pytest.raises(ValueError, match="MAKE_WEBHOOK_URL"):
        cfg.validate_for_runtime(is_autonomous=True, platforms=["LinkedIn"])


def test_validate_for_runtime_fail_fast_instagram_imgbb() -> None:
    cfg = Settings(
        _env_file=None,
        AUTONOMOUS_MODE=True,
        MAKE_WEBHOOK_URL="https://hook.eu2.make.com/test",
        IMAGE_HOST="imgbb",
        IMGBB_API_KEY=None,
    )
    with pytest.raises(ValueError, match="IMGBB_API_KEY"):
        cfg.validate_for_runtime(is_autonomous=True, platforms=["Instagram"])


def test_validate_for_runtime_allows_draft_mode_without_webhook() -> None:
    cfg = Settings(_env_file=None, AUTONOMOUS_MODE=False, MAKE_WEBHOOK_URL=None)
    cfg.validate_for_runtime(is_autonomous=False, platforms=["LinkedIn", "Instagram"])
