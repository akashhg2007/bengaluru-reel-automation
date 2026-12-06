"""Generate Bengaluru cutout-style profile avatar (1080x1080) and cover banner (1640x924)."""

from __future__ import annotations

import math
import os
from pathlib import Path

import cairo

from config import ROOT_DIR, ensure_skill_scripts_on_path

ensure_skill_scripts_on_path()
import engine  # noqa: E402
import vertical_engine  # noqa: E402


def render_avatar(out_path: Path) -> Path:
    """Render a circular-crop-safe 1080x1080 Bengaluru eco-civic cutout avatar."""
    size = 1080
    engine.W, engine.H = size, size
    engine.FONT = "Segoe UI" if os.name == "nt" else "DejaVu Sans"

    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, size, size)
    c = cairo.Context(surf)

    m = engine.MOODS["dusk"]
    engine.sky(c, m)
    engine.stars(c, 0.45)
    # Warm golden sun halo inside circular safe zone
    engine.sun(c, size * 0.5, size * 0.46, 300, m)

    # Stylized deep-emerald Cubbon horizon & Vidhana Soudha dome silhouette
    engine.skyline(c, 690, m, 0.0, True)
    # Central dome & chhatri spires silhouette centered at x=540
    c.set_source_rgba(*engine.hexc("182c2b"))
    c.rectangle(365, 560, 350, 140)
    c.fill()
    c.arc(540, 560, 92, math.pi, 0)
    c.fill()
    c.rectangle(531, 438, 18, 34)
    c.fill()
    c.arc(415, 560, 42, math.pi, 0)
    c.fill()
    c.arc(665, 560, 42, math.pi, 0)
    c.fill()

    # Lake water band across lower third + sunset shimmer bars
    c.rectangle(0, 695, size, 125)
    c.set_source_rgba(*engine.hexc("1f5d6b"))
    c.fill()
    for y, w, alpha in ((718, 290, 0.8), (742, 210, 0.65), (766, 150, 0.5), (790, 95, 0.38)):
        engine.rrect(c, 540 - w / 2, y, w, 9, 4)
        c.set_source_rgba(1.0, 0.86, 0.50, alpha)
        c.fill()

    # Lush green Bengaluru park/lakefront ground anchored cleanly under the trees
    c.rectangle(0, 815, size, size - 815)
    c.set_source_rgba(*engine.hexc("234d2c"))
    c.fill()
    c.move_to(0, 815)
    c.line_to(size, 815)
    engine.stroke(c, 3)

    # Sleek purple-white metro bridge band across the lake horizon
    c.rectangle(110, 678, 860, 22)
    c.set_source_rgba(*engine.hexc("3d3852"))
    c.fill()
    engine.rrect(c, 330, 646, 420, 34, 8)
    engine.fs(c, engine.hexc("efeaf6"))
    c.rectangle(338, 667, 404, 8)
    c.set_source_rgba(*engine.hexc("8e3d9e"))
    c.fill()

    # Lush green Cubbon rain trees & pink Tabebuia blossoms anchored on green lakefront bank
    for tx, sc, col in ((225, 1.05, "2d7a47"), (855, 1.05, "2d7a47")):
        vertical_engine._tree(c, tx, 825, sc, engine.hexc("523620"), engine.hexc(col))
    for bx, by, r in ((210, 615, 18), (252, 638, 16), (185, 652, 15), (848, 620, 17), (888, 645, 15), (818, 655, 14)):
        c.arc(bx, by, r, 0, math.tau)
        c.set_source_rgba(*engine.hexc("f49ac1")[:3], 0.92)
        c.fill()

    engine.dust(c, 0.9, m["dust"])
    engine.vignette(c, 0.42)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    surf.write_to_png(str(out_path))
    return out_path


def render_banner(out_path: Path) -> Path:
    """Render a 1640x924 Facebook Page / YouTube banner for Bengaluru News & Eco."""
    bw, bh = 1640, 924
    engine.W, engine.H = bw, bh
    engine.FONT = "Segoe UI" if os.name == "nt" else "DejaVu Sans"

    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, bw, bh)
    c = cairo.Context(surf)

    m = engine.MOODS["dusk"]
    engine.sky(c, m)
    engine.stars(c, 0.45)
    engine.sun(c, bw * 0.74, bh * 0.50, 185, m)
    engine.cloud(c, 220, 165, 1.0, (*engine.hexc(m["near"])[:3], 0.48))
    engine.cloud(c, 1180, 135, 1.2, (*engine.hexc(m["near"])[:3], 0.42))

    # Ground, skyline, metro viaduct & Cubbon greenery
    c.rectangle(0, 740, bw, bh - 740)
    c.set_source_rgba(*engine.hexc("264a30"))
    c.fill()
    engine.skyline(c, 740, m, 0.0, True)

    c.rectangle(0, 620, bw, 22)
    c.set_source_rgba(*engine.hexc("3d3852"))
    c.fill()
    engine.rrect(c, 920, 578, 360, 44, 10)
    engine.fs(c, engine.hexc("ebe7f2"))
    c.rectangle(928, 604, 344, 9)
    c.set_source_rgba(*engine.hexc("8e3d9e"))
    c.fill()

    vertical_engine._tree(c, 1465, 760, 1.15, engine.hexc("543822"), engine.hexc("2d7a47"))

    # Storyteller host on the right
    engine.CAST["_host"] = dict(
        skin="c",
        hair="bun",
        hair_col=engine.hexc("231915"),
        shirt=engine.hexc("20639b"),
        jacket=engine.hexc("f6d55c"),
        pants=engine.hexc("2e2a36"),
        shoes=engine.hexc("ffffff"),
        female=True,
    )
    c.save()
    c.translate(1225, 880)
    c.scale(1.30, 1.30)
    engine.character(c, "_host", 0.4, pose="present", expr="happy", blink=False, flip=True, seed=3)
    c.restore()

    engine.dust(c, 0.8, m["dust"])
    engine.vignette(c, 0.46)

    # Crisp left title & tagline
    engine.bigword(c, 1.0, 0.0, 560, 385, "USEFULL STORIESS", size=78, col=(1.0, 0.88, 0.42), rot=-0.015)
    engine.tag(
        c,
        1.0,
        0.0,
        560,
        515,
        "NAMMA BENGALURU DAILY",
        "News • Metro • Environment • 9 AM & 6 PM IST",
        rot=0.01,
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    surf.write_to_png(str(out_path))
    return out_path


def main() -> None:
    out_dir = ROOT_DIR / "assets" / "branding"
    av = render_avatar(out_dir / "profile_bengaluru_minimal.png")
    bn = render_banner(out_dir / "cover_banner.png")
    print(f"Generated:\n  {av}\n  {bn}")


if __name__ == "__main__":
    main()
