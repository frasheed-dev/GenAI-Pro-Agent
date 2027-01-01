import os
import sys

if sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8')

# Add src to python path to make importing clean
sys.path.append(os.path.join(os.path.dirname(__file__), 'src'))

import argparse
import time

from opentelemetry.trace import Status, StatusCode

from core.config import AUTONOMOUS_MODE, get_settings
from core.fetcher import fetch_latest_news
from core.image_generator import create_carousel_deck, create_news_image
from core.llm_processor import (
    curate_articles,
    draft_social_post,
    draft_web_article,
    generate_image_metadata,
    is_gemini_disabled,
)
from core.state_manager import (
    get_pending_deliveries,
    mark_as_published,
    record_brief_delivery,
    update_delivery_status,
)
from core.telemetry import setup_tracing, shutdown_tracing, span
from core.video_generator import compile_video, draft_video_script, generate_audio
from core.web_feed import build_feed_entry, fetch_pexels_photo, publish_to_web_feed, save_web_media
from publishers.make_webhook import post_to_make


def main(selected_platforms=None, is_autonomous=AUTONOMOUS_MODE):
    """Run the pipeline inside a root OpenTelemetry span (exporter chosen via OTEL_EXPORTER)."""
    cfg = get_settings()
    setup_tracing(cfg.otel_exporter, cfg.otel_service_name)
    try:
        with span(
            "pipeline.run",
            autonomous=bool(is_autonomous),
            platforms=",".join(selected_platforms or ["Facebook", "LinkedIn"]),
            visual_engine=cfg.visual_engine,
        ) as root:
            try:
                _run_pipeline(selected_platforms, is_autonomous)
            except SystemExit as exc:
                root.set_attribute("exit_code", int(exc.code or 0))
                if exc.code:
                    root.set_status(Status(StatusCode.ERROR, f"pipeline aborted (exit {exc.code})"))
                raise
    finally:
        shutdown_tracing()


_PLATFORM_DISPLAY = {
    "facebook": "Facebook",
    "linkedin": "LinkedIn",
    "instagram": "Instagram",
    "x": "X",
}


def _retry_pending_deliveries(pending_deliveries: list[dict], cfg) -> None:
    """Retry only failed/pending social channels from a prior partial run without duplicating succeeded ones."""
    print(f"\n[Recovery] Found {len(pending_deliveries)} brief(s) with pending channel deliveries.")
    still_failed: list[str] = []

    for entry in pending_deliveries:
        brief_slug = entry["brief_slug"]
        curated = entry.get("curated") or []
        web_article_url = entry.get("web_article_url") or f"https://www.genai-pro.com/articles/{brief_slug}"
        image_path = entry.get("image_path")
        metadata = entry.get("metadata") or {}

        if not image_path or not os.path.exists(image_path):
            headline = metadata.get("headline") or (curated[0]["title"] if curated else brief_slug)
            prompt = metadata.get("image_prompt") or headline
            image_path = create_news_image(
                image_prompt=prompt,
                headline=headline,
                output_path="drafts/news_image_universal.png",
            )
            if image_path:
                image_path = os.path.abspath(image_path)

        for plat_key in entry.get("retry_platforms") or []:
            platform = _PLATFORM_DISPLAY.get(plat_key.lower(), plat_key.title())
            print(f"\n[Recovery] Retrying failed channel '{platform}' for brief '{brief_slug}'...")
            post_content = draft_social_post(platform, curated, web_article_url=web_article_url)
            if not post_content or "Error generation failed" in post_content:
                update_delivery_status(brief_slug, platform, "failed", error="LLM drafting failed on retry")
                still_failed.append(f"{brief_slug}:{platform}")
                continue

            success = post_to_make(platform=platform, text=post_content, image_path=image_path)
            if success:
                print(f"✅ Recovery webhook accepted for {platform} ({brief_slug})!")
                update_delivery_status(brief_slug, platform, "webhook_accepted")
                for article in curated:
                    if article.get("link"):
                        mark_as_published(article["link"], platform.lower(), delivery_state="webhook_accepted")
            else:
                print(f"❌ Recovery webhook failed for {platform} ({brief_slug}).")
                update_delivery_status(brief_slug, platform, "failed", error="Make.com webhook failed on retry")
                still_failed.append(f"{brief_slug}:{platform}")

    if still_failed:
        print(f"\n❌ Recovery finished with remaining channel failures: {', '.join(still_failed)}")
        sys.exit(1)
    print("\n✅ All pending channel deliveries recovered cleanly.")


