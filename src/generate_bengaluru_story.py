"""Fetch live Bengaluru current/environment news and synthesize a 9:16 GrowKaz story.json via Gemini."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from config import OUTPUT_DIR, STATE_DIR, load_env, load_json, sanitize_err, save_json
from fetch_media import enrich_episode_media

HISTORY_PATH = STATE_DIR / "published_history.json"

RSS_QUERIES = {
    "env": "Bengaluru (environment OR lake OR tree OR park OR weather OR rainfall OR AQI OR green OR water OR solar) when:2d",
    "eco": "Bengaluru (weather OR climate OR biodiversity OR clean OR EV OR bus OR lake OR sustainability OR green) when:3d",
    "civic": "Bengaluru (Namma Metro OR civic OR BBMP OR traffic OR park OR green OR electric OR infrastructure) when:2d",
}

VALID_BGS = {
    "bengaluru_park",
    "bengaluru_lake",
    "bengaluru_metro",
    "bengaluru_vidhana",
    "bengaluru_blossom",
    "bengaluru_rain",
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
VALID_TRANSITIONS = {"whip", "iris", "wipe_up", "dip"}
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
    order_map = {
        "morning": ["env", "eco", "civic"],
        "noon": ["eco", "civic", "env"],
        "evening": ["civic", "env", "eco"],
    }
    order = order_map.get(slot, ["env", "eco", "civic"])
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
    prompt = f"""You are a viral short-form storyteller creating a 9:16 animated cutout Reel for @bengalurustoriess about today's real Bengaluru news & environment update.

VERIFIED NEWS ITEM ({today_label}):
- Headline: {news_item['headline']}
- Source: {news_item['source']}
- Context: {news_item['summary']}
- Category: {news_item['category']}
- Daily Slot: {slot}

CRITICAL ACCURACY RULE:
- Base EVERY fact strictly on the headline/context above. Do NOT invent unverified numbers, dates, or statistics. If exact numeric stats exist in the headline, showcase them with "gauge" or "counter"; otherwise use qualitative status or verified figures only.
- Keep narration crisp, engaging, and conversational (5 beats total, 10 to 16 words per beat, ~30 to 40 seconds total).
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
- "cast": dict of 2 distinct Bengaluru characters using ONLY valid engine keys:
  skin in ["a","b","c","d","e"], hair in ["short","bun","slick","bald","curly","long"], hex strings for hair_col/shirt/jacket/pants/shoes/bandana, optional booleans stubble/mustache/female/patched.
