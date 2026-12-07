"""Fetch non-repeating CC/PD Bengaluru editorial photographs and varied neighborhood map plates."""

from __future__ import annotations

import math
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
from pathlib import Path
from typing import Any

import requests
from PIL import Image, ImageEnhance, ImageFilter

USER_AGENT = "BengaluruReelAutomation/1.0 (https://github.com/akashhg2007/bengaluru-reel-automation)"

# Exact coordinates (lat, lon, label) for major Bengaluru landmarks & neighborhoods
BENGALURU_LOCATIONS: dict[str, tuple[float, float, str]] = {
    "vidhana": (12.9796, 77.5907, "Vidhana Soudha"),
    "cubbon": (12.9764, 77.5929, "Cubbon Park"),
    "lalbagh": (12.9507, 77.5848, "Lalbagh Gardens"),
    "bellandur": (12.9370, 77.6695, "Bellandur Lake"),
    "varthur": (12.9408, 77.7418, "Varthur Lake"),
    "ulsoor": (12.9822, 77.6203, "Ulsoor Lake"),
    "sankey": (13.0086, 77.5736, "Sankey Tank"),
    "hebbal": (13.0446, 77.5904, "Hebbal"),
    "silk board": (12.9177, 77.6238, "Silk Board Junction"),
    "whitefield": (12.9698, 77.7500, "Whitefield"),
    "indiranagar": (12.9784, 77.6408, "Indiranagar"),
    "koramangala": (12.9352, 77.6245, "Koramangala"),
    "electronic city": (12.8452, 77.6602, "Electronic City"),
    "yelahanka": (13.1007, 77.5963, "Yelahanka"),
    "jayanagar": (12.9299, 77.5826, "Jayanagar"),
    "majestic": (12.9756, 77.5728, "Kempegowda / Majestic"),
    "mg road": (12.9756, 77.6066, "MG Road"),
    "pink line": (12.9783, 77.6050, "Namma Metro Pink Line"),
    "purple line": (12.9756, 77.6066, "Namma Metro Purple Line"),
    "green line": (12.9756, 77.5728, "Namma Metro Green Line"),
    "yellow line": (12.8750, 77.6250, "Namma Metro Yellow Line"),
    "red line": (13.0250, 77.5850, "Namma Metro Red Line"),
    "airport": (13.1986, 77.7066, "KIA Airport Corridor"),
    "metro": (12.9756, 77.6066, "Namma Metro Bengaluru"),
    "bengaluru": (12.9716, 77.5946, "Namma Bengaluru"),
}

# Topic -> curated encyclopedic Wikipedia gallery pages (each provides 5..40 curated photos)
WIKIPEDIA_TOPIC_GALLERIES: list[tuple[tuple[str, ...], list[str]]] = [
    (("metro", "rail", "train", "pink line", "yellow line", "purple line", "red line", "bmrcl", "commut"),
     ["Namma_Metro", "Outer_Ring_Road,_Bengaluru", "Bengaluru", "Kempegowda_International_Airport"]),
    (("vidhana", "govt", "government", "bill", "cabinet", "policy", "court", "bbmp", "civic", "election"),
     ["Vidhana_Soudha", "Bengaluru", "Cubbon_Park"]),
    (("tree", "park", "cubbon", "lalbagh", "blossom", "tabebuia", "green", "forest", "biodiversity"),
     ["Cubbon_Park", "Lal_Bagh", "Bengaluru"]),
    (("lake", "water", "kaveri", "cauvery", "bellandur", "ulsoor", "reservoir", "sankey", "bwssb"),
     ["Ulsoor_Lake", "Bellandur_Lake", "Sankey_Tank", "Cubbon_Park"]),
    (("rain", "monsoon", "flood", "weather", "storm", "shower", "waterlog"),
     ["Cubbon_Park", "Ulsoor_Lake", "Bengaluru", "Lal_Bagh"]),
    (("traffic", "road", "flyover", "junction", "silk board", "bus", "bmtc", "orr", "tunnel"),
     ["Outer_Ring_Road,_Bengaluru", "Bengaluru", "Namma_Metro", "Whitefield,_Bengaluru"]),
    (("solar", "power", "energy", "electric", "ev", "elevator", "tech park", "whitefield", "electronic"),
     ["Whitefield,_Bengaluru", "Electronic_City", "Bengaluru", "Indian_Institute_of_Science"]),
    (("school", "student", "education", "campus", "library", "heritage"),
     ["Indian_Institute_of_Science", "Vidhana_Soudha", "Cubbon_Park", "Bengaluru"]),
    (("airport", "flight", "kia"),
     ["Kempegowda_International_Airport", "Bengaluru", "Namma_Metro"]),
]

