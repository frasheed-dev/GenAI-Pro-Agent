import inspect
import json
import re
import time
from collections.abc import Callable

from google import genai

from core.config import get_settings
from core.security import enforce_allowed_links, format_untrusted_block
from core.telemetry import set_attrs, span, traced

_gemini_client: genai.Client | None = None
_gemini_disabled_for_run: bool = False


def is_gemini_disabled() -> bool:
    """Return True if Gemini has already hit an auth/quota failure during this run."""
    return _gemini_disabled_for_run


def _get_gemini_client() -> genai.Client:
    """Lazily initialize the official google-genai Client so imports work offline."""
    global _gemini_client
    if _gemini_client is None:
        cfg = get_settings()
        if not cfg.gemini_api_key:
            raise ValueError("GEMINI_API_KEY is not configured")
        _gemini_client = genai.Client(api_key=cfg.gemini_api_key)
    return _gemini_client


def _call_gemini(prompt: str):
    """Execute a text generation call against the configured Gemini model."""
    cfg = get_settings()
    client = _get_gemini_client()
    return client.models.generate_content(
        model=cfg.gemini_model,
        contents=prompt,
    )

_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)


def _strip_reasoning_blocks(text: str) -> str:
    """Remove `<think>...</think>` reasoning blocks emitted by reasoning-tuned models."""
    if not text:
        return ""
    cleaned = _THINK_BLOCK_RE.sub("", text)
    # Also strip unclosed trailing <think>... if token limit truncated inside reasoning
    if "<think>" in cleaned.lower():
        cleaned = re.split(r"<think>", cleaned, maxsplit=1, flags=re.IGNORECASE)[0]
    return cleaned.strip()


def extract_text(response):
    raw = ""
    try:
        raw = response.text or ""
    except ValueError:
        if response.candidates and response.candidates[0].content.parts:
            raw = "".join([part.text for part in response.candidates[0].content.parts])
    return _strip_reasoning_blocks(raw)

class LLMResponseWrapper:
    def __init__(self, text):
        self.text = text
        self.candidates = []

def is_prepayment_error(err_str):
    err_lower = str(err_str).lower()
    return any(k in err_lower for k in ["prepayment credits", "depleted", "billing", "quota", "resourceexhausted", "resource_exhausted", "402", "429"])


def _openai_compatible_chat(
    url: str,
    token: str,
    model_id: str,
    prompt: str,
    extra_headers: dict | None = None,
    max_tokens: int = 2400,
):
    """Call an OpenAI-compatible chat completions endpoint (GitHub Models, Groq, NVIDIA NIM, OpenRouter)."""
    import requests

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    if extra_headers:
        headers.update(extra_headers)

    res = requests.post(
        url,
        headers=headers,
        json={
            "model": model_id,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 0.4,
        },
        timeout=35,
    )
    if res.status_code >= 400:
        snippet = (res.text or "").strip().replace("\n", " ")[:240]
        raise RuntimeError(f"HTTP {res.status_code} from {url}: {snippet or 'empty body'}")
    if not (res.text or "").strip():
        raise RuntimeError(f"Empty response body (HTTP {res.status_code}) from {url}")
    data = res.json()
    choices = data.get("choices") or []
    if choices:
        content = choices[0].get("message", {}).get("content", "")
        if content:
            return LLMResponseWrapper(content)
    return None


def _model_candidates(override: str | None, defaults: tuple[str, ...]) -> tuple[str, ...]:
    """Prepend an optional env model override without duplicating default candidates."""
    cleaned = (override or "").strip()
    if not cleaned:
        return defaults
    return (cleaned, *(m for m in defaults if m != cleaned))


