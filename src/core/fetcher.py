import html
import re
import time
from collections import Counter
from datetime import UTC, datetime, timedelta

import feedparser
import requests

from core.config import RSS_FEEDS, SOURCE_PRIORITY
from core.security import detect_injection, is_safe_link, sanitize_articles, sanitize_text
from core.state_manager import add_articles, get_recent_published_titles, load_state
from core.telemetry import set_attrs, traced
from core.web_feed import get_recent_published_topics

_TOPIC_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "into", "over", "after",
    "amid", "more", "new", "now", "its", "are", "has", "have", "will", "can", "how",
    "why", "what", "says", "said", "launches", "launch", "launched", "rolls", "out",
    "adds", "added", "unveils", "announces", "announced", "introduces", "introducing",
    "shows", "makes", "make", "push", "raising", "bar", "real", "time", "quoting",
    "models", "model", "news", "today", "update", "updates", "report", "finds",
    "study", "using", "about", "their", "your", "our", "first", "next", "latest",
    "big", "major", "top", "best", "full", "open", "free", "based", "powered",
})
_GENERIC_AI_BRANDS = frozenset({
    "ai", "genai", "llm", "llms", "openai", "anthropic", "google", "meta", "microsoft",
    "nvidia", "aws", "amazon", "apple", "agent", "agents", "agentic", "chatgpt",
    "gemini", "claude", "deepmind", "tech", "enterprise", "research", "code", "coding",
})
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[.-][a-z0-9]+)*")


def _extract_topic_tokens(text: str) -> tuple[set[str], set[str], set[str]]:
    """Return (all_content_tokens, brand_tokens, specific_tokens) for topic dedup."""
    raw_tokens = _TOKEN_RE.findall((text or "").lower())
    expanded: set[str] = set()
    for tok in raw_tokens:
        if len(tok) <= 1:
            continue
        expanded.add(tok)
        # Also split hyphenated product tokens like "gpt-live-1.2" -> {"gpt", "live", "1.2"}
        if "-" in tok:
            for part in tok.split("-"):
                if len(part) >= 2:
                    expanded.add(part)

    content = {t for t in expanded if t not in _TOPIC_STOPWORDS}
    brands = content & _GENERIC_AI_BRANDS
    specific = content - _GENERIC_AI_BRANDS
    return content, brands, specific


def is_duplicate_topic(candidate: dict, recent_topics: list[str]) -> bool:
    """Return True if `candidate` covers the same release/event as any recent headline."""
    if not recent_topics:
        return False
    title = str(candidate.get("title") or "").strip()
    summary = str(candidate.get("summary") or "").strip()
    cand_text = title
    if title.lower().startswith("quoting ") or len(title.split()) <= 5:
        cand_text = f"{title} {summary[:220]}".strip()

    cand_all, cand_brands, cand_specific = _extract_topic_tokens(cand_text)
    if not cand_all:
        return False

    for recent in recent_topics:
        rec_all, rec_brands, rec_specific = _extract_topic_tokens(recent)
        if not rec_all:
            continue

        common_all = cand_all & rec_all
        min_len = min(len(cand_all), len(rec_all))
        if len(common_all) >= 4 and min_len > 0 and (len(common_all) / min_len) >= 0.50:
            return True

        common_specific = cand_specific & rec_specific
        common_brands = cand_brands & rec_brands
        has_version_token = any(any(ch.isdigit() for ch in tok) for tok in common_specific)

        if len(common_specific) >= 3:
            return True
        if len(common_specific) >= 2 and (has_version_token or bool(common_brands)):
            return True
    return False


def filter_duplicate_topics(articles: list[dict], recent_topics: list[str]) -> list[dict]:
    """Drop candidate articles whose topic duplicates a recently published brief or an earlier candidate."""
    if not articles:
        return []
    kept: list[dict] = []
    seen_topics = list(recent_topics)
    for art in articles:
        if is_duplicate_topic(art, seen_topics):
            print(f"[Dedup] Skipping duplicate topic: '{art.get('title', '')}' ({art.get('source', '')})")
            continue
        kept.append(art)
        # Also prevent two different outlets covering the same event in the same run
        seen_topics.append(str(art.get("title") or ""))
    return kept