CITY_POOL_PAGES = [
    "Bengaluru",
    "Cubbon_Park",
    "Lal_Bagh",
    "Vidhana_Soudha",
    "Namma_Metro",
    "Ulsoor_Lake",
    "Bellandur_Lake",
    "Electronic_City",
    "Whitefield,_Bengaluru",
    "Kempegowda_International_Airport",
]

BAD_IMAGE_TOKENS = (
    ".svg", "map", "diagram", "route", "phase_", "upto", "schematic", "logo",
    "icon", "flag", "seal", "locator", "chart", "crest", "signature", "emblem",
    "cancellation", "stamp", "station_code", "line_map", "commons-", "wiki",
)

# Varied Esri tile styles so every episode map looks visually distinct
MAP_STYLES = [
    ("satellite", "World_Imagery", 15, "© Esri, Maxar, Earthstar Geographics", 0.72, 1.18),
    ("street", "World_Street_Map", 15, "© Esri, OpenStreetMap contributors", 0.62, 1.26),
    ("corridor", "World_Imagery", 14, "© Esri, Maxar, Earthstar Geographics", 0.75, 1.15),
    ("topo", "World_Topo_Map", 15, "© Esri, HERE, Garmin, OpenStreetMap", 0.66, 1.24),
]


def detect_bengaluru_location(headline: str) -> tuple[float, float, str]:
    """Pick the closest real Bengaluru coordinate & label for map visualization."""
    hl = headline.lower()
    for key, coords in BENGALURU_LOCATIONS.items():
        if key != "bengaluru" and key in hl:
            return coords
    return BENGALURU_LOCATIONS["bengaluru"]


def _fetch_wikipedia_gallery(page_slug: str) -> list[dict[str, str]]:
    """Fetch curated editorial photographs from a Wikipedia page media-list (with pageimages fallback)."""
    encoded = urllib.parse.quote(page_slug, safe=",()_'-")
    out: list[dict[str, str]] = []
    try:
        r = requests.get(
            f"https://en.wikipedia.org/api/rest_v1/page/media-list/{encoded}",
            headers={"User-Agent": USER_AGENT},
            timeout=10,
        )
        if r.ok:
            pretty_page = page_slug.replace("_", " ")
            for item in r.json().get("items") or []:
                if item.get("type") != "image" or not item.get("srcset"):
                    continue
                title = str(item.get("title") or "")
                tl = title.lower()
                if not tl.endswith((".jpg", ".jpeg", ".png")) or any(b in tl for b in BAD_IMAGE_TOKENS):
                    continue
                src = str(item["srcset"][-1].get("src") or "")
                if src.startswith("//"):
                    src = "https:" + src
                if not src:
                    continue
                cap = ""
                if isinstance(item.get("caption"), dict):
                    cap = str(item["caption"].get("text") or "").strip()
                out.append(
                    {
                        "url": src,
                        "title": title,
                        "query": pretty_page,
                        "credit": f"Wikimedia · {pretty_page[:28]}",
                        "caption": cap[:90],
                    }
                )
    except Exception:
        pass

    if out:
        return out

    # Fallback: lead pageimage API
    try:
        resp = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "titles": page_slug.replace("_", " "),
                "prop": "pageimages",
                "piprop": "thumbnail|original|name",
                "pithumbsize": "1400",
                "redirects": "1",
                "format": "json",
            },
            headers={"User-Agent": USER_AGENT},
            timeout=10,
        )
        if resp.ok:
            pages = (resp.json().get("query") or {}).get("pages") or {}
            for page in pages.values():
                thumb = page.get("thumbnail") or {}
                orig = page.get("original") or {}
                url = str(thumb.get("source") or orig.get("source") or "")
                w = int(thumb.get("width") or orig.get("width") or 0)
                h = int(thumb.get("height") or orig.get("height") or 0)
                if url and not url.lower().endswith(".svg") and w >= 550 and h >= 350:
                    pt = str(page.get("title", page_slug.replace("_", " ")))
                    out.append({"url": url, "title": pt, "query": pt, "credit": f"Wikimedia · {pt[:28]}"})
    except Exception:
        pass
    return out