def _accepts_kwarg(fn: Callable, kwarg: str) -> bool:
    """Check whether `fn` accepts `kwarg` (keeps monkeypatched single-arg test lambdas working)."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return any(
        p.name == kwarg or p.kind == inspect.Parameter.VAR_KEYWORD
        for p in sig.parameters.values()
    )


def _passes_validator(res, validator: Callable[[str], bool] | None, label: str) -> bool:
    """Return True if `validator` is None or `extract_text(res)` satisfies `validator`."""
    if validator is None:
        return True
    try:
        ok = bool(validator(extract_text(res)))
    except Exception as exc:
        print(f"[LLM Validator] {label} output rejected ({exc}); trying next candidate...")
        return False
    if not ok:
        print(f"[LLM Validator] {label} returned malformed/truncated output; trying next candidate...")
    return ok


def generate_with_hf_fallback(prompt, *, validator: Callable[[str], bool] | None = None):
    """
    Tier-2 free LLM fallback router (GitHub Models -> Groq -> NVIDIA NIM -> OpenRouter -> Hugging Face).
    Advances to the next model/provider if `validator` rejects a truncated or non-JSON response.
    Preserves function name for backward compatibility with existing callers/tests.
    """
    cfg = get_settings()

    # 2a. GitHub Models (built-in GITHUB_TOKEN in GitHub Actions with `models: read`, €0/mo)
    if cfg.github_token:
        gh_headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        gh_models = _model_candidates(
            cfg.github_model,
            ("openai/gpt-4.1-mini", "openai/gpt-4o-mini", "meta/llama-3.3-70b-instruct"),
        )
        for model_id in gh_models:
            try:
                print(f"[LLM Fallback] Attempting GitHub Models ({model_id})...")
                res = _openai_compatible_chat(
                    "https://models.github.ai/inference/chat/completions",
                    cfg.github_token,
                    model_id,
                    prompt,
                    extra_headers=gh_headers,
                )
                if res and _passes_validator(res, validator, f"GitHub Models ({model_id})"):
                    return res
            except Exception as ex:
                print(f"[LLM Fallback] GitHub Models {model_id} notice: {ex}")

    # 2b. Groq Free Tier (1,000+ req/day, €0/mo — prioritize deterministic Llama-3.3-70B ahead of reasoning models)
    if cfg.groq_api_key:
        groq_models = _model_candidates(
            cfg.groq_model,
            ("llama-3.3-70b-versatile", "openai/gpt-oss-120b", "llama-3.1-8b-instant"),
        )
        for model_id in groq_models:
            try:
                print(f"[LLM Fallback] Attempting Groq ({model_id})...")
                res = _openai_compatible_chat(
                    "https://api.groq.com/openai/v1/chat/completions",
                    cfg.groq_api_key,
                    model_id,
                    prompt,
                )
                if res and _passes_validator(res, validator, f"Groq ({model_id})"):
                    return res
            except Exception as ex:
                print(f"[LLM Fallback] Groq {model_id} notice: {ex}")

    # 2c. NVIDIA NIM Free Credits (OpenAI-compatible endpoint)
    if cfg.nvidia_api_key:
        nvidia_models = _model_candidates(
            cfg.nvidia_model,
            ("nvidia/llama-3.1-nemotron-70b-instruct", "meta/llama-3.3-70b-instruct"),
        )
        for model_id in nvidia_models:
            try:
                print(f"[LLM Fallback] Attempting NVIDIA NIM ({model_id})...")
                res = _openai_compatible_chat(
                    "https://integrate.api.nvidia.com/v1/chat/completions",
                    cfg.nvidia_api_key,
                    model_id,
                    prompt,
                )
                if res and _passes_validator(res, validator, f"NVIDIA NIM ({model_id})"):
                    return res
            except Exception as ex:
                print(f"[LLM Fallback] NVIDIA NIM {model_id} notice: {ex}")

    # 2d. OpenRouter Free Models (€0/mo)
    if cfg.openrouter_api_key:
        openrouter_models = _model_candidates(
            cfg.openrouter_model,
            ("meta-llama/llama-3.3-70b-instruct:free", "google/gemma-3-27b-it:free"),
        )
        for model_id in openrouter_models:
            try:
                print(f"[LLM Fallback] Attempting OpenRouter ({model_id})...")
                res = _openai_compatible_chat(
                    "https://openrouter.ai/api/v1/chat/completions",
                    cfg.openrouter_api_key,
                    model_id,
                    prompt,
                    extra_headers={"HTTP-Referer": "https://www.genai-pro.com", "X-Title": "GenAI Pro"},
                )
                if res and _passes_validator(res, validator, f"OpenRouter ({model_id})"):
                    return res
            except Exception as ex:
                print(f"[LLM Fallback] OpenRouter {model_id} notice: {ex}")

    # 2e. Hugging Face Free Inference
    hf_token = cfg.hf_token
    if hf_token:
        hf_models = _model_candidates(
            cfg.hf_model,
            ("meta-llama/Llama-3.1-8B-Instruct", "Qwen/Qwen2.5-Coder-32B-Instruct"),
        )
        for m in hf_models:
            try:
                print(f"[LLM Fallback] Attempting chat completion via Hugging Face ({m})...")
                from huggingface_hub import InferenceClient

                client = InferenceClient(token=hf_token)
                res = client.chat_completion(
                    messages=[{"role": "user", "content": prompt}],
                    model=m,
                    max_tokens=1800,
                )
                if res and hasattr(res, "choices") and len(res.choices) > 0:
                    text_out = res.choices[0].message.content
                    if text_out:
                        wrapped = LLMResponseWrapper(text_out)
                        if _passes_validator(wrapped, validator, f"Hugging Face ({m})"):
                            return wrapped
            except Exception as ex:
                print(f"[LLM Fallback] HF model {m} notice: {ex}")
    return None

def is_unretryable_gemini_error(err_msg: str) -> bool:
    """Returns True if the error is unrecoverable via retries (auth, invalid key, or quota exhaustion)."""
    return (
        is_prepayment_error(err_msg) or
        "401" in err_msg or
        "API_KEY_INVALID" in err_msg or
        "ACCESS_TOKEN_TYPE_UNSUPPORTED" in err_msg or
        "API key not valid" in err_msg or
        "403" in err_msg
    )

def _call_tier2_fallback(prompt: str, validator: Callable[[str], bool] | None):
    if validator is not None and _accepts_kwarg(generate_with_hf_fallback, "validator"):
        return generate_with_hf_fallback(prompt, validator=validator)
    return generate_with_hf_fallback(prompt)


def generate_with_retry(
    prompt,
    max_retries=5,
    delay=15,
    *,
    validator: Callable[[str], bool] | None = None,
):
    """Wraps the Gemini API call with exponential backoff retry logic and fast-fail auth/quota fallback handling."""
    with span("llm.generate", **{"llm.prompt_chars": len(prompt), "llm.max_retries": max_retries}) as sp:
        return _generate_with_retry(prompt, max_retries, delay, sp, validator=validator)


def _call_generate_with_retry(prompt: str, *, validator: Callable[[str], bool] | None = None):
    if validator is not None and _accepts_kwarg(generate_with_retry, "validator"):
        return generate_with_retry(prompt, validator=validator)
    return generate_with_retry(prompt)


def _generate_with_retry(prompt, max_retries, delay, sp, *, validator: Callable[[str], bool] | None = None):
    global _gemini_disabled_for_run
    if _gemini_disabled_for_run:
        print("[LLM] Gemini disabled earlier in this run; routing directly to fallback tier...")
        sp.set_attribute("llm.fallback_reason", "gemini_disabled_for_run")
        fallback_res = _call_tier2_fallback(prompt, validator)
        if fallback_res:
            sp.set_attribute("llm.tier", "tier2_fallback")
            return fallback_res
        raise RuntimeError("Gemini disabled for this run and all fallback tiers failed.")

    for attempt in range(max_retries):
        try:
            result = _call_gemini(prompt)
            if not _passes_validator(result, validator, "Gemini"):
                raise ValueError("Gemini output failed structural validator")
            sp.set_attribute("llm.tier", "gemini")
            sp.set_attribute("llm.attempts", attempt + 1)
            return result
        except Exception as e:
            err_msg = str(e)
            if is_unretryable_gemini_error(err_msg):
                _gemini_disabled_for_run = True
                print(f"⚠️ [LLM] Gemini Auth/Quota Error: {err_msg[:120]}...")
                print("[LLM] Skipping retries and switching to Tier-2 fallback cascade...")
                sp.set_attribute("llm.fallback_reason", "auth_or_quota")
                hf_res = _call_tier2_fallback(prompt, validator)
                if hf_res:
                    sp.set_attribute("llm.tier", "huggingface")
                    return hf_res
                raise e

            if attempt < max_retries - 1:
                print(f"[LLM] Gemini API error: {e}. Retrying in {delay} seconds (Attempt {attempt+1}/{max_retries})...")
                time.sleep(delay)
                delay *= 2  # Exponential backoff
            else:
                sp.set_attribute("llm.fallback_reason", "retries_exhausted")
                hf_res = _call_tier2_fallback(prompt, validator)
                if hf_res:
                    sp.set_attribute("llm.tier", "huggingface")
                    return hf_res
                raise e


_AI_PRIORITY_RE = re.compile(
    r"\b(?:ai|genai|llm|llms|agent|agents|agentic|gpt|claude|gemini|openai|anthropic|"
    r"deepmind|nvidia|mistral|llama|model|models|inference|reasoning|training|transformer|"
    r"copilot|rag|eval|evals|benchmark|neural|safety)\b",
    re.IGNORECASE,
)


def _select_ai_relevant_fallback(articles: list[dict], limit: int = 2) -> list[dict]:
    """Rank fetched articles by GenAI/agentic AI keyword hits so Tier-3 fallback avoids gadget noise."""
    if not articles:
        return []
    scored = []
    for idx, art in enumerate(articles):
        text = f"{art.get('title', '')} {art.get('summary', '')}"
        hits = len(set(m.group(0).lower() for m in _AI_PRIORITY_RE.finditer(text)))
        scored.append((-hits, idx, art))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in scored[:limit]]

@traced("pipeline.curate")
def curate_articles(articles, recent_headlines: list[str] | None = None):
    """
    Takes a list of fetched articles and asks the LLM to identify the 2 most
    important Generative AI news items, avoiding topics already published recently.
    """
    if not articles:
        return []

    if recent_headlines is None:
        try:
            from core.web_feed import get_recent_published_topics

            recent_headlines = get_recent_published_topics(days=7, limit=10)
        except Exception:
            recent_headlines = []

    recent_block = ""
    if recent_headlines:
        bullets = "\n".join(f"- {h}" for h in recent_headlines[:10])
        recent_block = (
            "RECENTLY PUBLISHED (DO NOT REPEAT): Skip any article covering the same "
            "product launch, model release, benchmark, or announcement as these recent briefs, "
            "even if reported by a different outlet:\n"
            f"{bullets}\n\n"
        )

    prompt = (
        "You are an expert AI news curator. Review the following recent news articles.\n"
        "Select strictly the top 1 or 2 most impactful developments specifically related to "
        "Generative AI, Large Language Models, or major AI product releases.\n"
        "Ensure the selected articles cover DISTINCT topics from each other and from the recently published list.\n\n"
        f"{recent_block}"
        "Return the result ONLY as a SINGLE valid JSON list containing the integer indices of the selected articles.\n"
        "Do not include any other text. For example: [0, 3]\n\n"
    )

    lines = [
        f"[{i}] Source: {a['source']} | Title: {a['title']} | Summary: {a['summary']}"
        for i, a in enumerate(articles)
    ]
    prompt += format_untrusted_block(lines)
        
    print("Asking Gemini to curate the articles...")

    def _valid_curation_json(raw: str) -> bool:
        m = re.search(r"\[.*?\]", raw.strip(), re.DOTALL)
        candidate = m.group(0) if m else raw.strip()
        arr = json.loads(candidate)
        return isinstance(arr, list) and all(isinstance(x, int) for x in arr)

    try:
        response = _call_generate_with_retry(prompt, validator=_valid_curation_json)
        text = extract_text(response).strip()
        # Robustly extract JSON array using non-greedy regex to ignore conversational fluff or multiple arrays
        match = re.search(r'\[.*?\]', text, re.DOTALL)
        if match:
            text = match.group(0)
            
        selected_indices = json.loads(text.strip())
        
        # Filter the original list based on selected indices
        curated = [articles[i] for i in selected_indices if 0 <= i < len(articles)]
        return curated if curated else _select_ai_relevant_fallback(articles, limit=2)
    except Exception as e:
        print(f"Error during curation: {e}")
        print("⚠️ Curation Fallback: Selecting top 2 AI-relevant fetched articles...")
        return _select_ai_relevant_fallback(articles, limit=2)

def apply_linkedin_company_tags(text: str) -> str:
    """
    Looks for exact references of major AI and tech companies and replaces them
    with LinkedIn's organization URN tagging format: @[Company Name](urn:li:organization:ID).
    Protects URLs and hashtags by replacing them with temporary placeholders before processing.
    """
    # 1. Extract URLs and replace with placeholders
    url_pattern = r'https?://[^\s]+|www\.[^\s]+'
    urls = re.findall(url_pattern, text)
    for i, url in enumerate(urls):
        text = text.replace(url, f'__URL_PLACEHOLDER_{i}__')
        
    # 2. Extract Hashtags and replace with placeholders
    hashtag_pattern = r'#[a-zA-Z0-9_]+'
    hashtags = re.findall(hashtag_pattern, text)
    for i, hashtag in enumerate(hashtags):
        text = text.replace(hashtag, f'__HASHTAG_PLACEHOLDER_{i}__')

    # 3. Replace company names
    company_map = {
        r'\bOpenAI\b': '@[OpenAI](urn:li:organization:11130470)',
        r'\bAnthropic\b': '@[Anthropic](urn:li:organization:7936402)',
        r'\bNVIDIA\b': '@[NVIDIA](urn:li:organization:3608)',
        r'\bMeta\b': '@[Meta](urn:li:organization:10667)',
        r'\bGoogle\b': '@[Google](urn:li:organization:1441)',
        r'\bMicrosoft\b': '@[Microsoft](urn:li:organization:1035)',
        r'\bCohere\b': '@[Cohere](urn:li:organization:24024765)',
        r'\bMistral\b(\s*AI)?': '@[Mistral AI](urn:li:organization:94273421)',
        r'\bPerplexity\b(\s*AI)?': '@[Perplexity](urn:li:organization:88007673)',
        r'\bMidjourney\b': '@[Midjourney](urn:li:organization:82318617)',
        r'\bxAI\b': '@[xAI](urn:li:organization:5191206)',
        # Fortune 500 Tech & AI giants
        r'\bIBM\b': '@[IBM](urn:li:organization:1009)',
        r'\bIntel\b': '@[Intel](urn:li:organization:1053)',
        r'\bOracle\b': '@[Oracle](urn:li:organization:1028)',
        r'\bCisco\b': '@[Cisco](urn:li:organization:1063)',
        r'\bAdobe\b': '@[Adobe](urn:li:organization:1480)',
        r'\bSalesforce\b': '@[Salesforce](urn:li:organization:3185)',
        r'\bAMD\b': '@[AMD](urn:li:organization:1497)',
        r'\bQualcomm\b': '@[Qualcomm](urn:li:organization:2017)',
        r'\bServiceNow\b': '@[ServiceNow](urn:li:organization:29352)',
        r'\bSnowflake\b': '@[Snowflake](urn:li:organization:3653845)',
        r'\bDatabricks\b': '@[Databricks](urn:li:organization:3477522)',
        r'\bPalantir\b': '@[Palantir Technologies](urn:li:organization:20708)',
        r'\bBroadcom\b': '@[Broadcom](urn:li:organization:3072)',
    }
    
    for pattern, tag in company_map.items():
        text = re.sub(pattern, tag, text, flags=re.IGNORECASE)

    # 4. Restore Hashtags
    for i, hashtag in enumerate(hashtags):
        text = text.replace(f'__HASHTAG_PLACEHOLDER_{i}__', hashtag)

    # 5. Restore URLs
    for i, url in enumerate(urls):
        text = text.replace(f'__URL_PLACEHOLDER_{i}__', url)

    return text

def clean_llm_post_text(text: str) -> str:
    """
    Cleans conversational preamble, bot chatter, and LLM artifacts from drafted posts.
    Strips intros like 'Here's the post:', 'Sure, here is...', 'Key developments in...', etc.
    """
    if not text:
        return ""

    # Strip markdown code blocks if the LLM wrapped the output
    text = re.sub(r'^```(?:markdown|text)?\s*\n', '', text.strip(), flags=re.IGNORECASE)
    text = re.sub(r'\n```$', '', text.strip())
    text = text.strip()

    # Regex patterns for conversational preambles at the start of LLM generations
    preamble_patterns = [
        r'^(?:Sure|Certainly|Of course)[\s,!.-]*(?:here[\'’]s|here is)?[^\n:]*:\s*',
        r'^(?:Here[\'’]s|Here is) (?:a |the |your )?(?:draft|post|LinkedIn post|Facebook post|summary|update|analysis)[^\n:]*:\s*',
        r'^Key developments in [^\n:]*:\s*',
        r'^(?:Post|Draft|Caption|Content|Update):\s*',
    ]

    for pattern in preamble_patterns:
        text = re.sub(pattern, '', text, flags=re.IGNORECASE).strip()

    # Strip residual markdown bold asterisks since social platforms render them literally
    text = text.replace("**", "")

    # Strip wrapping quotes if the LLM enclosed the whole post in quotation marks
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        text = text[1:-1].strip()

    return text

@traced("pipeline.draft_post")
def draft_social_post(platform, curated_articles, web_article_url=None):
    """
    Drafts a social media post based on the curated articles, tailored for the given platform.
    """
    set_attrs(platform=platform, article_count=len(curated_articles or []))
    if not curated_articles:
        return "No significant GenAI news to post today."

    # ── Platform-specific voice ───────────────────────────────────────────────
    if platform.lower() == "linkedin":
        platform_instructions = (
            "PLATFORM: LinkedIn — Strict 1-5-1 Executive Intelligence Format:\n"
            "- Voice: A practitioner who reads the research papers, direct, analytical, zero fluff.\n"
            "- Structure:\n"
            "  1. Line 1 (The Hook): Exactly one scroll-stopping sentence stating the core development. No rhetorical questions.\n"
            "  2. Blank line.\n"
            "  3. 5 Key Takeaway Bullets: EXACTLY 5 distinct bullet points using standard '•' characters (one bullet per line). "
            "Each bullet must deliver a specific technical spec, benchmark result, enterprise deployment detail, competitive impact, or key limitation.\n"
            "  4. Blank line.\n"
            "  5. Final Line (Analyst Perspective): Exactly one sharp sentence delivering your opinion or asking a technical discussion question.\n"
            "- Length: 500-900 characters. Highly scannable on mobile. No narrative walls of text.\n"
        )
    elif platform.lower() == "x" or platform.lower() == "twitter":
        platform_instructions = (
            "PLATFORM: X (Twitter) — single standalone tweet, NOT a thread.\n"
            "- The ENTIRE post must be 260 characters or fewer.\n"
            "- Line 1: One scroll-stopping sentence with a specific fact or counterintuitive angle. Not hype.\n"
            "- Lines 2-3: 2 ultra-short bullets with ⚡ or 🔥 emojis. Max 55 chars each.\n"
            "- Final line: 1-2 hyper-niche hashtags only (e.g. #GenAI #LLMOps). Never #AI or #Tech.\n"
            "- No URLs. No 'Thread:'. No section headers. Write it like a real person, not a bot.\n"
        )
    elif platform.lower() == "facebook":
        platform_instructions = (
            "PLATFORM: Facebook\n"
            "- Voice: Write like a knowledgeable friend explaining big AI news to a curious but "
            "non-technical audience. Warm, approachable, grounded. Never condescending.\n"
            "- If you use a technical term, briefly explain it in plain English right after.\n"
            "- Structure: One punchy opener sentence. Then a 'Key Highlights' section with 2-3 short, distinct bullet points (using standard '•' or '-' characters on separate lines). "
            "Then explain the news simply in a short executive summary (1-2 paragraphs) answering: Why should a normal person care? "
            "End with a genuine conversational question.\n"
            "- Length: 500-900 characters. Every sentence should be readable on mobile in a single glance.\n"
            "- Emojis: 2-4 total, placed where they add meaning — not as decoration.\n"
            "- Format: MUST include a bulleted list. Blank lines between sections.\n"
        )
    elif platform.lower() == "instagram":
        platform_instructions = (
            "PLATFORM: Instagram\n"
            "- Voice: Sharp, punchy. Every single line must be able to stand completely alone.\n"
            "- Structure: One hook line (max 8 words). Then a blank line. Then 4-6 standalone lines, "
            "each separated by a blank line. Close with one line that makes someone want to save or share.\n"
            "- CRITICAL: Do NOT include any raw URLs in the caption. Never. Not even shortened ones. "
            "Only write 'link in bio' if there is genuinely something to link to.\n"
            "- Emojis: 1 per line maximum. Purposefully chosen, not decorative.\n"
            "- Length: 500-800 characters. Shorter is better. Read-before-the-fold is the goal.\n"
        )
    else:
        platform_instructions = "- Keep it professional, direct, and genuinely useful to the reader.\n"

    # ── Core prompt ───────────────────────────────────────────────────────────
    prompt = (
        f"You are the voice of GenAI Pro on {platform.capitalize()} — a sharp, slightly irreverent AI "
        "industry analyst who cuts through hype to explain what's actually happening. "
        "Think: technically credible, occasionally dry, always substantive. "
        "You write like a real person who genuinely follows this space, not a content marketing bot. "
        "Your readers are smart, skeptical of AI hype, and can smell a template a mile away.\n\n"

        "Write a post summarizing the following Generative AI news developments.\n\n"

        "STRUCTURAL GUIDANCE (guidelines, not a rigid template to fill in):\n"
        "- Open with a single sentence that earns the stop-scroll: a surprising specific detail, "
        "a counterintuitive angle, or a sharp observation. NOT a rhetorical question. NOT 'Big news:' or 'Hot take:'.\n"
        "- Deliver the actual news with your perspective woven through it. What do you genuinely think? "
        "Your opinion should feel earned, not tacked on.\n"
        "- Close with something that invites a real response: a prediction people can agree or argue with, "
        "or a question with no obvious answer. Avoid 'What do you think?' and 'Thoughts?' endings.\n"
        "- The whole post must read like something a real human wrote in one sitting, not a template filled in.\n\n"

        "BANNED PHRASES — using any of these is an automatic failure:\n"
        "'game-changer', 'revolutionary', 'This changes everything', 'The future is here', "
        "'Let's unpack', 'Let's dive in', 'Mind-blowing', 'Drop your thoughts below', "
        "'The AI race is heating up', 'We're entering a new era', 'Excited to share', "
        "'Hot take:', 'Big news!', 'buckle up', 'It's official', 'paradigm shift', "
        "'The future of AI', 'rapidly evolving', 'landscape'.\n\n"

        "FORMATTING RULES — these are non-negotiable:\n"
        "- STRICT: NEVER include any conversational intro, chatbot greeting, or preamble like 'Here is the post:', "
        "'Here's the post:', 'Sure, here's...', 'Key developments in...', or 'Draft:'. "
        "Start IMMEDIATELY with the very first sentence of the actual post body.\n"
        "- Do NOT use markdown like **bold** or *italics* — social platforms show these as literal asterisks.\n"
        "- Do NOT output any section headings or labels from these instructions.\n"
        "- AERATED FORMAT IS MANDATORY: Write in short sentences. Put a blank line after every 1-2 sentences. "
        "No paragraph should ever exceed 2 sentences. Each line must be able to stand alone and pull "
        "the reader to the next. A wall of text is an automatic failure regardless of content quality.\n\n"

        f"{platform_instructions}\n"
    )

    # X has a strict char limit — source links and hashtags are handled in platform_instructions
    is_x = platform.lower() in ("x", "twitter")
    if not is_x:
        prompt += (
            "- Put the source links at the very bottom, formatted STRICTLY like this:\n"
            "Sources:\n"
            "[url 1]\n"
            "[url 2]\n"
            "- Add 3-5 hyper-relevant, niche hashtags below the sources (avoid generic tags like #AI).\n"
        )
    prompt += "\nNews Developments:\n"
    prompt += format_untrusted_block([
        f"- {a['title']} ({a['source']}): {a['summary']} [Link: {a['link']}]" for a in curated_articles
    ])

    print(f"Asking Gemini to draft the {platform.capitalize()} post...")
    allowed_links = [a["link"] for a in curated_articles]
    try:
        response = generate_with_retry(prompt)
        text = extract_text(response).strip()
        
        # Clean conversational intro, bot chatter, and residual markdown asterisks
        text = clean_llm_post_text(text)

        # Defense layer 3: drop any URL the model emitted that is not a curated source link
        text = enforce_allowed_links(text, allowed_links)

        # Phase 5.1: Bounded runtime do-and-judge self-critique pass
        if get_settings().agentic_self_critique:
            from core.critic import revise_social_post_if_needed

            source_text = "\n".join(
                f"- {a.get('title', '')} ({a.get('source', '')}): {a.get('summary', '')}" for a in curated_articles
            )
            text, revised = revise_social_post_if_needed(
                platform,
                text,
                source_text,
                allowed_links,
                llm_call=lambda p: extract_text(generate_with_retry(p, max_retries=2)),
                postprocess=lambda t: enforce_allowed_links(clean_llm_post_text(t), allowed_links),
            )
            if revised:
                print(f"[Critic] Revised {platform} post after self-critique check.")
        
        # Append concise attribution + website brief link to all platforms except X (due to char limits)
        if not is_x:
            if web_article_url:
                footer = f"\n\n---\nRead the full brief on GenAI Pro: {web_article_url}"
            else:
                footer = "\n\n---\nCurated by GenAI Pro · https://www.genai-pro.com"
            text += footer
            
        # Apply LinkedIn specific company tags after draft generation is complete
        if platform.lower() == "linkedin":
            text = apply_linkedin_company_tags(text)
            
        return text
    except Exception as e:
        print(f"Error drafting post: {e}")
        print("⚠️ Post Drafting Fallback: Generating clean 1-5-1 summary post...")
        article = curated_articles[0] if (curated_articles and len(curated_articles) > 0) else {
            "title": "Generative AI Market Intelligence Update",
            "summary": "Recent developments in Large Language Models and AI infrastructure.",
            "link": "https://genai-pro.com",
            "source": "GenAI Pro"
        }
        
        # Dynamically build 5 crisp bullets for LinkedIn/Facebook
        summary_text = article.get('summary', '')
        sents = [s.strip() for s in re.split(r'\. |\.\n', summary_text) if len(s.strip()) > 10]
        bullets = [f"• {s}." if not s.endswith('.') else f"• {s}" for s in sents[:5]]
        
        default_takeaways = [
            f"• Strategic development: {article['title']}.",
            "• Direct enterprise impact on model capabilities and infrastructure costs.",
            "• Performance gains reflect ongoing shifts in model optimization.",
            "• Open-weights and proprietary model trade-offs continue to evolve.",
            "• Technical founders should monitor roadmap shifts over the next quarter."
        ]
        for dt in default_takeaways:
            if len(bullets) < 5 and dt not in bullets:
                bullets.append(dt)
        bullets_block = "\n".join(bullets[:5])
        
        read_more = (
            f"---\nRead the full brief on GenAI Pro: {web_article_url}"
            if web_article_url
            else "---\nCurated by GenAI Pro · https://www.genai-pro.com"
        )
        fallback_text = (
            f"{article['title']}\n\n"
            f"{bullets_block}\n\n"
            f"Key Takeaway: Engineering teams should evaluate the concrete benchmarks, latency, and integration trade-offs in the primary report below.\n\n"
            f"Sources:\n{article.get('link', 'https://genai-pro.com')}\n\n"
            f"#AI #GenerativeAI #Tech #Innovation\n\n"
            f"{read_more}"
        )
        if platform.lower() == "linkedin":
            fallback_text = apply_linkedin_company_tags(fallback_text)
        return fallback_text

def _build_wordless_visual_prompt(category: str, clean_title: str) -> str:
    """Map story keywords into a pure visual metaphor without leaking headlines or negative-text triggers."""
    text = f"{category} {clean_title}".lower()
    if any(k in text for k in ("chip", "gpu", "silicon", "semiconductor", "hardware", "processor")):
        subject = "Interlocking geometric microchips, crisp metallic circuit pathways, and layered translucent silicon wafers suspended in deep space"
    elif any(k in text for k in ("robot", "drone", "embodied", "humanoid", "delivery", "vehicle")):
        subject = "Sleek minimalist geometric robotic silhouette traversing abstract architectural grid planes with glowing sensor arcs"
    elif any(k in text for k in ("glass", "glasses", "headset", "wearable", "vision", "optics")):
        subject = "Sleek minimalist geometric optical lenses floating above subtle concentric light rings and prism refraction rays"
    elif any(k in text for k in ("shield", "security", "safety", "cyber", "attack", "defense", "trust", "law")):
        subject = "Translucent geometric prism shield surrounded by interlocking orbital rings and calm protective light beams"
    elif any(k in text for k in ("agent", "workflow", "orchestration", "pipeline", "copilot", "node")):
        subject = "Interconnected luminous geometric nodes and clean curved signal trajectories forming a balanced constellation"
    elif any(k in text for k in ("model", "llm", "reasoning", "benchmark", "weights", "training", "context")):
        subject = "Layered crystalline polyhedra and ascending geometric light pillars representing structured computation"
    elif any(k in text for k in ("cloud", "datacenter", "server", "enterprise", "cluster", "infrastructure")):
        subject = "Minimalist isometric obsidian glass monoliths linked by fine warm amber fiber optic arcs"
    else:
        subject = "Abstract geometric obsidian monoliths and smooth luminous orbital arcs under calm studio lighting"

    return (
        f"{subject}, deep midnight navy, electric teal, and warm amber palette, "
        "quiet dark uncluttered lower foreground, flat geometric editorial illustration, "
        "clean matte finish, purely visual, unbranded, wordless"
    )


def build_dynamic_image_metadata(post_content: str) -> dict:
    """
    Dynamically extracts a story-specific headline, visual image prompt, category, and bullet takeaways
    directly from the curated post text, ensuring fallback posts are always 100% unique!
    """
    # Clean any LinkedIn URN organization tags before parsing: @[Company](urn:li:organization:123) -> Company
    clean_post = re.sub(r'@\[([^\]]+)\]\(urn:li:organization:\d+\)', r'\1', post_content)
    
    lines = [line.strip() for line in clean_post.splitlines() if line.strip()]
    first_line = lines[0] if lines else "AI Market Intelligence Update"
    
    # Strip any leading numbering like '1. ' or '2. '
    first_line = re.sub(r'^\d+\.\s*', '', first_line).strip()
    
    # Check if format is "Title: Summary" or just "Title"
    if ":" in first_line:
        parts = first_line.split(":", 1)
        raw_title = parts[0].strip()
        summary_intro = parts[1].strip()
    else:
        raw_title = first_line
        summary_intro = lines[1] if len(lines) > 1 else ""
        
    # Clean title
    clean_title = re.sub(r'[^\w\s-]', '', raw_title).strip()
    if not clean_title:
        clean_title = "Generative AI Industry Development"
        
    # Dynamic highlight in headline: wrap 1 or 2 core keywords in asterisks for Pillow highlighter
    words = clean_title.split()
    highlighted_words = []
    highlight_done = False
    keywords = ["AI", "LLM", "Agent", "Agents", "Model", "Models", "Chip", "Chips", "Compute", "Cloud", "OpenAI", "Google", "Meta", "NVIDIA", "Anthropic", "Apple", "Microsoft", "Intelligence", "Photos", "Virtual", "Search"]
    
    for w in words:
        clean_w = re.sub(r'[^\w]', '', w)
        if not highlight_done and any(k.lower() == clean_w.lower() for k in keywords):
            highlighted_words.append(f"*{w}*")
            highlight_done = True
        else:
            highlighted_words.append(w)
            
    if not highlight_done and len(words) >= 3:
        mid = len(words) // 2
        highlighted_words[mid] = f"*{highlighted_words[mid]}*"
        
    dynamic_headline = " ".join(highlighted_words[:12])
    
    # Dynamic Category based on keywords
    title_lower = clean_title.lower()
    if any(k in title_lower for k in ["hardware", "chip", "nvidia", "gpu", "silicon", "semiconductor"]):
        category = "AI HARDWARE"
    elif any(k in title_lower for k in ["agent", "agents", "autonomous", "workflow"]):
        category = "AI AGENTS"
    elif any(k in title_lower for k in ["model", "llm", "weights", "reasoning", "benchmark"]):
        category = "FOUNDATIONAL MODELS"
    elif any(k in title_lower for k in ["enterprise", "infrastructure", "cloud", "security"]):
        category = "ENTERPRISE AI"
    else:
        category = "MARKET INTELLIGENCE"
        
    # Dynamic wordless visual metaphor (reflects the topic without headline leakage or ghost-text triggers)
    image_prompt = _build_wordless_visual_prompt(category, clean_title)
    
    # Dynamic Bullets from summary
    bullets = []
    if summary_intro:
        sents = [s.strip() for s in re.split(r'\. |\.\n', summary_intro) if len(s.strip()) > 15]
        bullets = sents[:3]
    if len(bullets) < 3:
        bullets.extend([
            f"Key strategic implications of {clean_title}.",
            "Significant shifts in enterprise AI performance and adoption.",
            "Technical takeaways for engineering leaders and founders."
        ])
    bullets = bullets[:3]
    
    question = f"How will {clean_title} impact your team's technical roadmap?"
    
    return {
        "headline": dynamic_headline,
        "category": category,
        "image_prompt": image_prompt,
        "carousel_bullets": bullets,
        "discussion_question": question
    }

@traced("pipeline.image_metadata")
def generate_image_metadata(post_content):
    """
    Takes the drafted social post and asks Gemini to generate metadata for a 3-slide Carousel Deck.
    Enforces a strict journalistic, objective tone—prohibiting hype words like 'BREAKING AI NEWS'.
    """
    if not is_gemini_disabled():
        print("Pausing for 15 seconds to respect Gemini Free Tier rate limits...")
        time.sleep(15)
    else:
        print("[LLM] Gemini bypassed this run — skipping 15s rate-limit pause.")
    
    prompt = (
        "Based on the following social media post, generate metadata for a 3-slide Carousel Deck.\n"
        "TONE & STYLE: Strict journalistic, objective, and neutral tone. Absolutely NO hype words "
        "(e.g., do NOT use 'BREAKING AI NEWS', 'REVOLUTIONARY', 'MIND-BLOWING', 'GAME CHANGER'). "
        "Focus purely on factual data and analytical substance.\n\n"
        "Generate a valid JSON object containing the following keys:\n"
        "1. 'headline': A punchy 8-12 word headline capturing the primary factual news. "
        "Wrap 1 or 2 core keywords in asterisks for visual highlight (e.g., 'Meta Adjusts *AI Agent* Roadmap Amid *Latency Limits*').\n\n"
        "2. 'category': A 2-3 word neutral, professional category tag in uppercase (e.g., 'ENTERPRISE AI ANALYSIS', 'LLM BENCHMARKS', 'FOUNDATIONAL MODELS', 'AI INFRASTRUCTURE').\n\n"
        "3. 'image_prompt': A 50-80 word purely visual scene description of ONE concrete physical or geometric metaphor "
        "in flat editorial illustration style (deep midnight navy, electric teal, and warm amber palette, with a quiet "
        "darker uncluttered lower third). STRICT RULES: describe ONLY abstract objects, light, and composition; NEVER "
        "quote headlines, name companies/products, depict screens/signs/posters/books/UI panels, mention the word 'text' "
        "(do not write 'for text contrast'), or append negative word lists like 'no text'; end with 'purely visual, unbranded, wordless'.\n\n"
        "4. 'carousel_bullets': An array of EXACTLY 3 short, factual takeaway bullet points summarizing key details for Slide 2 (10-18 words per bullet).\n\n"
        "5. 'discussion_question': A single thought-provoking, analytical question for Slide 3 inviting executive discussion (e.g., 'How will this roadmap shift impact your team's Q3 deployment plans?').\n\n"
        f"Post Content:\n{format_untrusted_block([post_content])}\n"
        "Return the result strictly as a valid JSON object like this:\n"
        "{\n"
        '  "headline": "...",\n'
        '  "category": "...",\n'
        '  "image_prompt": "...",\n'
        '  "carousel_bullets": ["...", "...", "..."],\n'
        '  "discussion_question": "..."\n'
        "}\n"
    )
    
    print("Asking Gemini to generate image metadata...")

    def _valid_metadata_json(raw: str) -> bool:
        cleaned = raw.replace("```json", "").replace("```", "").strip()
        m = re.search(r"\{.*\}", cleaned, re.DOTALL)
        obj = json.loads(m.group(0) if m else cleaned)
        if isinstance(obj, list) and obj:
            obj = obj[0]
        return isinstance(obj, dict) and bool(obj.get("headline")) and bool(obj.get("image_prompt"))

    try:
        response = _call_generate_with_retry(prompt, validator=_valid_metadata_json)
        text = extract_text(response).strip()
        
        # Clean up markdown formatting if the LLM wrapped it
        text = text.replace('```json', '').replace('```', '').strip()
        
        try:
            parsed = json.loads(text)
            print(f"[Debug] Parsed Metadata keys: {type(parsed)} {parsed.keys() if isinstance(parsed, dict) else 'Not a dict'}")
            
            # If the LLM returned a list of dicts, grab the first one
            if isinstance(parsed, list) and len(parsed) > 0:
                parsed = parsed[0]
                
            return parsed
        except json.JSONDecodeError:
            # Fallback regex if there's trailing conversational text
            match = re.search(r'\{.*\}', text, re.DOTALL)
            if match:
                try:
                    parsed = json.loads(match.group(0))
                    if isinstance(parsed, list) and len(parsed) > 0:
                        parsed = parsed[0]
                    return parsed
                except Exception:
                    pass
            print(f"Failed to parse LLM output as JSON:\n{text}")
            print("⚠️ Metadata Fallback: Dynamically extracting story-specific metadata from news content...")
            return build_dynamic_image_metadata(post_content)
    except Exception as e:
        print(f"Error generating image metadata: {e}")
        print("⚠️ Metadata Fallback: Dynamically extracting story-specific metadata from news content...")
        return build_dynamic_image_metadata(post_content)

def draft_reel_script(curated_articles):
    """
    Takes curated articles and drafts a 3-6 slide script for a short-form video (Reel).
    Returns a parsed JSON object containing the slides.
    """
    if not curated_articles:
        return None

    if not is_gemini_disabled():
        print("Pausing for 15 seconds to respect Gemini Free Tier rate limits...")
        time.sleep(15)
    else:
        print("[LLM] Gemini bypassed this run — skipping 15s rate-limit pause.")

    prompt = (
        "You are an expert short-form video producer (Instagram Reels/TikTok). "
        "Create a fast-paced, highly engaging video script based on the following AI news.\n\n"
        "RULES:\n"
        "- Decide the number of slides (between 3 and 6) based on how complex the story is.\n"
        "- Slide 1 must be a powerful hook.\n"
        "- The narration must be conversational, sharp, and energetic (like a tech YouTuber).\n"
        "- The caption must be an ultra-short (5-10 words maximum) on-screen summary of the narration.\n"
        "- CRITICAL: Inside the caption, wrap the 1 or 2 most important keywords in asterisks (e.g. 'The *future* is here').\n"
        "- The image_prompt must describe a SPECIFIC background for an AI image generator. "\
        "Rules: bold clean digital illustration style (NOT photorealistic), story-specific subject (NOT generic tech), "\
        "strong silhouettes with punchy saturated colors (deep navy, electric teal, amber accents), "\
        "main subject in upper/middle frame (lower 40% used for text overlay), no text, no UI dashboards, no charts, "\
        "simple enough to read on a phone screen, 60-100 words.\n\n"
        "News Developments:\n"
    )

    prompt += format_untrusted_block([f"- {a['title']} ({a['source']}): {a['summary']}" for a in curated_articles])

    prompt += (
        "\nReturn the result STRICTLY as a valid JSON object following this exact schema:\n"
        "{\n"
        '  "slides": [\n'
        "    {\n"
        '      "narration": "...",\n'
        '      "caption": "...",\n'
        '      "image_prompt": "..."\n'
        "    }\n"
        "  ]\n"
        "}\n"
    )

    print("Asking Gemini to draft the Reel script...")
    try:
        response = generate_with_retry(prompt)
        text = extract_text(response).strip()
        
        # Clean up markdown formatting if the LLM wrapped it
        text = text.replace('```json', '').replace('```', '').strip()
        
        # Robust extraction
        match = re.search(r'\{.*\}', text, re.DOTALL)
        if match:
            text = match.group(0)
            
        parsed = json.loads(text)
        return parsed
    except Exception as e:
        print(f"Error drafting reel script: {e}")
        return None


def _trim_incomplete_trailing_sentence(text: str) -> str:
    """Trim a mid-sentence character-truncated tail from RSS excerpts while keeping complete sentences."""
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if not cleaned or cleaned[-1] in ".!?\"'”":
        return cleaned
    last_end = max(cleaned.rfind(". "), cleaned.rfind("! "), cleaned.rfind("? "))
    if last_end >= 15:
        return cleaned[: last_end + 1].strip()
    return f"{cleaned}."


def _build_fallback_web_article(curated_articles: list[dict]) -> dict:
    """Clean, zero-slop deterministic web brief used when all cloud LLMs are unavailable."""
    lead_art = curated_articles[0] if curated_articles else {
        "title": "Generative AI Industry Update",
        "summary": "Recent reporting from primary AI research and engineering feeds.",
        "source": "GenAI Pro",
        "link": "https://www.genai-pro.com",
    }
    title = lead_art.get("title", "Generative AI Industry Update").strip()
    source = lead_art.get("source", "Primary Source").strip()
    summary = _trim_incomplete_trailing_sentence(lead_art.get("summary", ""))
    meta = build_dynamic_image_metadata(f"{title}: {summary}")

    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", summary) if len(s.strip()) > 15]
    dek = sents[0] if sents else f"Reported by {source}: {title}."
    if summary and summary.lower() != title.lower():
        # Avoid broken "According to X, an early assessment of..." fragments when summary is a noun-phrase subtitle
        if re.match(r"^(?:A|An)\s+\w+", summary):
            lead_para = f"{source} published {summary[0].lower() + summary[1:]}"
        else:
            lead_para = f"{source} reports: {summary}"
    else:
        lead_para = f"{source} reported on {title}. Follow the primary source below for the full technical details."

    sections = []
    if len(sents) > 1:
        sections.append({"heading": f"Key Details from {source}", "body": " ".join(sents[1:])})
    if len(curated_articles) > 1:
        other = curated_articles[1]
        other_sum = _trim_incomplete_trailing_sentence(other.get("summary", ""))
        sections.append({
            "heading": f"Also in Today's Feed: {other.get('title', 'Related Story')}",
            "body": other_sum or f"Reported by {other.get('source', 'industry sources')}.",
        })

    takeaways = []
    for item in curated_articles[:3]:
        t = item.get("title", "").strip()
        src = item.get("source", "").strip()
        if t:
            takeaways.append(f"{t} ({src})." if src else f"{t}.")

    return {
        "title": title,
        "dek": dek,
        "lead": lead_para,
        "category": meta.get("category", "MARKET INTELLIGENCE"),
        "tags": ["GenAI", "AIEngineering", meta.get("category", "AI").title().replace(" ", "")],
        "sections": sections,
        "takeaways": takeaways,
        "analyst_note": "",
        "is_tier3_fallback": True,
    }


def _sanitize_web_article(data: dict, allowed_links: list[str]) -> dict:
    """Ensure every text field in a web article passes the URL allowlist and markdown cleanup."""
    clean = lambda s: enforce_allowed_links(str(s).replace("**", "").strip(), allowed_links)  # noqa: E731
    sections = []
    for sec in data.get("sections", []):
        if isinstance(sec, dict) and sec.get("body"):
            sections.append({"heading": clean(sec.get("heading", "")), "body": clean(sec["body"])})
    out = {
        "title": clean(data.get("title", "GenAI Pro Brief")),
        "dek": clean(data.get("dek", "")),
        "lead": clean(data.get("lead", "")),
        "category": str(data.get("category", "MARKET INTELLIGENCE")).upper().strip(),
        "tags": [clean(t).lstrip("#") for t in data.get("tags", []) if str(t).strip()][:5],
        "sections": sections,
        "takeaways": [clean(b) for b in data.get("takeaways", []) if str(b).strip()][:5],
        "analyst_note": clean(data.get("analyst_note", "")),
        "image_query": clean(data.get("image_query", ""))[:60],
    }
    if data.get("is_tier3_fallback"):
        out["is_tier3_fallback"] = True
    return out


@traced("pipeline.draft_web_article")
def draft_web_article(curated_articles: list[dict], *, fetch_context: bool = True) -> dict:
    """Draft a substantive 2-part editorial brief (350-500 words) for genai-pro.com readers."""
    set_attrs(article_count=len(curated_articles or []))
    if not curated_articles:
        return _build_fallback_web_article([])

    allowed_links = [a["link"] for a in curated_articles if a.get("link")]

    # Enrich thin RSS summaries with safely sanitized source paragraphs when available
    source_blocks = []
    for a in curated_articles:
        summary = a.get("summary", "")
        full_excerpt = ""
        if fetch_context and len(summary) < 600 and a.get("link"):
            from core.fetcher import fetch_article_context

            full_excerpt = fetch_article_context(a["link"])
        body_text = full_excerpt if len(full_excerpt) > len(summary) else summary
        source_blocks.append(f"- {a['title']} ({a['source']}): {body_text} [Link: {a['link']}]")

    prompt = (
        "You are a senior technology journalist writing for GenAI Pro (genai-pro.com), in the crisp, concrete style "
        "of Ars Technica and The Pragmatic Engineer.\n\n"
        "EDITORIAL RULES (STRICT):\n"
        "- Target length: 350-500 words total (a rewarding 2-3 minute read) whenever the source context supports it. "
        "Never invent facts or pad thin sources with corporate filler.\n"
        "- Inverted pyramid `lead`: 2-3 sharp sentences stating who did what, why it matters now, and the concrete detail.\n"
        "- `takeaways`: 3-4 distinct, high-signal factual bullet points for busy readers who skim first.\n"
        "- `sections`: EXACTLY 2 flowing body parts (`heading` MUST be empty string `\"\"` — an editorial photo is placed "
        "between Part 1 and Part 2). Part 1 unpacks the concrete news, specs, and context (2 short paragraphs separated by "
        "`\\n\\n`). Part 2 covers technical trade-offs, competitive dynamics, or what engineering teams should watch next "
        "(1-2 short paragraphs separated by `\\n\\n`).\n"
        "- `image_query`: 2-4 plain visual keywords for a clean editorial stock photo (e.g., 'data center server room', "
        "'microchip semiconductor macro', 'software engineer coding dark').\n"
        "- BANNED AI-SLOP PHRASES: 'game-changer', 'revolutionary', 'paradigm shift', 'buckle up', 'rapidly evolving', "
        "'deployment calculus', 'strategic implications', 'in today\\'s fast-paced', 'it remains to be seen'.\n"
        "- Grounding: only cite facts, numbers, and names present in the provided source text. No markdown (**bold**) or HTML.\n"
        "- Concise prose (Elements of Style): omit needless words, prefer active voice and concrete verbs/numbers over vague qualifiers, "
        "and cut hedging filler ('it is worth noting', 'in order to', 'essentially', 'actually').\n\n"
        "Return STRICTLY a valid JSON object matching this schema:\n"
        "{\n"
        '  "title": "6-13 word concrete journalistic headline",\n'
        '  "dek": "1-2 sentence subtitle (110-155 characters) for homepage cards and search snippets",\n'
        '  "lead": "2-3 sentence opening paragraph with key facts",\n'
        '  "category": "ONE OF: FOUNDATIONAL MODELS | AI AGENTS | AI HARDWARE | ENTERPRISE AI | RESEARCH & BENCHMARKS | MARKET INTELLIGENCE",\n'
        '  "tags": ["3 to 5 concise topic tags without #"],\n'
        '  "takeaways": ["3 to 4 distinct, factual key points"],\n'
        '  "sections": [\n'
        '    {"heading": "", "body": "Part 1: 2 crisp paragraphs separated by \\n\\n."},\n'
        '    {"heading": "", "body": "Part 2: 1-2 crisp paragraphs separated by \\n\\n."}\n'
        "  ],\n"
        '  "image_query": "2-4 visual stock photo keywords"\n'
        "}\n\n"
    )
    prompt += format_untrusted_block(source_blocks)

    def _valid_web_article_json(raw: str) -> bool:
        cleaned = raw.strip().replace("```json", "").replace("```", "").strip()
        m = re.search(r"\{.*\}", cleaned, re.DOTALL)
        obj = json.loads(m.group(0) if m else cleaned)
        if not isinstance(obj, dict) or not str(obj.get("title", "")).strip():
            return False
        has_lead = bool(str(obj.get("lead", "")).strip())
        secs = [s for s in (obj.get("sections") or []) if isinstance(s, dict) and str(s.get("body", "")).strip()]
        return has_lead and len(secs) >= 1

    try:
        response = _call_generate_with_retry(prompt, validator=_valid_web_article_json)
        text = extract_text(response).strip().replace("```json", "").replace("```", "").strip()
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            text = match.group(0)
        parsed = json.loads(text)
        if isinstance(parsed, dict) and parsed.get("title") and (parsed.get("lead") or parsed.get("sections")):
            sanitized = _sanitize_web_article(parsed, allowed_links)
            if get_settings().agentic_self_critique:
                from core.critic import revise_web_article_if_needed

                def _parse_revised(raw_json: str) -> dict | None:
                    data = json.loads(raw_json)
                    return _sanitize_web_article(data, allowed_links) if isinstance(data, dict) else None

                sanitized, revised = revise_web_article_if_needed(
                    sanitized,
                    "\n".join(source_blocks),
                    llm_call=lambda p: extract_text(generate_with_retry(p, max_retries=2)),
                    parse_and_sanitize=_parse_revised,
                )
                if revised:
                    print("[Critic] Revised web article brief after self-critique check.")
            return sanitized
    except Exception as e:
        print(f"[Web Article] Falling back to deterministic brief builder: {e}")

    return _sanitize_web_article(_build_fallback_web_article(curated_articles), allowed_links)

if __name__ == "__main__":
    sample_articles = [
        {"title": "OpenAI releases GPT-5", "link": "http://openai.com", "source": "OpenAI Blog", "summary": "The new model is here and it is incredibly fast and smart.", "published_at": "2023-10-27"}
    ]
    curated = curate_articles(sample_articles)
    print(f"Curated {len(curated)} articles.")
    post = draft_social_post("linkedin", curated)
    print("\n--- DRAFTED POST ---\n")
    print(post)
    
    metadata = generate_image_metadata(post)
    print("\n--- IMAGE METADATA ---\n")
    print(metadata)
