"""Unit tests for Obsidian & Signal Gold fallback background and NVIDIA NIM image tier."""

from __future__ import annotations

import base64
from io import BytesIO

import pytest
from PIL import Image

from core import image_generator


def _tiny_png_b64() -> str:
    buf = BytesIO()
    Image.new("RGB", (32, 32), (245, 158, 11)).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_obsidian_fallback_background_is_deterministic_and_dark_themed() -> None:
    img_a1 = image_generator.generate_fallback_background(540, 675, seed_text="AI Agent Security Oversight")
    img_a2 = image_generator.generate_fallback_background(540, 675, seed_text="AI Agent Security Oversight")
    img_b = image_generator.generate_fallback_background(540, 675, seed_text="NVIDIA Blackwell Inference Kernel")

    assert img_a1.size == (540, 675)
    assert img_a1.mode == "RGB"
    assert img_a1.tobytes() == img_a2.tobytes()
    assert img_a1.tobytes() != img_b.tobytes()

    # Corner pixel should be deep Obsidian dark theme (low RGB values, not old teal-blue)
    r, g, b = img_a1.getpixel((5, 5))
    assert r < 25 and g < 30 and b < 40


def test_nvidia_nim_image_parses_artifacts_and_handles_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    b64 = _tiny_png_b64()

    class OkResp:
        status_code = 200
        text = ""

        def json(self):
            return {"artifacts": [{"base64": b64}]}

    monkeypatch.setattr(image_generator.requests, "post", lambda *a, **k: OkResp())
    img = image_generator._generate_with_nvidia_nim("editorial graphic", "nvapi-test")
    assert img is not None
    assert img.size == (32, 32)

    class ErrResp:
        status_code = 429
        text = "rate limited"

        def json(self):
            return {}

    monkeypatch.setattr(image_generator.requests, "post", lambda *a, **k: ErrResp())
    assert image_generator._generate_with_nvidia_nim("editorial graphic", "nvapi-test") is None
