"""Unit tests for deterministic dynamic image metadata extraction."""

from __future__ import annotations

from core.image_generator import sanitize_image_prompt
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
    prompt_lower = meta["image_prompt"].lower()
    assert "wordless" in prompt_lower
    assert "nvidia" not in prompt_lower and "blackwell" not in prompt_lower
    assert "text contrast" not in prompt_lower and "no text" not in prompt_lower and "typography" not in prompt_lower
    assert len(meta["carousel_bullets"]) == 3
    assert meta["discussion_question"].endswith("?")


def test_sanitize_image_prompt_strips_ghost_text_triggers() -> None:
    raw = 'Minimalist circuit art representing "HELLO", lower 40% darker for text contrast. No text, no words, no typography.'
    sanitized = sanitize_image_prompt(raw)
    lower = sanitized.lower()
    assert "hello" not in lower
    assert "text contrast" not in lower
    assert "no text" not in lower
    assert "typography" not in lower
    assert "wordless" in lower


def test_build_dynamic_image_metadata_classifies_agents() -> None:
    post = "Autonomous AI Agents Enter Enterprise Coding Workflows\nTeams cut triage time in half."
    meta = build_dynamic_image_metadata(post)
    assert meta["category"] == "AI AGENTS"
    assert "Autonomous" in meta["headline"]