- "beats": array of EXACTLY 5 objects with HIGH VISUAL VARIETY across beats:
  - "narration": string (10-16 words, spoken-friendly for TTS ONLY — avoid abbreviations like Rs./govt.; write "rupees", "crore", or "government")
  - "bg": choose the most fitting set per beat from ["bengaluru_vidhana", "bengaluru_blossom", "bengaluru_rain", "bengaluru_park", "bengaluru_lake", "bengaluru_metro", "street", "plain", "silhouette"]
    - "mood": one of ["dusk", "night", "day", "gold"]
    - "transition": one of ["whip", "iris", "wipe_up", "dip"]
    - "zoom": [1.0, 1.14] or [1.08, 1.0] (subtle push-in or pull-back variety)
    - "chars": 0, 1, or 2 character dicts [{{"name": "<cast_key>", "x": 540, "scale": 1.48, "pose": "<pose>", "expr": "<expr>", "flip": false, "sil": false, "talk": [[0.15, 4.5]], "gestures": [[1.5, "<next_pose>"]], "expressions": [[1.5, "<next_expr>"]]}}]:
      - Keep visual variety across beats! For example:
        * Beat 1: bright instant-hook scene (t0=0.0 source_pill & tag + host waving on right x=730 scale=1.38)
        * Beat 2: Bengaluru live satellite map spotlight (chars=[], crisp top tag + animated map pin auto-attached)
        * Beat 3: 2 characters reacting together in FULL COLOR (sil=false on BOTH; left x=290, right x=790, scale=1.32) with crisp glass_card above them
        * Beat 4: "plain" dark slate bg with chars=[] and full-center visual chart (only when real numeric comparisons exist) or glass_card / gauge / qlist around y=820
        * Beat 5: outdoor Bengaluru park/blossom/lake scene with warm closing CTA wave & @bengalurustoriess follow CTA
      - Valid poses: ["idle","hips","cross","point","shrug","think","wave","up","hold","present"]
      - Valid exprs: ["neutral","happy","worried","angry","sly","think","sad","shock"]
    - "overlays": 1 or 2 clean non-overlapping overlays kept strictly in UPPER ZONE (x between 280..760, y between 340..540 when characters are present; or y 520..1080 on plain bg — put a single plain-bg overlay around y=820 so it fills the center!):
      Allowed overlay types:
      - {{"type": "source_pill", "t0": 0.0, "y": 256, "text": "{news_item['source']} · BENGALURU"}}
      - {{"type": "tag", "t0": 0.0, "x": 540, "y": 360, "title": "SHORT TITLE", "sub": "Bengaluru • {today_label}"}}
      - {{"type": "bigword", "t0": 0.35, "x": 540, "y": 500, "text": "3-5 WORD HOOK", "size": 56, "color": "#ffd86b"}}
      - {{"type": "glass_card", "t0": 0.15, "x": 540, "y": 485, "title": "KEY TAKEAWAY", "accent": "ffd86b", "lines": ["Short bullet 1", "Short bullet 2"], "source": "{news_item['source']}"}}
      - {{"type": "chart", "t0": 0.2, "x": 540, "y": 820, "title": "COMPARISON METRIC", "unit": " km", "source": "{news_item['source']}", "bars": [{{"label": "Existing", "value": 12.0}}, {{"label": "Target", "value": 24.0, "highlight": true}}]}} (ONLY use "chart" if values come strictly from verified facts above!)
      - {{"type": "stamp", "t0": 1.1, "x": 540, "y": 460, "text": "SHORT STAMP", "rot": -0.05}}
      - {{"type": "caption", "t0": 0.25, "x": 540, "y": 380, "text": "Short clear takeaway line"}}
      - {{"type": "icon", "t0": 0.25, "x": 540, "y": 500, "kind": "tree|leaf|drop|metro|heart|warning|shield|clock|money", "scale": 1.4}}
      - {{"type": "gauge", "t0": 0.25, "x": 540, "y": 820, "title": "SHORT METRIC", "value": 13.8, "max_val": 21.3, "unit": " km", "label": "Progress / Status", "palette": "good|warn"}} (ONLY use "gauge" when value > 0 from the news fact; NEVER use value=0)
      - {{"type": "qlist", "t0": 0.2, "x": 540, "y": 480, "title": "WHY IT MATTERS", "paper": true, "items": [{{"t": 0.4, "text": "Short bullet 1", "mark": "check"}}, {{"t": 1.3, "text": "Short bullet 2", "mark": "q"}}]}}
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


def _clip_words(text: str, max_len: int = 40) -> str:
    """Shorten headline/bullet on word boundaries instead of slicing mid-word."""
    clean = " ".join(str(text).split()).strip()
    if len(clean) <= max_len:
        return clean
    out: list[str] = []
    cur_len = 0
    for word in clean.split(" "):
        add = len(word) + (1 if out else 0)
        if cur_len + add > max_len - 1:
            break
        out.append(word)
        cur_len += add
    return (" ".join(out) + "...") if out else clean[: max_len - 3] + "..."


