"""Fetch free CC/PD Bengaluru photographs (Wikimedia Commons) and neighborhood map plates (CARTO/OSM)."""

from __future__ import annotations

import math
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
    "airport": (13.1986, 77.7066, "KIA Airport Corridor"),
    "metro": (12.9756, 77.6066, "Namma Metro Bengaluru"),
    "bengaluru": (12.9716, 77.5946, "Namma Bengaluru"),
}

# Wikipedia article hero photo lookups (always iconic encyclopedic photographs, never random equipment close-ups)
WIKIPEDIA_ARTICLES: list[tuple[tuple[str, ...], list[str]]] = [
    (("metro", "rail", "train", "pink line", "yellow line", "purple line", "commut"), ["Namma Metro", "Bengaluru"]),
    (("vidhana", "govt", "government", "bill", "cabinet", "policy", "court", "bbmp", "civic"), ["Vidhana Soudha", "Cubbon Park"]),
    (("tree", "park", "cubbon", "lalbagh", "blossom", "tabebuia", "green", "forest"), ["Cubbon Park", "Lalbagh Botanical Garden"]),
    (("lake", "water", "kaveri", "cauvery", "bellandur", "ulsoor", "reservoir"), ["Ulsoor Lake", "Bellandur Lake"]),
    (("rain", "monsoon", "flood", "weather", "storm", "shower"), ["Cubbon Park", "Ulsoor Lake"]),
    (("traffic", "road", "flyover", "junction", "silk board", "bus", "bmtc"), ["Bangalore Metropolitan Transport Corporation", "Bengaluru"]),
    (("solar", "power", "energy", "electric", "ev", "elevator", "tech park"), ["Bengaluru", "Electronic City"]),
    (("school", "student", "education", "campus"), ["Bengaluru", "Vidhana Soudha"]),
    (("airport", "flight", "kia"), ["Kempegowda International Airport", "Bengaluru"]),
]


def detect_bengaluru_location(headline: str) -> tuple[float, float, str]:
    """Pick the closest real Bengaluru coordinate & label for map visualization."""
    hl = headline.lower()
    for key, coords in BENGALURU_LOCATIONS.items():
        if key != "bengaluru" and key in hl:
            return coords
    return BENGALURU_LOCATIONS["bengaluru"]


def _fetch_wikipedia_lead_photo(article_title: str) -> dict[str, str] | None:
    """Fetch the iconic encyclopedic lead photograph for a Wikipedia article."""
    resp = requests.get(
        "https://en.wikipedia.org/w/api.php",
        params={
            "action": "query",
            "titles": article_title,
            "prop": "pageimages",
            "piprop": "thumbnail|original|name",
            "pithumbsize": "1400",
            "redirects": "1",
            "format": "json",
        },
        headers={"User-Agent": USER_AGENT},
        timeout=10,
    )
    resp.raise_for_status()
    pages = (resp.json().get("query") or {}).get("pages") or {}
    for page in pages.values():
        thumb = page.get("thumbnail") or {}
        orig = page.get("original") or {}
        url = str(thumb.get("source") or orig.get("source") or "")
        w = int(thumb.get("width") or orig.get("width") or 0)
        h = int(thumb.get("height") or orig.get("height") or 0)
        if not url or url.lower().endswith(".svg") or w < 500 or h < 350:
            continue
        return {
            "url": url,
            "title": str(page.get("title", article_title)),
            "credit": f"Wikimedia · {page.get('title', article_title)}",
        }
    return None


def _fit_9x16(im: Image.Image, target_w: int = 1080, target_h: int = 1920) -> Image.Image:
    """Center-crop and subtly grade an editorial image to crisp 1080x1920."""
    rgb = im.convert("RGB")
    sw, sh = rgb.size
    scale = max(target_w / sw, target_h / sh)
    nw, nh = max(target_w, int(round(sw * scale))), max(target_h, int(round(sh * scale)))
    rgb = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
    left = (nw - target_w) // 2
    top = (nh - target_h) // 2
    cropped = rgb.crop((left, top, left + target_w, top + target_h))
    # Subtle contrast & rich saturation polish for editorial background plates
    cropped = ImageEnhance.Color(cropped).enhance(1.12)
    cropped = ImageEnhance.Contrast(cropped).enhance(1.06)
    return cropped


def fetch_bengaluru_photos(headline: str, out_dir: Path, max_photos: int = 2) -> list[dict[str, str]]:
    """Download up to max_photos iconic Bengaluru hero photos as 1080x1920 editorial plates."""
    out_dir.mkdir(parents=True, exist_ok=True)
    hl = headline.lower()
    articles: list[str] = []
    for kws, alist in WIKIPEDIA_ARTICLES:
        if any(k in hl for k in kws):
            for art in alist:
                if art not in articles:
                    articles.append(art)
    for fallback_art in ("Bengaluru", "Vidhana Soudha", "Cubbon Park"):
        if fallback_art not in articles:
            articles.append(fallback_art)

    saved: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for art in articles:
        if len(saved) >= max_photos:
            break
        try:
            cand = _fetch_wikipedia_lead_photo(art)
        except Exception:
            continue
        if not cand or cand["url"] in seen_urls:
            continue
        seen_urls.add(cand["url"])
        try:
            r = requests.get(cand["url"], headers={"User-Agent": USER_AGENT}, timeout=12)
            r.raise_for_status()
            im = Image.open(BytesIO(r.content))
            plate = _fit_9x16(im)
            fname = f"media_photo_{len(saved) + 1}.jpg"
            fpath = out_dir / fname
            plate.save(fpath, quality=92, optimize=True)
            saved.append({"path": fname, "query": art, "credit": cand["credit"]})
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


def fetch_bengaluru_map_plate(headline: str, out_dir: Path, zoom: int = 15) -> dict[str, Any] | None:
    """Stitch crisp Esri World Imagery satellite tiles centered on the story's Bengaluru neighborhood into 1080x1920."""
    out_dir.mkdir(parents=True, exist_ok=True)
    lat, lon, loc_label = detect_bengaluru_location(headline)
    cx_px, cy_px = _latlon_to_tile_px(lat, lon, zoom)

    # Fetch 5x7 grid (256px tiles upsampled cleanly to 384px -> 1920x2688 working canvas)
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
        url = f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{zoom}/{ty}/{tx}"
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
    # Editorial moody color grade so glowing route lines, radar rings, and typography read effortlessly
    cropped = ImageEnhance.Brightness(cropped).enhance(0.72)
    cropped = ImageEnhance.Contrast(cropped).enhance(1.18)
    cropped = cropped.filter(ImageFilter.UnsharpMask(radius=1.1, percent=110, threshold=2))

    map_path = out_dir / "media_map.png"
    cropped.save(map_path, optimize=True)
    return {
        "path": "media_map.png",
        "label": loc_label,
        "lat": lat,
        "lon": lon,
        "pin_x": round(pin_global_x - x0, 1),
        "pin_y": round(pin_global_y - y0, 1),
        "credit": "© Esri, Maxar, Earthstar Geographics",
    }


def enrich_episode_media(headline: str, out_dir: Path) -> dict[str, Any]:
    """Fetch both real Bengaluru Wikimedia photos and a neighborhood map plate for an episode."""
    photos = fetch_bengaluru_photos(headline, out_dir, max_photos=2)
    map_info = fetch_bengaluru_map_plate(headline, out_dir)
    return {"photos": photos, "map": map_info}
