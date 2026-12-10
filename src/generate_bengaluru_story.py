"""Fetch live Bengaluru current/environment news and synthesize a 9:16 GrowKaz story.json via Gemini."""

from __future__ import annotations

import argparse
import email.utils
import html
import json
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from config import (
    OUTPUT_DIR,
    STATE_DIR,
    get_gemini_api_keys,
    is_key_quota_or_auth_error,
    load_env,
    load_json,
    sanitize_err,
    save_json,
)
from fetch_media import enrich_episode_media

IST = timezone(timedelta(hours=5, minutes=30))
HISTORY_PATH = STATE_DIR / "published_history.json"

RSS_QUERIES = {
    "env": "Bengaluru (environment OR lake OR tree OR park OR weather OR winter OR rain OR AQI OR green OR water OR wildlife OR garbage) when:12h",
    "eco": "Bengaluru (Namma Metro OR climate OR winter OR EV OR BMTC OR electric bus OR lake OR pollution OR Cubbon OR Lalbagh OR solar) when:12h",
    "civic": "Bengaluru (Namma Metro OR BMRCL OR BBMP OR traffic OR ORR OR flyover OR waterlogging OR civic OR footpath OR municipal OR road) when:12h",
    "hot": "(Bengaluru OR Bangalore) (Metro OR BBMP OR traffic OR rain OR weather OR winter OR lake OR water OR park OR road OR bus OR civic OR forest OR environment) when:12h",
}

DIRECT_CITY_FEEDS = [
    ("env", "The Hindu", "https://www.thehindu.com/news/cities/bangalore/feeder/default.rss"),
    ("civic", "Times of India", "https://timesofindia.indiatimes.com/rssfeeds/-2128833038.cms"),
]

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
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemini-3.5-flash",
]

DIRECTOR_STYLES = (
    "hero_photo_map_slate",
    "vector_open_photo_midmap",
    "left_host_topo_reveal",
    "closeup_editorial_outro",
)

PLAIN_PALETTES: list[tuple[str, dict[str, str]]] = [
    ("emerald", {"a": "204a38", "b": "0d1b18"}),
    ("navy", {"a": "182e52", "b": "081020"}),
    ("terracotta", {"a": "522819", "b": "1a0c08"}),
    ("indigo", {"a": "292252", "b": "0c091e"}),
    ("plum", {"a": "461f42", "b": "160a16"}),
    ("teal", {"a": "15494e", "b": "07191c"}),
]

