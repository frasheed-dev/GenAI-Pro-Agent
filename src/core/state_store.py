"""Pluggable state persistence backends (local JSON file vs. Google Cloud Storage)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class StateStore(Protocol):
    """Minimal key-value document store for `articles_state.json`."""

    def load(self) -> dict: ...

    def save(self, state: dict) -> None: ...


class LocalJsonStateStore:
    """Stores article state in a local JSON file (GitHub Actions & local dev)."""

    def __init__(self, path: str | Path = "data/articles_state.json") -> None:
        self.path = Path(path)

    def load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}

    def save(self, state: dict) -> None:
        if self.path.parent and str(self.path.parent) != ".":
            os.makedirs(self.path.parent, exist_ok=True)
        self.path.write_text(json.dumps(state, indent=4, ensure_ascii=False), encoding="utf-8")


class GcsStateStore:
    """Stores article state as a JSON object in Google Cloud Storage (Cloud Run Jobs).

    Requires the optional `gcp` extra (`google-cloud-storage`) and ADC / workload identity.
    """

    def __init__(self, bucket_name: str, object_name: str = "articles_state.json", client=None) -> None:
        if not bucket_name:
            raise ValueError("STATE_GCS_BUCKET must be configured when STATE_BACKEND=gcs")
        self.bucket_name = bucket_name
        self.object_name = object_name
        self._client = client

    def _get_blob(self):
        if self._client is None:
            from google.cloud import storage

            self._client = storage.Client()
        return self._client.bucket(self.bucket_name).blob(self.object_name)

    def load(self) -> dict:
        blob = self._get_blob()
        if not blob.exists():
            return {}
        try:
            return json.loads(blob.download_as_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}

    def save(self, state: dict) -> None:
        blob = self._get_blob()
        blob.upload_from_string(
            json.dumps(state, indent=4, ensure_ascii=False),
            content_type="application/json; charset=utf-8",
        )


def build_state_store(default_local_path: str = "data/articles_state.json") -> StateStore:
    """Instantiate the configured state backend from application settings."""
    from core.config import get_settings

    cfg = get_settings()
    if cfg.state_backend == "gcs":
        return GcsStateStore(bucket_name=cfg.state_gcs_bucket or "", object_name=cfg.state_gcs_object)
    return LocalJsonStateStore(path=default_local_path)
