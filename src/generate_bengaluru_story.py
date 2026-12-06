"""Fetch live Bengaluru current/environment news and synthesize a 9:16 GrowKaz story.json via Gemini."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

from config import OUTPUT_DIR, STATE_DIR, load_env, load_json, sanitize_err, save_json

HISTORY_PATH = STATE_DIR / "published_history.json"

RSS_QUERIES = {
    "env": "Bengaluru (environment OR lake OR tree OR park OR weather OR rainfall OR AQI OR green OR water OR solar) when:2d",
    "civic": "Bengaluru (Namma Metro OR civic OR BBMP OR traffic OR park OR green OR electric OR infrastructure) when:2d",
}

VALID_BGS = {
    "bengaluru_park",
    "bengaluru_lake",
    "bengaluru_metro",
    "street",
    "office",
    "roof",
    "plain",
    "silhouette",
    "apt",
}
VALID_MOODS = {"dusk", "night", "day", "gold"}
VALID_POSES = {"idle", "hips", "cross", "point", "shrug", "think", "wave", "up", "sad", "hold", "present"}
VALID_EXPRS = {"neutral", "happy", "worried", "angry", "sly", "think", "sad", "shock"}
VALID_ICONS = {
    "tree",
    "leaf",
    "drop",
    "metro",
    "money",
    "house",
    "heart",
    "shield",
    "clock",
    "trophy",
    "warning",
    "gear",
    "book",
    "question",
}

TEXT_MODEL_CHAIN = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-4-hydrogen",
    "gemini-3.5-flash",
]


def _clean_headline(raw_title: str) -> tuple[str, str]:
    """Strip trailing '- Source Name' from Google News RSS titles."""
    t = html.unescape(re.sub(r"\s+", " ", raw_title or "").strip())
    if " - " in t:
        head, source = t.rsplit(" - ", 1)
        return head.strip(), source.strip()
    return t, "News"


def _clean_desc(raw_desc: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", html.unescape(raw_desc or ""))
    return re.sub(r"\s+", " ", txt).strip()[:400]


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:52]


def _token_set(text: str) -> set[str]:
    stop = {"bengaluru", "bangalore", "the", "and", "for", "with", "from", "that", "this", "into", "over", "near", "amid"}
    words = set(re.findall(r"[a-z0-9]{3,}", text.lower()))
    return words - stop


def _is_duplicate_news(title: str, slug: str, history_items: list[dict[str, Any]]) -> bool:
    cand_tokens = _token_set(title)
    for item in history_items:
        if item.get("slug") == slug:
            return True
        old_title = item.get("news_headline") or item.get("title") or ""
        old_tokens = _token_set(old_title)
        if cand_tokens and old_tokens:
            overlap = len(cand_tokens & old_tokens) / max(1, min(len(cand_tokens), len(old_tokens)))
            if overlap >= 0.45:
                return True
    return False


def fetch_bengaluru_news(slot: str = "morning") -> list[dict[str, str]]:
    """Fetch fresh Bengaluru news items from Google News RSS prioritizing environment/civic updates."""
    order = ["env", "civic"] if slot == "morning" else ["civic", "env"]
    seen_titles: set[str] = set()
    items: list[dict[str, str]] = []

    for cat in order:
        q = urllib.parse.quote(RSS_QUERIES[cat])
        url = f"https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en"
        try:
            resp = requests.get(url, timeout=15)
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
        except Exception:
            continue

        for node in root.findall(".//item")[:10]:
            headline, source = _clean_headline(node.findtext("title", ""))
            if not headline or headline.lower() in seen_titles:
                continue
            seen_titles.add(headline.lower())
            items.append(
                {
                    "category": cat,
                    "headline": headline,
                    "source": source,
                    "summary": _clean_desc(node.findtext("description", "")),
                    "pub_date": (node.findtext("pubDate") or "").strip(),
                    "link": (node.findtext("link") or "").strip(),
                    "slug": _slugify(headline),
                }
            )
    return items


def pick_fresh_bengaluru_news(slot: str = "morning") -> dict[str, str]:
    """Select the freshest unused Bengaluru news story against state/published_history.json."""
    history = load_json(HISTORY_PATH, default={"published": []}).get("published", [])
    candidates = fetch_bengaluru_news(slot=slot)
    for item in candidates:
        if not _is_duplicate_news(item["headline"], item["slug"], history):
            return item
    if candidates:
        # Append date+slot to slug if all headlines are repeats on a quiet day
        fallback = dict(candidates[0])
        fallback["slug"] = f"{fallback['slug'][:38]}-{datetime.now().strftime('%m%d')}-{slot}"
        return fallback
    raise RuntimeError("Could not fetch any Bengaluru news items from RSS.")


def _extract_json_block(text: str) -> dict[str, Any]:
    raw = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, flags=re.S)
    if m:
        raw = m.group(1)
    else:
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end != -1 and end > start:
            raw = raw[start : end + 1]
    return json.loads(raw)


def _call_gemini_for_story(news_item: dict[str, str], slot: str) -> dict[str, Any] | None:
    """Ask Gemini text model chain to turn the verified Bengaluru headline into a 5-beat story.json."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None

    today_label = datetime.now().strftime("%b %d, %Y")
    prompt = f"""You are a viral short-form storyteller creating a 9:16 animated cutout Reel for @usefullstoriess about today's real Bengaluru news & environment update.

VERIFIED NEWS ITEM ({today_label}):
- Headline: {news_item['headline']}
- Source: {news_item['source']}
- Context: {news_item['summary']}
- Category: {news_item['category']}
- Daily Slot: {slot}

CRITICAL ACCURACY RULE:
- Base EVERY fact strictly on the headline/context above. Do NOT invent unverified numbers, dates, or statistics.
- Keep narration crisp, engaging, and conversational (5 beats total, 10 to 16 words per beat, ~35 to 45 seconds total).
- Connect the news to everyday life or Bengaluru's environment/future ("What does this mean for Namma Bengaluru?").

VISUAL SCHEMA (STRICTLY JSON ONLY):
Return a single JSON object with keys:
- "title": short reel title
- "youtube_title": "<title> | Bengaluru Update #Shorts" (<=95 chars)
- "caption": Viral Instagram Reels caption (use normal digits like 2023-24, NEVER spell out years/numbers in words) with:
  Line 1: scroll-stopping hook + 1-2 emojis
  Line 2: 1-2 short sentences explaining the Bengaluru update & why it matters for the city/environment
  Line 3: engaging comment-question CTA
  Line 4: 14 hashtags mixing #Bengaluru #NammaBengaluru #BengaluruNews #Environment #Bangalore #ReelsIndia #DidYouKnow etc. (DO NOT include #shorts in Instagram caption)
- "tags": list of 6 lowercase tag strings
- "cast": dict of 2 original characters using ONLY valid engine keys:
  skin in ["a","b","c","d","e"], hair in ["short","bun","slick","bald","curly","long"], hex strings for hair_col/shirt/jacket/pants/shoes/bandana, optional booleans stubble/mustache/female/patched.
- "beats": array of EXACTLY 5 objects, each with:
  - "narration": string (10-16 words, spoken-friendly for TTS ONLY — avoid abbreviations like Rs./govt.; write "rupees", "crore", or "government")
  - "bg": one of ["bengaluru_park", "bengaluru_lake", "bengaluru_metro", "street", "office", "roof", "plain", "silhouette"]
  - "mood": one of ["dusk", "night", "day", "gold"]
  - "chars": 0 or 1 character dict [{{"name": "<cast_key>", "x": 540, "scale": 1.48, "pose": "<pose>", "expr": "<expr>", "sil": false}}] (poses: idle/hips/cross/point/shrug/think/wave/present; expr: neutral/happy/worried/angry/sly/think/sad/shock; beat 1 can use sil=true on silhouette bg; beat 4 can use plain bg with chars=[])
  - "overlays": 1 or 2 clean non-overlapping overlays kept in UPPER ZONE (x between 280..760, y between 300..620 when a character is present; or y 500..950 on plain bg):
    Allowed overlay types:
    - {{"type": "tag", "t0": 0.25, "x": 540, "y": 350, "title": "SHORT TITLE", "sub": "Bengaluru • {today_label}"}}
    - {{"type": "bigword", "t0": 0.6, "x": 540, "y": 510, "text": "3-5 WORD HOOK", "size": 58, "color": "#ffd86b"}}
    - {{"type": "stamp", "t0": 1.2, "x": 540, "y": 460, "text": "SHORT STAMP", "rot": -0.05}}
    - {{"type": "caption", "t0": 0.25, "x": 540, "y": 390, "text": "Short clear takeaway line"}}
    - {{"type": "icon", "t0": 0.25, "x": 540, "y": 540, "kind": "tree|drop|metro|heart|warning|shield|clock|money", "scale": 1.5}}
    - {{"type": "qlist", "t0": 0.2, "x": 540, "y": 470, "title": "WHY IT MATTERS", "paper": true, "items": [{{"t": 0.4, "text": "Short bullet 1", "mark": "check"}}, {{"t": 1.3, "text": "Short bullet 2", "mark": "q"}}]}}
    - {{"type": "speech", "char": "<cast_key>", "t0": 0.25, "dx": 0, "dy": -190, "text": "Short quote line"}}
"""

    for model in TEXT_MODEL_CHAIN:
        try:
            resp = requests.post(
                "https://generativelanguage.googleapis.com/v1beta/interactions",
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json={"model": model, "input": prompt, "store": False},
                timeout=28,
            )
            if not resp.ok:
                print(f"[StoryGen] {model} HTTP {resp.status_code}; trying next...", flush=True)
                continue
            data = resp.json()
            texts = []
            for step in data.get("steps", []):
                if step.get("type") == "model_output":
                    for part in step.get("content", []):
                        if part.get("type") == "text":
                            texts.append(part.get("text", ""))
            raw_text = "\n".join(texts).strip() or data.get("output_text", "")
            parsed = _extract_json_block(raw_text)
            if isinstance(parsed, dict) and len(parsed.get("beats", [])) >= 4:
                print(f"[StoryGen] Generated story via {model}", flush=True)
                return parsed
        except Exception as e:
            print(f"[StoryGen] {model} failed ({sanitize_err(e)}); trying next...", flush=True)
    return None


