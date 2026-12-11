"""Unit tests for LLM post preamble stripping and LinkedIn company URN tagging."""

from __future__ import annotations

import pytest

from core.llm_processor import apply_linkedin_company_tags, clean_llm_post_text


@pytest.mark.parametrize(
    ("raw", "expected_prefix"),
    [
        ("Here's the post:\nOpenAI just released a new reasoning model.", "OpenAI just released"),
        ("Here is the post: Meta launches Llama 4 with 2M context.", "Meta launches Llama 4"),
        ("Key developments in AI infrastructure:\nNVIDIA unveils Blackwell Ultra.", "NVIDIA unveils Blackwell"),
        ("Sure, here is the LinkedIn post:\n\nAnthropic drops Claude 4.", "Anthropic drops Claude 4."),
        ("Certainly! Here's a draft:\nGoogle DeepMind publishes new benchmark.", "Google DeepMind publishes"),
        ("```markdown\nMistral releases open-weights model.\n```", "Mistral releases open-weights"),
        ("Post: Cohere ships enterprise RAG upgrade.", "Cohere ships enterprise RAG"),
        ('"Amazon Web Services announces custom Trainium3 chips."', "Amazon Web Services announces"),
    ],
)
def test_clean_llm_post_text_strips_preambles(raw: str, expected_prefix: str) -> None:
    cleaned = clean_llm_post_text(raw)
    assert cleaned.startswith(expected_prefix)
    assert "**" not in cleaned


def test_clean_llm_post_text_handles_empty() -> None:
    assert clean_llm_post_text("") == ""


def test_clean_llm_post_text_strips_markdown_bold() -> None:
    assert clean_llm_post_text("**OpenAI** ships **fast** reasoning.") == "OpenAI ships fast reasoning."


def test_apply_linkedin_company_tags_preserves_urls_and_hashtags() -> None:
    raw = "OpenAI and Anthropic released benchmarks. Source: https://openai.com/news #OpenAI #Anthropic"
    tagged = apply_linkedin_company_tags(raw)
    assert "@[OpenAI](urn:li:organization:11130470)" in tagged
    assert "@[Anthropic](urn:li:organization:7936402)" in tagged
    assert "https://openai.com/news" in tagged
    assert "#OpenAI #Anthropic" in tagged
