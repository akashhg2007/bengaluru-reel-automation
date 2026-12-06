"""Generate GrowKaz cutout-style profile avatar (1080x1080) and cover banner (1640x924)."""

from __future__ import annotations

import math
import os
from pathlib import Path

import cairo

from config import ROOT_DIR, ensure_skill_scripts_on_path

ensure_skill_scripts_on_path()
import engine  # noqa: E402


def render_avatar(out_path: Path) -> Path:
    """Render a circular-crop-safe 1080x1080 Instagram/YouTube profile avatar."""
    size = 1080
    engine.W, engine.H = size, size
    engine.FONT = "Segoe UI" if os.name == "nt" else "DejaVu Sans"

    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, size, size)
    c = cairo.Context(surf)

    m = engine.MOODS["dusk"]
    engine.sky(c, m)
    engine.stars(c, 0.55)
    # Huge warm sun centered behind head/shoulders for circular crop framing
    engine.sun(c, size * 0.5, size * 0.52, 320, m)

    # Distant dark mountain ridge framing the lower circle edge
    c.move_to(0, 860)
    for x, y in ((180, 790), (360, 845), (540, 780), (740, 850), (920, 795), (1080, 850)):
        c.line_to(x, y)
    c.line_to(size, size)
    c.line_to(0, size)
    c.close_path()
    c.set_source_rgba(*engine.hexc("4a2e52"))
    c.fill()

    # Original storyteller host character framed chest-up so face pops in small IG circle
    engine.CAST["_host"] = dict(
        skin="b",
        hair="curly",
        hair_col=engine.hexc("231915"),
        shirt=engine.hexc("f4ebd9"),
        jacket=engine.hexc("8f362d"),
        pants=engine.hexc("2e2a36"),
        shoes=engine.hexc("221c1a"),
        bandana=engine.hexc("e8a642"),
        stubble=True,
        mustache=False,
    )

    c.save()
    c.translate(size * 0.5, 1460)
    c.scale(2.55, 2.55)
    engine.character(c, "_host", 0.4, pose="hips", expr="happy", blink=False, flip=False, seed=3)
    c.restore()

    # Subtle golden spark particles & soft outer vignette
    engine.dust(c, 1.2, m["dust"])
    engine.vignette(c, 0.42)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    surf.write_to_png(str(out_path))
    return out_path


def render_banner(out_path: Path) -> Path:
    """Render a 1640x924 Facebook Page / YouTube banner in GrowKaz style."""
    bw, bh = 1640, 924
    engine.W, engine.H = bw, bh
    engine.FONT = "Segoe UI" if os.name == "nt" else "DejaVu Sans"

    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, bw, bh)
    c = cairo.Context(surf)

    m = engine.MOODS["dusk"]
    engine.sky(c, m)
    engine.stars(c, 0.5)
    engine.sun(c, bw * 0.72, bh * 0.52, 175, m)
    engine.cloud(c, 220, 170, 1.0, (*engine.hexc(m["near"])[:3], 0.48))
    engine.cloud(c, 1180, 140, 1.2, (*engine.hexc(m["near"])[:3], 0.42))

    # Ground and skyline
    c.rectangle(0, 740, bw, bh - 740)
    c.set_source_rgba(*engine.hexc("23152a"))
    c.fill()
    engine.skyline(c, 740, m, 0.0, True)

    # Storyteller character on the right
    engine.CAST["_host"] = dict(
        skin="b",
        hair="curly",
        hair_col=engine.hexc("231915"),
        shirt=engine.hexc("f4ebd9"),
        jacket=engine.hexc("8f362d"),
        pants=engine.hexc("2e2a36"),
        shoes=engine.hexc("221c1a"),
        bandana=engine.hexc("e8a642"),
        stubble=True,
    )
    c.save()
    c.translate(1220, 880)
    c.scale(1.32, 1.32)
    engine.character(c, "_host", 0.4, pose="present", expr="happy", blink=False, flip=True, seed=3)
    c.restore()

    engine.dust(c, 0.8, m["dust"])
    engine.vignette(c, 0.48)

    # Crisp left title & tagline
    engine.bigword(c, 1.0, 0.0, 560, 390, "USEFULL STORIESS", size=78, col=(1.0, 0.88, 0.42), rot=-0.015)
    engine.tag(c, 1.0, 0.0, 560, 515, "WHAT IF YOU WERE BORN AS...", "Daily Animated History Stories", rot=0.01)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    surf.write_to_png(str(out_path))
    return out_path


def main() -> None:
    out_dir = ROOT_DIR / "assets" / "branding"
    av = render_avatar(out_dir / "profile_avatar.png")
    bn = render_banner(out_dir / "cover_banner.png")
    print(f"Generated:\n  {av}\n  {bn}")


if __name__ == "__main__":
    main()
