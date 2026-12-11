"""Pluggable visual cascade: agentic HTML -> deterministic templates -> legacy Pillow."""

from __future__ import annotations

from pathlib import Path

from core.telemetry import set_attrs, traced
from visuals.models import VisualPayload, VisualResult, payload_from_metadata
from visuals.renderer import ALL_FORMATS, RenderError, render_html
from visuals.templates import STATIC_PROGRESS, render_template_html


def _render(html_doc: str, out_dir: Path, stem: str, formats: tuple[str, ...]) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / f"{stem}.html"
    html_path.write_text(html_doc, encoding="utf-8")
    return render_html(html_path, out_dir, stem=stem, formats=formats, static_progress=STATIC_PROGRESS)


def _result(tier: str, files: dict[str, Path], notes: list[str]) -> VisualResult:
    set_attrs(visual_tier=tier, fallback_notes=len(notes), has_mp4="mp4" in files)
    return VisualResult(tier=tier, png=files.get("png"), gif=files.get("gif"), mp4=files.get("mp4"), notes=notes)


@traced("pipeline.visual")
def generate_visual(
    payload: VisualPayload,
    out_dir: str | Path = "drafts",
    *,
    stem: str = "visual",
    formats: tuple[str, ...] = ALL_FORMATS,
    use_agentic: bool = False,
    legacy_metadata: dict | None = None,
) -> VisualResult:
    """Render the best available visual. Never raises: worst case returns the Pillow card."""
    out = Path(out_dir)
    notes: list[str] = []

    if use_agentic:
        from visuals.agentic import author_html

        doc = author_html(payload)
        if doc:
            try:
                return _result("agentic", _render(doc, out, stem, formats), notes)
            except Exception as exc:  # noqa: BLE001
                notes.append(f"agentic render failed: {exc}")
        else:
            notes.append("agentic tier skipped or produced invalid HTML")

    try:
        files = _render(render_template_html(payload), out, stem, formats)
        return _result("template", files, notes)
    except (RenderError, Exception) as exc:  # noqa: BLE001
        notes.append(f"template render failed: {exc}")

    # Tier 3: legacy Pillow compositor (still static PNG only)
    from core.image_generator import create_news_image

    meta = legacy_metadata or {}
    png = create_news_image(
        image_prompt=meta.get("image_prompt", payload.headline),
        headline=payload.headline,
        output_path=str(out / f"{stem}.png"),
    )
    return VisualResult(tier="pillow", png=Path(png) if png else None, notes=notes)


def generate_visual_from_metadata(meta: dict, out_dir: str | Path = "drafts", **kwargs) -> VisualResult:
    """Convenience wrapper taking the dict produced by `generate_image_metadata`."""
    return generate_visual(payload_from_metadata(meta), out_dir, legacy_metadata=meta, **kwargs)
