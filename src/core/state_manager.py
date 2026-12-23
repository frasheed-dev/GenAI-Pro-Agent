"""Article deduplication and publishing state manager backed by a pluggable StateStore."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from core.state_store import StateStore, build_state_store

STATE_FILE = "data/articles_state.json"
DEFAULT_RETENTION_DAYS = 15
_store_override: StateStore | None = None


def _parse_iso_datetime(value: object) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _record_latest_timestamp(record: dict) -> datetime | None:
    """Return the freshest timestamp on a state record (updated_at / discovered_at / published_date)."""
    timestamps = [
        dt
        for key in ("updated_at", "discovered_at", "published_date")
        if (dt := _parse_iso_datetime(record.get(key))) is not None
    ]
    return max(timestamps) if timestamps else None


def _prune_state_dict(
    state: dict,
    *,
    max_age_days: int = DEFAULT_RETENTION_DAYS,
    now: datetime | None = None,
) -> tuple[dict, int]:
    """Return a copy of `state` excluding records older than `max_age_days`."""
    if max_age_days <= 0 or not state:
        return state, 0
    cutoff = (now or datetime.now(UTC)) - timedelta(days=max_age_days)
    pruned: dict = {}
    removed = 0
    for link, record in state.items():
        ts = _record_latest_timestamp(record) if isinstance(record, dict) else None
        if ts is not None and ts < cutoff:
            removed += 1
            continue
        pruned[link] = record
    return pruned, removed


def prune_state(
    max_age_days: int = DEFAULT_RETENTION_DAYS,
    *,
    now: datetime | None = None,
) -> int:
    """Prune stale URL entries older than `max_age_days` from the StateStore."""
    state = load_state()
    pruned, removed = _prune_state_dict(state, max_age_days=max_age_days, now=now)
    if removed > 0:
        save_state(pruned)
    return removed


def get_recent_published_titles(
    days: int = 7,
    *,
    now: datetime | None = None,
) -> list[str]:
    """Return titles of articles marked PUBLISHED within the last `days` days."""
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    titles: list[str] = []
    for record in load_state().values():
        if not isinstance(record, dict) or record.get("status") != "PUBLISHED":
            continue
        ts = _record_latest_timestamp(record)
        if ts is not None and ts >= cutoff:
            title = str(record.get("title", "")).strip()
            if title:
                titles.append(title)
    return titles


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


def add_articles(articles: list[dict], *, max_age_days: int = DEFAULT_RETENTION_DAYS) -> int:
    """Add newly discovered articles and auto-prune entries older than `max_age_days`."""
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

    state, pruned_count = _prune_state_dict(state, max_age_days=max_age_days)
    if added_count > 0 or pruned_count > 0:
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