def _fallback_story(news_item: dict[str, str]) -> dict[str, Any]:
    """Deterministic factual Bengaluru news story if all Gemini text endpoints are unavailable."""
    headline = news_item["headline"]
    hl = headline.lower()
    is_metro = any(k in hl for k in ("metro", "traffic", "flyover", "rail", "commut"))
    is_rain = any(k in hl for k in ("rain", "monsoon", "flood", "weather", "shower"))
    is_lake = any(k in hl for k in ("lake", "water", "kaveri", "cauvery", "borewell"))
    is_gov = any(k in hl for k in ("govt", "government", "bbmp", "civic", "vidhana", "court", "bill", "tax"))
    if is_metro:
        bg_main, icon_main = "bengaluru_metro", "metro"
    elif is_rain:
        bg_main, icon_main = "bengaluru_rain", "drop"
    elif is_lake:
        bg_main, icon_main = "bengaluru_lake", "drop"
    elif is_gov:
        bg_main, icon_main = "bengaluru_vidhana", "shield"
    else:
        bg_main, icon_main = "bengaluru_blossom", "tree"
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
                "shoes": "#ffffff",
                "female": True,
            },
            "vikram": {
                "skin": "c",
                "hair": "curly",
                "hair_col": "#1f1814",
                "shirt": "#20639b",
                "jacket": "#e6b84c",
                "pants": "#2e3240",
                "shoes": "#ffffff",
                "stubble": True,
            },
        },
        "beats": [
            {
                "narration": f"Here is a big update shaping Bengaluru right now: {headline}.",
                "bg": bg_main,
                "mood": "dusk",
                "transition": "dip",
                "zoom": [1.0, 1.12],
                "chars": [
                    {
                        "name": "ananya",
                        "x": 730,
                        "scale": 1.38,
                        "pose": "wave",
                        "expr": "happy",
                        "talk": [[0.15, 5.5]],
                        "gestures": [[1.8, "present"]],
                    }
                ],
                "overlays": [
                    {"type": "source_pill", "t0": 0.0, "y": 256, "text": f"{news_item['source']} · BENGALURU"},
                    {"type": "tag", "t0": 0.0, "x": 540, "y": 365, "title": "BENGALURU UPDATE", "sub": today_label},
                    {"type": "bigword", "t0": 0.35, "x": 540, "y": 505, "text": "NAMMA BENGALURU", "size": 54, "color": "#ffd86b"},
                ],
            },
            {
                "narration": f"Reported today by {news_item['source']}, this development impacts citizens across neighborhoods.",
                "bg": "bengaluru_vidhana" if bg_main != "bengaluru_vidhana" else "bengaluru_park",
                "mood": "day",
                "transition": "whip",
                "zoom": [1.06, 1.0],
                "chars": [
                    {"name": "ananya", "x": 290, "scale": 1.32, "pose": "present", "expr": "happy", "talk": [[0.15, 5.0]]},
                    {"name": "vikram", "x": 790, "scale": 1.32, "pose": "think", "expr": "think", "flip": True},
                ],
                "overlays": [
                    {"type": "tag", "t0": 0.2, "x": 360, "y": 370, "title": "ANANYA", "sub": "Bengaluru local"},
                    {"type": "icon", "t0": 0.55, "x": 730, "y": 400, "kind": icon_main, "scale": 1.25},
                ],
            },
            {
                "narration": "Balancing urban growth, clean lakes, and green corridors remains key for our city's future.",
                "bg": "bengaluru_blossom",
                "mood": "dusk",
                "transition": "iris",
                "zoom": [1.0, 1.12],
                "chars": [
                    {
                        "name": "vikram",
                        "x": 720,
                        "scale": 1.48,
                        "pose": "point",
                        "expr": "worried",
                        "flip": True,
                        "talk": [[0.15, 5.2]],
                        "expressions": [[1.7, "think"]],
                    }
                ],
                "overlays": [
                    {
                        "type": "glass_card",
                        "t0": 0.15,
                        "x": 470,
                        "y": 480,
                        "title": "CITY IMPACT",
                        "accent": "ffd86b",
                        "lines": [
                            "Greener urban corridors",
                            "Cleaner lakes & neighborhood air",
                            "Follow-through & timely delivery",
                        ],
                        "source": news_item["source"],
                    }
                ],
            },
            {
                "narration": "Every civic decision and conservation project shapes Bengaluru's livability over the coming decade.",
                "bg": "plain",
                "bg_args": {"a": "204a38", "b": "0d1b18"},
                "transition": "wipe_up",
                "chars": [],
                "overlays": [
                    {"type": "icon", "t0": 0.15, "x": 540, "y": 460, "kind": icon_main, "scale": 1.55},
                    {
                        "type": "glass_card",
                        "t0": 0.25,
                        "x": 540,
                        "y": 820,
                        "title": "WHY IT MATTERS",
                        "accent": "4ee0a6",
                        "lines": [
                            _clip_words(headline, 40),
                            "Affects daily commute & green cover",
                        ],
                        "source": news_item["source"],
                    },
                ],
            },
            {
                "narration": "What do you think Bengaluru needs most right now? Share your view in the comments.",
                "bg": "bengaluru_lake",
                "mood": "dusk",
                "transition": "dip",
                "zoom": [1.02, 1.10],
                "chars": [
                    {"name": "ananya", "x": 540, "scale": 1.48, "pose": "wave", "expr": "happy", "talk": [[0.15, 5.0]]}
                ],
                "overlays": [
                    {"type": "caption", "t0": 0.2, "x": 540, "y": 370, "text": "Follow @bengalurustoriess for daily updates"},
                    {"type": "stamp", "t0": 1.0, "x": 540, "y": 515, "text": "COMMENT BELOW", "rot": -0.04},
                ],
            },
        ],
    }