def _fallback_story(news_item: dict[str, str]) -> dict[str, Any]:
    """Deterministic factual Bengaluru news story if all Gemini text endpoints are unavailable."""
    headline = news_item["headline"]
    is_metro = "metro" in headline.lower() or "traffic" in headline.lower()
    is_lake = "lake" in headline.lower() or "water" in headline.lower() or "rain" in headline.lower()
    bg_main = "bengaluru_metro" if is_metro else ("bengaluru_lake" if is_lake else "bengaluru_park")
    icon_main = "metro" if is_metro else ("drop" if is_lake else "tree")
    today_label = datetime.now().strftime("%b %d")

    return {
        "title": headline[:80],
        "youtube_title": f"{headline[:72]} | Bengaluru #Shorts",
        "caption": (
            f"Big Bengaluru update just dropped! 🚨🌿\n\n"
            f"{headline}. Decisions like this shape Bengaluru's greenery, commute, and everyday environment.\n\n"
            f"Good move for Namma Bengaluru or needs better execution? Drop your thoughts below! 👇💬\n\n"
            f"#Bengaluru #NammaBengaluru #BengaluruNews #Environment #Bangalore #BengaluruUpdates "
            f"#SaveBengaluru #GreenBengaluru #UrbanIndia #DailyNews #ReelsIndia #ExplorePage #DidYouKnow #CityLife"
        ),
        "tags": ["bengaluru", "nammabengaluru", "environment", "bengalurunews", "bangalore"],
        "cast": {
            "ananya": {
                "skin": "b",
                "hair": "bun",
                "hair_col": "#231915",
                "shirt": "#f0e8d8",
                "jacket": "#3d7a5a",
                "pants": "#2e3240",
                "shoes": "#221c1a",
                "female": True,
            }
        },
        "beats": [
            {
                "narration": f"Here is a big update shaping Bengaluru right now: {headline}.",
                "bg": "silhouette",
                "mood": "gold",
                "chars": [{"name": "ananya", "x": 540, "scale": 1.5, "pose": "hips", "sil": True}],
                "overlays": [
                    {"type": "tag", "t0": 0.25, "x": 540, "y": 350, "title": "BENGALURU UPDATE", "sub": today_label},
                    {"type": "bigword", "t0": 0.8, "x": 540, "y": 510, "text": "NAMMA BENGALURU", "size": 58, "color": "#ffd86b"},
                ],
            },
            {
                "narration": f"Reported today by {news_item['source']}, this move directly impacts our city's environment and daily life.",
                "bg": bg_main,
                "mood": "day",
                "chars": [{"name": "ananya", "x": 520, "scale": 1.48, "pose": "present", "expr": "happy", "talk": [[0.2, 3.0]]}],
                "overlays": [
                    {"type": "tag", "t0": 0.3, "x": 360, "y": 380, "title": "ANANYA", "sub": "Bengaluru local"},
                    {"type": "icon", "t0": 0.7, "x": 740, "y": 410, "kind": icon_main, "scale": 1.25},
                ],
            },
            {
                "narration": "With rapid growth across Bengaluru, protecting green cover, clean air, and smooth travel matters more than ever.",
                "bg": "bengaluru_park",
                "mood": "dusk",
                "chars": [{"name": "ananya", "x": 740, "scale": 1.38, "pose": "think", "expr": "think", "flip": True}],
                "overlays": [
                    {
                        "type": "qlist",
                        "t0": 0.2,
                        "x": 450,
                        "y": 480,
                        "title": "CITY IMPACT",
                        "paper": True,
                        "items": [
                            {"t": 0.4, "text": "Greener urban spaces", "mark": "check"},
                            {"t": 1.3, "text": "Cleaner city air & lakes", "mark": "check"},
                            {"t": 2.2, "text": "Long-term execution?", "mark": "q"},
                        ],
                    }
                ],
            },
            {
                "narration": "Every tree, lake, and public transit upgrade decides how livable Bengaluru stays for the next decade.",
                "bg": "plain",
                "bg_args": {"a": "204a38", "b": "0d1b18"},
                "chars": [],
                "overlays": [
                    {"type": "icon", "t0": 0.2, "x": 540, "y": 540, "kind": icon_main, "scale": 1.7},
                    {"type": "bigword", "t0": 0.9, "x": 540, "y": 860, "text": "PROTECT OUR CITY", "size": 62, "color": "#ffd86b"},
                ],
            },
            {
                "narration": "What do you think Bengaluru needs most right now? Tell us in the comments below.",
                "bg": "bengaluru_lake",
                "mood": "dusk",
                "chars": [{"name": "ananya", "x": 540, "scale": 1.48, "pose": "wave", "expr": "happy"}],
                "overlays": [
                    {"type": "caption", "t0": 0.25, "x": 540, "y": 380, "text": "What does Bengaluru need next?"},
                    {"type": "stamp", "t0": 1.4, "x": 540, "y": 540, "text": "COMMENT BELOW", "rot": -0.04},
                ],
            },
        ],
    }


