"""Deterministic HTML -> PNG / GIF / MP4 renderer (Playwright + FFmpeg).

Pattern adapted from the read-only `flowsketch` reference: the page exposes
`window.setProgress(t)`; we capture one frame per `t` and encode with FFmpeg.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from visuals.models import CARD_HEIGHT, CARD_WIDTH

ALL_FORMATS = ("png", "gif", "mp4")


class RenderError(RuntimeError):
    """Raised when HTML cannot be rendered into the requested formats."""


def _ffmpeg() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise RenderError("ffmpeg not found on PATH")
    return path


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise RenderError(f"ffmpeg failed: {proc.stderr.decode('utf-8', 'replace')[-400:]}")


def render_html(
    html_path: Path,
    out_dir: Path,
    *,
    stem: str = "visual",
    formats: tuple[str, ...] = ALL_FORMATS,
    width: int = CARD_WIDTH,
    height: int = CARD_HEIGHT,
    fps: int = 15,
    duration: float = 6.0,
    gif_width: int = 540,
    static_progress: float = 0.8,
) -> dict[str, Path]:
    """Render an HTML page exposing `window.setProgress(t)` into the requested formats."""
    from playwright.sync_api import sync_playwright

    html_path = Path(html_path).resolve()
    if not html_path.exists():
        raise FileNotFoundError(html_path)
    needs_video = any(f in formats for f in ("gif", "mp4"))
    ffmpeg = _ffmpeg() if needs_video else ""
    out_dir.mkdir(parents=True, exist_ok=True)
    total_frames = max(1, round(fps * duration))
    results: dict[str, Path] = {}

    with tempfile.TemporaryDirectory(prefix="genai_visual_") as tmp:
        frames = Path(tmp)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
                page.goto(html_path.as_uri(), wait_until="load")
                page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
                if not page.evaluate("() => typeof window.setProgress === 'function'"):
                    raise RenderError("HTML must define window.setProgress(t)")

                if needs_video:
                    for i in range(total_frames):
                        page.evaluate("(t) => window.setProgress(t)", i / total_frames)
                        page.screenshot(path=str(frames / f"frame_{i:04d}.png"))

                if "png" in formats:
                    page.evaluate("(t) => window.setProgress(t)", static_progress)
                    png = out_dir / f"{stem}.png"
                    page.screenshot(path=str(png))
                    results["png"] = png
            finally:
                browser.close()

        pattern = str(frames / "frame_%04d.png")
        if "mp4" in formats:
            mp4 = out_dir / f"{stem}.mp4"
            _run([
                ffmpeg, "-y", "-framerate", str(fps), "-i", pattern,
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20",
                "-movflags", "+faststart", str(mp4),
            ])
            results["mp4"] = mp4
        if "gif" in formats:
            gif = out_dir / f"{stem}.gif"
            palette = frames / "palette.png"
            scale = f"fps={fps},scale={gif_width}:-1:flags=lanczos"
            _run([ffmpeg, "-y", "-framerate", str(fps), "-i", pattern,
                  "-vf", f"{scale},palettegen=stats_mode=diff", str(palette)])
            _run([ffmpeg, "-y", "-framerate", str(fps), "-i", pattern, "-i", str(palette),
                  "-lavfi", f"{scale} [x]; [x][1:v] paletteuse=dither=bayer:bayer_scale=3",
                  "-loop", "0", str(gif)])
            results["gif"] = gif
    return results