CAST_PRESETS: list[tuple[str, dict[str, dict[str, Any]]]] = [
    (
        "ananya_vikram",
        {
            "ananya": {"skin": "b", "hair": "bun", "hair_col": "#231915", "shirt": "#f0e8d8", "jacket": "#3d7a5a", "pants": "#2e3240", "shoes": "#ffffff", "female": True},
            "vikram": {"skin": "c", "hair": "curly", "hair_col": "#1f1814", "shirt": "#20639b", "jacket": "#e6b84c", "pants": "#2e3240", "shoes": "#ffffff", "stubble": True},
        },
    ),
    (
        "rohan_meera",
        {
            "rohan": {"skin": "c", "hair": "short", "hair_col": "#1b1411", "shirt": "#f5efe6", "jacket": "#1e4b7a", "pants": "#222630", "shoes": "#d9534f", "stubble": True},
            "meera": {"skin": "b", "hair": "long", "hair_col": "#241812", "shirt": "#ffd166", "jacket": "#7b2cbf", "pants": "#2c2b3c", "shoes": "#ffffff", "female": True},
        },
    ),
    (
        "karthik_divya",
        {
            "karthik": {"skin": "d", "hair": "slick", "hair_col": "#181210", "shirt": "#ffe8d6", "jacket": "#c84b31", "pants": "#1d2633", "shoes": "#ffffff", "mustache": True},
            "divya": {"skin": "b", "hair": "bun", "hair_col": "#211714", "shirt": "#edf6f9", "jacket": "#006d77", "pants": "#293241", "shoes": "#f4a261", "female": True},
        },
    ),
    (
        "arjun_nisha",
        {
            "arjun": {"skin": "b", "hair": "curly", "hair_col": "#281c16", "shirt": "#ffffff", "jacket": "#2a9d8f", "pants": "#264653", "shoes": "#e9c46a", "stubble": True},
            "nisha": {"skin": "c", "hair": "long", "hair_col": "#1c1310", "shirt": "#fff1e6", "jacket": "#e76f51", "pants": "#2b2d42", "shoes": "#ffffff", "female": True},
        },
    ),
    (
        "dev_kavya",
        {
            "dev": {"skin": "c", "hair": "short", "hair_col": "#221a16", "shirt": "#e0fbfc", "jacket": "#3d5a80", "pants": "#293241", "shoes": "#ffffff"},
            "kavya": {"skin": "a", "hair": "curly", "hair_col": "#2a1b14", "shirt": "#fff8e7", "jacket": "#b56576", "pants": "#355070", "shoes": "#ffffff", "female": True},
        },
    ),
    (
        "siddharth_asha",
        {
            "siddharth": {"skin": "b", "hair": "slick", "hair_col": "#1f1713", "shirt": "#f8f9fa", "jacket": "#4a5759", "pants": "#212529", "shoes": "#f77f00", "bandana": "#fcbf49"},
            "asha": {"skin": "c", "hair": "bun", "hair_col": "#1c1411", "shirt": "#f4f1de", "jacket": "#588157", "pants": "#344e41", "shoes": "#ffffff", "female": True},
        },
    ),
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
    stop = {
        "bengaluru", "bangalore", "the", "and", "for", "with", "from", "that", "this",
        "into", "over", "near", "amid", "how", "will", "your", "line", "city", "today", "news",
    }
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


def _parse_pub_info(pub_date: str) -> tuple[float, bool]:
    """Parse RFC-2822 or ISO-8601 pubDate and return (age_hours, is_published_today_ist)."""
    raw = (pub_date or "").strip()
    if not raw:
        return 999.0, False
    dt: datetime | None = None
    try:
        dt = email.utils.parsedate_to_datetime(raw)
    except Exception:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except Exception:
            dt = None
    if dt is None:
        return 999.0, False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    now_ist = datetime.now(IST)
    dt_ist = dt.astimezone(IST)
    age = (now_ist - dt_ist).total_seconds() / 3600.0
    return max(0.0, round(age, 2)), (dt_ist.date() == now_ist.date())


def _parse_pub_age_hours(pub_date: str) -> float:
    return _parse_pub_info(pub_date)[0]


def _format_freshness_label(age_hours: float, is_today_ist: bool = True) -> str:
    if age_hours < 1.5:
        return "Just broke today (~1 hour ago)"
    if is_today_ist:
        return f"Published today ({max(1, int(round(age_hours)))} hours ago)"
    if age_hours < 16.0:
        return f"Breaking overnight ({max(1, int(round(age_hours)))} hours ago)"
    return "Recent Bengaluru update"


def _is_low_signal_or_offcity(headline: str, source: str = "") -> bool:
    hl = headline.lower()
    src = source.lower()
    if any(b in src for b in ("flightradar", "goodreturns", "bankbazaar", "kotal")):
        return True
    bengaluru_anchors = (
        "bengaluru", "bangalore", "cubbon", "lalbagh", "namma metro", "bmrcl", "bmtc",
        "bbmp", "bncc", "bwssb", "whitefield", "hebbal", "silk board", "indiranagar",
        "koramangala", "jayanagar", "yelahanka", "electronic city", "marathahalli",
        "bellandur", "varthur", "kempegowda", "vidhana soudha", "orr", "outer ring road",
        "mg road", "ulsoor", "jalahalli", "munnekolala",
    )
    offcity = (
        "dakshina kannada", "mangaluru", "udupi", "mysuru", "hubballi", "dharwad",
        "belagavi", "kalaburagi", "shivamogga", "ballari", "tumakuru", "vijayapura",
        "victoria legislative", "telangana",
    )
    if any(c in hl for c in offcity) and not any(a in hl for a in bengaluru_anchors):
        return True
    spam_or_blotter = (
        "horoscope", "astrology", "zodiac", "sponsored", "discount code",
        "live departures", "live arrivals", "passenger reviews", "gold rate",
        "silver rate", "petrol price", "diesel price", "match highlights",
        " vs ", "found dead", "dies after", "died after", "killed in", "ganja",
        "arrested", "remand", "custody", "suicide", "murder", "murdered",
        "assaults", "molest", "rape", "stolen", "theft", "conman", "family tree",
        "cheated", "holiday membership", "bjp mla", "allegations against", "eye on rss",
    )
    return any(s in hl for s in spam_or_blotter)


def _score_news_candidate(item: dict[str, Any], slot: str) -> float:
    """Rank candidates heavily toward present-day IST breaking news & multi-outlet hot topics."""
    hl = item["headline"].lower()
    desc = item.get("summary", "").lower()
    age_h = float(item.get("age_hours", 999.0))
    is_today = bool(item.get("is_today_ist", False))

    # Strict present-day IST priority + steep freshness curve
    score = 80.0 if is_today else -40.0
    if age_h <= 2.0:
        score += 64.0
    elif age_h <= 4.0:
        score += 46.0
    elif age_h <= 7.0:
        score += 28.0
    elif age_h <= 12.0:
        score += 14.0
    elif age_h <= 20.0:
        score -= 8.0
    else:
        score -= 45.0

    # Multi-outlet hotness bonus (stories covered by multiple papers right now)
    hot_count = int(item.get("hot_count", 1))
    if hot_count > 1:
        score += min(40.0, (hot_count - 1) * 20.0)

    # Broad civic/environment/metro hooks drive high Reels retention & shares
    viral_topics = (
        "metro", "pink line", "yellow line", "red line", "blue line", "bmrcl", "bmtc",
        "rain", "waterlog", "flood", "winter", "chilly", "weather", "traffic", "orr",
        "flyover", "tunnel", "lake", "cubbon", "lalbagh", "tree", "green", "park",
        "water", "cauvery", "kaveri", "bwssb", "bbmp", "bncc", "civic", "bond",
        "aqi", "pollution", "ev", "electric bus", "solar", "wildlife", "garbage",
        "footpath", "airport", "fine", "ban", "silk board", "hebbal", "whitefield",
    )
    topic_hits = sum(1 for kw in viral_topics if kw in hl)
    score += min(40.0, topic_hits * 10.0)

    if any(k in hl for k in ("bengaluru", "bangalore")):
        score += 8.0
    if re.search(r"(\d|rs\.?|rupees|crore|lakh|km|%)", hl):
        score += 10.0
    if len(desc) > len(hl) + 25:
        score += 8.0

    slot_pref = {"morning": "env", "noon": "eco", "evening": "civic"}.get(slot, "env")
    if item.get("category") == slot_pref:
        score += 6.0
    return score


def _clean_article_snippet(raw_html: str) -> str:
    """Extract meta description + clean opening body sentences from direct news pages."""
    pieces: list[str] = []
    for pat in (
        r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']',
    ):
        m = re.search(pat, raw_html, re.I)
        if m:
            txt = re.sub(r"\s+", " ", html.unescape(m.group(1))).strip()
            if len(txt) >= 35 and txt not in pieces:
                pieces.append(txt)
    for p_txt in re.findall(r"<p[^>]*>(.*?)</p>", raw_html, re.I | re.S)[:8]:
        clean = re.sub(r"<[^>]+>", " ", html.unescape(p_txt))
        clean = re.sub(r"\s+", " ", clean).strip()
        if len(clean) >= 55 and not any(
            bad in clean.lower()
            for bad in (
                "also read", "read more", "published -", "follow us", "subscribed with",
                "account subscription", "unlock these", "logout and login", "already a subscriber",
            )
        ):
            if clean not in pieces and not any(clean[:40] in prev for prev in pieces):
                pieces.append(clean)
            if sum(len(x) for x in pieces) >= 520:
                break
    return " ".join(pieces)[:650].strip()


def _enrich_article_context(winner: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Attach free factual article context + sibling outlet coverage for maximum accuracy."""
    enriched = dict(winner)
    enriched["freshness_label"] = _format_freshness_label(
        float(winner.get("age_hours", 999.0)),
        bool(winner.get("is_today_ist", True)),
    )
    link = winner.get("link", "")
    extra = ""
    if link and "news.google.com" not in link:
        try:
            r = requests.get(link, timeout=6, headers={"User-Agent": "Mozilla/5.0"})
            if r.ok:
                extra = _clean_article_snippet(r.text)
        except Exception:
            extra = ""

    win_tokens = _token_set(winner["headline"])
    related: list[str] = []
    sibling_links: list[str] = []
    for c in candidates:
        if c["slug"] == winner["slug"]:
            continue
        ctok = _token_set(c["headline"])
        if win_tokens and ctok:
            ov = len(win_tokens & ctok) / max(1, min(len(win_tokens), len(ctok)))
            if ov >= 0.36:
                related.append(f"- {c['headline']} ({c['source']})")
                if c.get("link") and "news.google.com" not in c["link"]:
                    sibling_links.append(c["link"])
                if len(related) >= 2:
                    break

    if (not extra or len(extra) <= len(winner["headline"]) + 24) and sibling_links:
        for slink in sibling_links[:1]:
            try:
                r = requests.get(slink, timeout=6, headers={"User-Agent": "Mozilla/5.0"})
                if r.ok:
                    sib_extra = _clean_article_snippet(r.text)
                    if sib_extra:
                        extra = sib_extra
                        break
            except Exception:
                pass

    enriched["context_detail"] = extra or winner.get("summary") or winner["headline"]
    enriched["related_angles"] = related
    return enriched


def fetch_bengaluru_news(
    slot: str = "morning",
    max_age_hours: float = 18.0,
    query_when: str = "12h",
) -> list[dict[str, Any]]:
    """Fetch fresh present-day hot Bengaluru news from Google News RSS + local Bengaluru RSS feeds."""
    order_map = {
        "morning": ["hot", "env", "eco", "civic"],
        "noon": ["hot", "eco", "civic", "env"],
        "evening": ["hot", "civic", "env", "eco"],
    }
    order = order_map.get(slot, ["hot", "env", "eco", "civic"])
    seen_titles: set[str] = set()
    items: list[dict[str, Any]] = []
    headers = {"User-Agent": "Mozilla/5.0"}

    def _ingest_rss(xml_bytes: bytes, cat: str, default_src: str | None = None, from_gnews: bool = True) -> None:
        try:
            root = ET.fromstring(xml_bytes)
        except Exception:
            return
        for node in root.findall(".//item")[:16]:
            raw_title = node.findtext("title", "")
            if from_gnews:
                headline, source = _clean_headline(raw_title)
            else:
                headline = html.unescape(re.sub(r"\s+", " ", raw_title or "").strip())
                source = default_src or "Bengaluru News"
            if not headline or headline.lower() in seen_titles or _is_low_signal_or_offcity(headline, source):
                continue
            pub_raw = (node.findtext("pubDate") or "").strip()
            age_h, is_today = _parse_pub_info(pub_raw)
            if age_h > max_age_hours:
                continue
            seen_titles.add(headline.lower())
            items.append(
                {
                    "category": cat,
                    "headline": headline,
                    "source": source,
                    "summary": _clean_desc(node.findtext("description", "")),
                    "pub_date": pub_raw,
                    "age_hours": age_h,
                    "is_today_ist": is_today,
                    "link": (node.findtext("link") or "").strip(),
                    "slug": _slugify(headline),
                }
            )

    for cat in order:
        raw_q = RSS_QUERIES[cat].replace("when:12h", f"when:{query_when}")
        q = urllib.parse.quote(raw_q)
        url = f"https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en"
        try:
            resp = requests.get(url, timeout=14, headers=headers)
            if resp.ok:
                _ingest_rss(resp.content, cat=cat, from_gnews=True)
        except Exception:
            continue

    for cat, src_name, feed_url in DIRECT_CITY_FEEDS:
        try:
            resp = requests.get(feed_url, timeout=10, headers=headers)
            if resp.ok:
                _ingest_rss(resp.content, cat=cat, default_src=src_name, from_gnews=False)
        except Exception:
            continue

    # Measure multi-outlet hotness (corroborating stories across different sources)
    toks = [_token_set(it["headline"]) for it in items]
    for i, it in enumerate(items):
        srcs = {it["source"]}
        ti = toks[i]
        if ti:
            for j, other in enumerate(items):
                if i == j or not toks[j]:
                    continue
                ov = len(ti & toks[j]) / max(1, min(len(ti), len(toks[j])))
                if ov >= 0.34:
                    srcs.add(other["source"])
        it["hot_count"] = len(srcs)

    items.sort(key=lambda it: _score_news_candidate(it, slot=slot), reverse=True)
    return items


def pick_fresh_bengaluru_news(slot: str = "morning") -> dict[str, Any]:
    """Select the freshest present-day hot unused Bengaluru story against published_history.json."""
    history = load_json(HISTORY_PATH, default={"published": []}).get("published", [])
    candidates = fetch_bengaluru_news(slot=slot, max_age_hours=18.0, query_when="12h")
    unused = [c for c in candidates if not _is_duplicate_news(c["headline"], c["slug"], history)]

    # Prefer articles published ON today's IST date first
    today_unused = [c for c in unused if c.get("is_today_ist")]
    if today_unused:
        winner = _enrich_article_context(today_unused[0], candidates)
        print(
            f"[NewsPicker] TODAY-IST hit: age={winner['age_hours']}h hot={winner.get('hot_count', 1)} | {winner['source']}: {winner['headline']}",
            flush=True,
        )
        return winner

    # Rare ultra-quiet early morning fallback: widen only if zero today-IST items exist
    if not unused:
        candidates = fetch_bengaluru_news(slot=slot, max_age_hours=24.0, query_when="1d")
        unused = [c for c in candidates if not _is_duplicate_news(c["headline"], c["slug"], history)]

    if unused:
        winner = _enrich_article_context(unused[0], candidates)
        print(
            f"[NewsPicker] Overnight fresh fallback: today={winner.get('is_today_ist')} age={winner['age_hours']}h | {winner['source']}: {winner['headline']}",
            flush=True,
        )
        return winner

    if candidates:
        fallback = dict(candidates[0])
        fallback["slug"] = f"{fallback['slug'][:38]}-{datetime.now(IST).strftime('%m%d')}-{slot}"
        return _enrich_article_context(fallback, candidates)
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


def _pick_non_recent(pool: list[Any] | tuple[Any, ...], recent: list[Any], seed: int) -> Any:
    """Pick an item from pool preferring entries not used in recent episodes."""
    for off in range(len(pool)):
        cand = pool[(seed + off) % len(pool)]
        if cand not in recent:
            return cand
    return pool[seed % len(pool)]


def _select_episode_variety(history: list[dict[str, Any]], slot: str) -> dict[str, Any]:
    """Cycle visual style, map style, slate palette, cast duo, and photo selection with zero consecutive repeats."""
    slot_off = {"morning": 0, "noon": 1, "evening": 2}.get(slot, 0)
    seed = len(history) + slot_off
    recent_styles = [h.get("director_style") for h in history[-3:]]
    recent_maps = [h.get("map_style") for h in history[-3:]]
    recent_palettes = [h.get("palette_id") for h in history[-5:]]
    recent_casts = [h.get("cast_preset") for h in history[-5:]]

    style = _pick_non_recent(DIRECTOR_STYLES, recent_styles, seed)
    map_styles = ("satellite", "street", "corridor", "topo")
    map_style = _pick_non_recent(map_styles, recent_maps, seed)
    pal_names = [p[0] for p in PLAIN_PALETTES]
    pal_name = _pick_non_recent(pal_names, recent_palettes, seed)
    pal_args = dict(next(p[1] for p in PLAIN_PALETTES if p[0] == pal_name))
    cast_names = [c[0] for c in CAST_PRESETS]
    cast_name = _pick_non_recent(cast_names, recent_casts, seed)
    cast_dict = dict(next(c[1] for c in CAST_PRESETS if c[0] == cast_name))

    used_urls: set[str] = set()
    for item in history[-30:]:
        for u in item.get("media_urls") or []:
            if isinstance(u, str) and u:
                used_urls.add(u)

    return {
        "seed": seed,
        "director_style": style,
        "map_style": map_style,
        "palette_id": pal_name,
        "palette_args": pal_args,
        "cast_preset": cast_name,
        "cast_dict": cast_dict,
        "used_urls": used_urls,
    }


def _call_gemini_for_story(
    news_item: dict[str, Any],
    slot: str,
    variety: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, int]:
    """Ask Gemini text model chain (with automatic backup-key failover) for a 5-beat story.json."""
    keys = get_gemini_api_keys()
    if not keys:
        return None, 0

    var = variety or _select_episode_variety([], slot)
    style_name = var["director_style"]
    map_beat_num = 3 if style_name in ("vector_open_photo_midmap", "closeup_editorial_outro") else 2
    react_beat_num = 2 if map_beat_num == 3 else 3
    cast_pair_names = list(var["cast_dict"].keys())
    cast_json_hint = json.dumps(var["cast_dict"], separators=(",", ":"))

    now_ist = datetime.now(IST)
    today_label = now_ist.strftime("%b %d, %Y")
    now_clock = now_ist.strftime("%A, %b %d, %Y · %I:%M %p IST")
    related_block = "\n".join(news_item.get("related_angles") or []) or "None"
    prompt = f"""You are the head short-form scriptwriter for @bengalurustoriess creating a high-retention 9:16 animated Reel / YouTube Short about a breaking Bengaluru update RIGHT NOW.

CURRENT TIMESTAMP: {now_clock}
VERIFIED BREAKING BENGALURU STORY:
- Freshness: {news_item.get('freshness_label', today_label)}
- Headline: {news_item['headline']}
- Primary Source: {news_item['source']}
- RSS Summary: {news_item['summary']}
- Extra Article Context: {news_item.get('context_detail', news_item['summary'])}
- Related Coverage:
{related_block}
- Category: {news_item['category']} | Slot: {slot}

VIRAL 2026 REELS & SHORTS RULES (CRITICAL FOR RETENTION):
1. STOP-STACK FIRST 3 SECONDS (Beat 1):
   - NEVER open with boring TV-announcer filler ("Here is a big update...", "Have you heard...", "In this video...", "Welcome back", "Reports say...").
   - Beat 1 MUST stack: (a) a razor-specific "tag" title (2-4 words e.g. "PINK LINE BY 2027", "ROADS FLOODED TODAY", "156-YR PARK AT RISK?"), NOT generic "BENGALURU UPDATE"; (b) an urgent "bigword" tension phrase (2-3 words, gold); and (c) an immediate curiosity-gap or local identity spoken hook ("If you commute near Hebbal, stop scrolling — ...", "Wait till you see what just hit Bengaluru's ...", "Why did BMRCL just spend ...").
2. FAST MICRO-DOCUMENTARY ARC (5 beats, 11 to 15 spoken words per beat, ~30-35s total):
   - Beat 1 (0-6s | THE HOOK): Name exact locality/stakes + strong emotion (`shock`, `worried`, or `happy`).
   - Beat {map_beat_num} (LOCATION SPOTLIGHT): Put WHO/WHERE/WHAT happened here (`chars: []`; live Bengaluru map pin auto-attaches to Beat {map_beat_num}!).
   - Beat {react_beat_num} (HUMAN STAKES & TENSION): Put Bengaluru residents debating + sharp frosted `glass_card` with 2-3 specific verified takeaways (<= 40 chars/bullet).
   - Beat 4 (19-26s | PROOF OR IMPACT): "plain" dark slate center showcase (`y: 820`, `chars: []`). Use "chart" (2-4 bars) or "gauge" ONLY when verified real numbers exist above; otherwise use "qlist" or "glass_card".
   - Beat 5 (26-32s | POLARIZING DEBATE CTA): Deliver crisp takeaway, then ask ONE concrete two-sided Bengaluru debate question (A vs B) + quick "@bengalurustoriess" loop mention.
3. ZERO HALLUCINATIONS & CLEAN TTS:
   - Use ONLY facts, numbers, dates, locations, and agencies explicitly present above. NEVER invent statistics.
   - Inside "narration": write clean spoken English ONLY ("rupees", "crore", "kilometres", "government" — NO abbreviations like "Rs.", "govt.", "km.", NO emojis/hashtags). Say "Bengaluru Stories" (not "Storiess") for crisp speech.
   - Inside Instagram "caption": use normal digits (`2.56 crore`, `2027`), opening scroll-stop hook line, 2 concise fact bullets with a share trigger ("Send this to a Bengaluru friend!"), exact debate question, and 14 relevant hashtags (NEVER #shorts in IG caption).

VISUAL VARIETY FOR THIS EPISODE (style={style_name}):
- Use THIS exact fresh character pair in "cast": {cast_json_hint} (characters "{cast_pair_names[0]}" and "{cast_pair_names[1]}").
- Populate "chars" with animated characters on Beat 1, Beat {react_beat_num}, and Beat 5; keep "chars": [] ONLY on Beat {map_beat_num} and Beat 4.
- Return one STRICT JSON object with keys: "title", "youtube_title" (<=92 chars with #Shorts), "caption", "tags" (6 strings), "cast", "beats" (EXACTLY 5 objects with keys: "narration", "bg" in ["bengaluru_vidhana","bengaluru_blossom","bengaluru_rain","bengaluru_park","bengaluru_lake","bengaluru_metro","street","plain"], "mood" in ["dusk","night","day","gold"], "transition" in ["whip","iris","wipe_up","dip"], "zoom", "chars", "overlays").
- Overlays allowed in UPPER ZONE (`y: 340..540` with chars; `y: 820` on `plain`):
  * {{"type": "source_pill", "t0": 0.0, "y": 256, "text": "{news_item['source']} · TODAY"}}
  * {{"type": "tag", "t0": 0.0, "x": 540, "y": 360, "title": "TOPIC-SPECIFIC 3-WORD HOOK", "sub": "Bengaluru • {today_label}"}}
  * {{"type": "bigword", "t0": 0.25, "x": 540, "y": 500, "text": "2-3 SHORT WORDS", "size": 52, "color": "#ffd86b"}}
  * {{"type": "glass_card", "t0": 0.15, "x": 540, "y": 485, "title": "WHAT WE KNOW", "accent": "ffd86b", "lines": ["Specific point 1", "Specific point 2"], "source": "{news_item['source']}"}}
  * {{"type": "chart", "t0": 0.2, "x": 540, "y": 820, "title": "METRIC COMPARISON", "unit": " cr", "source": "{news_item['source']}", "bars": [{{"label": "A", "value": 10.0}}, {{"label": "B", "value": 20.0, "highlight": true}}]}}
  * {{"type": "gauge", "t0": 0.2, "x": 540, "y": 820, "title": "METRIC", "value": 13.8, "max_val": 21.3, "unit": " km", "label": "Status", "palette": "good|warn"}}
  * {{"type": "qlist", "t0": 0.2, "x": 540, "y": 820, "title": "WHAT CHANGES NOW", "paper": true, "items": [{{"t": 0.3, "text": "Specific effect 1", "mark": "check"}}, {{"t": 1.0, "text": "Open question?", "mark": "q"}}]}}
  * {{"type": "caption", "t0": 0.2, "x": 540, "y": 380, "text": "Follow @bengalurustoriess for daily alerts"}}
  * {{"type": "stamp", "t0": 0.9, "x": 540, "y": 480, "text": "YOUR TAKE BELOW?", "rot": -0.04}}
"""

    for key_idx, api_key in enumerate(keys):
        key_exhausted = False
        for model in TEXT_MODEL_CHAIN:
            for attempt in (1, 2):
                try:
                    resp = requests.post(
                        "https://generativelanguage.googleapis.com/v1beta/interactions",
                        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                        json={"model": model, "input": prompt, "store": False},
                        timeout=32,
                    )
                    if is_key_quota_or_auth_error(resp.status_code, resp.text):
                        print(
                            f"[StoryGen] Key #{key_idx + 1} quota/auth limit ({model} HTTP {resp.status_code}); "
                            f"{'switching to backup key...' if key_idx + 1 < len(keys) else 'no more backup keys.'}",
                            flush=True,
                        )
                        key_exhausted = True
                        break
                    if resp.status_code == 503 and attempt == 1:
                        print(f"[StoryGen] Key #{key_idx + 1} {model} HTTP 503; brief retry...", flush=True)
                        time.sleep(1.5)
                        continue
                    if not resp.ok:
                        print(f"[StoryGen] Key #{key_idx + 1} {model} HTTP {resp.status_code}; trying next...", flush=True)
                        break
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
                        print(f"[StoryGen] Generated story via {model} (key #{key_idx + 1})", flush=True)
                        return parsed, key_idx + 1
                    break
                except Exception as e:
                    err_s = sanitize_err(e)
                    print(f"[StoryGen] Key #{key_idx + 1} {model} failed ({err_s}); trying next...", flush=True)
                    if is_key_quota_or_auth_error(None, err_s):
                        key_exhausted = True
                    break
            if key_exhausted:
                break
    return None, 0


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


def _fallback_story(
    news_item: dict[str, Any],
    variety: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministic Stop-Stack Bengaluru news story if all Gemini text endpoints are unavailable."""
    var = variety or _select_episode_variety([], "morning")
    cast_dict = dict(var["cast_dict"])
    lead_char, side_char = list(cast_dict.keys())[:2]
    headline = news_item["headline"]
    hl = headline.lower()
    is_metro = any(k in hl for k in ("metro", "traffic", "flyover", "rail", "commut"))
    is_rain = any(k in hl for k in ("rain", "monsoon", "flood", "weather", "shower"))
    is_lake = any(k in hl for k in ("lake", "water", "kaveri", "cauvery", "borewell"))
    is_gov = any(k in hl for k in ("govt", "government", "bbmp", "civic", "vidhana", "court", "bill", "tax"))
    if is_metro:
        bg_main, icon_main, hook_tag, hook_big = "bengaluru_metro", "metro", "COMMUTE SHIFT!", "METRO UPDATE NOW"
        hook_line = f"Bengaluru commuters, take note today: {headline}."
        debate_q = "Will this ease Bengaluru traffic or add delays?"
    elif is_rain:
        bg_main, icon_main, hook_tag, hook_big = "bengaluru_rain", "drop", "RAIN ALERT!", "ROADS HIT TODAY"
        hook_line = f"Heavy weather just hit Bengaluru today: {headline}."
        debate_q = "How was the waterlogging on your road today?"
    elif is_lake:
        bg_main, icon_main, hook_tag, hook_big = "bengaluru_lake", "drop", "WATER & LAKES!", "ACT FOR LAKES"
        hook_line = f"Watch closely, Bengaluru residents: {headline}."
        debate_q = "Can civic agencies fix this fast enough?"
    elif is_gov:
        bg_main, icon_main, hook_tag, hook_big = "bengaluru_vidhana", "shield", "CIVIC ALERT!", "POLICY SHIFT NOW"
        hook_line = f"A major civic decision just dropped in Bengaluru: {headline}."
        debate_q = "Smart step or too slow on execution?"
    else:
        bg_main, icon_main, hook_tag, hook_big = "bengaluru_blossom", "tree", "GREEN ALERT!", "CITY AT STAKE"
        hook_line = f"Stop scrolling if you care about Bengaluru: {headline}."
        debate_q = "Right call for Bengaluru or needs rethink?"
    today_label = datetime.now(IST).strftime("%b %d")

    return {
        "title": headline[:80],
        "youtube_title": f"{_clip_words(headline, 70)} | Bengaluru #Shorts",
        "caption": (
            f"Bengaluru just woke up to this update 🚨📍\n\n"
            f"• {headline} ({news_item['source']}).\n"
            f"• Send this to a Bengaluru friend affected by daily commute and green cover!\n\n"
            f"{debate_q} 👇💬\n\n"
            f"#Bengaluru #NammaBengaluru #BengaluruNews #Environment #Bangalore #BengaluruUpdates "
            f"#SaveBengaluru #GreenBengaluru #UrbanIndia #DailyNews #ReelsIndia #ExplorePage #DidYouKnow #CityLife"
        ),
        "tags": ["bengaluru", "nammabengaluru", "environment", "bengalurunews", "bangalore"],
        "cast": cast_dict,
        "beats": [
            {
                "narration": hook_line,
                "bg": bg_main,
                "mood": "dusk",
                "transition": "dip",
                "zoom": [1.0, 1.12],
                "chars": [
                    {
                        "name": lead_char,
                        "x": 730,
                        "scale": 1.38,
                        "pose": "wave",
                        "expr": "shock" if (is_rain or is_gov) else "worried",
                        "talk": [[0.15, 5.5]],
                        "gestures": [[1.6, "present"]],
                    }
                ],
                "overlays": [
                    {"type": "source_pill", "t0": 0.0, "y": 256, "text": f"{news_item['source']} · TODAY"},
                    {"type": "tag", "t0": 0.0, "x": 540, "y": 360, "title": hook_tag, "sub": today_label},
                    {"type": "bigword", "t0": 0.25, "x": 540, "y": 500, "text": hook_big, "size": 52, "color": "#ffd86b"},
                ],
            },
            {
                "narration": f"Confirmed today by {news_item['source']}, this directly shapes traffic, greenery, and neighborhood life.",
                "bg": "bengaluru_vidhana" if bg_main != "bengaluru_vidhana" else "bengaluru_park",
                "mood": "day",
                "transition": "whip",
                "zoom": [1.06, 1.0],
                "chars": [
                    {"name": lead_char, "x": 290, "scale": 1.32, "pose": "present", "expr": "happy", "talk": [[0.15, 5.0]]},
                    {"name": side_char, "x": 790, "scale": 1.32, "pose": "think", "expr": "think", "flip": True},
                ],
                "overlays": [
                    {"type": "tag", "t0": 0.2, "x": 360, "y": 370, "title": lead_char.upper(), "sub": "Bengaluru local"},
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
                        "name": side_char,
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


def _attach_map_beat(beat_obj: dict[str, Any], map_info: dict[str, Any], transition: str = "whip") -> None:
    """Turn a beat cleanly into a Bengaluru live map spotlight with concentric radar marker."""
    beat_obj["bg_image"] = map_info["path"]
    beat_obj["bg_credit"] = map_info["credit"]
    beat_obj["focus"] = [float(map_info["pin_x"]), float(map_info["pin_y"])]
    beat_obj["zoom"] = [1.0, 1.06]
    beat_obj["transition"] = transition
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
            "sub": f"Bengaluru · {str(map_info.get('map_style', 'Live')).title()} Map",
            "credit": "",
        },
    ]


def _sanitize_story(
    raw: dict[str, Any],
    news_item: dict[str, Any],
    media_bundle: dict[str, Any] | None = None,
    variety: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and clamp all AI-generated story fields so rendering never fails or overlaps."""
    story = dict(raw)
    story["slug"] = news_item["slug"]
    story["news_headline"] = news_item["headline"]
    story["news_source"] = news_item["source"]
    story["news_url"] = news_item.get("link", "")
    story["news_pub_date"] = news_item.get("pub_date", "")
    story["news_freshness"] = news_item.get("freshness_label", "")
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
    var = variety or _select_episode_variety([], "morning")
    dir_style = var["director_style"]
    pal_id = var["palette_id"]
    pal_args = dict(var["palette_args"])
    if not clean_cast:
        clean_cast = dict(var["cast_dict"])
    story["cast"] = clean_cast
    default_char = next(iter(clean_cast))

    photos = list((media_bundle or {}).get("photos") or [])
    map_info = (media_bundle or {}).get("map")
    default_transitions = ["dip", "whip", "iris", "wipe_up", "dip"]
    map_beat_idx = 2 if dir_style in ("vector_open_photo_midmap", "closeup_editorial_outro") else 1
    react_beat_idx = 2 if map_beat_idx == 1 else 1
    cast_names = list(clean_cast.keys())
    second_char = cast_names[1] if len(cast_names) > 1 else default_char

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
            if ch_idx == 1 and chars and cname == chars[0]["name"] and len(cast_names) > 1:
                cname = next((n for n in cast_names if n != chars[0]["name"]), cname)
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
        if not chars and idx == 0:
            chars = [{
                "name": default_char, "x": 730.0, "scale": 1.38, "pose": "wave",
                "expr": "shock", "flip": False, "sil": False, "talk": [[0.15, 6.0]],
                "gestures": [[1.5, "point"]], "expressions": [],
            }]
        elif not chars and idx == react_beat_idx and bg != "plain":
            chars = [
                {"name": default_char, "x": 290.0, "scale": 1.32, "pose": "present", "expr": "think", "flip": False, "sil": False, "talk": [[0.15, 6.0]], "gestures": [[1.6, "hips"]], "expressions": []},
                {"name": second_char, "x": 790.0, "scale": 1.32, "pose": "think", "expr": "worried", "flip": True, "sil": False, "talk": [], "gestures": [[2.0, "shrug"]], "expressions": []},
            ]
        elif not chars and idx == 4:
            chars = [{
                "name": second_char, "x": 540.0, "scale": 1.46, "pose": "wave",
                "expr": "happy", "flip": False, "sil": False, "talk": [[0.15, 6.0]],
                "gestures": [[1.8, "present"]], "expressions": [],
            }]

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
            elif otype == "bigword":
                bw_txt = _clip_words(str(clean_ov.get("text", "BENGALURU NOW")), 22).rstrip(".")
                clean_ov["text"] = bw_txt
                max_sz = int(max(36, min(60, 760.0 / max(1.0, len(bw_txt) * 0.62))))
                clean_ov["size"] = min(int(clean_ov.get("size", 52)), max_sz)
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
            beat_obj["bg_args"] = pal_args

        # Beat 0: Always guarantee instant frame-0 hook overlays (t0=0.0 source_pill + tag)
        if idx == 0:
            has_pill = any(o.get("type") == "source_pill" for o in beat_obj["overlays"])
            if not has_pill:
                beat_obj["overlays"].insert(0, {
                    "type": "source_pill",
                    "t0": 0.0,
                    "x": 540,
                    "y": 256,
                    "text": f"{news_item['source']} · TODAY",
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

            # Vary frame-0 backdrop & host framing per director_style so consecutive Reel covers never look identical
            if dir_style == "hero_photo_map_slate" and photos:
                beat_obj["bg_image"] = photos[0]["path"]
                beat_obj["bg_credit"] = photos[0]["credit"]
                if len(beat_obj["chars"]) == 1:
                    beat_obj["chars"][0]["x"] = 730.0
                    beat_obj["chars"][0]["scale"] = 1.38
            elif dir_style == "vector_open_photo_midmap":
                # Pure illustrated Bengaluru vector set opening + left-anchored host (distinct thumbnail!)
                if beat_obj["bg"] == "plain":
                    beat_obj["bg"] = "bengaluru_metro" if "metro" in news_item["headline"].lower() else "bengaluru_blossom"
                beat_obj["mood"] = "dusk"
                if len(beat_obj["chars"]) == 1:
                    beat_obj["chars"][0]["x"] = 320.0
                    beat_obj["chars"][0]["scale"] = 1.42
                    beat_obj["chars"][0]["flip"] = False
            elif dir_style == "left_host_topo_reveal":
                if photos:
                    beat_obj["bg_image"] = photos[0]["path"]
                    beat_obj["bg_credit"] = photos[0]["credit"]
                beat_obj["zoom"] = [1.14, 1.0]
                if len(beat_obj["chars"]) == 1:
                    beat_obj["chars"][0]["x"] = 315.0
                    beat_obj["chars"][0]["scale"] = 1.40
                    beat_obj["chars"][0]["flip"] = False
            elif dir_style == "closeup_editorial_outro":
                if photos:
                    beat_obj["bg_image"] = photos[0]["path"]
                    beat_obj["bg_credit"] = photos[0]["credit"]
                if len(beat_obj["chars"]) == 1:
                    beat_obj["chars"][0]["x"] = 540.0
                    beat_obj["chars"][0]["scale"] = 1.44

        # Dynamic map spotlight slot (Beat 1 in Styles 0/2; Beat 2 in Styles 1/3)
        elif idx == map_beat_idx and map_info:
            map_tr = "iris" if dir_style == "left_host_topo_reveal" else ("wipe_up" if dir_style in ("vector_open_photo_midmap", "closeup_editorial_outro") else "whip")
            _attach_map_beat(beat_obj, map_info, transition=map_tr)

        # Vary mid-episode beats so visual compositions, photo usage & character framing rotate cleanly
        elif idx == 1:
            if dir_style == "vector_open_photo_midmap" and photos:
                beat_obj["bg_image"] = photos[0]["path"]
                beat_obj["bg_credit"] = photos[0]["credit"]
                beat_obj["transition"] = "iris"
            elif dir_style == "closeup_editorial_outro" and beat_obj["bg"] == "plain":
                beat_obj["bg"] = "bengaluru_park"

        elif idx == 2:
            if dir_style == "hero_photo_map_slate" and len(photos) >= 2 and beat_obj["bg"] != "plain":
                beat_obj["bg_image"] = photos[1]["path"]
                beat_obj["bg_credit"] = photos[1]["credit"]
            elif dir_style == "left_host_topo_reveal":
                # Keep Beat 2 as illustrated close-up narrator
                if beat_obj["bg"] == "plain":
                    beat_obj["bg"] = "bengaluru_vidhana"
                if len(beat_obj["chars"]) == 1:
                    beat_obj["chars"][0]["x"] = 540.0
                    beat_obj["chars"][0]["scale"] = 1.54

        elif idx == 3:
            if dir_style == "left_host_topo_reveal" and len(photos) >= 2 and not beat_obj["chars"]:
                beat_obj["bg_image"] = photos[1]["path"]
                beat_obj["bg_credit"] = photos[1]["credit"]

        elif idx == 4:
            if dir_style == "vector_open_photo_midmap" and len(photos) >= 2:
                beat_obj["bg_image"] = photos[1]["path"]
                beat_obj["bg_credit"] = photos[1]["credit"]
                if len(beat_obj["chars"]) == 1:
                    beat_obj["chars"][0]["x"] = 720.0
            elif dir_style == "left_host_topo_reveal":
                beat_obj["mood"] = "gold"
            elif dir_style == "closeup_editorial_outro":
                if len(beat_obj["chars"]) == 1:
                    beat_obj["chars"][0]["x"] = 360.0

        clean_beats.append(beat_obj)

    if len(clean_beats) < 4:
        fb = _fallback_story(news_item, variety=var)
        return _sanitize_story(fb, news_item, media_bundle=media_bundle, variety=var)
    story["beats"] = clean_beats
    story["director_style"] = dir_style
    story["map_style"] = map_info.get("map_style", "none") if map_info else "none"
    story["palette_id"] = pal_id
    story["cast_preset"] = var["cast_preset"]
    story["media_urls"] = [p["url"] for p in photos if p.get("url")]
    return story


def create_bengaluru_episode(slot: str = "morning", out_dir: Path | None = None) -> dict[str, Any]:
    """Fetch fresh Bengaluru news, pull non-repeating media/layouts, synthesize story.json, and write dir."""
    load_env()
    history = load_json(HISTORY_PATH, default={"published": []}).get("published", [])
    variety = _select_episode_variety(history, slot=slot)
    news_item = pick_fresh_bengaluru_news(slot=slot)
    today = datetime.now(IST).strftime("%Y-%m-%d")
    ep_dir = out_dir or (OUTPUT_DIR / f"{today}_{slot}_{news_item['slug'][:36]}")
    ep_dir.mkdir(parents=True, exist_ok=True)

    media_bundle: dict[str, Any] = {"photos": [], "map": None}
    try:
        media_bundle = enrich_episode_media(
            news_item["headline"],
            ep_dir,
            used_urls=variety["used_urls"],
            variation_seed=variety["seed"],
            map_style=variety.get("map_style"),
        )
    except Exception as e:
        print(f"[MediaEnrich] Skipping real media fallback ({sanitize_err(e)})", flush=True)

    ai_story, used_key_idx = _call_gemini_for_story(news_item, slot=slot, variety=variety)
    story = _sanitize_story(
        ai_story or _fallback_story(news_item, variety=variety),
        news_item,
        media_bundle=media_bundle,
        variety=variety,
    )
    story["gemini_key_used"] = used_key_idx

    save_json(ep_dir / "topic.json", news_item)
    save_json(ep_dir / "story.json", story)
    return {
        "episode_dir": str(ep_dir),
        "news": news_item,
        "used_ai": ai_story is not None,
        "gemini_key_used": used_key_idx,
        "director_style": story["director_style"],
        "map_style": story["map_style"],
        "palette_id": story["palette_id"],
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
