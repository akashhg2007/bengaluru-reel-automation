"""9:16 vertical (1080x1920) adaptation layer on top of growkaz-cutout-tales/scripts/engine.py."""

from __future__ import annotations

import math
import os
import random
from functools import lru_cache
from pathlib import Path
from typing import Any

import cairo
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from config import ROOT_DIR, ensure_skill_scripts_on_path

ensure_skill_scripts_on_path()
import engine  # noqa: E402

# Configure engine globals for 9:16 Reels / Shorts
W, H, FPS = 1080, 1920, 30
FEET = 1520
FONTS_DIR = ROOT_DIR / "assets" / "fonts"

engine.W = W
engine.H = H
engine.FPS = FPS
engine.FONT = "Segoe UI" if os.name == "nt" else "Poppins"

random.seed(7)
engine.STARS = [(random.random() * (W + 240) - 120, random.random() * 720, random.random()) for _ in range(85)]
engine.DUST = [
    (random.random() * W, random.random() * H, random.uniform(1.2, 3.2), random.random() * 6.3, random.uniform(8, 22))
    for _ in range(90)
]

random.seed(11)
_skyline = []
_x = -260
while _x < W + 360:
    _w = random.randint(85, 175)
    _h = random.randint(180, 440)
    _skyline.append((_x, _w, _h, random.random()))
    _x += _w + random.randint(-12, 16)
engine.SKYLINE = _skyline
engine.SKYLINE2 = [(x + 48, w_ * 0.82, h_ * 0.72, r) for x, w_, h_, r in _skyline]


def register_cast(custom_cast: dict[str, dict[str, Any]] | None) -> None:
    """Register per-story original character definitions into engine.CAST."""
    if not custom_cast:
        return
    color_keys = ("hair_col", "shirt", "jacket", "tie", "pants", "shoes", "cap", "stetson", "band", "bandana")
    for name, spec in custom_cast.items():
        parsed = dict(spec)
        for ck in color_keys:
            val = parsed.get(ck)
            if isinstance(val, str):
                parsed[ck] = engine.hexc(val)
        engine.CAST[name] = parsed


def head_y(ch: dict[str, Any]) -> float:
    """Estimate head top-center Y coordinate for overlay/bubble placement."""
    chibi = engine.CAST[ch["n"]].get("chibi")
    return ch["y"] - (540 if chibi else 470) * ch["s"] * (0.62 if chibi else 1.0)


def C(
    n: str,
    x: float = 520,
    s: float = 1.48,
    pose: str = "idle",
    expr: str = "neutral",
    flip: bool = False,
    g: list[tuple[float, str]] | tuple = (),
    e: list[tuple[float, str]] | tuple = (),
    talk: list[tuple[float, float]] | tuple = (),
    y: float = FEET,
    sil: bool = False,
) -> dict[str, Any]:
    """Create a character placement spec tuned for 1080x1920 vertical framing."""
    return dict(n=n, x=x, s=s, pose=pose, expr=expr, flip=flip, g=list(g), e=list(e), talk=list(talk), y=y, sil=sil)


def pose_at(ch: dict[str, Any], lt: float) -> tuple[str, str | None, float]:
    """Interpolate character gesture transitions at local shot time lt."""
    cur = ch["pose"]
    for tt, p in ch["g"]:
        if lt >= tt:
            kk = engine.ease((lt - tt) / 0.45)
            if kk < 1:
                return cur, p, kk
            cur = p
    return cur, None, 0.0


def expr_at(ch: dict[str, Any], lt: float) -> str:
    """Return active expression key at local shot time lt."""
    ex = ch["expr"]
    for tt, x in ch["e"]:
        if lt >= tt:
            ex = x
    return ex


def ease_expo_out(x: float) -> float:
    x = engine.clamp(x)
    return 0.0 if x <= 0.0 else (1.0 if x >= 1.0 else 1.0 - (2.0 ** (-10.0 * x)))


def ease_power3_in(x: float) -> float:
    x = engine.clamp(x)
    return x * x * x


def spring_scale(lt: float, t0: float, enter_d: float = 0.34, t1: float | None = None) -> float:
    """Premium damped-spring entrance with crisp 40%-faster exit."""
    if lt < t0:
        return 0.0
    if t1 is not None and lt > t1:
        return 0.0
    u = engine.clamp((lt - t0) / max(0.05, enter_d))
    # Damped overshoot ~8% settling cleanly
    s = 1.0 - math.exp(-7.0 * u) * math.cos(u * 4.8)
    s = engine.clamp(s * 1.02, 0.0, 1.12)
    if t1 is not None:
        exit_d = max(0.14, enter_d * 0.55)
        if lt > t1 - exit_d:
            s *= 1.0 - ease_power3_in((lt - (t1 - exit_d)) / exit_d)
    return max(0.0, s)


def draw_char_v(c: cairo.Context, ch: dict[str, Any], t: float, lt: float, seed: int) -> None:
    """Draw a character (or crisp silhouette) at vertical coordinates with secondary breathing/nod."""
    p1, p2, k = pose_at(ch, lt)
    ex = expr_at(ch, lt)
    blink = ((t + seed * 1.37) % 3.6) < 0.13
    talking = any(a <= lt <= b for a, b in ch["talk"])
    if talking and int(lt * 8) % 2 == 0:
        engine.EXPR["_talk"] = dict(engine.EXPR[ex])
        engine.EXPR["_talk"]["mouth_o"] = True
        ex = "_talk"

    # Secondary acting follow-through (breathing & micro head-nod cadence while speaking)
    bob_y = math.sin(t * 3.1 + seed) * 2.4
    lean_rad = math.sin(lt * 6.8 + seed) * 0.014 if talking else math.sin(t * 1.3 + seed) * 0.006

    if ch.get("sil"):
        # Render into an offscreen buffer so any CAST rig becomes a clean dark silhouette
        buf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
        bc = cairo.Context(buf)
        bc.translate(ch["x"], ch["y"] + bob_y)
        bc.scale(ch["s"], ch["s"])
        engine.character(bc, ch["n"], t, p1, ex, blink, ch["flip"], p2, k, seed)
        c.save()
        c.set_source_rgb(0.08, 0.05, 0.10)
        c.mask_surface(buf, 0, 0)
        c.restore()
        return

    c.save()
    c.translate(ch["x"], ch["y"])
    # Anchor shadow firmly on floor, animate upper body gently above anchor
    c.save()
    c.scale(ch["s"], ch["s"] * 0.16)
    c.arc(0, 0, 110, 0, 6.3)
    c.set_source_rgba(0, 0, 0, 0.24)
    c.fill()
    c.restore()

    c.translate(0, bob_y)
    c.rotate(lean_rad)
    c.scale(ch["s"], ch["s"])
    engine.character(c, ch["n"], t, p1, ex, blink, ch["flip"], p2, k, seed)
    c.restore()


# ======================= 9:16 SETS =======================

def vset_apt(c: cairo.Context, t: float, mood: str = "dusk", couch_: bool = True, lamp_: bool = True) -> None:
    m = engine.MOODS[mood]
    wall_col = engine.hexc("c9a98a") if mood != "night" else engine.hexc("5f5069")
    engine.wall(c, wall_col, engine.hexc("9a6a4a"), fy=1450)
    engine.window(c, 500, 320, 440, 400, m, t)
    engine.frame_pic(c, 120, 360, 170, 140, engine.hexc("e0b070"))
    engine.frame_pic(c, 320, 400, 110, 150, engine.hexc("8ab0c0"))
    if couch_:
        engine.couch(c, 50, 1470, engine.hexc("5a7a8a"))
    if lamp_:
        engine.lamp(c, 920, 1450)
    engine.plant(c, 770, 1450)


