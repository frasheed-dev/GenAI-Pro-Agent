"""Unit tests for deterministic dynamic image metadata extraction."""

from __future__ import annotations

from core.llm_processor import build_dynamic_image_metadata


def test_build_dynamic_image_metadata_extracts_hardware_story() -> None:
    post = (
        "1. @[NVIDIA](urn:li:organization:3608) Unveils Blackwell Ultra GPU Cluster: "
        "New silicon delivers 288GB HBM3e memory per chip. Latency drops 40% across enterprise inference workloads."
    )
    meta = build_dynamic_image_metadata(post)

    assert "urn:li:organization" not in meta["headline"]
    assert "*" in meta["headline"]
    assert meta["category"] == "AI HARDWARE"
    assert "no text" in meta["image_prompt"].lower()
    assert len(meta["carousel_bullets"]) == 3
    assert meta["discussion_question"].endswith("?")


def test_build_dynamic_image_metadata_classifies_agents() -> None:
    post = "Autonomous AI Agents Enter Enterprise Coding Workflows\nTeams cut triage time in half."
    meta = build_dynamic_image_metadata(post)
    assert meta["category"] == "AI AGENTS"
    assert "Autonomous" in meta["headline"]