def _sanitize_story(raw: dict[str, Any], news_item: dict[str, str]) -> dict[str, Any]:
    """Validate and clamp all AI-generated story fields so rendering never fails or overlaps."""
    story = dict(raw)
    story["slug"] = news_item["slug"]
    story["news_headline"] = news_item["headline"]
    story["news_source"] = news_item["source"]
    story["news_url"] = news_item.get("link", "")
    story["news_category"] = news_item.get("category", "env")
    story.setdefault("title", news_item["headline"][:90])
    story.setdefault("youtube_title", f"{news_item['headline'][:72]} | Bengaluru #Shorts")

    # Sanitize cast
    raw_cast = story.get("cast") or {}
    clean_cast: dict[str, dict[str, Any]] = {}
    for cname, spec in list(raw_cast.items())[:4]:
        if not isinstance(spec, dict):
            continue
        clean_cast[str(cname)] = {
            "skin": spec.get("skin") if spec.get("skin") in ("a", "b", "c", "d", "e") else "b",
            "hair": spec.get("hair") if spec.get("hair") in ("short", "bun", "slick", "bald", "curly", "long") else "short",
            "hair_col": spec.get("hair_col", "#231915"),
            "shirt": spec.get("shirt", "#f0e8d8"),
            "jacket": spec.get("jacket", "#3d7a5a"),
            "pants": spec.get("pants", "#2e3240"),
            "shoes": spec.get("shoes", "#221c1a"),
            **({"bandana": spec["bandana"]} if isinstance(spec.get("bandana"), str) else {}),
            **({"female": True} if spec.get("female") else {}),
            **({"stubble": True} if spec.get("stubble") else {}),
            **({"mustache": True} if spec.get("mustache") else {}),
            **({"patched": True} if spec.get("patched") else {}),
        }
    if not clean_cast:
        clean_cast = _fallback_story(news_item)["cast"]
    story["cast"] = clean_cast
    default_char = next(iter(clean_cast))

    clean_beats = []
    for idx, b in enumerate(story.get("beats", [])[:6]):
        if not isinstance(b, dict) or not str(b.get("narration", "")).strip():
            continue
        bg = b.get("bg") if b.get("bg") in VALID_BGS else "bengaluru_park"
        mood = b.get("mood") if b.get("mood") in VALID_MOODS else "dusk"
        chars = []
        for ch in (b.get("chars") or [])[:2]:
            if not isinstance(ch, dict):
                continue
            cname = ch.get("name") if ch.get("name") in clean_cast else default_char
            chars.append(
                {
                    "name": cname,
                    "x": max(240, min(820, float(ch.get("x", 540)))),
                    "scale": max(1.2, min(1.6, float(ch.get("scale", 1.48)))),
                    "pose": ch.get("pose") if ch.get("pose") in VALID_POSES else "idle",
                    "expr": ch.get("expr") if ch.get("expr") in VALID_EXPRS else "neutral",
                    "flip": bool(ch.get("flip", False)),
                    "sil": bool(ch.get("sil", False)),
                    "talk": [[0.2, 2.8]] if ch.get("talk") else [],
                }
            )
        has_chars = len(chars) > 0
        overlays = []
        for ov in (b.get("overlays") or [])[:2]:
            if not isinstance(ov, dict):
                continue
            otype = ov.get("type")
            max_y = 620 if has_chars else 1180
            oy = max(300, min(max_y, float(ov.get("y", 420))))
            ox = max(280, min(780, float(ov.get("x", 540))))
            clean_ov = dict(ov)
            clean_ov["x"] = ox
            clean_ov["y"] = oy
            clean_ov["t0"] = float(ov.get("t0", 0.25))
            if otype == "icon" and clean_ov.get("kind") not in VALID_ICONS:
                clean_ov["kind"] = "tree"
            if otype == "speech":
                clean_ov["char"] = clean_ov.get("char") if clean_ov.get("char") in clean_cast else default_char
                clean_ov["dy"] = min(-175, float(clean_ov.get("dy", -190)))
            overlays.append(clean_ov)

        beat_obj: dict[str, Any] = {
            "narration": str(b["narration"]).strip(),
            "bg": bg,
            "mood": mood,
            "chars": chars,
            "overlays": overlays,
        }
        if bg == "plain":
            beat_obj["bg_args"] = b.get("bg_args") or {"a": "204a38", "b": "0d1b18"}
        clean_beats.append(beat_obj)

    if len(clean_beats) < 4:
        return _fallback_story(news_item) | {
            "slug": news_item["slug"],
            "news_headline": news_item["headline"],
            "news_source": news_item["source"],
            "news_url": news_item.get("link", ""),
            "news_category": news_item.get("category", "env"),
        }
    story["beats"] = clean_beats
    return story


