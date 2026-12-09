"""Daily Reel automation orchestrator: topic selection, media prep, QC, render, and upload."""

from __future__ import annotations

import argparse
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from config import CONFIG_DIR, OUTPUT_DIR, STATE_DIR, load_env, load_json, probe_media, sanitize_err, save_json
from check_slot import is_slot_done_today
from generate_bengaluru_story import create_bengaluru_episode
from generate_broll import generate_broll_clip
from generate_tts import generate_voiceover_and_timing
from qa_reel import validate_reel
from render_reel import render_full_reel, render_qc_sheet
from upload_instagram import upload_instagram_reel
from upload_youtube import upload_youtube_short

TOPICS_PATH = CONFIG_DIR / "topics_queue.json"
HISTORY_PATH = STATE_DIR / "published_history.json"


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:50]


def pick_next_topic(create_dir: bool = True) -> dict[str, Any]:
    """Select the next unused topic from config/topics_queue.json without repeating history."""
    queue_data = load_json(TOPICS_PATH, default={"topics": []})
    history_data = load_json(HISTORY_PATH, default={"published": []})
    used_slugs = {item.get("slug") for item in history_data.get("published", [])}

    topics = queue_data.get("topics", [])
    remaining = [t for t in topics if t.get("slug") not in used_slugs]
    if not remaining:
        raise RuntimeError(
            "All topics in config/topics_queue.json have been used! Add fresh topics before running."
        )

    topic = dict(remaining[0])
    today = datetime.now().strftime("%Y-%m-%d")
    ep_slug = _slugify(topic["slug"])
    ep_dir = OUTPUT_DIR / f"{today}_{ep_slug}"
    if create_dir:
        ep_dir.mkdir(parents=True, exist_ok=True)
        save_json(ep_dir / "topic.json", topic)

    return {
        "topic": topic,
        "episode_dir": str(ep_dir),
        "remaining_after_today": len(remaining) - 1,
    }


def prepare_episode(
    episode_dir: Path,
    tts_provider: str = "auto",
    with_broll: bool = True,
) -> dict[str, Any]:
    """Run TTS + timing alignment, optional Gemini Omni B-roll, and render qc.png."""
    load_env()
    story_path = episode_dir / "story.json"
    if not story_path.exists():
        raise FileNotFoundError(f"story.json not found in {episode_dir}")

    tts_res = generate_voiceover_and_timing(story_path, episode_dir, provider=tts_provider)

    story = load_json(story_path)
    timing_data = load_json(episode_dir / "timing.json")
    aligned = timing_data[0]
    broll_results: list[dict[str, Any]] = []

    if with_broll:
        changed = False
        for idx, beat in enumerate(story.get("beats", [])):
            prompt = beat.get("broll_prompt")
            if not prompt:
                continue
            rel_out = beat.get("broll_video") or f"broll/beat_{idx + 1}.mp4"
            out_mp4 = episode_dir / rel_out
            if not out_mp4.exists():
                seg_dur = max(3, min(15, int(round(aligned[idx]["t1"] - aligned[idx]["t0"]))))
                b_res = generate_broll_clip(prompt, out_mp4, duration_sec=seg_dur, resolution="1080p")
                broll_results.append({"beat": idx + 1, **b_res})
                if b_res.get("status") == "ok":
                    beat["broll_video"] = rel_out
                    changed = True
            else:
                beat["broll_video"] = rel_out
                broll_results.append({"beat": idx + 1, "status": "cached", "path": str(out_mp4)})
        if changed:
            save_json(story_path, story)

    qc_path = render_qc_sheet(episode_dir, story_path, episode_dir / "timing.json")
    return {"tts": tts_res, "broll": broll_results, "qc_png": str(qc_path)}