_PARA_RE = re.compile(r"<p\b[^>]*>(.*?)</p>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_FEED_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
}
_HF_DAILY_PAPERS_URL = "https://huggingface.co/api/daily_papers"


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


def _normalize_feed_entry(source_name: str, entry, *, is_google_news: bool = False) -> tuple[str, str, str]:
    """Clean publisher attribution, strip Google News title suffixes, and strip HTML from summaries."""
    title = html.unescape(re.sub(r"\s+", " ", getattr(entry, "title", "") or "")).strip()
    publisher = source_name

    if is_google_news:
        src_obj = entry.get("source") if hasattr(entry, "get") else getattr(entry, "source", None)
        pub = (
            src_obj.get("title")
            if isinstance(src_obj, dict)
            else getattr(src_obj, "title", None)
        )
        if pub:
            publisher = str(pub).strip()
        if publisher:
            title = re.sub(rf"\s+-\s+{re.escape(publisher)}$", "", title).strip()

    raw_summary = ""
    if hasattr(entry, "get"):
        raw_summary = entry.get("summary") or entry.get("description") or ""
    else:
        raw_summary = getattr(entry, "summary", "") or ""

    clean_summary = html.unescape(_TAG_RE.sub(" ", str(raw_summary)))
    clean_summary = re.sub(r"\s+", " ", clean_summary).strip()
    if len(clean_summary) < 25 or (is_google_news and publisher.lower() in clean_summary.lower() and len(clean_summary) <= len(title) + len(publisher) + 12):
        clean_summary = title

    return publisher, title, clean_summary or "No summary available."


def fetch_hf_daily_papers(hours_ago: int = 72, limit: int = 3) -> list[dict]:
    """Fetch top-upvoted recent AI research papers from Hugging Face Daily Papers (no key required)."""
    try:
        res = requests.get(_HF_DAILY_PAPERS_URL, headers=_FEED_HEADERS, timeout=8)
        if res.status_code != 200:
            return []
        payload = res.json()
        if not isinstance(payload, list):
            return []
    except Exception as ex:
        print(f"Error fetching Hugging Face Daily Papers: {ex}")
        return []

    cutoff_time = datetime.now(UTC) - timedelta(hours=hours_ago)
    candidates: list[tuple[int, dict]] = []

    for item in payload:
        if not isinstance(item, dict):
            continue
        paper = item.get("paper") if isinstance(item.get("paper"), dict) else item
        paper_id = str(paper.get("id", "")).strip()
        title = re.sub(r"\s+", " ", str(paper.get("title") or item.get("title") or "")).strip()
        pub_raw = str(paper.get("publishedAt") or item.get("publishedAt") or "").strip()
        if not paper_id or not title or not pub_raw:
            continue
        try:
            pub_dt = datetime.fromisoformat(pub_raw.replace("Z", "+00:00"))
            if pub_dt.tzinfo is None:
                pub_dt = pub_dt.replace(tzinfo=UTC)
            else:
                pub_dt = pub_dt.astimezone(UTC)
        except ValueError:
            continue
        if pub_dt <= cutoff_time:
            continue

        upvotes = int(paper.get("upvotes") or item.get("upvotes") or 0)
        summary = re.sub(
            r"\s+",
            " ",
            str(paper.get("ai_summary") or paper.get("summary") or title),
        ).strip()
        candidates.append((
            upvotes,
            {
                "source": "Hugging Face Papers",
                "title": title,
                "link": f"https://huggingface.co/papers/{paper_id}",
                "published_date": pub_dt,
                "summary": summary[:1200],
            },
        ))

    candidates.sort(key=lambda pair: pair[0], reverse=True)
    return [art for _, art in candidates[:limit]]


