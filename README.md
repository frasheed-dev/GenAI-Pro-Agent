# GenAI Pro — Self-Healing, Eval-Gated AI News & Editorial Intelligence Pipeline

[![CI & Security](https://github.com/frasheed-dev/GenAI-Pro-Agent/actions/workflows/ci.yml/badge.svg)](https://github.com/frasheed-dev/GenAI-Pro-Agent/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Live Hub: genai-pro.com](https://img.shields.io/badge/Live%20Hub-genai--pro.com-F5B82E.svg)](https://www.genai-pro.com)
[![Architecture: Zero--Cost](https://img.shields.io/badge/Infra-€0%2Fmonth%20Serverless-00C7B7.svg)](#architecture-overview)

An open-source, production-hardened **LLM publishing and editorial intelligence pipeline** that powers **[genai-pro.com](https://www.genai-pro.com)**, multi-channel social distribution (**LinkedIn, Facebook, Instagram**), and an automated **Weekly AI Engineering Briefing** newsletter—operating hands-free at **€0/month** infrastructure cost.

Unlike fragile cron wrappers that break on quota limits or ship unverified LLM output, GenAI Pro combines **3-layer RSS prompt-injection defense**, **JSON-validated multi-provider LLM failover**, a runtime **`do-and-judge` self-critique loop**, **CI-gated golden evaluations**, and **OpenTelemetry tracing**.

---

## Architecture Overview

```mermaid
flowchart TD
    subgraph INGEST ["1. Ingestion & Prompt-Injection Quarantine"]
        RSS["14 Primary AI Feeds + HF Daily Papers<br/>(OpenAI, Anthropic, DeepMind, Google AI, NVIDIA, AWS, Ars, MIT)"]
        SEC["3-Layer Security Filter (security.py)<br/>• Injection pattern quarantine<br/>• &lt;untrusted_articles&gt; isolation<br/>• 7-day cross-outlet topic dedup"]
        RSS --> SEC
    end

    subgraph BRAIN ["2. JSON-Validated Multi-Provider LLM Router"]
        T1["Tier 1: Google Gemini API<br/>(google-genai SDK)"]
        T2["Tier 2: 5-Provider Free Failover<br/>(GitHub Models → Groq → NVIDIA NIM → OpenRouter → Hugging Face)<br/>+ Structural JSON &amp; &lt;think&gt;-tag validator"]
        T3["Tier 3: Deterministic Offline Extractor<br/>+ Autonomous Web Quality Gate (fail-closed on stubs)"]
        SEC --> T1
        T1 -- "401 / 402 / 429 Fast-Fail" --> T2
        T2 -- "All Cloud Providers Exhausted" --> T3
    end

    subgraph CRITIC ["3. Drafting & Runtime Self-Critique"]
        WEB["Editorial Web Brief (350–500w)<br/>Inverted-pyramid lead + 2-part analysis"]
        SOC["Platform Copy Engine<br/>LinkedIn 1-5-1 + Org URN tags + Preamble Sanitizer"]
        JUDGE["Runtime do-and-judge Critic (critic.py)<br/>Anti-slop graders + LLM-as-a-Judge grounding check<br/>+ URL allowlist enforcement"]
        T1 & T2 --> WEB & SOC --> JUDGE
    end

    subgraph VISUALS ["4. Visual & Media Engine"]
        IMG["Hybrid Editorial Card Compositor<br/>NVIDIA NIM Flux / Gemini / Obsidian &amp; Gold Pillow fallback"]
        ANIM["Pluggable Animated Engine (src/visuals/)<br/>HTML/SVG → Playwright → FFmpeg PNG / GIF / H.264 MP4"]
        JUDGE --> IMG
        JUDGE -. "VISUAL_ENGINE=animated" .-> ANIM
    end

    subgraph PUBLISH ["5. Partial-Failure-Safe Distribution & State"]
        HUB["genai-pro.com Unified Feed<br/>(data/published_feed.json + /llms.txt + /rss.xml)"]
        MAKE["Make.com Multi-Payload Router<br/>Multipart binary (LI/FB) + Cloud JPEG URL (IG)"]
        NEWS["Sunday Weekly Briefing<br/>(Resend Segments API)"]
        STORE[("Pluggable StateStore<br/>LocalJsonStateStore / GcsStateStore")]
        IMG --> MAKE
        JUDGE --> HUB & MAKE
        HUB --> NEWS
        MAKE --> STORE
    end
```

---

## Key Production Engineering Capabilities

### 1. JSON-Validated 3-Tier LLM Failover & Editorial Quality Gate
Free and prepaid LLM quotas fluctuate. Instead of retry-looping on `402`/`429` errors—or blindly accepting truncated JSON from reasoning models—`src/core/llm_processor.py` enforces structural validation across every tier:
- **Tier 1 (Primary):** Official `google-genai` SDK (`gemini-2.5-flash`). Fast-fails immediately for the remainder of the run on auth or quota exhaustion.
- **Tier 2 (5-Provider Failover):** Routes through **GitHub Models** (`GITHUB_TOKEN`), **Groq** (`llama-3.3-70b-versatile`), **NVIDIA NIM**, **OpenRouter**, and **Hugging Face**. Strips `<think>` reasoning blocks and validates JSON schema integrity before accepting a response—automatically advancing to the next provider if output is truncated.
- **Tier 3 & Autonomous Quality Gate:** Offline deterministic extractor keeps local `--draft true` runs working with zero API keys, while autonomous production runs **fail closed** (skipping the cycle cleanly) rather than publishing degraded stub articles to `genai-pro.com`.

### 2. 3-Layer Prompt-Injection Defense & URL Allowlisting
Untrusted RSS feeds and scraped web excerpts are treated as adversarial inputs (`src/core/security.py`):
1. **Ingestion Sanitization & Quarantine:** Strips HTML/control sequences and quarantines articles matching instruction-override or secret-exfiltration patterns before LLM curation.
2. **Delimiter Isolation:** Wraps external content inside explicit `<untrusted_articles>` blocks.
3. **Output Link Allowlisting:** `enforce_allowed_links()` strips any URL from generated web briefs and social posts that was not present in the curated source articles (plus `genai-pro.com`), neutralizing injected phishing links.

### 3. Golden Evaluation Suite & Runtime `do-and-judge` Self-Critique
- **CI-Gated Offline Evals (`src/evals/`):** 26-case golden dataset (`eval_data/golden_articles.json` covering benign releases, thin feeds, and adversarial prompt-injection payloads) graded deterministically on `1-5-1` structure, banned AI-slop phrases, markdown cleanup, and link safety.
- **Runtime Self-Critique (`src/core/critic.py`):** Reuses the deterministic graders plus an **LLM-as-a-Judge** factual grounding check (`src/evals/judge.py`) inside an OpenTelemetry `agent.self_critique` span, performing a bounded single-pass revision when unsupported claims or slop phrases are detected.

### 4. Partial-Failure-Safe Multi-Channel Publishing & Unified Web Hub
- **Unified Media Hub:** Generates structured editorial briefs (`data/published_feed.json`) consumed live by **[genai-pro.com](https://www.genai-pro.com)** alongside human-authored illustrated engineering Deep Dives, `/llms.txt`, `/sitemap.xml`, and `/rss.xml`.
- **Idempotent State Sync:** Web briefs and per-platform `articles_state.json` records persist atomically once the first social channel succeeds, paired with `if: always()` CI state commits so partial webhook outages never create broken `genai-pro.com/articles/<slug>` links or duplicate posts.
- **Automated Weekly Digest (`src/core/newsletter.py`):** Compiles top weekly stories into a responsive dark-editorial HTML email dispatched every Sunday via Resend.

### 5. Observability, Typed Config & Cloud Run Portability
- **OpenTelemetry Tracing (`src/core/telemetry.py`):** Structured spans across `pipeline.run`, `pipeline.fetch`, `pipeline.curate`, `llm.generate`, `agent.self_critique`, and `pipeline.publish` (`OTEL_EXPORTER=none|console|otlp|gcp`), without leaking prompt text.
- **Typed Settings & Cloud Packaging:** Validated `pydantic-settings` (`src/core/config.py`), reproducible `uv.lock`, pluggable `LocalJsonStateStore` / `GcsStateStore` (`src/core/state_store.py`), non-root `Dockerfile`, and GCP Cloud Run Job manifests (`deploy/cloudrun-job.yaml`).

---

## Directory Structure

```text
├── .github/workflows/
│   ├── agent_cron.yml          # 10-hour autonomous publishing cron (partial-failure-safe state sync)
│   ├── ci.yml                  # Ruff lint + offline pytest unit suite + golden evals + Gitleaks
│   └── weekly_newsletter.yml   # Sunday 14:00 UTC automated Resend digest workflow
├── assets/fonts/               # Brand typography (Roboto-Black, Font Awesome)
├── data/
│   ├── articles_state.json     # Per-platform deduplication state (15-day auto-pruned)
│   └── published_feed.json     # Live JSON feed powering genai-pro.com
├── deploy/
│   ├── cloudrun-job.yaml       # Ephemeral GCP Cloud Run Job manifest (GcsStateStore + Cloud Trace)
│   └── README.md               # Step-by-step GCP provisioning runbook
├── eval_data/
│   └── golden_articles.json    # 26-case golden eval dataset (benign, thin, prompt-injection attacks)
├── src/
│   ├── core/
│   │   ├── config.py           # Typed pydantic-settings configuration & runtime validation
│   │   ├── critic.py           # Runtime do-and-judge self-critique & single-pass revision loop
│   │   ├── fetcher.py          # 14-feed RSS + HF Papers ingestion, source diversity & context enricher
│   │   ├── image_generator.py  # Multi-tier wordless AI illustration + Pillow editorial compositor
│   │   ├── llm_processor.py    # JSON-validated 3-tier LLM failover, 1-5-1 copy & web brief engines
│   │   ├── newsletter.py       # Weekly digest selector, HTML renderer & Resend Segments sender
│   │   ├── security.py         # 3-layer RSS prompt-injection quarantine & URL allowlist
│   │   ├── state_manager.py    # Platform deduplication & 7-day cross-outlet topic dedup
│   │   ├── state_store.py      # Pluggable LocalJsonStateStore & GcsStateStore abstraction
│   │   ├── telemetry.py        # OpenTelemetry tracing setup (none / console / OTLP / GCP Cloud Trace)
│   │   ├── video_generator.py  # Narrated short-form video engine (pronunciation lexicon + -14 LUFS)
│   │   └── web_feed.py         # Unified genai-pro.com feed builder & Pexels/card media exporter
│   ├── evals/
│   │   ├── graders.py          # Deterministic format, anti-slop, link-safety & injection graders
│   │   ├── judge.py            # LLM-as-a-Judge factual grounding verifier (supports local Ollama/vLLM)
│   │   └── run_evals.py        # Offline CI & live evaluation CLI runner
│   ├── publishers/
│   │   └── make_webhook.py     # Multi-payload Make.com router (multipart binary vs JSON image_url)
│   └── visuals/                # Pluggable HTML/SVG -> Playwright -> FFmpeg animated card engine
├── tests/
│   ├── unit/                   # 100+ fast, offline mocked pytest tests
│   └── integration/            # Live API, visual deck & webhook schema retrain utilities
├── Dockerfile                  # Production Python 3.12-slim + uv + FFmpeg non-root container
├── main.py                     # Primary pipeline CLI entrypoint
├── pyproject.toml              # uv dependencies, ruff & pytest configuration
└── uv.lock                     # Reproducible locked dependency graph
```

---

## Quickstart & Verification

### 1. Install Dependencies (`uv`)
```bash
git clone https://github.com/frasheed-dev/GenAI-Pro-Agent.git
cd GenAI-Pro-Agent
uv sync --dev
cp .env.template .env
```

### 2. Run Offline Draft Mode (No Live Webhooks Required)
```bash
# Drafts social copy, rendered visual cards, and published_feed_draft.json into drafts/
uv run python main.py --platform linkedin --draft true
```

### 3. Run Linter, Unit Tests & Golden Evaluation Suite
```bash
uv run ruff check src main.py tests/unit
uv run pytest tests/unit/ -v
uv run python -m evals.run_evals
```

---

## Roadmap & Project Status

- [x] **Modern Python, Typed Config & CI Security:** `uv` + `pyproject.toml`, `ruff`, official `google-genai` SDK, `pydantic-settings`, 100+ offline `pytest` unit tests, `gitleaks` secret scanning, and production `Dockerfile`.
- [x] **Security, Golden Evals, Self-Critique & Observability:** 3-layer RSS prompt-injection defense, 26-case golden eval suite + LLM-as-a-Judge grounding check, runtime `do-and-judge` critic (`critic.py`), OpenTelemetry spans, and `GcsStateStore` + Cloud Run manifests.
- [x] **Unified `genai-pro.com` Media Hub & Automated Newsletter:** Structured web briefs (`published_feed.json`), JSON-validated 5-provider LLM failover with fail-closed editorial quality gate, `/llms.txt` & `/rss.xml`, and automated Sunday Resend newsletter.
- [x] **Pluggable Animated Visual Engine (`src/visuals/`):** Deterministic HTML/SVG + Playwright + FFmpeg templates rendering PNG, looping GIF, and H.264 MP4 cards (verified & gated behind `VISUAL_ENGINE=animated`).
- [ ] **Optional Cloud Run Live Cutover & Short-Form Video Syndication:** Provision billing-enabled GCP project for Cloud Run Job execution (currently running at €0/mo on GitHub Actions) and enable Make.com MP4/Reels video modules (`GENERATE_VIDEO=true`).

---

## License & Author

Distributed under the **MIT License** — see [`LICENSE`](LICENSE).

Engineered by **[Farhan Rasheed, PhD](https://www.linkedin.com/in/frasheedf)** · [Portfolio](https://frasheed-dev.github.io/) · Live Media Hub: **[genai-pro.com](https://www.genai-pro.com)** · [GenAI Pro on LinkedIn](https://www.linkedin.com/company/102614443)