def build_and_publish(
    episode_dir: Path,
    skip_upload: bool = False,
    youtube_only: bool = False,
    instagram_only: bool = False,
    force_render: bool = False,
) -> dict[str, Any]:
    """Render full 1080x1920 MP4, validate with ffprobe, upload, and log history."""
    load_env()
    story_path = episode_dir / "story.json"
    timing_path = episode_dir / "timing.json"
    voice_mp3 = episode_dir / "voice.mp3"
    reel_mp4 = episode_dir / "reel.mp4"

    if force_render or not reel_mp4.exists():
        render_res = render_full_reel(episode_dir, story_path, timing_path, voice_mp3)
        metrics = render_res["metrics"]
    else:
        metrics = probe_media(reel_mp4)

    if metrics["width"] != 1080 or metrics["height"] != 1920:
        raise RuntimeError(f"Invalid reel resolution {metrics['width']}x{metrics['height']}; expected 1080x1920")
    if metrics["duration"] > 59.5 or not metrics["has_audio"]:
        raise RuntimeError(f"Invalid reel metrics for Shorts/Reels: {metrics}")

    qa_report = validate_reel(episode_dir, strict=True)
    results: dict[str, Any] = {"metrics": metrics, "qa": qa_report, "uploads": {}}
    if skip_upload:
        return results

    yt_enabled = os.environ.get("ENABLE_YOUTUBE", "true").strip().lower() in ("1", "true", "yes")
    ig_enabled = os.environ.get("ENABLE_INSTAGRAM", "true").strip().lower() in ("1", "true", "yes")

    if not instagram_only and yt_enabled:
        try:
            results["uploads"]["youtube"] = upload_youtube_short(episode_dir, interactive=False)
        except Exception as e:
            results["uploads"]["youtube"] = {"status": "failed", "error": sanitize_err(e)}
    elif not instagram_only and not yt_enabled:
        results["uploads"]["youtube"] = {"status": "skipped", "reason": "ENABLE_YOUTUBE=false"}

    if not youtube_only and ig_enabled:
        try:
            results["uploads"]["instagram"] = upload_instagram_reel(episode_dir)
        except Exception as e:
            results["uploads"]["instagram"] = {"status": "failed", "error": sanitize_err(e)}
    elif not youtube_only and not ig_enabled:
        results["uploads"]["instagram"] = {"status": "skipped", "reason": "ENABLE_INSTAGRAM=false"}

    yt_ok = results["uploads"].get("youtube", {}).get("status") == "uploaded"
    ig_ok = results["uploads"].get("instagram", {}).get("status") == "uploaded"

    story = load_json(story_path)
    history = load_json(HISTORY_PATH, default={"published": []})
    slug = story.get("slug")
    if yt_ok or ig_ok:
        existing_idx = next((i for i, it in enumerate(history["published"]) if it.get("slug") == slug), None)
        existing_entry = history["published"][existing_idx] if existing_idx is not None else {}
        yt_entry = results["uploads"].get("youtube")
        ig_entry = results["uploads"].get("instagram")
        if yt_entry is None and existing_entry.get("youtube"):
            yt_entry = existing_entry["youtube"]
        if ig_entry is None and existing_entry.get("instagram"):
            ig_entry = existing_entry["instagram"]
        entry = {
            "slug": slug,
            "title": story.get("title"),
            "news_headline": story.get("news_headline"),
            "news_source": story.get("news_source"),
            "episode_dir": str(existing_entry.get("episode_dir") or episode_dir),
            "published_at": datetime.now().isoformat(),
            "director_style": story.get("director_style"),
            "map_style": story.get("map_style"),
            "palette_id": story.get("palette_id"),
            "cast_preset": story.get("cast_preset"),
            "media_urls": (story.get("media_urls") or [])[:4],
            "youtube": yt_entry,
            "instagram": ig_entry,
        }
        if existing_idx is not None:
            history["published"][existing_idx] = entry
        else:
            history["published"].append(entry)
        save_json(HISTORY_PATH, history)

    if (not instagram_only and yt_enabled and not yt_ok) or (not youtube_only and ig_enabled and not ig_ok):
        raise RuntimeError(f"One or more enabled uploads failed: {results['uploads']}")

    return results


def _slot_already_published_today(slot: str) -> bool:
    return is_slot_done_today(slot, HISTORY_PATH)


def run_bengaluru_pipeline(
    slot: str = "morning",
    skip_upload: bool = False,
    tts_provider: str = "auto",
    skip_if_slot_done: bool = False,
) -> dict[str, Any]:
    """Full end-to-end cloud run: Bengaluru news -> AI story -> TTS -> QC -> MP4 -> Instagram/YouTube."""
    if skip_if_slot_done and _slot_already_published_today(slot):
        return {"status": "skipped", "reason": f"Slot {slot} already published today"}
    created = create_bengaluru_episode(slot=slot)
    ep_dir = Path(created["episode_dir"])
    prep = prepare_episode(ep_dir, tts_provider=tts_provider, with_broll=False)
    pub = build_and_publish(ep_dir, skip_upload=skip_upload, force_render=True)
    return {"created": created, "prepare": prep, "publish": pub}


def main() -> None:
    parser = argparse.ArgumentParser(description="Daily Reel Automation CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_next = sub.add_parser("next-topic", help="Pick next unused topic and initialize output directory")
    p_next.add_argument("--no-mkdir", action="store_true")

    p_prep = sub.add_parser("prepare", help="Run TTS, alignment, optional B-roll, and QC sheet")
    p_prep.add_argument("episode_dir", type=Path)
    p_prep.add_argument("--tts-provider", choices=["auto", "gemini", "edge"], default="auto")
    p_prep.add_argument("--no-broll", action="store_true")

    p_pub = sub.add_parser("publish", help="Render final MP4, validate, and upload to YouTube/Instagram")
    p_pub.add_argument("episode_dir", type=Path)
    p_pub.add_argument("--skip-upload", action="store_true")
    p_pub.add_argument("--youtube-only", action="store_true")
    p_pub.add_argument("--instagram-only", action="store_true")
    p_pub.add_argument("--force-render", action="store_true")

    p_blr = sub.add_parser("run-bengaluru", help="Full Bengaluru news & environment pipeline end-to-end")
    p_blr.add_argument("--slot", choices=["morning", "noon", "evening"], default="morning")
    p_blr.add_argument("--skip-upload", action="store_true")
    p_blr.add_argument("--skip-if-slot-done", action="store_true")
    p_blr.add_argument("--tts-provider", choices=["auto", "gemini", "edge"], default="auto")

    args = parser.parse_args()
    if args.cmd == "next-topic":
        print(pick_next_topic(create_dir=not args.no_mkdir))
    elif args.cmd == "prepare":
        print(prepare_episode(args.episode_dir, tts_provider=args.tts_provider, with_broll=not args.no_broll))
    elif args.cmd == "publish":
        res = build_and_publish(
            args.episode_dir,
            skip_upload=args.skip_upload,
            youtube_only=args.youtube_only,
            instagram_only=args.instagram_only,
            force_render=args.force_render,
        )
        print(res)
    elif args.cmd == "run-bengaluru":
        res = run_bengaluru_pipeline(
            slot=args.slot,
            skip_upload=args.skip_upload,
            tts_provider=args.tts_provider,
            skip_if_slot_done=args.skip_if_slot_done,
        )
        print(res)


if __name__ == "__main__":
    main()