def apply_source_diversity(articles: list[dict], *, max_per_source: int = 2) -> list[dict]:
    """Rank by freshness day, then source credibility weight, capping high-volume outlets."""
    def _sort_key(art: dict) -> tuple[int, int, float]:
        dt = art.get("published_date")
        if isinstance(dt, datetime):
            day_bucket = dt.date().toordinal()
            ts = dt.timestamp()
        else:
            day_bucket = 0
            ts = 0.0
        priority = SOURCE_PRIORITY.get(str(art.get("source", "")), 1)
        return (-day_bucket, -priority, -ts)

    ordered = sorted(articles, key=_sort_key)
    counts: Counter[str] = Counter()
    diversified: list[dict] = []
    for art in ordered:
        src = str(art.get("source", "Unknown"))
        if counts[src] < max_per_source:
            counts[src] += 1
            diversified.append(art)
    return diversified


@traced("pipeline.fetch")
def fetch_latest_news(hours_ago: int = 72, *, max_per_source: int = 2):
    """
    Fetches news from credible RSS feeds and HF Daily Papers within the last `hours_ago` hours.
    Applies day-bucketed source credibility weighting and a per-outlet diversity cap.
    """
    recent_articles = []
    cutoff_time = datetime.now(UTC) - timedelta(hours=hours_ago)

    for source_name, url in RSS_FEEDS.items():
        print(f"Fetching from {source_name} ({url})...")
        try:
            res = requests.get(url, headers=_FEED_HEADERS, timeout=10)
            if res.status_code >= 400:
                print(f"Skipping {source_name}: HTTP {res.status_code}")
                continue
            feed = feedparser.parse(res.content)
            is_gnews = "news.google.com" in url
            for entry in feed.entries:
                if hasattr(entry, "published_parsed") and entry.published_parsed:
                    published_date = datetime.fromtimestamp(time.mktime(entry.published_parsed), UTC)
                elif hasattr(entry, "updated_parsed") and entry.updated_parsed:
                    published_date = datetime.fromtimestamp(time.mktime(entry.updated_parsed), UTC)
                else:
                    continue

                if published_date > cutoff_time:
                    publisher, clean_title, clean_summary = _normalize_feed_entry(
                        source_name, entry, is_google_news=is_gnews
                    )
                    if not clean_title or not getattr(entry, "link", None):
                        continue
                    recent_articles.append({
                        "source": publisher,
                        "title": clean_title,
                        "link": entry.link,
                        "published_date": published_date,
                        "summary": clean_summary,
                    })
        except Exception as e:
            print(f"Error fetching from {source_name}: {e}")

    recent_articles.extend(fetch_hf_daily_papers(hours_ago=hours_ago, limit=3))

    # Defense layer 1: sanitize untrusted feed text and quarantine injection attempts / unsafe links
    recent_articles, quarantined = sanitize_articles(recent_articles)
    for q in quarantined:
        print(f"🛡️ Quarantined article '{q['title']}' ({q['link']}) — findings: {q['findings']}")

    # Track discovered articles in State Manager
    new_count = add_articles(recent_articles)
    print(f"--- Discovered {new_count} brand new articles to track in the database ---")

    state = load_state()
    pending_articles = [
        art for art in recent_articles
        if state.get(art["link"], {}).get("status", "PENDING") == "PENDING"
    ]

    pending_articles = apply_source_diversity(pending_articles, max_per_source=max_per_source)

    recent_topics = list(dict.fromkeys([
        *get_recent_published_topics(days=7),
        *get_recent_published_titles(days=7),
    ]))
    before_dedup = len(pending_articles)
    pending_articles = filter_duplicate_topics(pending_articles, recent_topics)
    deduped_count = before_dedup - len(pending_articles)

    set_attrs(
        feeds=len(RSS_FEEDS),
        quarantined_count=len(quarantined),
        new_articles=new_count,
        deduped_topics=deduped_count,
        pending_articles=len(pending_articles),
    )
    return pending_articles


if __name__ == "__main__":
    articles = fetch_latest_news(hours_ago=24 * 7)
    print(f"--- Founds {len(articles)} recent articles in the last 7 days ---")
    for idx, article in enumerate(articles, 1):
        print(f"\n{idx}. [{article['source']}] {article['title']}")
        print(f"   Date: {article['published_date'].strftime('%Y-%m-%d %H:%M:%S UTC')}")
        print(f"   Link: {article['link']}")