def create_bengaluru_episode(slot: str = "morning", out_dir: Path | None = None) -> dict[str, Any]:
    """Fetch fresh Bengaluru news, synthesize story.json, and write into episode directory."""
    load_env()
    news_item = pick_fresh_bengaluru_news(slot=slot)
    today = datetime.now().strftime("%Y-%m-%d")
    ep_dir = out_dir or (OUTPUT_DIR / f"{today}_{slot}_{news_item['slug'][:36]}")
    ep_dir.mkdir(parents=True, exist_ok=True)

    ai_story = _call_gemini_for_story(news_item, slot=slot)
    story = _sanitize_story(ai_story or _fallback_story(news_item), news_item)

    save_json(ep_dir / "topic.json", news_item)
    save_json(ep_dir / "story.json", story)
    return {
        "episode_dir": str(ep_dir),
        "news": news_item,
        "used_ai": ai_story is not None,
        "beats": len(story["beats"]),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a Bengaluru current-news & environment Reel story.json.")
    parser.add_argument("--slot", choices=["morning", "evening"], default="morning")
    parser.add_argument("--out-dir", type=Path, default=None)
    args = parser.parse_args()

    res = create_bengaluru_episode(slot=args.slot, out_dir=args.out_dir)
    print(res)


if __name__ == "__main__":
    main()
