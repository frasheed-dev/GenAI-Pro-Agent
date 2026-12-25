"""Typed application configuration powered by pydantic-settings."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Target RSS Feeds (verified live HTTP 200 sources)
RSS_FEEDS: dict[str, str] = {
    # Tier 1 — Primary AI Labs & Cloud Engineering Blogs
    "OpenAI": "https://openai.com/news/rss.xml",
    "Anthropic": "https://news.google.com/rss/search?q=site:anthropic.com/news+when:14d&hl=en-US&gl=US&ceid=US:en",
    "Google DeepMind": "https://deepmind.google/blog/rss.xml",
    "Google AI": "https://blog.research.google/feeds/posts/default?alt=rss",
    "Hugging Face Blog": "https://huggingface.co/blog/feed.xml",
    "NVIDIA Blog": "https://blogs.nvidia.com/feed/",
    "AWS ML Blog": "https://aws.amazon.com/blogs/machine-learning/feed/",
    # Tier 2 — Credible Wire & Technical Journalism
    "Reuters": "https://news.google.com/rss/search?q=site:reuters.com+(AI+OR+OpenAI+OR+Anthropic+OR+NVIDIA)+when:3d&hl=en-US&gl=US&ceid=US:en",
    "Ars Technica AI": "https://arstechnica.com/ai/feed/",
    "MIT Tech Review AI": "https://www.technologyreview.com/topic/artificial-intelligence/feed/",
    "The Decoder": "https://the-decoder.com/feed/",
    "Simon Willison": "https://simonwillison.net/atom/everything/",
    # Tier 3 — General Tech Coverage (capped per run)
    "The Verge AI": "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
    "TechCrunch AI": "https://techcrunch.com/category/artificial-intelligence/feed/",
}

# Credibility weights used alongside freshness to keep primary labs & wires ahead of general blogs
SOURCE_PRIORITY: dict[str, int] = {
    "OpenAI": 3,
    "Anthropic": 3,
    "Google DeepMind": 3,
    "Google AI": 3,
    "Hugging Face Blog": 3,
    "Hugging Face Papers": 3,
    "NVIDIA Blog": 3,
    "AWS ML Blog": 3,
    "Reuters": 2,
    "Ars Technica AI": 2,
    "MIT Tech Review AI": 2,
    "The Decoder": 2,
    "Simon Willison": 2,
    "The Verge AI": 1,
    "TechCrunch AI": 1,
}


class Settings(BaseSettings):
    """Typed, validated settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # LLM & Media API Keys & Optional Model Overrides
    gemini_api_key: str | None = Field(default=None, alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-2.5-flash", alias="GEMINI_MODEL")
    gemini_image_model: str = Field(default="gemini-2.5-flash-image", alias="GEMINI_IMAGE_MODEL")
    github_token: str | None = Field(default=None, alias="GITHUB_TOKEN")
    github_model: str | None = Field(default=None, alias="GITHUB_MODEL")
    groq_api_key: str | None = Field(default=None, alias="GROQ_API_KEY")
    groq_model: str | None = Field(default=None, alias="GROQ_MODEL")
    nvidia_api_key: str | None = Field(default=None, alias="NVIDIA_API_KEY")
    nvidia_model: str | None = Field(default=None, alias="NVIDIA_MODEL")
    nvidia_image_model: str = Field(
        default="black-forest-labs/flux.1-schnell",
        alias="NVIDIA_IMAGE_MODEL",
    )
    openrouter_api_key: str | None = Field(default=None, alias="OPENROUTER_API_KEY")
    openrouter_model: str | None = Field(default=None, alias="OPENROUTER_MODEL")
    hf_token: str | None = Field(default=None, alias="HF_TOKEN")
    hf_model: str | None = Field(default=None, alias="HF_MODEL")
    local_llm_base_url: str | None = Field(default=None, alias="LOCAL_LLM_BASE_URL")
    local_llm_api_key: str = Field(default="local", alias="LOCAL_LLM_API_KEY")
    local_llm_model: str | None = Field(default=None, alias="LOCAL_LLM_MODEL")
    pexels_api_key: str | None = Field(default=None, alias="PEXELS_API_KEY")
    together_api_key: str | None = Field(default=None, alias="TOGETHER_API_KEY")
    pollinations_api_key: str | None = Field(default=None, alias="POLLINATIONS_API_KEY")

    # Publishing, Newsletter & Image Hosting
    make_webhook_url: str | None = Field(default=None, alias="MAKE_WEBHOOK_URL")
    resend_api_key: str | None = Field(default=None, alias="RESEND_API_KEY")
    resend_segment_id: str | None = Field(default=None, alias="RESEND_SEGMENT_ID")
    resend_audience_id: str | None = Field(default=None, alias="RESEND_AUDIENCE_ID")
    newsletter_from_email: str = Field(
        default="GenAI Pro <briefing@genai-pro.com>",
        alias="NEWSLETTER_FROM_EMAIL",
    )
    image_host: Literal["imgbb", "dropbox", "catbox"] = Field(default="imgbb", alias="IMAGE_HOST")
    imgbb_api_key: str | None = Field(default=None, alias="IMGBB_API_KEY")
    dropbox_access_token: str | None = Field(default=None, alias="DROPBOX_ACCESS_TOKEN")

    # Legacy Direct Platform Tokens (optional)
    linkedin_access_token: str | None = Field(default=None, alias="LINKEDIN_ACCESS_TOKEN")
    linkedin_org_id: str | None = Field(default=None, alias="LINKEDIN_ORG_ID")
    facebook_page_id: str | None = Field(default=None, alias="FACEBOOK_PAGE_ID")
    facebook_page_access_token: str | None = Field(default=None, alias="FACEBOOK_PAGE_ACCESS_TOKEN")

    # Application Modes
    autonomous_mode: bool = Field(default=False, alias="AUTONOMOUS_MODE")
    generate_video: bool = Field(default=False, alias="GENERATE_VIDEO")
    generate_carousel: bool = Field(default=False, alias="GENERATE_CAROUSEL")
    agentic_self_critique: bool = Field(default=True, alias="AGENTIC_SELF_CRITIQUE")
    allow_tier3_web_publish: bool = Field(default=False, alias="ALLOW_TIER3_WEB_PUBLISH")

    # Visual engine: "legacy" (Pillow compositor) or "animated" (HTML/SVG -> Playwright -> FFmpeg)
    visual_engine: Literal["legacy", "animated"] = Field(default="legacy", alias="VISUAL_ENGINE")
    agentic_visuals: bool = Field(default=False, alias="AGENTIC_VISUALS")

    # Observability (OpenTelemetry) and state storage
    otel_exporter: Literal["none", "console", "otlp", "gcp"] = Field(default="none", alias="OTEL_EXPORTER")
    otel_service_name: str = Field(default="genai-pro-agent", alias="OTEL_SERVICE_NAME")
    state_backend: Literal["local", "gcs"] = Field(default="local", alias="STATE_BACKEND")
    state_gcs_bucket: str | None = Field(default=None, alias="STATE_GCS_BUCKET")
    state_gcs_object: str = Field(default="articles_state.json", alias="STATE_GCS_OBJECT")

    @field_validator("image_host", mode="before")
    @classmethod
    def _normalize_image_host(cls, value: str) -> str:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("newsletter_from_email", mode="before")
    @classmethod
    def _default_blank_newsletter_from(cls, value: str | None) -> str:
        if value is None or (isinstance(value, str) and not value.strip()):
            return "GenAI Pro <briefing@genai-pro.com>"
        return value.strip() if isinstance(value, str) else value

    def validate_for_runtime(self, is_autonomous: bool | None = None, platforms: list[str] | None = None) -> None:
        """Fail-fast validation before executing a live publishing run."""
        if self.state_backend == "gcs" and not self.state_gcs_bucket:
            raise ValueError("STATE_GCS_BUCKET must be configured when STATE_BACKEND=gcs.")
        autonomous = self.autonomous_mode if is_autonomous is None else is_autonomous
        if autonomous and not self.make_webhook_url:
            raise ValueError("MAKE_WEBHOOK_URL must be configured when running in autonomous mode.")
        if autonomous and platforms and any(p.lower() == "instagram" for p in platforms):
            if self.image_host == "imgbb" and not self.imgbb_api_key:
                raise ValueError("IMGBB_API_KEY must be configured when IMAGE_HOST=imgbb for Instagram publishing.")
            if self.image_host == "dropbox" and not self.dropbox_access_token:
                raise ValueError("DROPBOX_ACCESS_TOKEN must be configured when IMAGE_HOST=dropbox.")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()


settings = get_settings()

# Backward-compatible module-level aliases
GEMINI_API_KEY = settings.gemini_api_key
LINKEDIN_ACCESS_TOKEN = settings.linkedin_access_token
LINKEDIN_ORG_ID = settings.linkedin_org_id
FACEBOOK_PAGE_ID = settings.facebook_page_id
FACEBOOK_PAGE_ACCESS_TOKEN = settings.facebook_page_access_token
AUTONOMOUS_MODE = settings.autonomous_mode