def _fit_9x16(
    im: Image.Image,
    target_w: int = 1080,
    target_h: int = 1920,
    crop_shift: float = 0.0,
) -> Image.Image:
    """Crop and subtly grade an editorial photograph to crisp 1080x1920 with optional horizontal pan offset."""
    rgb = im.convert("RGB")
    sw, sh = rgb.size
    scale = max(target_w / sw, target_h / sh)
    nw, nh = max(target_w, int(round(sw * scale))), max(target_h, int(round(sh * scale)))
    rgb = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
    max_shift_x = max(0, nw - target_w)
    left = int(round(max_shift_x * max(0.15, min(0.85, 0.5 + crop_shift))))
    top = (nh - target_h) // 2
    cropped = rgb.crop((left, top, left + target_w, top + target_h))
    cropped = ImageEnhance.Color(cropped).enhance(1.14)
    cropped = ImageEnhance.Contrast(cropped).enhance(1.07)
    return cropped


def fetch_bengaluru_photos(
    headline: str,
    out_dir: Path,
    max_photos: int = 2,
    used_urls: set[str] | None = None,
    variation_seed: int = 0,
) -> list[dict[str, str]]:
    """Download up to max_photos non-repeating Bengaluru hero photos into out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    hl = headline.lower()
    slugs: list[str] = []
    for kws, slist in WIKIPEDIA_TOPIC_GALLERIES:
        if any(k in hl for k in kws):
            for s in slist:
                if s not in slugs:
                    slugs.append(s)
    for fallback_s in CITY_POOL_PAGES:
        if fallback_s not in slugs:
            slugs.append(fallback_s)

    # Rotate page priority slightly across runs while keeping primary matched topics first
    if len(slugs) > 2:
        head_s = slugs[:1]
        tail_s = slugs[1:]
        shift = variation_seed % len(tail_s)
        slugs = head_s + tail_s[shift:] + tail_s[:shift]

    candidates: list[dict[str, str]] = []
    seen_cands: set[str] = set()
    for slug in slugs[:6]:
        for c in _fetch_wikipedia_gallery(slug):
            if c["url"] not in seen_cands:
                seen_cands.add(c["url"])
                candidates.append(c)

    prioritized: list[dict[str, str]] = []
    used = used_urls or set()
    fresh = [c for c in candidates if c["url"] not in used]
    reused = [c for c in candidates if c["url"] in used]
    if fresh:
        rot = variation_seed % len(fresh)
        fresh = fresh[rot:] + fresh[:rot]
    prioritized = fresh + reused

    saved: list[dict[str, str]] = []
    crop_shifts = [-0.16, 0.16, 0.0, -0.08]
    for idx, cand in enumerate(prioritized):
        if len(saved) >= max_photos:
            break
        try:
            r = requests.get(cand["url"], headers={"User-Agent": USER_AGENT}, timeout=12)
            r.raise_for_status()
            im = Image.open(BytesIO(r.content))
            w, h = im.size
            if w < 640 or h < 360 or (w / max(1, h)) > 3.2:
                continue
            shift = crop_shifts[(variation_seed + len(saved)) % len(crop_shifts)]
            plate = _fit_9x16(im, crop_shift=shift)
            fname = f"media_photo_{len(saved) + 1}.jpg"
            fpath = out_dir / fname
            plate.save(fpath, quality=92, optimize=True)
            saved.append(
                {
                    "path": fname,
                    "url": cand["url"],
                    "query": cand["query"],
                    "credit": cand["credit"],
                }
            )
        except Exception:
            continue
    return saved


def _latlon_to_tile_px(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    """Convert WGS84 lat/lon to global pixel coordinates at Web Mercator zoom."""
    lat_rad = math.radians(lat)
    n = 2.0 ** zoom
    x = (lon + 180.0) / 360.0 * n * 256.0
    y = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n * 256.0
    return x, y


def fetch_bengaluru_map_plate(
    headline: str,
    out_dir: Path,
    variation_seed: int = 0,
    style_name: str | None = None,
) -> dict[str, Any] | None:
    """Stitch crisp Esri map tiles (rotated between satellite, street, corridor & topo) into 1080x1920."""
    out_dir.mkdir(parents=True, exist_ok=True)
    lat, lon, loc_label = detect_bengaluru_location(headline)

    chosen = next((m for m in MAP_STYLES if m[0] == style_name), None)
    if chosen is None:
        chosen = MAP_STYLES[variation_seed % len(MAP_STYLES)]
    m_name, layer, zoom, credit, bright, contrast = chosen

    cx_px, cy_px = _latlon_to_tile_px(lat, lon, zoom)
    center_tx = int(cx_px // 256)
    center_ty = int(cy_px // 256)
    half_x, half_y = 2, 3
    tile_px = 384
    grid_w = (half_x * 2 + 1) * tile_px
    grid_h = (half_y * 2 + 1) * tile_px
    canvas = Image.new("RGB", (grid_w, grid_h), (14, 19, 32))

    def _get_tile(dx: int, dy: int) -> tuple[int, int, Image.Image | None]:
        tx = center_tx + dx
        ty = center_ty + dy
        url = f"https://server.arcgisonline.com/ArcGIS/rest/services/{layer}/MapServer/tile/{zoom}/{ty}/{tx}"
        try:
            resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=8)
            if resp.ok and len(resp.content) > 1500:
                tile = Image.open(BytesIO(resp.content)).convert("RGB").resize((tile_px, tile_px), Image.Resampling.LANCZOS)
                return dx, dy, tile
        except Exception:
            pass
        return dx, dy, None

    ok_tiles = 0
    coords = [(dx, dy) for dx in range(-half_x, half_x + 1) for dy in range(-half_y, half_y + 1)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        for future in as_completed([pool.submit(_get_tile, dx, dy) for dx, dy in coords]):
            dx, dy, tile = future.result()
            if tile is not None:
                canvas.paste(tile, ((dx + half_x) * tile_px, (dy + half_y) * tile_px))
                ok_tiles += 1

    if ok_tiles < 8:
        return None

    scale_f = tile_px / 256.0
    in_tile_x = (cx_px - center_tx * 256.0) * scale_f
    in_tile_y = (cy_px - center_ty * 256.0) * scale_f
    pin_global_x = half_x * tile_px + in_tile_x
    pin_global_y = half_y * tile_px + in_tile_y

    x0 = max(0, min(grid_w - 1080, int(round(pin_global_x - 540))))
    y0 = max(0, min(grid_h - 1920, int(round(pin_global_y - 940))))
    cropped = canvas.crop((x0, y0, x0 + 1080, y0 + 1920))
    cropped = ImageEnhance.Brightness(cropped).enhance(bright)
    cropped = ImageEnhance.Contrast(cropped).enhance(contrast)
    cropped = cropped.filter(ImageFilter.UnsharpMask(radius=1.1, percent=110, threshold=2))

    map_path = out_dir / "media_map.png"
    cropped.save(map_path, optimize=True)
    return {
        "path": "media_map.png",
        "map_style": m_name,
        "zoom": zoom,
        "label": loc_label,
        "lat": lat,
        "lon": lon,
        "pin_x": round(pin_global_x - x0, 1),
        "pin_y": round(pin_global_y - y0, 1),
        "credit": credit,
    }


def enrich_episode_media(
    headline: str,
    out_dir: Path,
    used_urls: set[str] | None = None,
    variation_seed: int = 0,
    map_style: str | None = None,
) -> dict[str, Any]:
    """Fetch non-repeating Bengaluru photographs and a varied neighborhood map plate."""
    photos = fetch_bengaluru_photos(
        headline,
        out_dir,
        max_photos=2,
        used_urls=used_urls,
        variation_seed=variation_seed,
    )
    map_info = fetch_bengaluru_map_plate(
        headline,
        out_dir,
        variation_seed=variation_seed,
        style_name=map_style,
    )
    return {"photos": photos, "map": map_info}