def _run_pipeline(selected_platforms=None, is_autonomous=AUTONOMOUS_MODE):
    print("=== Starting GenAI News Agent ===")
    cfg = get_settings()
    platforms = selected_platforms if selected_platforms else ["Facebook", "LinkedIn"]
    cfg.validate_for_runtime(is_autonomous=is_autonomous, platforms=platforms)

    # 0. Retry any failed/pending channel deliveries from a prior partial run without duplicating succeeded channels
    if is_autonomous:
        pending_deliveries = get_pending_deliveries(selected_platforms=platforms)
        if pending_deliveries:
            _retry_pending_deliveries(pending_deliveries, cfg)
            return
    
    # 1. Fetch
    print("\n[Stage 1] Fetching recent AI news feeds...")
    articles = fetch_latest_news(hours_ago=72)
    print(f"Found {len(articles)} total articles across all feeds.")
    
    # 2. Curate
    print("\n[Stage 2] Curating top Generative AI developments...")
    curated = curate_articles(articles)
    
    if not curated:
        print("No highly relevant GenAI articles found today matching our standards.")
        return
        
    # --- NEW: Generate Global Image & Carousel Deck ---
    print("\n[Stage 3] Generating universal news image & 3-slide Carousel Deck...")
    image_path = None
    clean_bg_path = None
    carousel_paths = []
    
    # We ask Gemini to generate metadata based purely on the raw curated news facts
    news_summary = ""
    for idx, article in enumerate(curated):
        news_summary += f"{idx+1}. {article['title']}: {article['summary']}\n"
        
    metadata = generate_image_metadata(news_summary)
    
    if metadata and "image_prompt" in metadata and "headline" in metadata:
        if cfg.visual_engine == "animated":
            from visuals import generate_visual_from_metadata

            visual = generate_visual_from_metadata(
                metadata, "drafts", stem="news_visual", use_agentic=cfg.agentic_visuals
            )
            print(f"[Visuals] Tier used: {visual.tier} | notes: {visual.notes}")
            image_path = str(visual.png) if visual.png else None
            if visual.mp4:
                print(f"✅ Animated assets ready: {visual.gif} | {visual.mp4}")
        else:
            clean_bg_path = "drafts/news_bg_clean.png"
            image_path = create_news_image(
                image_prompt=metadata["image_prompt"],
                headline=metadata["headline"],
                output_path="drafts/news_image_universal.png",
                clean_bg_output_path=clean_bg_path,
            )
        
        # Legacy 3-slide carousel is opt-in (GENERATE_CAROUSEL=true) and skipped in animated mode
        if cfg.generate_carousel and cfg.visual_engine != "animated":
            carousel_paths = create_carousel_deck(metadata, output_dir="drafts")
            print(f"✅ Generated Carousel Deck: {len(carousel_paths)} slides ready in drafts/")
        
        if image_path:
            image_path = os.path.abspath(image_path)
            
            # --- NEW: Generate Video ---
            # Temporarily paused so we can focus on getting the image-based agent flawlessly posting!
            # To re-enable, add GENERATE_VIDEO=True to your .env file
            if cfg.generate_video:
                print("\n[Stage 3.5] Generating Short-Form Video...")
                video_script = draft_video_script(curated)
                if video_script:
                    print(f"[Video Script] {video_script}")
                    audio_path, subs_path = generate_audio(video_script, output_path="drafts/voiceover.mp3", subs_path="drafts/subs.ass")
                    video_path = compile_video(image_path, audio_path, subs_path, output_path="drafts/final_video.mp4")
                    if video_path:
                        print(f"✅ Video Asset Ready: {video_path}")
                else:
                    print("Failed to draft video script.")
            else:
                print("\n[Stage 3.5] Video generation is paused (GENERATE_VIDEO=False). Skipping to posting...")
        else:
            print("\n❌ CRITICAL ERROR: Image generation via pollinations.ai failed (create_news_image returned None).")
            print("Aborting the entire process to prevent sending incomplete payloads to Make.com.")
            sys.exit(1)
                
    else:
        print("\n❌ CRITICAL ERROR: Failed to generate universal image metadata from Gemini. Aborting to prevent Make.com errors (scenario requires image).")
        sys.exit(1)
    
    # --- Stage 3.8: Unified Web Hub Brief (prepared BEFORE social so posts link directly to genai-pro.com) ---
    print("\n[Stage 3.8] Drafting full web brief for genai-pro.com...")
    web_article = draft_web_article(curated)
    if is_autonomous and web_article.get("is_tier3_fallback") and not cfg.allow_tier3_web_publish:
        print(
            "\n⚠️ [Quality Gate] All cloud LLMs failed structured web brief generation (Tier-3 stub). "
            "Skipping autonomous publish this cycle to protect genai-pro.com editorial quality "
            "(set ALLOW_TIER3_WEB_PUBLISH=true to override)."
        )
        return

    feed_entry = build_feed_entry(web_article, curated)
    web_media_source = clean_bg_path if (clean_bg_path and os.path.exists(clean_bg_path)) else image_path
    web_media = fetch_pexels_photo(web_article.get("image_query") or web_article.get("title", ""))
    web_article_url = f"https://www.genai-pro.com/articles/{feed_entry['slug']}"

    if not is_autonomous:
        if web_media:
            feed_entry["media"] = web_media
        os.makedirs("drafts", exist_ok=True)
        draft_feed_path = publish_to_web_feed(feed_entry, feed_path="drafts/published_feed_draft.json")
        print(f"🛡️ Saved draft web brief '{feed_entry['slug']}' to {draft_feed_path}")

    web_feed_persisted = False
    failed_platforms: list[str] = []

    def _persist_live_web_feed_once() -> None:
        nonlocal web_feed_persisted, web_media
        if web_feed_persisted:
            return
        if not web_media and web_media_source:
            web_media = save_web_media(web_media_source, feed_entry["slug"], alt=feed_entry["title"])
        if web_media:
            feed_entry["media"] = web_media
        feed_path = publish_to_web_feed(feed_entry)
        web_feed_persisted = True
        print(f"✅ Published web brief '{feed_entry['slug']}' to {feed_path}")

    if is_autonomous:
        record_brief_delivery(
            feed_entry["slug"],
            platforms=platforms,
            curated=curated,
            web_article_url=web_article_url,
            image_path=image_path,
            metadata=metadata,
        )

    # --- Platform Posting Loop ---
    for platform in platforms:
        if not is_gemini_disabled():
            print("\n[Stage 4] Pausing for 15 seconds to respect Gemini Free Tier rate limits...")
            time.sleep(15)
        else:
            print("\n[Stage 4] Gemini bypassed this run — pausing 3s to respect Tier-2 rate limits...")
            time.sleep(3)
        
        print(f"\n[Stage 4] Drafting {platform} post text...")
        post_content = draft_social_post(platform, curated, web_article_url=web_article_url)
        
        # Check if generation actually succeeded
        if not post_content or "Error generation failed" in post_content:
            print(f"\n❌ CRITICAL ERROR: Post preparation failed for {platform} (LLM drafting issue).")
            print(f"Skipping {platform} to prevent sending incomplete payloads to Make.com. Reason: {post_content}")
            if is_autonomous:
                update_delivery_status(feed_entry["slug"], platform, "failed", error="LLM drafting failed")
            failed_platforms.append(platform)
            continue
        
        # 5. Publish / Draft Mode
        if is_autonomous:
            print(f"\n[Stage 5] 🚀 AUTONOMOUS MODE: Pushing to Make.com Webhook for {platform}...")
            
            # Use the unified Make.com Webhook Bridge
            success = post_to_make(platform=platform, text=post_content, image_path=image_path)
            
            if success:
                print(f"Post payload successfully handed off to Make.com for {platform} (webhook_accepted)!")
                _persist_live_web_feed_once()
                update_delivery_status(feed_entry["slug"], platform, "webhook_accepted")
                for article in curated:
                    mark_as_published(article["link"], platform.lower(), delivery_state="webhook_accepted")
            else:
                print(f"\n❌ CRITICAL ERROR: Make.com Webhook failed to process or upload image for {platform}.")
                update_delivery_status(feed_entry["slug"], platform, "failed", error="Make.com webhook failed")
                failed_platforms.append(platform)
                
        else:
            print(f"\n[Stage 5] 🛡️ APPROVAL MODE: Saving draft locally for {platform}...")
            os.makedirs('drafts', exist_ok=True)
            draft_path = f"drafts/post_draft_{platform.lower()}.txt"
            with open(draft_path, "w", encoding="utf-8") as f:
                f.write(post_content)
                
            print(f"\n[Draft Created] Your proposed {platform} post was written to: {draft_path}")
            if image_path:
                print(f"[Image Attached] Universal visual asset: {image_path}")
                
            print(f"\n--- {platform.upper()} DRAFT PREVIEW ---\n")
            print(post_content)
            print("\n---------------------\n")
            print(f"If you approve this, you can manually copy/paste it to {platform}!")

    if failed_platforms:
        print(f"\n❌ Pipeline finished with platform failures: {', '.join(failed_platforms)}")
        sys.exit(1)
    
    print("\nTo allow me to post automatically next time, set AUTONOMOUS_MODE=True in your .env file.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="GenAI Pro Agent")
    parser.add_argument("--platform", type=str, choices=["facebook", "linkedin", "instagram", "x", "all"], default="all", help="Platform to post to")
    parser.add_argument("--draft", type=str, choices=["true", "false"], help="Run in draft mode (True) or autonomous mode (False)")
    args = parser.parse_args()
    
    # Parse platforms
    selected_platforms = ["Facebook", "LinkedIn"]
    if args.platform.lower() == "facebook":
        selected_platforms = ["Facebook"]
    elif args.platform.lower() == "linkedin":
        selected_platforms = ["LinkedIn"]
    elif args.platform.lower() == "instagram":
        selected_platforms = ["Instagram"]
    elif args.platform.lower() == "x":
        selected_platforms = ["X"]
        
    # Parse autonomous mode
    is_autonomous = AUTONOMOUS_MODE
    if args.draft:
        if args.draft.lower() == "true":
            is_autonomous = False
        elif args.draft.lower() == "false":
            is_autonomous = True
            
    main(selected_platforms, is_autonomous)