def vset_night(c: cairo.Context, t: float) -> None:
    vset_apt(c, t, mood="night", couch_=False, lamp_=True)
    c.set_source_rgba(0.05, 0.05, 0.15, 0.26)
    c.paint()


def vset_office(c: cairo.Context, t: float, mood: str = "day") -> None:
    m = engine.MOODS[mood]
    engine.wall(c, engine.hexc("b9c4cc"), engine.hexc("6a6a72"), fy=1450)
    engine.window(c, 500, 300, 450, 410, m, t)
    for i in range(9):
        c.rectangle(500, 312 + i * 44, 450, 6)
        c.set_source_rgba(0.95, 0.95, 0.95, 0.5)
        c.fill()
    engine.frame_pic(c, 110, 360, 230, 155, engine.hexc("e0c060"))
    engine.rrect(c, 140, 390, 170, 95, 2)
    c.set_source_rgba(*engine.hexc("7ab06a"))
    c.fill()
    c.move_to(150, 470)
    c.line_to(195, 440)
    c.line_to(240, 455)
    c.line_to(295, 402)
    engine.stroke(c, 5, (1, 1, 1))
    engine.plant(c, 160, 1450)


def vset_street(c: cairo.Context, t: float, mood: str = "dusk", lamps: bool = True) -> None:
    m = engine.MOODS[mood]
    engine.sky(c, m)
    if mood == "night":
        engine.stars(c, 0.65)
        engine.sun(c, 780, 480, 65, m, True)
    else:
        engine.sun(c, 760, 860, 90, m)
    engine.cloud(c, 140 + t * 6, 360, 0.95, (*engine.hexc(m["near"])[:3], 0.45))
    engine.cloud(c, 640 + t * 4, 280, 1.1, (*engine.hexc(m["near"])[:3], 0.4))
    engine.skyline(c, 1340, m, t, True)
    engine.skyline(c, 1380, m, t, False)
    # Sidewalk & road
    c.rectangle(-200, 1380, W + 400, 80)
    c.set_source_rgba(*engine.hexc("8a8a90"))
    c.fill()
    c.move_to(-200, 1380)
    c.line_to(W + 200, 1380)
    engine.stroke(c, 3)
    g = cairo.LinearGradient(0, 1460, 0, H)
    g.add_color_stop_rgba(0, *engine.hexc("4a4a54"))
    g.add_color_stop_rgba(1, *engine.hexc("2e2e36"))
    c.rectangle(-200, 1460, W + 400, H)
    c.set_source(g)
    c.fill()
    c.move_to(-200, 1460)
    c.line_to(W + 200, 1460)
    engine.stroke(c, 3)
    for i in range(-1, 8):
        engine.rrect(c, i * 190, 1660, 100, 12, 4)
        c.set_source_rgba(0.95, 0.85, 0.5, 0.78)
        c.fill()
    if lamps:
        for lx in (140, 900):
            if mood != "day":
                engine.glow(c, lx + 36, 980, 50, (1, 0.85, 0.5), 0.5, 5)
            engine.rrect(c, lx - 7, 980, 14, 410, 4)
            engine.fs(c, engine.hexc("2e2e36"))
            c.move_to(lx, 990)
            c.curve_to(lx, 960, lx + 28, 955, lx + 44, 965)
            engine.stroke(c, 8, engine.hexc("2e2e36"))
            engine.rrect(c, lx + 26, 962, 34, 18, 6)
            engine.fs(c, engine.hexc("ffe0a0"))


def _mountains(c: cairo.Context, base: float, pts: list[tuple[float, float]], col: tuple) -> None:
    c.move_to(-200, base)
    for x, y in pts:
        c.line_to(x, y)
    c.line_to(W + 200, base)
    c.line_to(W + 200, H)
    c.line_to(-200, H)
    c.close_path()
    c.set_source_rgba(*col)
    c.fill()


