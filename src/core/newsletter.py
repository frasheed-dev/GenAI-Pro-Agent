"""100% automated weekly AI engineering newsletter compiler and Resend broadcaster."""

from __future__ import annotations

import argparse
import html
from datetime import UTC, datetime, timedelta
from pathlib import Path

import requests

from core.config import get_settings
from core.web_feed import DEFAULT_FEED_PATH, load_web_feed

RESEND_API_BASE = "https://api.resend.com"


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except ValueError:
        return None


def select_digest_articles(
    feed_path: str | Path = DEFAULT_FEED_PATH,
    *,
    days: int = 7,
    limit: int = 5,
) -> list[dict]:
    """Select the top `limit` briefs from the last `days` days (falling back to latest briefs)."""
    feed = load_web_feed(feed_path)
    articles = [a for a in feed.get("articles", []) if isinstance(a, dict) and a.get("slug") and a.get("title")]
    if not articles:
        return []

    cutoff = datetime.now(UTC) - timedelta(days=days)
    recent = []
    for art in articles:
        dt = _parse_iso(art.get("published_at"))
        if dt and dt >= cutoff:
            recent.append(art)

    if len(recent) >= 2:
        return recent[:limit]
    return articles[:limit]


def render_digest_html(
    articles: list[dict],
    *,
    issue_date: str | None = None,
    site_url: str = "https://www.genai-pro.com",
) -> tuple[str, str, str]:
    """Build `(subject, html_body, plain_text_body)` deterministically with zero LLM calls."""
    date_label = issue_date or datetime.now(UTC).strftime("%b %d, %Y")
    base = site_url.rstrip("/")

    if articles:
        lead_title = str(articles[0].get("title", "Weekly AI Engineering Briefing")).strip()
        subject = f"GenAI Pro Weekly ({date_label}): {lead_title}"
    else:
        subject = f"GenAI Pro Weekly AI Engineering Briefing — {date_label}"

    html_items: list[str] = []
    text_items: list[str] = [f"GENAI PRO WEEKLY — {date_label}", "=" * 48, ""]

    for idx, art in enumerate(articles, 1):
        title = html.escape(str(art.get("title", "AI Engineering Brief")))
        category = html.escape(str(art.get("category", "AI BRIEFING")).upper())
        dek = html.escape(str(art.get("dek", "")).strip())
        slug = str(art.get("slug", "")).strip()
        url = f"{base}/articles/{slug}" if slug else base
        safe_url = html.escape(url, quote=True)

        takeaways = [str(t).strip() for t in art.get("takeaways", []) if str(t).strip()][:2]
        bullet_html = ""
        if takeaways:
            li_items = "".join(
                f'<li style="margin:4px 0;color:#D0D7DE;">{html.escape(t)}</li>' for t in takeaways
            )
            bullet_html = f'<ul style="margin:10px 0 12px 18px;padding:0;font-size:14px;line-height:1.5;">{li_items}</ul>'

        html_items.append(
            f"""
            <tr>
              <td style="padding:20px 24px;background:#161B24;border:1px solid #262E3D;border-radius:10px;">
                <div style="font-family:monospace;font-size:11px;letter-spacing:1.2px;color:#F5B82E;text-transform:uppercase;margin-bottom:6px;">
                  0{idx} · {category}
                </div>
                <h2 style="margin:0 0 8px 0;font-size:19px;line-height:1.3;color:#F0F6FC;">
                  <a href="{safe_url}" style="color:#F0F6FC;text-decoration:none;">{title}</a>
                </h2>
                {f'<p style="margin:0 0 10px 0;font-size:14px;line-height:1.6;color:#9BA6B2;">{dek}</p>' if dek else ''}
                {bullet_html}
                <a href="{safe_url}" style="display:inline-block;font-family:monospace;font-size:12px;font-weight:bold;color:#0D1117;background:#F5B82E;padding:8px 14px;border-radius:6px;text-decoration:none;">
                  Read full brief →
                </a>
              </td>
            </tr>
            <tr><td style="height:14px;"></td></tr>
            """.strip()
        )

        text_items.append(f"0{idx}. [{art.get('category', 'AI BRIEFING')}] {art.get('title', '')}")
        if art.get("dek"):
            text_items.append(f"    {art['dek']}")
        for t in takeaways:
            text_items.append(f"    • {t}")
        text_items.append(f"    Read: {url}")
        text_items.append("")

    _resend_unsub = "{{{RESEND_UNSUBSCRIBE_URL}}}"
    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>{html.escape(subject)}</title></head>
