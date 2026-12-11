"""Unit tests for Make.com multi-channel webhook routing (multipart vs JSON)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from core.config import Settings
from publishers import make_webhook


def _make_sample_png(tmp_path: Path) -> str:
    img_path = tmp_path / "card.png"
    Image.new("RGBA", (64, 64), (20, 61, 89, 255)).save(img_path, format="PNG")
    return str(img_path)


def test_post_to_make_linkedin_sends_multipart(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: dict = {}

    def fake_post(url, data=None, files=None, json=None):
        captured["url"] = url
        captured["data"] = data
        captured["files"] = files
        captured["json"] = json
        return SimpleNamespace(raise_for_status=lambda: None, text="Accepted")

    monkeypatch.setattr(
        make_webhook,
        "get_settings",
        lambda: Settings(_env_file=None, MAKE_WEBHOOK_URL="https://hook.eu2.make.com/test"),
    )
    monkeypatch.setattr(make_webhook.requests, "post", fake_post)

    img_path = _make_sample_png(tmp_path)
    ok = make_webhook.post_to_make("LinkedIn", "Hello LinkedIn", image_path=img_path)

    assert ok is True
    assert captured["files"] is not None
    assert "image" in captured["files"]
    assert captured["json"] is None
    assert captured["data"]["platform"] == "linkedin"
    assert captured["data"]["image_url"] == ""


def test_post_to_make_instagram_sends_json_with_public_url(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: dict = {}

    def fake_post(url, data=None, files=None, json=None):
        captured["url"] = url
        captured["data"] = data
        captured["files"] = files
        captured["json"] = json
        return SimpleNamespace(raise_for_status=lambda: None, text="Accepted")

    monkeypatch.setattr(
        make_webhook,
        "get_settings",
        lambda: Settings(_env_file=None, MAKE_WEBHOOK_URL="https://hook.eu2.make.com/test"),
    )
    monkeypatch.setattr(make_webhook, "_get_public_image_url", lambda _p: "https://i.ibb.co/example/card.jpg")
    monkeypatch.setattr(make_webhook.requests, "post", fake_post)

    img_path = _make_sample_png(tmp_path)
    ok = make_webhook.post_to_make("Instagram", "Hello IG", image_path=img_path)

    assert ok is True
    assert captured["files"] is None
    assert captured["json"] is not None
    assert captured["json"]["platform"] == "instagram"
    assert captured["json"]["image_url"] == "https://i.ibb.co/example/card.jpg"


def test_post_to_make_returns_false_without_webhook_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        make_webhook,
        "get_settings",
        lambda: Settings(_env_file=None, MAKE_WEBHOOK_URL=None),
    )
    assert make_webhook.post_to_make("LinkedIn", "Test") is False