def _sanitize_story(
    raw: dict[str, Any],
    news_item: dict[str, str],
    media_bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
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

    photos = list((media_bundle or {}).get("photos") or [])
    map_info = (media_bundle or {}).get("map")
    default_transitions = ["dip", "whip", "iris", "wipe_up", "dip"]

    clean_beats = []
    for idx, b in enumerate(story.get("beats", [])[:6]):
        if not isinstance(b, dict) or not str(b.get("narration", "")).strip():
            continue
        bg = b.get("bg") if b.get("bg") in VALID_BGS else "bengaluru_park"
        mood = b.get("mood") if b.get("mood") in VALID_MOODS else "dusk"
        transition = b.get("transition") if b.get("transition") in VALID_TRANSITIONS else default_transitions[min(idx, 4)]

        chars = []
        raw_chars = (b.get("chars") or [])[:2]
        is_pair = len(raw_chars) == 2
        for ch_idx, ch in enumerate(raw_chars):
            if not isinstance(ch, dict):
                continue
            cname = ch.get("name") if ch.get("name") in clean_cast else default_char
            # Never turn a normal scene character into a black silhouette unless bg == "silhouette"
            is_sil = bool(ch.get("sil", False)) and bg == "silhouette"
            pose = ch.get("pose") if ch.get("pose") in VALID_POSES else ("wave" if idx == 0 else "present")
            if is_pair and ch_idx == 0 and pose == "point":
                pose = "present"
            expr = ch.get("expr") if ch.get("expr") in VALID_EXPRS else "neutral"
            gestures = [
                [float(g[0]), ("hips" if is_pair and g[1] == "point" else g[1])]
                for g in (ch.get("gestures") or [])
                if isinstance(g, (list, tuple)) and len(g) >= 2 and g[1] in VALID_POSES
            ]
            if not gestures and idx in (1, 2) and ch_idx == 0 and not is_sil and not is_pair:
                next_pose = "point" if pose != "point" else "present"
                gestures = [[1.6, next_pose]]
            expressions = [
                [float(e[0]), e[1]]
                for e in (ch.get("expressions") or [])
                if isinstance(e, (list, tuple)) and len(e) >= 2 and e[1] in VALID_EXPRS
            ]
            # Auto lip-sync on the primary speaking non-silhouette character
            raw_talk = ch.get("talk")
            if isinstance(raw_talk, list) and raw_talk:
                talk = [[float(t_pair[0]), float(t_pair[1])] for t_pair in raw_talk if isinstance(t_pair, (list, tuple)) and len(t_pair) >= 2]
            elif ch_idx == 0 and not is_sil:
                talk = [[0.15, 6.5]]
            else:
                talk = []
            default_x = 290 if is_pair and ch_idx == 0 else (790 if is_pair else 540)
            cx = float(ch.get("x", default_x))
            if is_pair:
                cx = min(320.0, cx) if ch_idx == 0 else max(760.0, cx)
            chars.append(
                {
                    "name": cname,
                    "x": max(240, min(840, cx)),
                    "scale": max(1.22, min(1.68, float(ch.get("scale", 1.32 if is_pair else 1.48)))),
                    "pose": pose,
                    "expr": expr,
                    "flip": bool(ch.get("flip", is_pair and ch_idx == 1)),
                    "sil": is_sil,
                    "talk": talk,
                    "gestures": gestures,
                    "expressions": expressions,
                }
            )
        has_chars = len(chars) > 0
        raw_ovs = [ov for ov in (b.get("overlays") or [])[:3] if isinstance(ov, dict)]
        overlays = []
        for ov_idx, ov in enumerate(raw_ovs):
            otype = ov.get("type")
            max_y = 560 if has_chars else 1120
            default_oy = (820 if len(raw_ovs) == 1 else (520 if ov_idx == 0 else 880)) if not has_chars else 420
            oy_raw = float(ov.get("y", default_oy))
            if not has_chars and len(raw_ovs) == 1 and oy_raw < 680 and otype not in ("tag", "source_pill"):
                oy_raw = 820.0
            oy = max(256 if otype == "source_pill" else 340, min(max_y, oy_raw))
            ox = max(280, min(780, float(ov.get("x", 540))))
            clean_ov = dict(ov)
            clean_ov["x"] = ox
            clean_ov["y"] = oy
            clean_ov["t0"] = float(ov.get("t0", 0.25))
            if otype == "icon" and clean_ov.get("kind") not in VALID_ICONS:
                clean_ov["kind"] = "tree"
            elif otype == "source_pill":
                clean_ov["y"] = 256.0
                clean_ov["text"] = str(clean_ov.get("text", f"{news_item['source']} · BENGALURU"))[:36]
            elif otype == "glass_card":
                clean_ov["title"] = str(clean_ov.get("title", "KEY TAKEAWAY"))[:32]
                lines_clean = [_clip_words(str(ln).strip(), 42) for ln in (clean_ov.get("lines") or []) if str(ln).strip()][:3]
                clean_ov["lines"] = lines_clean or [_clip_words(news_item["headline"], 42)]
                clean_ov["w"] = min(760.0, float(clean_ov.get("w", 720)))
                clean_ov["y"] = max(360.0, min(500.0 if has_chars else 860.0, oy))
                clean_ov["accent"] = str(clean_ov.get("accent", "ffd86b")).lstrip("#")
                clean_ov["source"] = str(clean_ov.get("source", news_item["source"]))[:36]
            elif otype == "chart":
                valid_bars = []
                for bar in (clean_ov.get("bars") or [])[:4]:
                    if isinstance(bar, dict):
                        try:
                            val = float(bar.get("value", 0))
                        except (TypeError, ValueError):
                            val = 0.0
                        if val > 0:
                            valid_bars.append({
                                "label": str(bar.get("label", "Metric"))[:12],
                                "value": val,
                                "highlight": bool(bar.get("highlight", False)),
                            })
                if len(valid_bars) >= 2:
                    clean_ov["bars"] = valid_bars
                    clean_ov["title"] = str(clean_ov.get("title", "IMPACT OVERVIEW"))[:32]
                    clean_ov["unit"] = str(clean_ov.get("unit", ""))[:8]
                    clean_ov["source"] = str(clean_ov.get("source", news_item["source"]))[:36]
                    clean_ov["y"] = max(460.0, min(530.0 if has_chars else 830.0, oy))
                else:
                    clean_ov = {
                        "type": "glass_card",
                        "t0": clean_ov["t0"],
                        "x": ox,
                        "y": 500.0 if has_chars else 820.0,
                        "title": str(clean_ov.get("title", "CITY UPDATE"))[:32],
                        "lines": [_clip_words(news_item["headline"], 42), f"Reported by {news_item['source']}"],
                        "accent": "ffd86b",
                        "source": news_item["source"],
                    }
            elif otype == "gauge":
                g_val = float(clean_ov.get("value", 70))
                if g_val <= 0:
                    clean_ov = {
                        "type": "glass_card",
                        "t0": clean_ov["t0"],
                        "x": ox,
                        "y": oy,
                        "title": str(clean_ov.get("title", "CITY UPDATE"))[:32],
                        "lines": [str(clean_ov.get("label", "Status Under Review"))[:40], "Action Awaited"],
                        "accent": "ffd86b",
                        "source": news_item["source"],
                    }
                else:
                    clean_ov["title"] = str(clean_ov.get("title", "CITY METRIC"))[:28]
                    clean_ov["value"] = g_val
                    clean_ov["max_val"] = max(1.0, float(clean_ov.get("max_val", 100)))
                    clean_ov["unit"] = str(clean_ov.get("unit", "%"))[:8]
                    clean_ov["label"] = str(clean_ov.get("label", ""))[:30]
                    clean_ov["palette"] = clean_ov.get("palette") if clean_ov.get("palette") in ("good", "warn") else "good"
            elif otype == "speech":
                clean_ov["char"] = clean_ov.get("char") if clean_ov.get("char") in clean_cast else default_char
                clean_ov["dy"] = min(-175, float(clean_ov.get("dy", -190)))
            overlays.append(clean_ov)

        zoom_raw = b.get("zoom")
        if isinstance(zoom_raw, (list, tuple)) and len(zoom_raw) == 2:
            zoom = [max(0.95, min(1.2, float(zoom_raw[0]))), max(0.95, min(1.2, float(zoom_raw[1])))]
        else:
            zoom = [1.0, 1.12] if idx % 2 == 0 else [1.08, 1.0]

        beat_obj: dict[str, Any] = {
            "narration": str(b["narration"]).strip(),
            "bg": bg,
            "mood": mood,
            "transition": transition,
            "zoom": zoom,
            "chars": chars,
            "overlays": overlays,
        }
        if bg == "plain":
            beat_obj["bg_args"] = b.get("bg_args") or {"a": "204a38", "b": "0d1b18"}

        # Beat 0: Frame 0 instant hook (t0=0.0 source_pill + tag) + hero real Bengaluru photo
        if idx == 0:
            if photos:
                beat_obj["bg_image"] = photos[0]["path"]
                beat_obj["bg_credit"] = photos[0]["credit"]
                if len(beat_obj["chars"]) == 1:
                    beat_obj["chars"][0]["x"] = max(700.0, float(beat_obj["chars"][0]["x"]))
                    beat_obj["chars"][0]["scale"] = min(1.42, float(beat_obj["chars"][0]["scale"]))
            has_pill = any(o.get("type") == "source_pill" for o in beat_obj["overlays"])
            if not has_pill:
                beat_obj["overlays"].insert(0, {
                    "type": "source_pill",
                    "t0": 0.0,
                    "x": 540,
                    "y": 256,
                    "text": f"{news_item['source']} · BENGALURU",
                })
            for o in beat_obj["overlays"]:
                if o.get("type") == "source_pill":
                    o["t0"] = 0.0
                    o["y"] = 256.0
                elif o.get("type") == "tag":
                    o["t0"] = 0.0
                    o["y"] = max(360.0, float(o.get("y", 365.0)))
                elif o.get("type") == "bigword":
                    o["y"] = max(495.0, float(o.get("y", 505.0)))

        # Beat 1: Grounded Bengaluru Satellite Map spotlight with concentric radar pin
        elif idx == 1 and map_info:
            beat_obj["bg_image"] = map_info["path"]
            beat_obj["bg_credit"] = map_info["credit"]
            beat_obj["focus"] = [float(map_info["pin_x"]), float(map_info["pin_y"])]
            beat_obj["zoom"] = [1.0, 1.06]
            beat_obj["transition"] = "whip"
            beat_obj["chars"] = []
            beat_obj["overlays"] = [
                {
                    "type": "tag",
                    "t0": 0.06,
                    "x": 540,
                    "y": 355,
                    "title": "LOCATION SPOTLIGHT",
                    "sub": str(map_info["label"])[:32],
                },
                {
                    "type": "map_pin",
                    "t0": 0.18,
                    "x": float(map_info["pin_x"]),
                    "y": float(map_info["pin_y"]),
                    "pin_x": float(map_info["pin_x"]),
                    "pin_y": float(map_info["pin_y"]),
                    "label": str(map_info["label"]),
                    "sub": "Bengaluru · Live Map",
                    "credit": "",
                },
            ]

        # Beat 2: Secondary real Bengaluru photo when available (unless Beat 2 is an explicit plain card)
        elif idx == 2 and len(photos) >= 2 and beat_obj["bg"] != "plain":
            beat_obj["bg_image"] = photos[1]["path"]
            beat_obj["bg_credit"] = photos[1]["credit"]

        clean_beats.append(beat_obj)

    if len(clean_beats) < 4:
        fb = _fallback_story(news_item)
        return _sanitize_story(fb, news_item, media_bundle=media_bundle)
    story["beats"] = clean_beats
    return story


def create_bengaluru_episode(slot: str = "morning", out_dir: Path | None = None) -> dict[str, Any]:
    """Fetch fresh Bengaluru news, enrich real map/photos, synthesize story.json, and write into episode dir."""
    load_env()
    news_item = pick_fresh_bengaluru_news(slot=slot)
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")
    ep_dir = out_dir or (OUTPUT_DIR / f"{today}_{slot}_{news_item['slug'][:36]}")
    ep_dir.mkdir(parents=True, exist_ok=True)

    media_bundle: dict[str, Any] = {"photos": [], "map": None}
    try:
        media_bundle = enrich_episode_media(news_item["headline"], ep_dir)
    except Exception as e:
        print(f"[MediaEnrich] Skipping real media fallback ({sanitize_err(e)})", flush=True)

    ai_story = _call_gemini_for_story(news_item, slot=slot)
    story = _sanitize_story(ai_story or _fallback_story(news_item), news_item, media_bundle=media_bundle)

    save_json(ep_dir / "topic.json", news_item)
    save_json(ep_dir / "story.json", story)
    return {
        "episode_dir": str(ep_dir),
        "news": news_item,
        "used_ai": ai_story is not None,
        "media_photos": len(media_bundle.get("photos") or []),
        "has_map": media_bundle.get("map") is not None,
        "beats": len(story["beats"]),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a Bengaluru current-news & environment Reel story.json.")
    parser.add_argument("--slot", choices=["morning", "noon", "evening"], default="morning")
    parser.add_argument("--out-dir", type=Path, default=None)
    args = parser.parse_args()

    res = create_bengaluru_episode(slot=args.slot, out_dir=args.out_dir)
    print(res)


if __name__ == "__main__":
    main()
