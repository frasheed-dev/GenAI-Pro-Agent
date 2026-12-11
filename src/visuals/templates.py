"""Deterministic EUR-0 HTML/SVG templates. Every page exposes `window.setProgress(t)`, t in [0, 1)."""

from __future__ import annotations

import html
import re
from pathlib import Path

from visuals.models import (
    CARD_HEIGHT,
    CARD_WIDTH,
    TEMPLATE_COMPARISON,
    TEMPLATE_FLOW,
    TEMPLATE_QUOTE,
    TEMPLATE_STAT,
    VisualPayload,
)

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
FONT_PATH = ROOT_DIR / "assets" / "fonts" / "Roboto-Black.ttf"

# Timeline: reveal 0..0.55, hold to 0.88, fade-out 0.88..1.0 -> seamless GIF/MP4 loop.
STATIC_PROGRESS = 0.8

_BASE_JS = """
const clamp = (v) => Math.min(1, Math.max(0, v));
const ease = (v) => 1 - Math.pow(1 - clamp(v), 3);
window.setProgress = function (t) {
  const fade = t > 0.88 ? 1 - clamp((t - 0.88) / 0.12) : 1;
  document.querySelectorAll('[data-a]').forEach((el) => {
    const a = parseFloat(el.dataset.a), b = parseFloat(el.dataset.b);
    const p = ease((t - a) / (b - a));
    const dy = parseFloat(el.dataset.dy || '24');
    el.style.opacity = p * fade;
    el.style.transform = 'translateY(' + ((1 - p) * dy) + 'px)';
  });
  document.querySelectorAll('[data-bar]').forEach((el) => {
    const a = parseFloat(el.dataset.a), b = parseFloat(el.dataset.b);
    el.style.width = (parseFloat(el.dataset.bar) * ease((t - a) / (b - a))) + '%';
  });
  document.querySelectorAll('[data-count]').forEach((el) => {
    const a = parseFloat(el.dataset.a), b = parseFloat(el.dataset.b);
    const target = parseFloat(el.dataset.count), dec = parseInt(el.dataset.dec || '0');
    el.textContent = (el.dataset.prefix || '') + (target * ease((t - a) / (b - a))).toFixed(dec) + (el.dataset.suffix || '');
  });
  document.querySelectorAll('[data-pulse]').forEach((el) => {
    el.style.opacity = (0.55 + 0.45 * Math.sin(2 * Math.PI * t * 2)) * fade;
  });
};
window.setProgress(0);
"""


def _font_face() -> str:
    if FONT_PATH.exists():
        return f"@font-face {{ font-family: 'GenAIBrand'; src: url('{FONT_PATH.as_uri()}'); }}"
    return ""


def _headline_html(raw: str) -> str:
    return re.sub(r"\*([^*]+)\*", r'<span class="hl">\1</span>', html.escape(raw))


def _split_stat(value: str) -> tuple[str, float, int, str]:
    """Split '$1,200.5 GB' into (prefix, number, decimals, suffix) for the count-up animation."""
    match = re.search(r"([\d,]*\.?\d+)", value)
    if not match:
        return "", 0.0, 0, value
    raw = match.group(1).replace(",", "")
    decimals = len(raw.split(".")[1]) if "." in raw else 0
    return value[: match.start()], float(raw), decimals, value[match.end():]


