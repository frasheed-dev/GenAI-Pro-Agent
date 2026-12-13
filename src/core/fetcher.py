import re
import time
from datetime import UTC, datetime, timedelta

import feedparser
import requests

from core.config import RSS_FEEDS
from core.security import detect_injection, is_safe_link, sanitize_articles, sanitize_text
from core.state_manager import add_articles, load_state
from core.telemetry import set_attrs, traced

_PARA_RE = re.compile(r"<p\b[^>]*>(.*?)</p>", re.IGNORECASE | re.DOTALL)


def fetch_article_context(url: str, max_chars: int = 2800) -> str:
    """Safely fetch readable paragraph text from a source article to enrich thin RSS teasers.

    Never raises: returns empty string on paywalls, timeouts, or detected prompt injection.
    """
    if not is_safe_link(url):
        return ""
    try:
        res = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; GenAIProBot/1.0; +https://www.genai-pro.com)"},
            timeout=6,
        )
        if res.status_code != 200 or "html" not in res.headers.get("Content-Type", "").lower():
            return ""
        paragraphs = []
        for match in _PARA_RE.findall(res.text):
            cleaned = sanitize_text(match, 600)
            if len(cleaned) >= 45 and not detect_injection(cleaned):
                paragraphs.append(cleaned)
            if sum(len(p) for p in paragraphs) >= max_chars:
                break
        return " ".join(paragraphs)[:max_chars].strip()
    except Exception:
        return ""


@traced("pipeline.fetch")
def fetch_latest_news(hours_ago=72):
    """
    Fetches news from configured RSS feeds published within the last `hours_ago` hours.
    By default we look back 72 hours to ensure we catch recent news.
    """
    recent_articles = []
    cutoff_time = datetime.now(UTC) - timedelta(hours=hours_ago)

    for source_name, url in RSS_FEEDS.items():
        print(f"Fetching from {source_name} ({url})...")
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries:
                # Parse published date
                if hasattr(entry, 'published_parsed') and entry.published_parsed:
                    published_date = datetime.fromtimestamp(time.mktime(entry.published_parsed), UTC)
                elif hasattr(entry, 'updated_parsed') and entry.updated_parsed:
                    published_date = datetime.fromtimestamp(time.mktime(entry.updated_parsed), UTC)
                else:
                    print(f"Skipping article '{entry.title}' due to missing date.")
                    continue

                if published_date > cutoff_time:
                    recent_articles.append({
                        "source": source_name,
                        "title": entry.title,
                        "link": entry.link,
                        "published_date": published_date,
                        "summary": entry.get('summary', 'No summary available.')
                    })
        except Exception as e:
            print(f"Error fetching from {source_name}: {e}")

    # Defense layer 1: sanitize untrusted RSS text and quarantine injection attempts / unsafe links
    recent_articles, quarantined = sanitize_articles(recent_articles)
    for q in quarantined:
        print(f"🛡️ Quarantined article '{q['title']}' ({q['link']}) — findings: {q['findings']}")

    # Add all found articles to the State Manager (duplicates are automatically ignored)
    new_count = add_articles(recent_articles)
    print(f"--- Discovered {new_count} brand new articles to track in the database ---")
    
    # Filter out anything that has already been PUBLISHED or IGNORED in the past
    state = load_state()
    pending_articles = [
        art for art in recent_articles 
        if state.get(art["link"], {}).get("status", "PENDING") == "PENDING"
    ]

    # Sort pending articles by date descending
    pending_articles.sort(key=lambda x: x['published_date'], reverse=True)
    set_attrs(
        feeds=len(RSS_FEEDS),
        quarantined_count=len(quarantined),
        new_articles=new_count,
        pending_articles=len(pending_articles),
    )
    return pending_articles

if __name__ == "__main__":
    # Test execution: let's fetch news from the last 7 days to see if it works
    articles = fetch_latest_news(hours_ago=24 * 7) 
    print(f"--- Founds {len(articles)} recent articles in the last 7 days ---")
    for idx, article in enumerate(articles, 1):
        print(f"\n{idx}. [{article['source']}] {article['title']}")
        print(f"   Date: {article['published_date'].strftime('%Y-%m-%d %H:%M:%S UTC')}")
        print(f"   Link: {article['link']}")