def _wooden_building(c: cairo.Context, x: float, w: float, h: float, col: tuple, sign: str | None = None) -> None:
    gy = 1360
    trim = engine.hexc("3c2a24")
    engine.rrect(c, x, gy - h, w, h, 2)
    engine.fs(c, col, 3)
    engine.rrect(c, x - 8, gy - h - 16, w + 16, 22, 3)
    engine.fs(c, trim, 3)
    for i in range(int(w // 75)):
        wx = x + 22 + i * 75
        if wx + 36 > x + w - 10:
            break
        engine.rrect(c, wx, gy - h + 52, 36, 48, 3)
        engine.fs(c, engine.hexc("f2c46d"), 2.6)
    engine.poly(c, [(x - 12, gy - 112), (x + w + 12, gy - 112), (x + w + 4, gy - 92), (x - 4, gy - 92)])
    engine.fs(c, trim, 3)
    engine.rrect(c, x + w / 2 - 26, gy - 84, 52, 84, 3)
    engine.fs(c, engine.hexc("5a3a2c"), 3)
    if sign:
        engine.rrect(c, x + w / 2 - 64, gy - h + 8, 128, 30, 4)
        engine.fs(c, engine.hexc("efe2c4"), 2.6)
        engine.text_c(c, sign, x + w / 2, gy - h + 30, 18)


def vset_western(c: cairo.Context, t: float, mood: str = "dusk") -> None:
    m = engine.MOODS[mood]
    engine.sky(c, m)
    if mood == "night":
        engine.stars(c, 0.7)
        engine.sun(c, 740, 500, 75, m, True)
    else:
        engine.sun(c, 740, 880, 105, m)
    engine.cloud(c, 130 + t * 6, 360, 0.95, (*engine.hexc(m["near"])[:3], 0.5))
    engine.cloud(c, 650 + t * 4, 280, 1.1, (*engine.hexc(m["near"])[:3], 0.45))
    _mountains(
        c,
        1360,
        [(-150, 1140), (140, 990), (350, 1160), (590, 960), (830, 1120), (1180, 1010)],
        engine.hexc(m["far"]),
    )
    _mountains(
        c,
        1360,
        [(-150, 1240), (240, 1170), (540, 1250), (860, 1150), (1200, 1230)],
        engine.hexc(m["near"]),
    )
    _wooden_building(c, 20, 260, 290, engine.hexc("a8705a"), "INN")
    _wooden_building(c, 810, 250, 270, engine.hexc("8e6a5e"), "MARKET")
    g = cairo.LinearGradient(0, 1360, 0, H)
    g.add_color_stop_rgba(0, *engine.hexc("c98a5a"))
    g.add_color_stop_rgba(1, *engine.hexc("8e5a3c"))
    c.rectangle(-200, 1360, W + 400, H)
    c.set_source(g)
    c.fill()
    c.move_to(-200, 1360)
    c.line_to(W + 200, 1360)
    engine.stroke(c, 3)


def vset_stage(c: cairo.Context, t: float, mood: str = "night") -> None:
    c.set_source_rgba(*engine.hexc("241a2a"))
    c.paint()
    engine.glow(c, W / 2, 900, 220, (1, 0.85, 0.6), 0.48, 4)
    g = cairo.LinearGradient(0, 1460, 0, H)
    g.add_color_stop_rgba(0, *engine.hexc("8a5a3a"))
    g.add_color_stop_rgba(1, *engine.hexc("4a2e20"))
    c.rectangle(0, 1460, W, H)
    c.set_source(g)
    c.fill()
    c.move_to(0, 1460)
    c.line_to(W, 1460)
    engine.stroke(c, 3)
    for s in (-1, 1):
        x0 = 0 if s < 0 else W
        for i in range(4):
            xx = x0 - s * (i * 44) if s > 0 else i * 44
            c.move_to(xx, 0)
            c.curve_to(xx + 25, 480, xx - 18, 980, xx + 8, 1480)
            c.line_to(xx + 44, 1480)
            c.curve_to(xx + 18, 980, xx + 62, 480, xx + 42, 0)
            c.close_path()
            engine.fs(c, engine.hexc("9a2a2a") if i % 2 else engine.hexc("7a1e22"), 2.5)
    for i in range(9):
        xx = i * 140 - 20
        c.move_to(xx, 0)
        c.curve_to(xx + 35, 95, xx + 105, 95, xx + 140, 0)
        c.close_path()
        engine.fs(c, engine.hexc("8a2226"), 2.5)


def vset_dinner(c: cairo.Context, t: float, mood: str = "night") -> None:
    m = engine.MOODS[mood]
    engine.wall(c, engine.hexc("b98a6a"), engine.hexc("7a5236"), fy=1450)
    engine.window(c, 340, 320, 400, 350, m, t)
    engine.glow(c, W / 2, 240, 70, (1, 0.85, 0.5), 0.5, 5)
    c.move_to(W / 2, 0)
    c.line_to(W / 2, 230)
    engine.stroke(c, 3)
    engine.poly(c, [(W / 2 - 60, 260), (W / 2 + 60, 260), (W / 2 + 30, 220), (W / 2 - 30, 220)])
    engine.fs(c, engine.hexc("f2d79a"))


def vset_roof(c: cairo.Context, t: float, mood: str = "dusk") -> None:
    m = engine.MOODS[mood]
    engine.sky(c, m)
    engine.sun(c, W * 0.52, 920, 175, m)
    engine.stars(c, 0.35)
    engine.skyline(c, 1420, m, t, True)
    c.rectangle(-100, 1420, W + 200, H)
    c.set_source_rgb(0.1, 0.06, 0.11)
    c.fill()
    for x in (110, 820):
        engine.rrect(c, x, 1345, 130, 75, 4)
        c.set_source_rgb(0.1, 0.06, 0.11)
        c.fill()


def vset_silhouette(c: cairo.Context, t: float, mood: str = "gold") -> None:
    m = engine.MOODS[mood]
    engine.sky(c, m)
    engine.stars(c, 0.35)
    engine.sun(c, W * 0.5, 960, 270, m)
    c.rectangle(-100, 1460, W + 200, H)
    c.set_source_rgb(0.08, 0.05, 0.10)
    c.fill()


def vset_plain(c: cairo.Context, t: float, a: str = "3a2a4a", b: str = "140c18") -> None:
    engine.plain(c, a, b)


def _tree(c: cairo.Context, x: float, y: float, scale: float, trunk_col: tuple, leaf_col: tuple) -> None:
    """Draw a layered flat-vector cutout tree canopy."""
    c.save()
    c.translate(x, y)
    c.scale(scale, scale)
    engine.rrect(c, -18, -190, 36, 190, 6)
    engine.fs(c, trunk_col, 3)
    for dx, dy, r, shade_k in (
        (-55, -210, 68, 0.85),
        (55, -205, 64, 0.85),
        (0, -255, 84, 1.0),
        (-36, -165, 54, 0.92),
        (40, -165, 52, 0.92),
    ):
        col = leaf_col if shade_k == 1.0 else engine.darker(leaf_col, shade_k)
        c.new_sub_path()
        c.arc(dx, dy, r, 0, 6.3)
        engine.fs(c, col, 3)
    c.restore()


def vset_bengaluru_park(c: cairo.Context, t: float, mood: str = "day") -> None:
    """Lush Bengaluru park / tree-cover scene (Cubbon / Lalbagh inspired)."""
    m = engine.MOODS.get(mood, engine.MOODS["day"])
    engine.sky(c, m)
    if mood == "night":
        engine.stars(c, 0.65)
        engine.sun(c, 780, 480, 70, m, True)
    else:
        engine.sun(c, 740, 680, 105, m)
    engine.cloud(c, 160 + t * 5, 340, 0.9, (*engine.hexc(m["near"])[:3], 0.45))
    engine.cloud(c, 680 + t * 4, 270, 1.05, (*engine.hexc(m["near"])[:3], 0.4))
    _mountains(
        c,
        1390,
        [(-120, 1250), (180, 1140), (490, 1220), (820, 1130), (1180, 1240)],
        engine.hexc("3d6647") if mood == "day" else engine.hexc(m["far"]),
    )
    leaf_base = engine.hexc("4d8c4a") if mood != "night" else engine.hexc("254d38")
    trunk = engine.hexc("6b442a")
    _tree(c, 170, 1410, 1.35, trunk, leaf_base)
    _tree(c, 920, 1410, 1.4, trunk, engine.darker(leaf_base, 0.9))
    _tree(c, 540, 1390, 0.95, trunk, engine.darker(leaf_base, 0.8))
    # Lush lawn & paved park walkway
    g = cairo.LinearGradient(0, 1390, 0, H)
    g.add_color_stop_rgba(0, *engine.hexc("5d9448" if mood != "night" else "24462c"))
    g.add_color_stop_rgba(1, *engine.hexc("3a642c" if mood != "night" else "162b1c"))
    c.rectangle(-200, 1390, W + 400, H)
    c.set_source(g)
    c.fill()
    c.move_to(-200, 1390)
    c.line_to(W + 200, 1390)
    engine.stroke(c, 3)
    # Wooden park bench on left
    engine.rrect(c, 70, 1330, 270, 44, 6)
    engine.fs(c, engine.hexc("9a653e"))
    engine.rrect(c, 60, 1384, 290, 26, 6)
    engine.fs(c, engine.hexc("b0764a"))
    for lx in (90, 305):
        engine.rrect(c, lx, 1410, 18, 48, 3)
        engine.fs(c, engine.hexc("4a3222"))


def vset_bengaluru_lake(c: cairo.Context, t: float, mood: str = "dusk") -> None:
    """Bengaluru lakeside / water conservation scene."""
    m = engine.MOODS.get(mood, engine.MOODS["dusk"])
    engine.sky(c, m)
    if mood == "night":
        engine.stars(c, 0.7)
        engine.sun(c, 540, 620, 80, m, True)
    else:
        engine.sun(c, 540, 920, 130, m)
    engine.cloud(c, 150 + t * 5, 360, 0.95, (*engine.hexc(m["near"])[:3], 0.45))
    engine.skyline(c, 1180, m, t, True)
    # Lake water band
    wg = cairo.LinearGradient(0, 1180, 0, 1460)
    wg.add_color_stop_rgba(0, *engine.hexc("4d7da6" if mood == "day" else "3e4e78"))
    wg.add_color_stop_rgba(1, *engine.hexc("2b4f6e" if mood == "day" else "242b4d"))
    c.rectangle(-200, 1180, W + 400, 280)
    c.set_source(wg)
    c.fill()
    for i in range(6):
        rx = 260 + math.sin(t * 1.4 + i) * 35
        ry = 1220 + i * 36
        engine.rrect(c, rx, ry, 540 - i * 48, 8, 4)
        c.set_source_rgba(1.0, 0.88, 0.65, 0.28)
        c.fill()
    # Green shore & boardwalk foreground
    c.rectangle(-200, 1430, W + 400, 45)
    engine.fs(c, engine.hexc("4c7a3e"))
    fg = cairo.LinearGradient(0, 1475, 0, H)
    fg.add_color_stop_rgba(0, *engine.hexc("7c573c"))
    fg.add_color_stop_rgba(1, *engine.hexc("4d3322"))
    c.rectangle(-200, 1475, W + 400, H)
    c.set_source(fg)
    c.fill()
    c.move_to(-200, 1475)
    c.line_to(W + 200, 1475)
    engine.stroke(c, 3)


def vset_bengaluru_metro(c: cairo.Context, t: float, mood: str = "dusk") -> None:
    """Bengaluru Namma Metro elevated viaduct + lush avenue scene."""
    vset_street(c, t, mood=mood, lamps=False)
    # Elevated concrete metro viaduct & moving train
    c.rectangle(-200, 1080, W + 400, 38)
    engine.fs(c, engine.hexc("6e6a7a"))
    for px in (200, 860):
        engine.rrect(c, px - 24, 1118, 48, 268, 4)
        engine.fs(c, engine.hexc("5b5766"))
    train_x = ((t * 160) % (W + 760)) - 520
    engine.rrect(c, train_x, 1012, 460, 66, 14)
    engine.fs(c, engine.hexc("ebe7f2"))
    c.rectangle(train_x + 12, 1052, 436, 12)
    c.set_source_rgba(*engine.hexc("8e3d9e"))
    c.fill()
    for wx in range(6):
        engine.rrect(c, train_x + 28 + wx * 68, 1024, 46, 22, 4)
        engine.fs(c, engine.hexc("ffe28a"), 2.0)
    _tree(c, 110, 1390, 0.8, engine.hexc("5a3b26"), engine.hexc("3f7a44"))
    _tree(c, 960, 1390, 0.8, engine.hexc("5a3b26"), engine.hexc("3f7a44"))


def vset_bengaluru_vidhana(c: cairo.Context, t: float, mood: str = "dusk") -> None:
    """Bengaluru Vidhana Soudha dusk/night monument scene."""
    m = engine.MOODS.get(mood, engine.MOODS["dusk"])
    engine.sky(c, m)
    if mood == "night":
        engine.stars(c, 0.7)
        engine.sun(c, 540, 560, 85, m, True)
    else:
        engine.sun(c, 540, 960, 145, m)
    engine.cloud(c, 150 + t * 4, 340, 0.95, (*engine.hexc(m["near"])[:3], 0.42))
    engine.cloud(c, 740 + t * 3, 280, 1.05, (*engine.hexc(m["near"])[:3], 0.36))

    # Distant garden-city horizon
    _mountains(
        c,
        1360,
        [(-120, 1240), (180, 1170), (540, 1220), (860, 1165), (1180, 1245)],
        engine.hexc(m["far"]),
    )

    # Vidhana Soudha facade centered cleanly above character ground
    base_y = 1350
    stone = engine.hexc("dfb673" if mood != "night" else "9c7d4d")
    dark_stone = engine.darker(stone, 0.78)
    win_glow = engine.hexc("ffe38e")

    # Side wings
    engine.rrect(c, 70, base_y - 165, 940, 165, 4)
    engine.fs(c, stone, 3)
    for wx in range(10):
        xx = 104 + wx * 88
        if 370 < xx < 660:
            continue
        engine.rrect(c, xx, base_y - 128, 30, 48, 8)
        engine.fs(c, win_glow, 2)
        engine.rrect(c, xx, base_y - 62, 30, 42, 6)
        engine.fs(c, dark_stone, 2)

    # Central elevated block, portico columns, and Neo-Dravidian dome + chhatris
    engine.rrect(c, 325, base_y - 240, 430, 240, 4)
    engine.fs(c, stone, 3)
    for cx in range(365, 725, 58):
        engine.rrect(c, cx, base_y - 155, 20, 155, 2)
        engine.fs(c, engine.hexc("f2d08f" if mood != "night" else "bfa068"), 2.4)
    # Central dome & flanking chhatris
    for dx, r_dome in ((390, 38), (690, 38), (540, 78)):
        c.new_sub_path()
        c.arc(dx, base_y - 240, r_dome, math.pi, 0)
        c.close_path()
        engine.fs(c, dark_stone, 3)
        engine.rrect(c, dx - 6, base_y - 240 - r_dome - 20, 12, 22, 3)
        engine.fs(c, engine.hexc("f5cf6e"), 2)

    # Lush front avenue lawn & garden trees
    g = cairo.LinearGradient(0, 1350, 0, H)
    g.add_color_stop_rgba(0, *engine.hexc("4d8442" if mood != "night" else "1f3d26"))
    g.add_color_stop_rgba(1, *engine.hexc("2f5728" if mood != "night" else "122416"))
    c.rectangle(-200, 1350, W + 400, H)
    c.set_source(g)
    c.fill()
    c.move_to(-200, 1350)
    c.line_to(W + 200, 1350)
    engine.stroke(c, 3)
    _tree(c, 110, 1380, 1.0, engine.hexc("5b3b24"), engine.hexc("3d7a44"))
    _tree(c, 965, 1380, 1.0, engine.hexc("5b3b24"), engine.hexc("3d7a44"))


def vset_bengaluru_blossom(c: cairo.Context, t: float, mood: str = "day") -> None:
    """Bengaluru Tabebuia pink blossom avenue with gently drifting petals."""
    vset_bengaluru_park(c, t, mood=mood)
    pink1 = engine.hexc("f493bd")
    pink2 = engine.hexc("fad0e2")
    pink3 = engine.hexc("df6a9f")
    # Lush blossom clusters across park tree crowns
    clusters = (
        (115, 1085, 36, pink1),
        (215, 1045, 42, pink2),
        (165, 1140, 32, pink3),
        (865, 1060, 40, pink1),
        (955, 1110, 36, pink2),
        (905, 1020, 30, pink3),
        (540, 1145, 28, pink2),
    )
    for bx, by, r, col in clusters:
        c.new_sub_path()
        c.arc(bx, by, r, 0, math.tau)
        c.set_source_rgba(*col[:3], 0.92)
        c.fill()
    # Animated falling pink petals drifting gently across the frame
    for i in range(24):
        px = ((i * 113 + t * (28 + (i % 4) * 9) + math.sin(t * 2.1 + i) * 24) % (W + 80)) - 40
        py = ((i * 167 + t * (62 + (i % 5) * 14)) % 1420) + 120
        c.save()
        c.translate(px, py)
        c.rotate(t * 1.4 + i)
        c.scale(1.6, 0.8)
        c.arc(0, 0, 5.5, 0, math.tau)
        c.set_source_rgba(*pink2[:3], 0.85)
        c.fill()
        c.restore()


def vset_bengaluru_rain(c: cairo.Context, t: float, mood: str = "dusk") -> None:
    """Bengaluru monsoon evening street with animated raindrops and warm puddle reflections."""
    rain_m = dict(engine.MOODS.get(mood, engine.MOODS["dusk"]))
    rain_m["sky1"] = "2b384e"
    rain_m["sky2"] = "4b5d78"
    engine.sky(c, rain_m)
    engine.cloud(c, 160 + t * 8, 300, 1.15, (*engine.hexc("677691")[:3], 0.72))
    engine.cloud(c, 690 + t * 6, 250, 1.3, (*engine.hexc("54637c")[:3], 0.72))
    engine.skyline(c, 1340, rain_m, t, True)

    # Wet asphalt avenue & glowing warm streetlamps
    c.rectangle(-200, 1340, W + 400, H)
    engine.fs(c, engine.hexc("232936"))
    for lx in (175, 905):
        engine.rrect(c, lx - 6, 980, 12, 360, 3)
        engine.fs(c, engine.hexc("3d4454"), 2)
        engine.glow(c, lx, 985, 85, (1.0, 0.88, 0.55), 0.35, 3)
        c.arc(lx, 985, 16, 0, math.tau)
        engine.fs(c, engine.hexc("ffe89e"), 2)

    # Road puddle ripples
    for px, py, rad in ((310, 1520, 48), (770, 1465, 40)):
        r_anim = rad + (t * 28) % 24
        c.save()
        c.translate(px, py)
        c.scale(2.2, 0.55)
        c.arc(0, 0, r_anim, 0, math.tau)
        c.set_source_rgba(0.62, 0.80, 0.96, max(0.08, 0.45 - ((t * 28) % 24) / 60.0))
        c.set_line_width(2.5)
        c.stroke()
        c.restore()

    # Crisp diagonal falling monsoon rain streaks
    c.set_source_rgba(0.76, 0.89, 1.0, 0.42)
    c.set_line_width(2.0)
    for i in range(65):
        rx = ((i * 97 - t * 180) % (W + 160)) - 80
        ry = ((i * 193 + t * 920) % (H + 120)) - 60
        c.move_to(rx, ry)
        c.line_to(rx - 10, ry + 34)
        c.stroke()


VSETS = {
    "apt": vset_apt,
    "night": vset_night,
    "office": vset_office,
    "street": vset_street,
    "western": vset_western,
    "stage": vset_stage,
    "dinner": vset_dinner,
    "roof": vset_roof,
    "silhouette": vset_silhouette,
    "plain": vset_plain,
    "bengaluru_park": vset_bengaluru_park,
    "bengaluru_lake": vset_bengaluru_lake,
    "bengaluru_metro": vset_bengaluru_metro,
    "bengaluru_vidhana": vset_bengaluru_vidhana,
    "bengaluru_blossom": vset_bengaluru_blossom,
    "bengaluru_rain": vset_bengaluru_rain,
}


# ======================= SAFE-ZONE 9:16 OVERLAYS =======================

def _safe_x(x: float, margin: float = 210) -> float:
    return engine.clamp(x, margin, W - margin - 40)


def _safe_y(y: float) -> float:
    return engine.clamp(y, 260, 1450)


def v_tag(c: cairo.Context, t: float, t0: float, x: float, y: float, title: str, sub: str | None = None, rot: float = -0.04) -> None:
    engine.tag(c, t, t0, _safe_x(x, 220), _safe_y(y), title, sub, rot)


def v_stamp(
    c: cairo.Context,
    t: float,
    t0: float,
    x: float,
    y: float,
    txt: str,
    rot: float = 0.06,
    col: tuple = (0.78, 0.15, 0.13, 1),
    size: int = 34,
) -> None:
    engine.stamp(c, t, t0, _safe_x(x, 220), _safe_y(y), txt, rot, col, size)


def v_speech(
    c: cairo.Context,
    lt: float,
    ch: dict[str, Any],
    t0: float,
    t1: float,
    txt: str,
    dx: float = 0,
    dy: float = -180,
    think: bool = False,
    size: int = 32,
    maxw: int = 500,
) -> None:
    hx, hy = ch["x"], head_y(ch)
    bx = engine.clamp(hx + dx, 300, 740)
    by = engine.clamp(hy + dy, 300, 820)
    engine.bubble(c, lt, t0, t1, bx, by, txt, tip=(hx - bx, hy - by - 25), size=size, maxw=maxw, think=think)


def v_caption(
    c: cairo.Context,
    t: float,
    t0: float,
    t1: float,
    txt: str,
    y: float = 1340,
    size: int = 40,
    col: tuple = (1, 1, 1),
) -> None:
    """Safe-width vertical caption ribbon wrapping within 760px."""
    if t < t0 or t > t1:
        return
    s = engine.pop(t, t0, 0.28) * (1 - engine.ease((t - (t1 - 0.2)) / 0.2))
    lines = engine.wrap(c, txt, size, 760)
    engine.font(c, size)
    lw = max(c.text_extents(l).x_advance for l in lines)
    h = len(lines) * size * 1.25 + 32
    yy = engine.clamp(y, 280, 1430)
    c.save()
    c.translate(W * 0.48, yy)
    c.scale(engine.S(s), engine.S(s))
    c.rotate(-0.01)
    engine.rrect(c, -lw / 2 - 34, -h / 2, lw + 68, h, 14)
    c.set_source_rgba(0.08, 0.06, 0.1, 0.86)
    c.fill()
    for i, l in enumerate(lines):
        engine.text_c(c, l, 0, -h / 2 + 16 + size * 0.95 + i * size * 1.25, size, col)
    c.restore()


def v_bigword(
    c: cairo.Context,
    t: float,
    t0: float,
    x: float,
    y: float,
    txt: str,
    size: int = 68,
    col: tuple = (1, 1, 1),
    rot: float = -0.025,
    t1: float | None = None,
) -> None:
    """Wrap big display text across lines if wider than 780px in 9:16."""
    if t < t0 or (t1 and t > t1):
        return
    lines = engine.wrap(c, txt, size, 780)
    yy = _safe_y(y)
    xx = engine.clamp(x, 260, 820)
    line_step = size * 1.15
    start_y = yy - (len(lines) - 1) * line_step * 0.5
    for idx, line in enumerate(lines):
        engine.bigword(c, t, t0, xx, start_y + idx * line_step, line, size, col, rot, t1)


def v_rating(c: cairo.Context, t: float, t0: float, x: float, y: float, label: str, stars: int = 5) -> None:
    """5-star rating widget ported from GrowKaz scene.py."""
    if t < t0:
        return
    xx = _safe_x(x, 200)
    yy = _safe_y(y)
    c.save()
    c.translate(xx, yy)
    a = engine.clamp((t - t0) / 0.25)
    engine.font(c, 32, True)
    e = c.text_extents(label)
    c.move_to(-e.width / 2 - e.x_bearing + 3, 3)
    c.set_source_rgba(0, 0, 0, 0.45 * a)
    c.show_text(label)
    c.move_to(-e.width / 2 - e.x_bearing, 0)
    c.set_source_rgba(1, 1, 1, a)
    c.show_text(label)
    for i in range(stars):
        s = engine.back_out((t - t0 - 0.22 - i * 0.12) / 0.25)
        if s <= 0:
            continue
        c.save()
        c.translate(-96 + i * 48, 44)
        c.scale(engine.S(s), engine.S(s))
        pts = []
        for j in range(10):
            ang = -math.pi / 2 + j * math.pi / 5
            rr = 20 if j % 2 == 0 else 9
            pts.append((rr * math.cos(ang), rr * math.sin(ang)))
        engine.poly(c, pts)
        c.set_source_rgba(1, 0.84, 0.3, 1)
        c.fill_preserve()
        engine.stroke(c, 2.4)
        c.restore()
    c.restore()


def v_card(
    c: cairo.Context,
    t: float,
    t0: float,
    x: float,
    y: float,
    title: str,
    lines_: list[str],
    w: float = 680,
    rot: float = -0.02,
    paper: bool = True,
    t1: float | None = None,
) -> None:
    engine.card(c, t, t0, engine.clamp(x, 380, 700), engine.clamp(y, 380, 1280), title, lines_, min(w, 720), rot, paper, t1)


def v_qlist(
    c: cairo.Context,
    lt: float,
    x: float,
    y: float,
    title: str,
    items: list[tuple[float, str, str | None]],
    w: float = 700,
    paper: bool = True,
    rot: float = -0.02,
    t0: float = 0,
) -> None:
    """Vertical checklist card adapted from money_explainer.py."""
    if lt < t0:
        return
    w = min(w, 720)
    s = engine.pop(lt, t0, 0.32)
    h = 110 + len(items) * 62
    c.save()
    c.translate(engine.clamp(x, 380, 700), engine.clamp(y, 400, 1220))
    c.rotate(rot)
    c.scale(engine.S(s), engine.S(s))
    engine.shadow_rect(c, -w / 2, -h / 2, w, h, 10)
    engine.rrect(c, -w / 2, -h / 2, w, h, 10)
    engine.fs(c, engine.hexc("f6ecd6") if paper else engine.hexc("2f4a3a"), 4)
    tc = engine.LINE if paper else (0.97, 0.97, 0.92)
    engine.text_c(c, title, 0, -h / 2 + 62, 34, tc)
    c.move_to(-w / 2 + 36, -h / 2 + 84)
    c.line_to(w / 2 - 36, -h / 2 + 84)
    engine.stroke(c, 2.5, tc)
    for i, (tt, txt, mark) in enumerate(items):
        k = engine.clamp((lt - tt) / 0.25)
        if k <= 0:
            continue
        yy = -h / 2 + 138 + i * 62
        engine.font(c, 28, False)
        c.move_to(-w / 2 + 92, yy)
        c.set_source_rgba(tc[0], tc[1], tc[2], k)
        c.show_text(txt)
        ms = engine.back_out((lt - tt) / 0.3)
        c.save()
        c.translate(-w / 2 + 56, yy - 10)
        c.scale(engine.S(ms), engine.S(ms))
        if mark == "check":
            c.arc(0, 0, 18, 0, 6.3)
            c.set_source_rgba(*engine.hexc("5a9a4a"))
            c.fill()
            c.move_to(-8, 0)
            c.line_to(-2, 7)
            c.line_to(9, -7)
            engine.stroke(c, 4.5, (1, 1, 1))
        elif mark == "x":
            c.arc(0, 0, 18, 0, 6.3)
            c.set_source_rgba(*engine.hexc("c4403a"))
            c.fill()
            c.move_to(-7, -7)
            c.line_to(7, 7)
            c.move_to(7, -7)
            c.line_to(-7, 7)
            engine.stroke(c, 4.5, (1, 1, 1))
        elif mark == "q":
            c.arc(0, 0, 18, 0, 6.3)
            c.set_source_rgba(*engine.hexc("e0a030"))
            c.fill()
            engine.text_c(c, "?", 0, 10, 26, (1, 1, 1))
        else:
            c.arc(0, 0, 7, 0, 6.3)
            c.set_source_rgba(*tc[:3], 1)
            c.fill()
        c.restore()
    c.restore()


def v_counter(
    c: cairo.Context,
    t: float,
    t0: float,
    t1: float,
    x: float,
    y: float,
    a: float,
    b: float,
    prefix: str = "$",
    size: int = 84,
    col: tuple = (1, 0.86, 0.35),
) -> None:
    engine.counter(c, t, t0, t1, _safe_x(x, 220), _safe_y(y), a, b, prefix, size, col)


def v_icon(
    c: cairo.Context,
    t: float,
    t0: float,
    x: float,
    y: float,
    kind: str,
    s: float = 1.0,
    t1: float | None = None,
) -> None:
    xx = _safe_x(x, 160)
    yy = _safe_y(y)
    if kind in ("tree", "leaf", "drop", "metro"):
        if t < t0 or (t1 and t > t1):
            return
        k = engine.pop(t, t0) * s
        if t1:
            k *= 1 - engine.ease((t - (t1 - 0.2)) / 0.2)
        c.save()
        c.translate(xx, yy + math.sin(t * 2 + xx) * 4)
        c.scale(engine.S(k), engine.S(k))
        if kind in ("tree", "leaf"):
            engine.rrect(c, -12, 12, 24, 58, 4)
            engine.fs(c, engine.hexc("6e462a"))
            for dx, dy, r in ((-28, -12, 34), (28, -12, 34), (0, -40, 42)):
                c.new_sub_path()
                c.arc(dx, dy, r, 0, 6.3)
                engine.fs(c, engine.hexc("4ea352"))
        elif kind == "drop":
            c.move_to(0, -64)
            c.curve_to(54, 4, 52, 62, 0, 66)
            c.curve_to(-52, 62, -54, 4, 0, -64)
            engine.fs(c, engine.hexc("54a8e8"))
        elif kind == "metro":
            engine.rrect(c, -64, -46, 128, 92, 16)
            engine.fs(c, engine.hexc("ebe7f2"))
            engine.rrect(c, -46, -28, 92, 34, 6)
            engine.fs(c, engine.hexc("5aa8d8"))
            c.rectangle(-58, 22, 116, 12)
            c.set_source_rgba(*engine.hexc("8e3d9e"))
            c.fill()
        c.restore()
        return
    engine.icon(c, t, t0, xx, yy, kind, s, t1)


def v_gauge(
    c: cairo.Context,
    lt: float,
    t0: float,
    x: float,
    y: float,
    title: str,
    value: float,
    max_val: float = 100.0,
    unit: str = "%",
    label: str = "",
    palette: str = "good",
) -> None:
    """Animated semicircular data/AQI/impact gauge card for Bengaluru metrics."""
    if lt < t0:
        return
    s = engine.pop(lt, t0, 0.3)
    prog = engine.ease((lt - t0 - 0.1) / 0.85)
    frac = engine.clamp(value / max(1e-6, max_val)) * prog
    cx, cy = engine.clamp(x, 380, 700), engine.clamp(y, 380, 1180)
    w, h = 640, 330

    if palette == "warn":
        arc_col = engine.hexc("e05248" if value / max(1e-6, max_val) > 0.6 else "e6a435")
    else:
        arc_col = engine.hexc("44a35d")

    c.save()
    c.translate(cx, cy)
    c.scale(engine.S(s), engine.S(s))
    engine.shadow_rect(c, -w / 2, -h / 2, w, h, 14)
    engine.rrect(c, -w / 2, -h / 2, w, h, 14)
    engine.fs(c, engine.hexc("fbf6e8"), 3.5)

    engine.text_c(c, title.upper(), 0, -h / 2 + 48, 26, engine.LINE)
    # Gauge semicircle track
    arc_cx, arc_cy, arc_r = 0, 68, 134
    c.set_line_width(24)
    c.set_line_cap(cairo.LINE_CAP_ROUND)
    c.new_sub_path()
    c.arc(arc_cx, arc_cy, arc_r, math.pi, 0)
    c.set_source_rgba(0.18, 0.20, 0.24, 0.14)
    c.stroke()

    if frac > 0.005:
        c.new_sub_path()
        c.arc(arc_cx, arc_cy, arc_r, math.pi, math.pi + math.pi * frac)
        c.set_source_rgba(*arc_col)
        c.stroke()
    c.set_line_cap(cairo.LINE_CAP_BUTT)

    cur_v = value * prog
    val_txt = f"{int(round(cur_v))}{unit}" if abs(value - round(value)) < 0.05 else f"{cur_v:.1f}{unit}"
    engine.text_c(c, val_txt, 0, arc_cy - 18, 52, engine.LINE)
    if label:
        engine.text_c(c, label, 0, h / 2 - 26, 26, arc_col)
    c.restore()


def v_glass_card(
    c: cairo.Context,
    lt: float,
    t0: float,
    x: float,
    y: float,
    title: str,
    lines_: list[str],
    w: float = 760,
    accent_hex: str = "ffd86b",
    source: str = "",
    t1: float | None = None,
) -> None:
    """Dark frosted-glass editorial card designed for crisp legibility over photos & maps."""
    s = spring_scale(lt, t0, 0.36, t1=t1)
    if s <= 0.005:
        return
    w = min(float(w), 820.0)
    wrapped: list[str] = []
    for raw_ln in lines_[:4]:
        wrapped.extend(engine.wrap(c, str(raw_ln), 28, int(w - 92), False)[:2])
    wrapped = wrapped[:5]
    row_h = 46
    h = 132 + max(1, len(wrapped)) * row_h + (28 if source else 0)
    cx = engine.clamp(x, w / 2 + 70, W - w / 2 - 70)
    cy = engine.clamp(y, 330, 1220)
    acc = engine.hexc(accent_hex)

    c.save()
    c.translate(cx, cy)
    c.scale(engine.S(s), engine.S(s))
    engine.shadow_rect(c, -w / 2, -h / 2 + 8, w, h, 22, 0.42)
    engine.rrect(c, -w / 2, -h / 2, w, h, 22)
    c.set_source_rgba(0.055, 0.075, 0.135, 0.86)
    c.fill_preserve()
    c.set_source_rgba(1.0, 1.0, 1.0, 0.20)
    c.set_line_width(2.2)
    c.stroke()

    # Left vertical accent pill
    engine.rrect(c, -w / 2 + 22, -h / 2 + 28, 7, 46, 3.5)
    c.set_source_rgba(*acc[:3], 0.96)
    c.fill()

    engine.font(c, 32, True)
    c.move_to(-w / 2 + 46, -h / 2 + 62)
    c.set_source_rgba(0.98, 0.99, 1.0, 1.0)
    c.show_text(title.upper()[:34])

    c.move_to(-w / 2 + 28, -h / 2 + 86)
    c.line_to(w / 2 - 28, -h / 2 + 86)
    c.set_source_rgba(1.0, 1.0, 1.0, 0.14)
    c.set_line_width(1.6)
    c.stroke()

    for idx, ln in enumerate(wrapped):
        k = ease_expo_out((lt - t0 - 0.12 - idx * 0.08) / 0.28)
        if k <= 0.01:
            continue
        yy = -h / 2 + 132 + idx * row_h
        c.arc(-w / 2 + 40, yy - 9, 5.5, 0, math.tau)
        c.set_source_rgba(*acc[:3], k)
        c.fill()
        engine.font(c, 27, False)
        c.move_to(-w / 2 + 60, yy)
        c.set_source_rgba(0.92, 0.95, 0.99, k)
        c.show_text(ln)

    if source:
        engine.font(c, 19, False)
        c.move_to(-w / 2 + 40, h / 2 - 20)
        c.set_source_rgba(0.68, 0.75, 0.85, 0.85)
        c.show_text(f"Source: {source}"[:48])
    c.restore()


def v_chart(
    c: cairo.Context,
    lt: float,
    t0: float,
    x: float,
    y: float,
    title: str,
    bars: list[dict[str, Any]],
    unit: str = "",
    source: str = "",
    t1: float | None = None,
) -> None:
    """Manim/Data.md-inspired animated bar comparison card with progressive reveal."""
    s = spring_scale(lt, t0, 0.34, t1=t1)
    if s <= 0.005 or not bars:
        return
    bars = bars[:4]
    w, h = 760, 440
    cx = engine.clamp(x, w / 2 + 70, W - w / 2 - 70)
    cy = engine.clamp(y, 380, 1180)
    max_v = max([max(1.0, float(b.get("value", 1))) for b in bars] + [1.0])

    c.save()
    c.translate(cx, cy)
    c.scale(engine.S(s), engine.S(s))
    engine.shadow_rect(c, -w / 2, -h / 2 + 10, w, h, 22, 0.45)
    engine.rrect(c, -w / 2, -h / 2, w, h, 22)
    c.set_source_rgba(0.055, 0.082, 0.145, 0.92)
    c.fill_preserve()
    c.set_source_rgba(1.0, 1.0, 1.0, 0.18)
    c.set_line_width(2.0)
    c.stroke()

    engine.text_c(c, title.upper()[:34], 0, -h / 2 + 54, 30, (0.98, 0.99, 1.0))

    # Plot frame & axes draw in first (reading order per data.md)
    plot_l, plot_r = -w / 2 + 72, w / 2 - 56
    plot_b, plot_t = h / 2 - 86, -h / 2 + 110
    axis_k = ease_expo_out((lt - t0) / 0.38)
    if axis_k > 0:
        for frac in (0.5, 1.0):
            gy = plot_b - (plot_b - plot_t) * frac
            c.move_to(plot_l, gy)
            c.line_to(plot_l + (plot_r - plot_l) * axis_k, gy)
            c.set_source_rgba(1.0, 1.0, 1.0, 0.10)
            c.set_line_width(1.4)
            c.stroke()
        c.move_to(plot_l, plot_b)
        c.line_to(plot_l + (plot_r - plot_l) * axis_k, plot_b)
        c.set_source_rgba(0.75, 0.82, 0.92, 0.45)
        c.set_line_width(2.2)
        c.stroke()

    n = len(bars)
    slot_w = (plot_r - plot_l) / n
    bar_w = min(98.0, slot_w * 0.56)
    for idx, b in enumerate(bars):
        val = float(b.get("value", 0))
        lbl = str(b.get("label", ""))[:12]
        hi = bool(b.get("highlight", idx == n - 1))
        bk = ease_expo_out((lt - t0 - 0.25 - idx * 0.12) / 0.85)
        bh = max(6.0, (plot_b - plot_t - 18) * (val / max_v) * bk)
        bx = plot_l + slot_w * (idx + 0.5) - bar_w / 2
        by = plot_b - bh

        bar_col = engine.hexc("ffd84d") if hi else engine.hexc("4d6b8a")
        engine.rrect(c, bx, by, bar_w, bh, 8)
        c.set_source_rgba(*bar_col[:3], 0.95)
        c.fill()

        # Numeric readout above bar
        cur_num = val * bk
        num_txt = f"{int(round(cur_num))}{unit}" if abs(val - round(val)) < 0.05 else f"{cur_num:.1f}{unit}"
        engine.text_c(c, num_txt, bx + bar_w / 2, by - 12, 26, (1.0, 0.86, 0.34) if hi else (0.85, 0.90, 0.96))
        engine.text_c(c, lbl, bx + bar_w / 2, plot_b + 30, 22, (0.90, 0.94, 0.98), False)

    if source:
        engine.text_c(c, source[:46], 0, h / 2 - 22, 19, (0.64, 0.72, 0.82), False)
    c.restore()


def v_map_pin(
    c: cairo.Context,
    lt: float,
    t0: float,
    pin_x: float,
    pin_y: float,
    label: str,
    sub: str = "Bengaluru",
    credit: str = "© Esri, Maxar, Earthstar Geographics",
) -> None:
    """Remotion/HyperFrames map radar pulse, pin marker, glass location label, and attribution."""
    if lt < t0:
        return
    k = spring_scale(lt, t0, 0.40)
    px = engine.clamp(pin_x, 180, W - 180)
    py = engine.clamp(pin_y, 380, 1220)

    c.save()
    # Concentric animated radar pulses
    for wave_idx in range(3):
        phase = ((lt - t0) * 0.75 + wave_idx * 0.33) % 1.0
        rad = 18.0 + phase * 115.0
        alpha = max(0.0, (1.0 - phase) * 0.65)
        c.new_sub_path()
        c.arc(px, py, rad, 0, math.tau)
        c.set_source_rgba(1.0, 0.84, 0.32, alpha)
        c.set_line_width(3.5)
        c.stroke()

    # Crisp central glowing target pin
    c.translate(px, py)
    c.scale(engine.S(k), engine.S(k))
    c.arc(0, 0, 20, 0, math.tau)
    c.set_source_rgba(1.0, 0.84, 0.32, 1.0)
    c.fill_preserve()
    c.set_source_rgba(0.06, 0.08, 0.14, 1.0)
    c.set_line_width(4.0)
    c.stroke()
    c.arc(0, 0, 7, 0, math.tau)
    c.set_source_rgba(0.06, 0.08, 0.14, 1.0)
    c.fill()

    # Glass callout badge cleanly anchored above pin
    badge_w, badge_h = 460, 88
    engine.shadow_rect(c, -badge_w / 2, -138, badge_w, badge_h, 18, 0.45)
    engine.rrect(c, -badge_w / 2, -138, badge_w, badge_h, 18)
    c.set_source_rgba(0.055, 0.075, 0.135, 0.88)
    c.fill_preserve()
    c.set_source_rgba(1.0, 0.84, 0.32, 0.78)
    c.set_line_width(2.2)
    c.stroke()
    engine.text_c(c, label.upper()[:28], 0, -96, 26, (1.0, 0.86, 0.36))
    engine.text_c(c, sub[:34], 0, -66, 19, (0.85, 0.90, 0.96), False)
    c.restore()

    # Attribution chip cleanly inside lower-left margin above captions (data-layout-ignore convention)
    if credit:
        c.save()
        engine.rrect(c, 92, 1468, 390, 32, 10)
        c.set_source_rgba(0.04, 0.06, 0.10, 0.72)
        c.fill()
        engine.font(c, 16, False)
        c.move_to(108, 1490)
        c.set_source_rgba(0.82, 0.86, 0.92, 0.9)
        c.show_text(credit[:42])
        c.restore()


def v_source_pill(c: cairo.Context, lt: float, t0: float, source_text: str, y: float = 256) -> None:
    """Compact newsroom source badge pulsing cleanly under the top progress bar."""
    s = spring_scale(lt, t0, 0.28)
    if s <= 0.01 or not source_text:
        return
    txt = source_text.upper()[:36]
    c.save()
    c.translate(W / 2, y)
    c.scale(engine.S(s), engine.S(s))
    engine.font(c, 19, True)
    tw = c.text_extents(txt).width
    pw = min(760, tw + 74)
    engine.rrect(c, -pw / 2, -21, pw, 42, 21)
    c.set_source_rgba(0.05, 0.07, 0.12, 0.82)
    c.fill_preserve()
    c.set_source_rgba(1.0, 1.0, 1.0, 0.22)
    c.set_line_width(1.5)
    c.stroke()
    pulse = 0.55 + 0.45 * math.sin(lt * 5.0)
    c.arc(-pw / 2 + 24, 0, 6, 0, math.tau)
    c.set_source_rgba(0.95, 0.28, 0.30, pulse)
    c.fill()
    c.move_to(-pw / 2 + 40, 7)
    c.set_source_rgba(0.96, 0.98, 1.0, 0.95)
    c.show_text(txt)
    c.restore()


def v_progress_bar(c: cairo.Context, t: float, total_dur: float) -> None:
    """Subtle top safe-zone Reel pacing bar showing overall story progress."""
    frac = engine.clamp(t / max(0.1, total_dur))
    bw, bh = 700, 7
    bx, by = (W - bw) / 2, 214
    engine.rrect(c, bx, by, bw, bh, 3.5)
    c.set_source_rgba(1.0, 1.0, 1.0, 0.22)
    c.fill()
    if frac > 0.005:
        engine.rrect(c, bx, by, max(bh, bw * frac), bh, 3.5)
        c.set_source_rgba(1.0, 0.85, 0.34, 0.92)
        c.fill()


@lru_cache(maxsize=4)
def _load_caption_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for fname in ("Poppins-ExtraBold.ttf", "Poppins-Bold.ttf", "Poppins-SemiBold.ttf"):
        fpath = FONTS_DIR / fname
        if fpath.exists():
            return ImageFont.truetype(str(fpath), size=size)
    return ImageFont.load_default()


def v_word_captions(c: cairo.Context, word_chunks: list[dict[str, Any]], t: float, has_floor_chars: bool = True) -> None:
    """Render bold Poppins word-by-word kinetic subtitles with spring active-word pill."""
    chunk = next((ch for ch in word_chunks if ch["t0"] <= t <= ch["t1"]), None)
    if not chunk:
        return
    words = chunk.get("words") or []
    if not words:
        return

    active_idx = 0
    for idx, w in enumerate(words):
        if t >= w["t0"]:
            active_idx = idx

    strip_w, strip_h = 940, 136
    gap = 20
    font = _load_caption_font(46)
    widths: list[int] = []
    tmp = Image.new("RGBA", (strip_w, strip_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(tmp)
    fsize_used = 46
    for fsize in (46, 40, 34, 28):
        fsize_used = fsize
        font = _load_caption_font(fsize)
        widths = [
            (lambda box: box[2] - box[0])(draw.textbbox((0, 0), w["text"], font=font, stroke_width=3))
            for w in words
        ]
        total_w = sum(widths) + gap * max(0, len(words) - 1)
        if total_w <= strip_w - 72:
            break
    else:
        total_w = sum(widths) + gap * max(0, len(words) - 1)

    pad_x = 30
    pill_w = min(strip_w - 16, total_w + pad_x * 2)
    pill_x0 = (strip_w - pill_w) // 2
    draw.rounded_rectangle(
        [pill_x0, 16, pill_x0 + pill_w, 16 + int(fsize_used * 1.48) + 20],
        radius=22,
        fill=(11, 14, 22, 218),
        outline=(255, 255, 255, 52),
        width=2,
    )

    cur_x = (strip_w - total_w) // 2
    text_y = 26
    for idx, (w, w_px) in enumerate(zip(words, widths)):
        is_active = idx == active_idx
        if is_active:
            draw.rounded_rectangle(
                [cur_x - 8, text_y - 4, cur_x + w_px + 8, text_y + int(fsize_used * 1.18) + 4],
                radius=12,
                fill=(255, 216, 77, 46),
                outline=(255, 216, 77, 130),
                width=1,
            )
        fill_col = (255, 218, 72, 255) if is_active else (246, 249, 255, 255)
        draw.text(
            (cur_x, text_y),
            w["text"],
            font=font,
            fill=fill_col,
            stroke_width=3,
            stroke_fill=(8, 10, 16, 245),
        )
        cur_x += w_px + gap

    arr = np.asarray(tmp, dtype=np.uint8)
    # PIL RGBA -> Cairo ARGB32 (BGRA byte order on little-endian) with premultiplied alpha
    bgra = np.empty_like(arr)
    alpha_f = arr[:, :, 3:4].astype(np.float32) / 255.0
    bgra[:, :, 0] = (arr[:, :, 2] * alpha_f[:, :, 0]).astype(np.uint8)
    bgra[:, :, 1] = (arr[:, :, 1] * alpha_f[:, :, 0]).astype(np.uint8)
    bgra[:, :, 2] = (arr[:, :, 0] * alpha_f[:, :, 0]).astype(np.uint8)
    bgra[:, :, 3] = arr[:, :, 3]
    buf = bytearray(bgra.tobytes())
    surf = cairo.ImageSurface.create_for_data(buf, cairo.FORMAT_ARGB32, strip_w, strip_h, strip_w * 4)

    c.save()
    y_dest = 1540 if has_floor_chars else 1350
    c.set_source_surface(surf, (W - strip_w) / 2, y_dest)
    c.paint()
    c.restore()
