"""Unified web feed exporter (`data/published_feed.json`) consumed by genai-pro.com."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import requests

DEFAULT_FEED_PATH = Path("data/published_feed.json")
DEFAULT_MEDIA_DIR = Path("data/media")
GITHUB_RAW_MEDIA_BASE = "https://raw.githubusercontent.com/frasheed-dev/GenAI-Pro-Agent/main/data/media"


def save_web_media(
    source_image_path: str | Path,
    slug: str,
    *,
    alt: str = "",
    media_dir: str | Path = DEFAULT_MEDIA_DIR,
    max_width: int = 960,
    max_files: int = 30,
) -> dict | None:
    """Save a lightweight compressed JPEG of the generated social card into `data/media/` for genai-pro.com.

    Auto-prunes oldest images beyond `max_files` so git history stays lean.
    """
    src = Path(source_image_path)
    if not src.exists():
        return None
    try:
        from PIL import Image

        out_dir = Path(media_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"{slug}.jpg"

        with Image.open(src) as img:
            rgb = img.convert("RGB")
            if rgb.width > max_width:
                ratio = max_width / rgb.width
                rgb = rgb.resize((max_width, int(rgb.height * ratio)), Image.Resampling.LANCZOS)
            rgb.save(out_file, format="JPEG", quality=82, optimize=True)

        # Prune oldest files beyond max_files
        jpgs = sorted(out_dir.glob("*.jpg"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in jpgs[max_files:]:
            old.unlink(missing_ok=True)

        return {
            "url": f"{GITHUB_RAW_MEDIA_BASE}/{slug}.jpg",
            "type": "image",
            "alt": alt or slug,
        }
    except Exception as exc:
        print(f"[Web Feed] Could not save web media JPEG: {exc}")
        return None


def fetch_pexels_photo(query: str, api_key: str | None = None) -> dict | None:
    """Fetch a clean, commercially-licensed landscape editorial photo from Pexels (€0 free tier)."""
    if api_key is None:
        from core.config import get_settings

        api_key = get_settings().pexels_api_key
    if not api_key:
        return None
    clean_query = re.sub(r"[^a-zA-Z0-9\s]", " ", query or "artificial intelligence technology").strip()
    search_terms = " ".join(clean_query.split()[:5]) or "artificial intelligence technology"
    try:
        res = requests.get(
            "https://api.pexels.com/v1/search",
            headers={"Authorization": api_key},
            params={"query": search_terms, "per_page": 3, "orientation": "landscape"},
            timeout=8,
        )
        res.raise_for_status()
        photos = res.json().get("photos") or []
        if not photos:
            return None
        photo = photos[0]
        src = photo.get("src") or {}
        url = src.get("large2x") or src.get("large") or src.get("medium")
        if not url:
            return None
        return {
            "url": url,
            "type": "image",
            "alt": photo.get("alt") or search_terms,
            "credit": f"Photo by {photo.get('photographer', 'Pexels')} on Pexels",
            "credit_url": photo.get("url") or "https://www.pexels.com",
        }
    except Exception as exc:
        print(f"[Web Feed] Pexels photo lookup skipped: {exc}")
        return None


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
    media: dict | None = None,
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
        "media": media or ({"url": media_url, "type": media_type} if media_url else None),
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


def get_recent_published_topics(
    days: int = 7,
    feed_path: str | Path = DEFAULT_FEED_PATH,
    *,
    limit: int = 20,
    now: datetime | None = None,
) -> list[str]:
    """Return recent web-brief headlines (and their primary source titles) published within `days`."""
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    feed = load_web_feed(feed_path)
    topics: list[str] = []
    seen: set[str] = set()

    for item in feed.get("articles", []):
        if not isinstance(item, dict):
            continue
        raw_ts = str(item.get("published_at") or "").strip()
        if raw_ts:
            try:
                pub_dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                if pub_dt.tzinfo is None:
                    pub_dt = pub_dt.replace(tzinfo=UTC)
                else:
                    pub_dt = pub_dt.astimezone(UTC)
                if pub_dt < cutoff:
                    continue
            except ValueError:
                pass

        for text in [
            str(item.get("title") or "").strip(),
            *[str(s.get("title") or "").strip() for s in item.get("sources") or [] if isinstance(s, dict)],
        ]:
            if text and text not in seen:
                seen.add(text)
                topics.append(text)
        if len(topics) >= limit:
            break
    return topics[:limit]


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
