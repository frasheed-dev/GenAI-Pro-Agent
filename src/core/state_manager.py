"""Article deduplication and publishing state manager backed by a pluggable StateStore."""

from __future__ import annotations

from datetime import UTC, datetime

from core.state_store import StateStore, build_state_store

STATE_FILE = "data/articles_state.json"
_store_override: StateStore | None = None


def set_state_store(store: StateStore | None) -> None:
    """Inject a custom StateStore (useful for tests or Cloud Run bootstrapping)."""
    global _store_override
    _store_override = store


def get_state_store() -> StateStore:
    """Return the active StateStore (honoring overrides and legacy `STATE_FILE` path)."""
    if _store_override is not None:
        return _store_override
    return build_state_store(default_local_path=STATE_FILE)


def load_state() -> dict:
    """Load the article state database from the active StateStore."""
    return get_state_store().load()


def save_state(state: dict) -> None:
    """Save the article state database to the active StateStore."""
    get_state_store().save(state)


def add_articles(articles: list[dict]) -> int:
    """Add newly discovered articles; ignores URLs already present in state."""
    state = load_state()
    added_count = 0

    for article in articles:
        link = article["link"]
        if link not in state:
            pub_date = article["published_date"]
            if isinstance(pub_date, datetime):
                pub_date = pub_date.isoformat()

            state[link] = {
                "title": article["title"],
                "source": article["source"],
                "published_date": pub_date,
                "discovered_at": datetime.now(UTC).isoformat(),
                "status": "PENDING",
            }
            added_count += 1

    if added_count > 0:
        save_state(state)
    return added_count


def get_pending_articles() -> list[dict]:
    """Return all articles waiting to be reviewed/published."""
    state = load_state()
    return [
        {"link": link, **data}
        for link, data in state.items()
        if data.get("status") == "PENDING"
    ]


def update_status(link: str, status: str) -> bool:
    """Update the status of an article ('PENDING', 'PUBLISHED', 'IGNORED')."""
    state = load_state()
    if link in state:
        state[link]["status"] = status
        state[link]["updated_at"] = datetime.now(UTC).isoformat()
        save_state(state)
        return True
    return False


def mark_as_published(link: str, platform: str) -> bool:
    """Mark an article as published and record the platform and timestamp."""
    state = load_state()
    if link in state:
        state[link]["status"] = "PUBLISHED"
        if "publish_history" not in state[link]:
            state[link]["publish_history"] = {}
        state[link]["publish_history"][platform] = datetime.now(UTC).isoformat()
        state[link]["updated_at"] = datetime.now(UTC).isoformat()
        save_state(state)
        return True
    return False


def get_article_by_link(link: str) -> dict | None:
    """Fetch metadata for a specific article URL."""
    return load_state().get(link)
