"""Unit tests for Phase 5.1 agentic critic, Phase 5.3 audio polish, and Phase 5.4 judge gateway."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import critic, llm_processor, video_generator
from evals import judge


def test_critique_social_post_flags_banned_slop_and_revises_once() -> None:
    slop_draft = (
        "Anthropic launched a game-changer eval suite for enterprise models.\n\n"
        "• Tracks 12k trajectories.\n"
        "• Latency stays under 200ms.\n"
        "• Open license.\n"
        "• Covers agentic tool calls.\n"
        "• Offline CI mode included.\n\n"
        "Teams gain verifiable release gates.\n\n"
        "Sources:\nhttps://anthropic.com/evals"
    )
    clean_draft = slop_draft.replace("a game-changer", "an open-source")
    llm_calls: list[str] = []

    def fake_llm(prompt: str) -> str:
        llm_calls.append(prompt)
        return clean_draft

    revised, changed = critic.revise_social_post_if_needed(
        "linkedin",
        slop_draft,
        "Anthropic launched an open-source eval suite for enterprise models.",
        ["https://anthropic.com/evals"],
        llm_call=fake_llm,
        postprocess=lambda t: t.strip(),
    )
    assert changed is True
    assert revised == clean_draft
    assert len(llm_calls) == 1
    assert "no_banned_phrases" in llm_calls[0]


def test_critique_social_post_uses_llm_judge_for_unsupported_claims() -> None:
    draft = (
        "Anthropic shipped its enterprise eval suite with 10x speedup claims.\n\n"
        "• Measures grounding accuracy.\n"
        "• Latency stays under 200ms.\n"
        "• Supports agent trajectories.\n"
        "• Integrates cleanly with CI.\n"
        "• Open-source harness.\n\n"
        "Grounding checks stabilize agent rollouts.\n\n"
        "Sources:\nhttps://anthropic.com/evals"
    )
    fixed_draft = draft.replace(" with 10x speedup claims", "")
    calls = 0

    def fake_llm(_prompt: str) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            return json.dumps({
                "score": 2,
                "verdict": "fail",
                "unsupported_claims": ["claims 10x speedup"],
            })
        return fixed_draft

    revised, changed = critic.revise_social_post_if_needed(
        "linkedin",
        draft,
        "Anthropic shipped an enterprise eval suite with sub-200ms latency.",
        ["https://anthropic.com/evals"],
        llm_call=fake_llm,
        postprocess=lambda t: t.strip(),
    )
    assert changed is True
    assert "10x speedup" not in revised
    assert calls == 2


def test_critique_web_article_flags_slop_and_revises_json() -> None:
    article = {
        "title": "OpenAI Ships Responses API Update",
        "dek": "Deployment calculus changes for agent builders.",
        "lead": "OpenAI updated the Responses API.",
        "category": "AI AGENTS",
        "tags": ["Agents"],
        "takeaways": ["Lower latency"],
        "sections": [{"heading": "", "body": "Details on the release."}],
        "image_query": "server cluster",
    }
    fixed = {**article, "dek": "Stateful tool execution lands in Responses API."}

    revised, changed = critic.revise_web_article_if_needed(
        article,
        "OpenAI updated the Responses API for stateful tool execution.",
        llm_call=lambda _p: json.dumps(fixed),
        parse_and_sanitize=lambda raw: json.loads(raw),
    )
    assert changed is True
    assert revised["dek"] == fixed["dek"]

    # Invalid JSON revision falls back cleanly without raising
    same, bad_changed = critic.revise_web_article_if_needed(
        article,
        "OpenAI updated the Responses API.",
        llm_call=lambda _p: "not valid json at all",
        parse_and_sanitize=lambda raw: json.loads(raw),
    )
    assert bad_changed is False
    assert same == article


def test_apply_pronunciation_lexicon_handles_ai_acronyms() -> None:
    sample = "QLoRA and LoRA fine-tuning on vLLM with Qwen, RAG, arXiv, HBM3e, and LLMs beats a dragon."
    spoken = video_generator.apply_pronunciation_lexicon(sample)
    assert "Q LoRA" in spoken
    assert "Low Rah" in spoken
    assert "V L L M" in spoken
    assert "Chwen" in spoken
    assert "R A G" in spoken
    assert "Archive" in spoken
    assert "H B M 3 E" in spoken
    assert "L L Ms" in spoken
    assert "dragon" in spoken


def test_build_ffmpeg_command_includes_loudnorm_14_lufs(tmp_path: Path) -> None:
    cmd = video_generator.build_ffmpeg_command(
        str(tmp_path / "img.png"),
        str(tmp_path / "aud.mp3"),
        "drafts/subs.ass",
        str(tmp_path / "out.mp4"),
    )
    filter_idx = cmd.index("-filter_complex")
    filter_graph = cmd[filter_idx + 1]
    assert "loudnorm=I=-14:TP=-1.5:LRA=11" in filter_graph
    assert "[a_norm]" in cmd


def test_generate_audio_falls_back_to_second_voice(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    attempted_voices: list[str] = []

    def fake_run(cmd: list[str], check: bool = False):
        voice = cmd[cmd.index("--voice") + 1]
        attempted_voices.append(voice)
        if len(attempted_voices) == 1:
            raise subprocess.CalledProcessError(1, cmd)
        assert "Chwen" in cmd[cmd.index("--text") + 1]
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(video_generator.random, "choice", lambda seq: seq[0])
    monkeypatch.setattr(video_generator.subprocess, "run", fake_run)
    monkeypatch.setattr(video_generator, "parse_vtt_to_whisper_json", lambda _p: {"segments": []})
    monkeypatch.setattr(video_generator, "generate_kinetic_captions", lambda *a, **k: None)

    out_mp3 = str(tmp_path / "voice.mp3")
    out_ass = str(tmp_path / "subs.ass")
    audio_path, subs_path = video_generator.generate_audio("Qwen powers local agents", output_path=out_mp3, subs_path=out_ass)
    assert audio_path == out_mp3
    assert subs_path == out_ass
    assert attempted_voices == video_generator.VOICES


def test_judge_default_llm_call_routes_to_local_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, str, str]] = []
    fake_cfg = SimpleNamespace(
        local_llm_base_url="http://localhost:8080/v1/",
        local_llm_api_key="local-dev",
        local_llm_model="llama3.2",
    )
    monkeypatch.setattr("core.config.get_settings", lambda: fake_cfg)
    monkeypatch.setattr(
        llm_processor,
        "_openai_compatible_chat",
        lambda url, key, model, prompt: calls.append((url, key, model, prompt)) or llm_processor.LLMResponseWrapper('{"score":5,"verdict":"pass"}'),
    )

    out = judge.default_llm_call("Check grounding")
    assert '"verdict":"pass"' in out
    assert calls == [("http://localhost:8080/v1/chat/completions", "local-dev", "llama3.2", "Check grounding")]