<body style="margin:0;padding:24px 12px;background:#0D1117;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#F0F6FC;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:640px;margin:0 auto;">
    <tr>
      <td style="padding:20px 24px;border-bottom:2px solid #F5B82E;">
        <div style="font-family:monospace;font-size:12px;letter-spacing:1.6px;color:#F5B82E;text-transform:uppercase;">
          GENAI PRO · WEEKLY BRIEFING
        </div>
        <h1 style="margin:6px 0 4px 0;font-size:24px;color:#F0F6FC;">
          AI Engineering Intelligence — {html.escape(date_label)}
        </h1>
        <p style="margin:0;font-size:13px;color:#9BA6B2;">
          Curated automatically from primary labs, research papers, and technical journalism.
        </p>
      </td>
    </tr>
    <tr><td style="height:16px;"></td></tr>
    {"".join(html_items)}
    <tr>
      <td style="padding:16px 8px;border-top:1px solid #262E3D;font-size:12px;color:#8B949E;text-align:center;">
        Browse all briefs at <a href="{html.escape(base, quote=True)}" style="color:#F5B82E;">genai-pro.com</a>
        · <a href="{html.escape(base + '/rss.xml', quote=True)}" style="color:#F5B82E;">RSS</a>
        · <a href="{_resend_unsub}" style="color:#8B949E;">Unsubscribe</a>
      </td>
    </tr>
  </table>
</body>
</html>"""

    text_items.extend([
        "---",
        f"All briefs: {base}",
        f"RSS: {base}/rss.xml",
        "Unsubscribe: {{{RESEND_UNSUBSCRIBE_URL}}}",
    ])
    return subject, html_body, "\n".join(text_items)


def send_digest_via_resend(
    subject: str,
    html_body: str,
    text_body: str,
    *,
    api_key: str | None,
    audience_id: str | None,
    from_email: str = "GenAI Pro <briefing@genai-pro.com>",
) -> bool:
    """Create and trigger a Resend audience broadcast; returns False cleanly if unconfigured."""
    if not api_key or not audience_id:
        print("[Newsletter] RESEND_API_KEY or RESEND_AUDIENCE_ID not set — skipping live send (HTML preview only).")
        return False

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    create_res = requests.post(
        f"{RESEND_API_BASE}/broadcasts",
        headers=headers,
        json={
            "audience_id": audience_id,
            "from": from_email,
            "subject": subject,
            "html": html_body,
            "text": text_body,
        },
        timeout=15,
    )
    if create_res.status_code >= 400:
        raise RuntimeError(f"Resend create broadcast failed ({create_res.status_code}): {create_res.text[:240]}")

    broadcast_id = (create_res.json() or {}).get("id")
    if not broadcast_id:
        raise RuntimeError("Resend broadcast creation returned no broadcast ID.")

    send_res = requests.post(
        f"{RESEND_API_BASE}/broadcasts/{broadcast_id}/send",
        headers=headers,
        json={},
        timeout=15,
    )
    if send_res.status_code >= 400:
        raise RuntimeError(f"Resend send broadcast failed ({send_res.status_code}): {send_res.text[:240]}")

    print(f"[Newsletter] ✅ Broadcast '{broadcast_id}' queued via Resend.")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compile and optionally send the GenAI Pro weekly briefing.")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--output", type=Path, default=Path("drafts/newsletter_latest.html"))
    parser.add_argument("--send", action="store_true", help="Send broadcast via Resend when keys are configured.")
    args = parser.parse_args(argv)

    articles = select_digest_articles(days=args.days, limit=args.limit)
    subject, html_body, text_body = render_digest_html(articles)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(html_body, encoding="utf-8")
    print(f"[Newsletter] Compiled {len(articles)} briefs → {args.output} ({subject})")

    if args.send:
        cfg = get_settings()
        send_digest_via_resend(
            subject,
            html_body,
            text_body,
            api_key=cfg.resend_api_key,
            audience_id=cfg.resend_audience_id,
            from_email=cfg.newsletter_from_email,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
