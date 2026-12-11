"""Unit tests for pluggable StateStore backends (LocalJsonStateStore & GcsStateStore)."""

from __future__ import annotations

from pathlib import Path

import pytest

from core import state_manager
from core.config import Settings
from core.state_store import GcsStateStore, LocalJsonStateStore, StateStore, build_state_store


class _FakeBlob:
    def __init__(self) -> None:
        self.payload: str | None = None
        self.content_type: str | None = None

    def exists(self) -> bool:
        return self.payload is not None

    def download_as_text(self, encoding: str = "utf-8") -> str:
        assert self.payload is not None
        return self.payload

    def upload_from_string(self, data: str, content_type: str = "") -> None:
        self.payload = data
        self.content_type = content_type


class _FakeStorageClient:
    def __init__(self) -> None:
        self.blobs: dict[tuple[str, str], _FakeBlob] = {}

    def bucket(self, name: str):
        client = self

        class _Bucket:
            def blob(self, obj: str) -> _FakeBlob:
                return client.blobs.setdefault((name, obj), _FakeBlob())

        return _Bucket()


def test_local_json_state_store_roundtrip_and_corrupt_recovery(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "state.json"
    store = LocalJsonStateStore(path)
    assert isinstance(store, StateStore)
    assert store.load() == {}

    store.save({"https://a.example": {"status": "PENDING"}})
    assert store.load()["https://a.example"]["status"] == "PENDING"

    path.write_text("{corrupt json", encoding="utf-8")
    assert store.load() == {}


def test_gcs_state_store_roundtrip_with_fake_client() -> None:
    client = _FakeStorageClient()
    store = GcsStateStore("genai-pro-state", "prod/articles_state.json", client=client)
    assert isinstance(store, StateStore)
    assert store.load() == {}

    store.save({"https://b.example": {"status": "PUBLISHED"}})
    assert store.load() == {"https://b.example": {"status": "PUBLISHED"}}
    blob = client.blobs[("genai-pro-state", "prod/articles_state.json")]
    assert "application/json" in (blob.content_type or "")


def test_gcs_state_store_requires_bucket_name() -> None:
    with pytest.raises(ValueError, match="STATE_GCS_BUCKET"):
        GcsStateStore("")


def test_build_state_store_switches_on_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "core.config.get_settings",
        lambda: Settings(_env_file=None, STATE_BACKEND="gcs", STATE_GCS_BUCKET="my-bucket", STATE_GCS_OBJECT="s.json"),
    )
    store = build_state_store()
    assert isinstance(store, GcsStateStore)
    assert store.bucket_name == "my-bucket" and store.object_name == "s.json"

    monkeypatch.setattr("core.config.get_settings", lambda: Settings(_env_file=None, STATE_BACKEND="local"))
    local = build_state_store(str(tmp_path / "state.json"))
    assert isinstance(local, LocalJsonStateStore)


def test_state_manager_supports_injected_store() -> None:
    client = _FakeStorageClient()
    store = GcsStateStore("bucket", "state.json", client=client)
    state_manager.set_state_store(store)
    try:
        added = state_manager.add_articles(
            [{"title": "Cloud Run", "link": "https://c.example", "source": "Google AI", "published_date": "2026-12-11"}]
        )
        assert added == 1
        assert state_manager.mark_as_published("https://c.example", "linkedin") is True
        assert state_manager.get_article_by_link("https://c.example")["status"] == "PUBLISHED"
    finally:
        state_manager.set_state_store(None)
