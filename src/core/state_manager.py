"""Article deduplication and publishing state manager backed by a pluggable StateStore."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from core.state_store import StateStore, build_state_store

STATE_FILE = "data/articles_state.json"
PENDING_DELIVERIES_KEY = "__pending_deliveries__"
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
        if link == PENDING_DELIVERIES_KEY:
            pruned[link] = record
            continue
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
    for link, record in load_state().items():
        if link == PENDING_DELIVERIES_KEY or not isinstance(record, dict) or record.get("status") != "PUBLISHED":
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
        if link != PENDING_DELIVERIES_KEY and isinstance(data, dict) and data.get("status") == "PENDING"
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


def mark_as_published(
    link: str,
    platform: str,
    *,
    delivery_state: str = "webhook_accepted",
) -> bool:
    """Mark an article as handed off/published for a platform, tracking webhook vs confirmed state."""
    state = load_state()
    if link in state and isinstance(state[link], dict):
        now_iso = datetime.now(UTC).isoformat()
        state[link]["status"] = "PUBLISHED"
        if "publish_history" not in state[link]:
            state[link]["publish_history"] = {}
        state[link]["publish_history"][platform] = now_iso
        if "delivery_states" not in state[link]:
            state[link]["delivery_states"] = {}
        state[link]["delivery_states"][platform] = {
            "state": delivery_state,
            "updated_at": now_iso,
        }
        state[link]["updated_at"] = now_iso
        save_state(state)
        return True
    return False


def record_brief_delivery(
    brief_slug: str,
    *,
    platforms: list[str],
    curated: list[dict],
    web_article_url: str,
    image_path: str | None = None,
    metadata: dict | None = None,
) -> None:
    """Persist a per-(brief, platform) delivery ledger entry so failed channels can retry cleanly."""
    state = load_state()
    pending = state.get(PENDING_DELIVERIES_KEY)
    if not isinstance(pending, dict):
        pending = {}

    now_iso = datetime.now(UTC).isoformat()
    existing = pending.get(brief_slug, {})
    deliveries = dict(existing.get("deliveries") or {})
    for plat in platforms:
        key = plat.lower()
        if key not in deliveries:
            deliveries[key] = {"state": "pending", "updated_at": now_iso}

    safe_curated = [
        {
            "title": a.get("title", ""),
            "summary": a.get("summary", ""),
            "source": a.get("source", ""),
            "link": a.get("link", ""),
        }
        for a in curated
    ]

    pending[brief_slug] = {
        "brief_slug": brief_slug,
        "web_article_url": web_article_url,
        "image_path": image_path,
        "metadata": metadata or existing.get("metadata") or {},
        "curated": safe_curated,
        "deliveries": deliveries,
        "created_at": existing.get("created_at") or now_iso,
        "updated_at": now_iso,
    }
    state[PENDING_DELIVERIES_KEY] = pending
    save_state(state)


def update_delivery_status(
    brief_slug: str,
    platform: str,
    delivery_state: str,
    *,
    error: str | None = None,
) -> bool:
    """Update delivery state ('pending', 'failed', 'webhook_accepted', 'confirmed_published') for a channel."""
    state = load_state()
    pending = state.get(PENDING_DELIVERIES_KEY)
    if not isinstance(pending, dict) or brief_slug not in pending:
        return False

    now_iso = datetime.now(UTC).isoformat()
    entry = pending[brief_slug]
    deliveries = dict(entry.get("deliveries") or {})
    record = {"state": delivery_state, "updated_at": now_iso}
    if error:
        record["error"] = error[:240]
    deliveries[platform.lower()] = record
    entry["deliveries"] = deliveries
    entry["updated_at"] = now_iso

    all_done = all(
        d.get("state") in ("webhook_accepted", "confirmed_published")
        for d in deliveries.values()
    )
    if all_done:
        del pending[brief_slug]
    else:
        pending[brief_slug] = entry

    state[PENDING_DELIVERIES_KEY] = pending
    save_state(state)
    return True


def get_pending_deliveries(selected_platforms: list[str] | None = None) -> list[dict]:
    """Return briefs that still have pending or failed channel deliveries."""
    state = load_state()
    pending = state.get(PENDING_DELIVERIES_KEY)
    if not isinstance(pending, dict):
        return []

    wanted = {p.lower() for p in selected_platforms} if selected_platforms else None
    results: list[dict] = []
    for slug, entry in pending.items():
        if not isinstance(entry, dict):
            continue
        deliveries = entry.get("deliveries") or {}
        retry_channels = [
            plat
            for plat, info in deliveries.items()
            if info.get("state") in ("pending", "failed")
            and (wanted is None or plat in wanted)
        ]
        if retry_channels:
            results.append({**entry, "brief_slug": slug, "retry_platforms": retry_channels})
    return results


def get_article_by_link(link: str) -> dict | None:
    """Fetch metadata for a specific article URL."""
    return load_state().get(link)