def _page(body: str, payload: VisualPayload) -> str:
    esc = html.escape
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><title>GenAI Pro Visual</title>
<style>
{_font_face()}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
html, body {{ width: {CARD_WIDTH}px; height: {CARD_HEIGHT}px; overflow: hidden; background: #0B1E2D;
  font-family: 'GenAIBrand', 'Segoe UI', Roboto, Arial, sans-serif; color: #F8FAFC; }}
.canvas {{ width: {CARD_WIDTH}px; height: {CARD_HEIGHT}px; padding: 64px; display: flex; flex-direction: column;
  background: radial-gradient(circle at 20% 0%, #143D59 0%, #0B1E2D 62%); position: relative; }}
.canvas::before {{ content: ''; position: absolute; inset: 0;
  background-image: radial-gradient(rgba(244,180,26,0.13) 1.5px, transparent 1.5px); background-size: 28px 28px; }}
.canvas > * {{ position: relative; }}
.top {{ display: flex; justify-content: space-between; align-items: center; padding-bottom: 26px;
  border-bottom: 1.5px solid rgba(255,255,255,0.16); }}
.brand {{ font-size: 30px; letter-spacing: -0.01em; }} .brand b {{ color: #F4B41A; }}
.pill {{ font-size: 21px; letter-spacing: 0.12em; padding: 10px 18px; border: 1.5px solid rgba(244,180,26,0.6);
  color: #F4B41A; background: rgba(244,180,26,0.12); border-radius: 6px; }}
.headline {{ font-size: 70px; line-height: 1.08; letter-spacing: -0.025em; margin-top: 54px; }}
.hl {{ background: #F4B41A; color: #0B1E2D; padding: 0 14px 4px; border-radius: 8px; display: inline-block; }}
.stage {{ flex: 1; display: flex; flex-direction: column; justify-content: center; gap: 22px; }}
.foot {{ display: flex; justify-content: space-between; padding-top: 24px; font-size: 22px; color: #8FA6BC;
  border-top: 1.5px solid rgba(255,255,255,0.16); letter-spacing: 0.06em; }}
.foot .src {{ color: #F4B41A; }}
.mono {{ letter-spacing: 0.1em; color: #8FA6BC; font-size: 22px; }}
{_CSS_BY_TEMPLATE.get(payload.template, "")}
</style></head><body>
<main class="canvas">
  <header class="top" data-a="0" data-b="0.12" data-dy="-12">
    <div class="brand">Gen<b>AI</b> Pro</div><div class="pill">{esc(payload.category)}</div>
  </header>
  <h1 class="headline" data-a="0.05" data-b="0.28">{_headline_html(payload.headline)}</h1>
  <section class="stage">{body}</section>
  <footer class="foot" data-a="0.5" data-b="0.62" data-dy="12">
    <span>{esc(payload.source_label)}</span><span class="src" data-pulse="1">FOLLOW FOR DAILY AI BRIEFS</span>
  </footer>
</main>
<script>{_BASE_JS}</script>
</body></html>
"""


_CSS_BY_TEMPLATE = {
    TEMPLATE_STAT: """
.stat {{ font-size: 220px; line-height: 1; color: #F4B41A; letter-spacing: -0.04em; }}
.stat-label {{ font-size: 36px; color: #CBD5E1; max-width: 880px; line-height: 1.3; }}
.bullet {{ font-size: 30px; color: #CBD5E1; padding-left: 26px; border-left: 4px solid #F4B41A; }}
""".replace("{{", "{").replace("}}", "}"),
    TEMPLATE_COMPARISON: """
.cols { display: grid; grid-template-columns: 1fr 1fr; gap: 28px; }
.col { border: 1.5px solid rgba(255,255,255,0.18); border-radius: 14px; padding: 30px; background: rgba(255,255,255,0.04); }
.col.acc { border-color: rgba(244,180,26,0.7); background: rgba(244,180,26,0.1); }
.col h3 { font-size: 40px; margin-bottom: 18px; } .col.acc h3 { color: #F4B41A; }
.col p { font-size: 27px; color: #CBD5E1; line-height: 1.35; margin-top: 12px; }
""",
    TEMPLATE_FLOW: """
.step { display: flex; align-items: center; gap: 24px; padding: 26px 30px; border-radius: 14px;
  border: 1.5px solid rgba(255,255,255,0.18); background: rgba(255,255,255,0.04); }
.step .n { font-size: 34px; color: #0B1E2D; background: #F4B41A; width: 64px; height: 64px; border-radius: 50%;
  display: flex; align-items: center; justify-content: center; flex: none; }
.step .t { font-size: 29px; color: #E2E8F0; line-height: 1.3; }
.link { width: 4px; height: 24px; background: #F4B41A; margin-left: 60px; opacity: .7; }
""",
    TEMPLATE_QUOTE: """
.quote { font-size: 44px; line-height: 1.3; color: #E2E8F0; padding-left: 30px; border-left: 6px solid #F4B41A; }
.q-mark { font-size: 150px; line-height: .6; color: #F4B41A; }
.bullet { font-size: 29px; color: #CBD5E1; padding-left: 26px; border-left: 4px solid rgba(244,180,26,.6); }
""",
}


def _stat_body(p: VisualPayload) -> str:
    prefix, number, dec, suffix = _split_stat(p.stat_value)
    bullets = "".join(
        f'<div class="bullet" data-a="{0.4 + i * 0.1:.2f}" data-b="{0.55 + i * 0.1:.2f}">{html.escape(b)}</div>'
        for i, b in enumerate(p.bullets[:2])
    )
    return (
        f'<div class="stat" data-a="0.15" data-b="0.5" data-count="{number}" data-dec="{dec}" '
        f'data-prefix="{html.escape(prefix)}" data-suffix="{html.escape(suffix)}">{html.escape(p.stat_value)}</div>'
        f'<div class="stat-label" data-a="0.3" data-b="0.5">{html.escape(p.stat_label)}</div>{bullets}'
    )


def _comparison_body(p: VisualPayload) -> str:
    def col(title: str, points: list[str], acc: bool, a: float) -> str:
        pts = "".join(f"<p>{html.escape(x)}</p>" for x in points)
        return (
            f'<div class="col{" acc" if acc else ""}" data-a="{a}" data-b="{a + 0.2:.2f}">'
            f"<h3>{html.escape(title)}</h3>{pts}</div>"
        )

    return (
        '<div class="cols">'
        + col(p.left_title, p.left_points, False, 0.25)
        + col(p.right_title, p.right_points, True, 0.4)
        + "</div>"
    )


def _flow_body(p: VisualPayload) -> str:
    out = []
    for i, text in enumerate(p.bullets[:3]):
        a = 0.22 + i * 0.13
        out.append(
            f'<div class="step" data-a="{a:.2f}" data-b="{a + 0.15:.2f}"><div class="n">{i + 1}</div>'
            f'<div class="t">{html.escape(text)}</div></div>'
        )
        if i < min(len(p.bullets), 3) - 1:
            out.append(f'<div class="link" data-a="{a + 0.08:.2f}" data-b="{a + 0.18:.2f}"></div>')
    return "".join(out)


def _quote_body(p: VisualPayload) -> str:
    quote = p.question or (p.bullets[0] if p.bullets else p.headline.replace("*", ""))
    bullets = "".join(
        f'<div class="bullet" data-a="{0.4 + i * 0.1:.2f}" data-b="{0.55 + i * 0.1:.2f}">{html.escape(b)}</div>'
        for i, b in enumerate(p.bullets[:2])
    )
    return (
        f'<div class="q-mark" data-a="0.2" data-b="0.35">&ldquo;</div>'
        f'<div class="quote" data-a="0.25" data-b="0.5">{html.escape(quote)}</div>{bullets}'
    )


_BODIES = {
    TEMPLATE_STAT: _stat_body,
    TEMPLATE_COMPARISON: _comparison_body,
    TEMPLATE_FLOW: _flow_body,
    TEMPLATE_QUOTE: _quote_body,
}


def render_template_html(payload: VisualPayload) -> str:
    """Return a complete animated HTML page for the payload's template."""
    builder = _BODIES.get(payload.template, _quote_body)
    return _page(builder(payload), payload)
