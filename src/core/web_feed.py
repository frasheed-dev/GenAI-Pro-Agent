"""Unified web feed exporter (`data/published_feed.json`) consumed by genai-pro.com."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_FEED_PATH = Path("data/published_feed.json")


def slugify(text: str, max_len: int = 72) -> str:
    """Convert an article headline into a clean, URL-safe slug."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip("-")
    return cleaned or "genai-brief"


def estimate_read_minutes(article: dict) -> int:
    """Estimate reading time in minutes (~200 wpm, minimum 1)."""
    chunks = [article.get("title", ""), article.get("dek", ""), article.get("lead", ""), article.get("analyst_note", "")]
    for sec in article.get("sections", []):
        chunks.append(sec.get("heading", ""))
        chunks.append(sec.get("body", ""))
    chunks.extend(article.get("takeaways", []))
    words = len(" ".join(chunks).split())
    return max(1, round(words / 200))


def build_feed_entry(
    web_article: dict,
    curated_articles: list[dict],
    *,
    media_url: str | None = None,
    media_type: str = "image",
    published_at: str | None = None,
) -> dict:
    """Assemble a normalized, web-ready article record for `published_feed.json`."""
    now_iso = published_at or datetime.now(UTC).isoformat()
    date_prefix = now_iso[:10]
    title = web_article.get("title") or (curated_articles[0]["title"] if curated_articles else "GenAI Pro Brief")
    slug = f"{date_prefix}-{slugify(title)}"

    sources = [
        {
            "name": a.get("source", "Primary Source"),
            "title": a.get("title", ""),
            "url": a.get("link", ""),
        }
        for a in curated_articles
        if a.get("link")
    ]

    entry = {
        "id": slug,
        "slug": slug,
        "published_at": now_iso,
        "title": title,
        "dek": web_article.get("dek", ""),
        "lead": web_article.get("lead", ""),
        "category": str(web_article.get("category", "MARKET INTELLIGENCE")).upper(),
        "tags": list(web_article.get("tags", []))[:5],
        "read_minutes": estimate_read_minutes(web_article),
        "sections": list(web_article.get("sections", [])),
        "takeaways": list(web_article.get("takeaways", [])),
        "analyst_note": web_article.get("analyst_note", ""),
        "sources": sources,
        "media": {"url": media_url, "type": media_type} if media_url else None,
    }
    return entry


def load_web_feed(feed_path: str | Path = DEFAULT_FEED_PATH) -> dict:
    """Load existing `published_feed.json` or return an empty feed envelope."""
    path = Path(feed_path)
    if not path.exists():
        return {"version": 1, "site": "https://genai-pro.com", "updated_at": None, "articles": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("articles"), list):
            return data
    except json.JSONDecodeError:
        pass
    return {"version": 1, "site": "https://genai-pro.com", "updated_at": None, "articles": []}


def publish_to_web_feed(
    entry: dict,
    feed_path: str | Path = DEFAULT_FEED_PATH,
    *,
    max_items: int = 100,
) -> Path:
    """Prepend a new entry to `published_feed.json`, deduplicating by slug or primary source URL."""
    path = Path(feed_path)
    feed = load_web_feed(path)
    existing: list[dict] = feed.get("articles", [])

    primary_url = entry["sources"][0]["url"] if entry.get("sources") else None
    filtered = [
        item
        for item in existing
        if item.get("slug") != entry["slug"]
        and (
            not primary_url
            or not item.get("sources")
            or item["sources"][0].get("url") != primary_url
        )
    ]

    updated_articles = [entry, *filtered][:max_items]
    payload = {
        "version": 1,
        "site": "https://genai-pro.com",
        "updated_at": datetime.now(UTC).isoformat(),
        "articles": updated_articles,
    }
    if path.parent and str(path.parent) != ".":
        os.makedirs(path.parent, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path
