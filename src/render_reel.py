"""Render a 9:16 story.json reel (QC contact sheet or full MP4 with SFX + loudness mix)."""

from __future__ import annotations

import argparse
import math
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any

import cairo
import numpy as np
from PIL import Image, ImageDraw

from config import load_json, probe_media, require_binary
from generate_tts import build_word_chunks
import vertical_engine as ve


# ======================= PROCEDURAL SFX SYNTHESIS =======================
# Matches growkaz-cutout-tales/scripts/sfx.py waveforms, driven dynamically by story.json
SR = 44100


def _env(n: int, a: float = 0.003, dec: float = 8.0) -> np.ndarray:
    t = np.arange(n) / SR
    return np.minimum(1.0, t / a) * np.exp(-t * dec)


def _synth_sound(kind: str, rng: np.random.Generator, pitch: float = 1.0) -> np.ndarray:
    if kind == "pop":
        n = int(0.12 * SR)
        t = np.arange(n) / SR
        f = 860 * pitch * np.exp(-t * 25) + 290 * pitch
        return 0.45 * np.sin(2 * np.pi * np.cumsum(f) / SR) * _env(n, 0.002, 30)
    if kind == "whoosh":
        n = int(0.42 * SR)
        x = rng.standard_normal(n)
        t = np.arange(n) / SR
        win = int(max(12, min(48, round(26 / max(0.7, pitch)))))
        y = np.convolve(x, np.ones(win) / win, "same")
        e = np.sin(np.pi * t / 0.42) ** 2
        return 0.34 * y * e / max(np.abs(y).max(), 1e-6)
    if kind == "swish":
        n = int(0.24 * SR)
        x = rng.standard_normal(n)
        y = x - np.convolve(x, np.ones(8) / 8, "same")
        t = np.arange(n) / SR
        return 0.13 * y * np.sin(np.pi * t / 0.24) ** 2
    if kind == "thud":
        n = int(0.35 * SR)
        t = np.arange(n) / SR
        f = 140 * np.exp(-t * 12) + 50
        return 0.9 * np.sin(2 * np.pi * np.cumsum(f) / SR) * _env(n, 0.001, 14) + 0.25 * rng.standard_normal(n) * _env(n, 0.001, 60)
    if kind == "boom":
        n = int(0.55 * SR)
        t = np.arange(n) / SR
        f = 90 * np.exp(-t * 5) + 40
        return 0.7 * np.sin(2 * np.pi * np.cumsum(f) / SR) * _env(n, 0.004, 6)
    if kind == "tick":
        n = int(0.03 * SR)
        return 0.18 * rng.standard_normal(n) * _env(n, 0.0005, 180)
    if kind == "tock":
        n = int(0.08 * SR)
        t = np.arange(n) / SR
        return 0.4 * np.sin(2 * np.pi * 1200 * t) * _env(n, 0.001, 60)
    if kind == "ding":
        n = int(0.55 * SR)
        t = np.arange(n) / SR
        return 0.3 * (np.sin(2 * np.pi * 1320 * t) + 0.5 * np.sin(2 * np.pi * 1980 * t)) * _env(n, 0.002, 7)
    if kind == "paper":
        n = int(0.25 * SR)
        x = rng.standard_normal(n)
        y = x - np.convolve(x, np.ones(4) / 4, "same")
        t = np.arange(n) / SR
        return 0.2 * y * np.sin(np.pi * t / 0.25)
    if kind == "coins":
        out = np.zeros(int(1.0 * SR))
        for k in range(10):
            s = int(k * 0.08 * SR)
            n = int(0.15 * SR)
            t = np.arange(n) / SR
            fr = rng.uniform(2500, 4200)
            out[s : s + n] += 0.15 * np.sin(2 * np.pi * fr * t) * _env(n, 0.001, 30)
        return out
    return np.zeros(1)


def _overlay_sfx_events(beat_t0: float, beat_dur: float, ov: dict[str, Any]) -> list[tuple[float, str]]:
    """Map an overlay dict into timed SFX triggers."""
    kind = ov.get("type", "")
    t0 = float(ov.get("t0", 0.2))
    events: list[tuple[float, str]] = []
    map_simple = {
        "tag": "pop",
        "icon": "pop",
        "rating": "ding",
        "stamp": "thud",
        "bigword": "boom",
        "caption": "swish",
        "card": "paper",
        "glass_card": "swish",
        "chart": "swish",
        "map_pin": "pop",
        "source_pill": "tick",
        "counter": "coins",
        "gauge": "ding",
    }
    if kind in map_simple:
        # Land SFX 1 frame (+0.035s) after visual onset per sound.md
        events.append((beat_t0 + t0 + 0.035, map_simple[kind]))
    elif kind == "speech":
        events.append((beat_t0 + t0, "pop"))
        txt = ov.get("text", "")
        t1 = float(ov.get("t1", max(t0 + 1.2, beat_dur - 0.15)))
        n = min(len(txt), 36)
        d = min(1.1, max(0.3, (t1 - t0) * 0.4))
        for j in range(0, n, 4):
            events.append((beat_t0 + t0 + 0.08 + d * j / max(n, 1), "tick"))
    elif kind == "qlist":
        events.append((beat_t0 + t0, "paper"))
        for item in ov.get("items", []):
            it_t = float(item.get("t", t0 + 0.3))
            mark = item.get("mark")
            events.append((beat_t0 + it_t, "ding" if mark == "check" else "tock"))
    return events


def build_sfx_wav(beats: list[dict[str, Any]], total_dur: float, out_wav: Path) -> Path:
    """Synthesize sfx.wav across all beat transitions and overlays."""
    events: list[tuple[float, str]] = []
    for idx, b in enumerate(beats):
        if idx > 0:
            events.append((max(0.0, b["t0"] - 0.14), "whoosh"))
        dur = b["t1"] - b["t0"]
        for ov in b.get("overlays", []):
            events.extend(_overlay_sfx_events(b["t0"], dur, ov))

    rng = np.random.default_rng(1)
    track = np.zeros(int((total_dur + 0.8) * SR))
    seen: set[tuple[float, str]] = set()
    for ts, kind in sorted(events):
        key = (round(ts, 2), kind)
        if key in seen or ts < 0 or ts >= total_dur:
            continue
        seen.add(key)
        # Rotate pitch/timbre slightly so consecutive hits never sound robotic
        s = _synth_sound(kind, rng, pitch=float(rng.uniform(0.90, 1.12)))
        i = int(ts * SR)
        end = min(len(track), i + len(s))
        track[i:end] += s[: end - i]

    amb = np.convolve(rng.standard_normal(len(track)), np.ones(200) / 200, "same") * 0.014
    track = np.clip(track + amb, -1.0, 1.0)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_wav), "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((track * 32767 * 0.9).astype(np.int16).tobytes())
    return out_wav


def build_music_wav(total_dur: float, category: str, out_wav: Path) -> Path:
    """Synthesize a warm phone-speaker-audible lo-fi ambient music bed with subtle percussive pulse."""
    n_samples = max(SR, int((total_dur + 0.6) * SR))
    t = np.arange(n_samples, dtype=np.float64) / SR
    bed = np.zeros(n_samples, dtype=np.float64)
    rng = np.random.default_rng(42)

    # Mid-range chord voicings (220..660 Hz) so mobile speakers carry harmonic warmth
    chords = (
        (220.00, 261.63, 329.63, 440.00),
        (196.00, 246.94, 293.66, 392.00),
        (174.61, 220.00, 261.63, 349.23),
        (196.00, 261.63, 329.63, 392.00),
    )
    bar_sec = 2.0
    bar_samples = int(bar_sec * SR)
    total_bars = math.ceil(n_samples / bar_samples)
    for b_idx in range(total_bars):
        i0 = b_idx * bar_samples
        i1 = min(n_samples, i0 + bar_samples)
        lt = (np.arange(i1 - i0, dtype=np.float64)) / SR
        chord = chords[b_idx % len(chords)]
        bar_env = np.minimum(1.0, lt / 0.12) * np.minimum(1.0, np.maximum(0.0, (bar_sec - lt) / 0.16))
        pad = np.zeros_like(lt)
        for freq in chord:
            pad += 0.14 * np.sin(2 * np.pi * freq * lt) + 0.04 * np.sin(2 * np.pi * (freq * 2.0) * lt)
        pad += 0.12 * np.sin(2 * np.pi * (chord[0] * 0.75) * lt)
        bed[i0:i1] += pad * bar_env

    # Kalimba/marimba melody (523..1046 Hz) + soft shaker on 0.34s (~88 BPM) groove
    motif = (523.25, 659.25, 587.33, 783.99, 659.25, 523.25, 587.33, 440.00)
    if category == "civic":
        motif = (523.25, 659.25, 783.99, 659.25, 880.00, 783.99, 659.25, 587.33)
    step_sec = 0.34
    step_samples = int(step_sec * SR)
    for s_idx in range(n_samples // step_samples):
        i0 = s_idx * step_samples
        i1 = min(n_samples, i0 + int(0.32 * SR))
        lt = np.arange(i1 - i0, dtype=np.float64) / SR
        f = motif[s_idx % len(motif)]
        pluck = 0.08 * np.sin(2 * np.pi * f * lt) * np.minimum(1.0, lt / 0.005) * np.exp(-lt * 9.5)
        # Soft muffled brush shaker on off-beats
        if s_idx % 2 == 1:
            n_sh = min(len(lt), int(0.045 * SR))
            sh = (rng.standard_normal(n_sh) - np.convolve(rng.standard_normal(n_sh), np.ones(6) / 6, "same")) * np.exp(-lt[:n_sh] * 70)
            pluck[:n_sh] += 0.025 * sh
        bed[i0:i1] += pluck

    fade_in = np.minimum(1.0, t / 0.4)
    fade_out = np.minimum(1.0, np.maximum(0.0, (total_dur - t) / 1.5))
    bed *= fade_in * fade_out
    peak = max(float(np.max(np.abs(bed))), 1e-6)
    bed = (bed / peak) * 0.50

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_wav), "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((bed * 32767).astype(np.int16).tobytes())
    return out_wav


# ======================= B-ROLL FRAME LOADER =======================

def _load_bg_image_surface(img_path: Path) -> tuple[cairo.ImageSurface, bytearray]:
    """Load and center-crop any image to a 1080x1920 Cairo BGRA surface."""
    im = Image.open(img_path).convert("RGBA")
    src_w, src_h = im.size
    scale = max(ve.W / src_w, ve.H / src_h)
    nw, nh = max(ve.W, int(round(src_w * scale))), max(ve.H, int(round(src_h * scale)))
    im = im.resize((nw, nh), Image.Resampling.LANCZOS)
    left = (nw - ve.W) // 2
    top = (nh - ve.H) // 2
    im = im.crop((left, top, left + ve.W, top + ve.H))
    r, g, b, a = im.split()
    bgra = Image.merge("RGBA", (b, g, r, a))
    buf = bytearray(bgra.tobytes())
    surf = cairo.ImageSurface.create_for_data(buf, cairo.FORMAT_ARGB32, ve.W, ve.H, ve.W * 4)
    return surf, buf


def _load_broll_frames(video_path: Path, target_fps: int = ve.FPS) -> list[bytes]:
    """Decode a 9:16 video clip via ffmpeg into raw BGRA bytes per frame (1080x1920)."""
    ffmpeg = require_binary("ffmpeg")
    vf = (
        f"scale={ve.W}:{ve.H}:force_original_aspect_ratio=increase,"
        f"crop={ve.W}:{ve.H},fps={target_fps},format=bgra"
    )
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(video_path), "-vf", vf, "-f", "rawvideo", "-pix_fmt", "bgra", "-"],
        capture_output=True,
        check=True,
    )
    frame_bytes = ve.W * ve.H * 4
    raw = proc.stdout
    count = len(raw) // frame_bytes
    return [raw[i * frame_bytes : (i + 1) * frame_bytes] for i in range(count)]


# ======================= SHOT RENDERER =======================

def _draw_overlay(
    c: cairo.Context,
    lt: float,
    dur: float,
    ov: dict[str, Any],
    chars_by_id: dict[str, dict[str, Any]],
) -> None:
    kind = ov.get("type")
    t0_raw = float(ov.get("t0", 0.2))
    # Ensure frame-0 hook badges (t0 <= 0.0) are already popped in cleanly at full scale on frame 0
    t0 = -0.32 if t0_raw <= 0.0 else t0_raw
    t1 = float(ov.get("t1", max(t0_raw + 1.0, dur - 0.15)))
    x = float(ov.get("x", 540))
    y = float(ov.get("y", 420))

    if kind == "tag":
        ve.v_tag(c, lt, t0, x, y, ov["title"], ov.get("sub"), float(ov.get("rot", -0.04)))
    elif kind == "stamp":
        col = tuple(ve.engine.hexc(ov["color"])) if isinstance(ov.get("color"), str) else (0.78, 0.15, 0.13, 1)
        ve.v_stamp(c, lt, t0, x, y, ov["text"], float(ov.get("rot", 0.06)), col, int(ov.get("size", 32)))
    elif kind == "caption":
        ve.v_caption(c, lt, t0, t1, ov["text"], y=float(ov.get("y", 1320)), size=int(ov.get("size", 40)))
    elif kind == "bigword":
        col = tuple(ve.engine.hexc(ov["color"])[:3]) if isinstance(ov.get("color"), str) else (1, 1, 1)
        ve.v_bigword(
            c,
            lt,
            t0,
            x,
            y,
            ov["text"],
            size=int(ov.get("size", 66)),
            col=col,
            rot=float(ov.get("rot", -0.02)),
            t1=ov.get("t1"),
        )
    elif kind == "rating":
        ve.v_rating(c, lt, t0, x, y, ov["label"], int(ov.get("stars", 5)))
    elif kind == "card":
        ve.v_card(
            c,
            lt,
            t0,
            x,
            y,
            ov["title"],
            ov.get("lines", []),
            w=float(ov.get("w", 680)),
            paper=bool(ov.get("paper", True)),
            t1=ov.get("t1"),
        )
    elif kind == "qlist":
        items = [(float(it.get("t", t0 + 0.3)), it["text"], it.get("mark")) for it in ov.get("items", [])]
        ve.v_qlist(c, lt, x, y, ov["title"], items, w=float(ov.get("w", 700)), paper=bool(ov.get("paper", True)), t0=t0)
    elif kind == "counter":
        ve.v_counter(c, lt, t0, t1, x, y, float(ov.get("from", 0)), float(ov["to"]), ov.get("prefix", "$"))
    elif kind == "gauge":
        ve.v_gauge(
            c,
            lt,
            t0,
            x,
            y,
            ov.get("title", "CITY METRIC"),
            float(ov.get("value", 75)),
            float(ov.get("max_val", 100)),
            ov.get("unit", "%"),
            ov.get("label", ""),
            ov.get("palette", "good"),
        )
    elif kind == "glass_card":
        ve.v_glass_card(
            c,
            lt,
            t0,
            x,
            y,
            ov.get("title", "BENGALURU UPDATE"),
            ov.get("lines", []),
            w=float(ov.get("w", 760)),
            accent_hex=str(ov.get("accent", "ffd86b")),
            source=str(ov.get("source", "")),
            t1=ov.get("t1"),
        )
    elif kind == "chart":
        ve.v_chart(
            c,
            lt,
            t0,
            x,
            y,
            ov.get("title", "IMPACT OVERVIEW"),
            ov.get("bars", []),
            unit=str(ov.get("unit", "")),
            source=str(ov.get("source", "")),
            t1=ov.get("t1"),
        )
    elif kind == "map_pin":
        ve.v_map_pin(
            c,
            lt,
            t0,
            float(ov.get("pin_x", x)),
            float(ov.get("pin_y", y)),
            str(ov.get("label", "BENGALURU")),
            sub=str(ov.get("sub", "Live Location")),
            credit=str(ov.get("credit", "© Esri, Maxar, Earthstar Geographics")),
        )
    elif kind == "source_pill":
        ve.v_source_pill(c, lt, t0, str(ov.get("text", "BENGALURU VERIFIED")), y=float(ov.get("y", 256)))
    elif kind == "icon":
        ve.v_icon(c, lt, t0, x, y, ov["kind"], s=float(ov.get("scale", 1.0)), t1=ov.get("t1"))
    elif kind == "speech":
        char_id = ov.get("char") or next(iter(chars_by_id), None)
        if char_id and char_id in chars_by_id:
            ve.v_speech(
                c,
                lt,
                chars_by_id[char_id],
                t0,
                t1,
                ov["text"],
                dx=float(ov.get("dx", 0)),
                dy=float(ov.get("dy", -190)),
                think=bool(ov.get("think", False)),
                size=int(ov.get("size", 32)),
            )


def _prepare_beats(story: dict[str, Any], timing_data: list[list[dict[str, Any]]], episode_dir: Path) -> list[dict[str, Any]]:
    """Combine story beats with aligned timing.json timestamps and optional B-roll frames."""
    aligned = timing_data[0]
    raw_beats = story["beats"]
    if len(aligned) != len(raw_beats):
        raise ValueError(f"Timing beat count ({len(aligned)}) != story beat count ({len(raw_beats)})")

    beats: list[dict[str, Any]] = []
    for i, (b_spec, t_seg) in enumerate(zip(raw_beats, aligned)):
        b = dict(b_spec)
        b["t0"] = 0.0 if i == 0 else float(t_seg["t0"])
        b["t1"] = float(t_seg["t1"])
        b["chars_resolved"] = [
            ve.C(
                n=ch["name"],
                x=float(ch.get("x", 520)),
                s=float(ch.get("scale", 1.48)),
                pose=ch.get("pose", "idle"),
                expr=ch.get("expr", "neutral"),
                flip=bool(ch.get("flip", False)),
                g=[tuple(item) for item in ch.get("gestures", [])],
                e=[tuple(item) for item in ch.get("expressions", [])],
                talk=[tuple(item) for item in ch.get("talk", [])],
                y=float(ch.get("y", ve.FEET)),
                sil=bool(ch.get("sil", False)),
            )
            for ch in b.get("chars", [])
        ]
        b["chars_by_id"] = {ch["n"]: ch for ch in b["chars_resolved"]}
        broll_rel = b.get("broll_video")
        b["broll_frames"] = None
        if broll_rel:
            broll_path = Path(broll_rel) if Path(broll_rel).is_absolute() else (episode_dir / broll_rel)
            if broll_path.exists():
                b["broll_frames"] = _load_broll_frames(broll_path)
        bg_img_rel = b.get("bg_image")
        b["bg_image_data"] = None
        if bg_img_rel:
            bg_img_path = Path(bg_img_rel) if Path(bg_img_rel).is_absolute() else (episode_dir / bg_img_rel)
            if bg_img_path.exists():
                b["bg_image_data"] = _load_bg_image_surface(bg_img_path)
        beats.append(b)
    return beats


def _render_frame(
    beats: list[dict[str, Any]],
    total_dur: float,
    t: float,
    word_chunks: list[dict[str, Any]] | None = None,
) -> cairo.ImageSurface:
    """Render one 1080x1920 frame at global time t."""
    b = next((x for x in beats if x["t0"] <= t < x["t1"]), beats[-1])
    lt = max(0.0, t - b["t0"])
    dur = max(0.1, b["t1"] - b["t0"])

    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, ve.W, ve.H)
    c = cairo.Context(surf)

    # Optional Gemini Omni 1.2 Flash 9:16 B-roll background
    broll_frames = b.get("broll_frames")
    if broll_frames:
        idx = min(len(broll_frames) - 1, int(lt * ve.FPS) % len(broll_frames))
        bg_buf = bytearray(broll_frames[idx])
        bg_surf = cairo.ImageSurface.create_for_data(
            bg_buf, cairo.FORMAT_ARGB32, ve.W, ve.H, ve.W * 4
        )
        c.set_source_surface(bg_surf, 0, 0)
        c.paint()
        # Subtle scrim so GrowKaz overlays stay legible over AI B-roll
        c.set_source_rgba(0.06, 0.04, 0.09, 0.24)
        c.paint()
    else:
        z0, z1 = b.get("zoom", [1.0, 1.12])
        z = ve.engine.lerp(float(z0), float(z1), ve.engine.ease(lt / dur))
        fx, fy = b.get("focus", [ve.W * 0.5, ve.H * 0.52])

        def cam(depth: float) -> None:
            zz = 1.0 + (z - 1.0) * depth
            c.translate(fx, fy)
            c.scale(zz, zz)
            c.translate(-fx - lt * 5.0 * depth, -fy)

        bg_img_data = b.get("bg_image_data")
        if bg_img_data:
            c.save()
            cam(0.75)
            c.set_source_surface(bg_img_data[0], 0, 0)
            c.paint()
            c.restore()
            # Editorial dark gradient scrim for crisp contrast over real photography/maps (per overlays.md)
            scrim = cairo.LinearGradient(0, 0, 0, ve.H)
            scrim.add_color_stop_rgba(0.0, 0.03, 0.05, 0.10, 0.62)
            scrim.add_color_stop_rgba(0.45, 0.03, 0.05, 0.10, 0.34)
            scrim.add_color_stop_rgba(1.0, 0.03, 0.05, 0.10, 0.82)
            c.rectangle(0, 0, ve.W, ve.H)
            c.set_source(scrim)
            c.fill()
            bg_credit = str(b.get("bg_credit", "")).strip()
            if bg_credit:
                cred_y = 1436 if b["chars_resolved"] else 1468
                cred_w = min(520, len(bg_credit) * 11 + 36)
                cred_x = (ve.W - cred_w) / 2 if len(b["chars_resolved"]) >= 2 else 92
                c.save()
                ve.engine.rrect(c, cred_x, cred_y, cred_w, 30, 9)
                c.set_source_rgba(0.04, 0.06, 0.10, 0.70)
                c.fill()
                ve.engine.font(c, 16, False)
                c.move_to(cred_x + 16, cred_y + 21)
                c.set_source_rgba(0.84, 0.88, 0.94, 0.90)
                c.show_text(bg_credit[:42])
                c.restore()
        else:
            bg_name = b.get("bg", "street")
            bg_fn = ve.VSETS.get(bg_name, ve.vset_street)
            bg_args = dict(b.get("bg_args", {}))
            if bg_name not in ("stage", "night", "plain") and "mood" not in bg_args:
                bg_args["mood"] = b.get("mood", "dusk")

            c.save()
            cam(0.6)
            bg_fn(c, t, **bg_args)
            c.restore()

        c.save()
        cam(1.0)
        for i, ch in enumerate(b["chars_resolved"]):
            ve.draw_char_v(c, ch, t, lt, i + int(ch["x"]))
        c.restore()

        mood_key = b.get("mood", b.get("bg_args", {}).get("mood", "dusk"))
        mood_cfg = ve.engine.MOODS.get(mood_key, ve.engine.MOODS["dusk"])
        ve.engine.dust(c, t, mood_cfg["dust"])

    ve.engine.vignette(c, 0.55)

    # Overlays (kept in safe screen-space or gently parallaxed)
    if b.get("overlays"):
        c.save()
        for ov in b["overlays"]:
            _draw_overlay(c, lt, dur, ov, b["chars_by_id"])
        c.restore()

    if word_chunks:
        ve.v_word_captions(c, word_chunks, t, has_floor_chars=bool(b["chars_resolved"]))
    ve.v_progress_bar(c, t, total_dur)

    # Multi-style transitions with a cause (motion.md) — frame 0 stays 100% bright
    tr_kind = b.get("transition", "dip")
    if b is not beats[0]:
        if tr_kind == "iris" and lt < 0.26:
            rad = 90.0 + ve.ease_expo_out(lt / 0.26) * 1260.0
            c.save()
            c.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
            c.rectangle(0, 0, ve.W, ve.H)
            c.new_sub_path()
            c.arc(ve.W / 2, ve.H * 0.48, rad, 0, math.tau)
            c.set_source_rgba(0.04, 0.05, 0.10, 0.92 * (1.0 - lt / 0.26))
            c.fill()
            c.restore()
        elif tr_kind == "wipe_up" and lt < 0.22:
            slide = ve.ease_expo_out(lt / 0.22)
            c.save()
            c.rectangle(0, 0, ve.W, ve.H * (1.0 - slide))
            c.set_source_rgba(0.05, 0.07, 0.13, 0.88)
            c.fill()
            c.restore()
        elif tr_kind == "whip" and lt < 0.18:
            slide = ve.ease_expo_out(lt / 0.18)
            c.save()
            c.rectangle(ve.W * slide, 0, ve.W * (1.0 - slide), ve.H)
            c.set_source_rgba(0.06, 0.09, 0.16, 0.80)
            c.fill()
            c.restore()
        elif lt < 0.18:
            c.set_source_rgba(0.03, 0.04, 0.08, (1.0 - ve.ease_expo_out(lt / 0.18)) * 0.55)
            c.paint()

    if b is not beats[-1] and lt > dur - 0.16:
        # Subtle 40% dip cut out (never black hole)
        c.set_source_rgba(0.03, 0.04, 0.08, ve.ease_power3_in((lt - (dur - 0.16)) / 0.16) * 0.45)
        c.paint()

    end_fade = ve.engine.ease((t - (total_dur - 0.55)) / 0.55)
    if end_fade > 0:
        c.set_source_rgba(0, 0, 0, end_fade)
        c.paint()

    return surf


def _load_or_build_word_chunks(episode_dir: Path, aligned: list[dict[str, Any]]) -> list[dict[str, Any]]:
    wt_path = episode_dir / "word_timing.json"
    if wt_path.exists():
        data = load_json(wt_path)
        if isinstance(data, list) and data:
            return data
    return build_word_chunks(aligned)


def render_qc_sheet(episode_dir: Path, story_path: Path, timing_path: Path) -> Path:
    """Render a 540x960-per-tile QC contact sheet across all shots."""
    story = load_json(story_path)
    ve.register_cast(story.get("cast"))
    timing_data = load_json(timing_path)
    beats = _prepare_beats(story, timing_data, episode_dir)
    word_chunks = _load_or_build_word_chunks(episode_dir, timing_data[0])
    total_dur = beats[-1]["t1"]

    tile_w, tile_h = 540, 960
    cols = min(3, max(1, len(beats)))
    rows = math.ceil(len(beats) / cols)
    sheet = Image.new("RGB", (cols * tile_w, rows * tile_h), (18, 18, 22))
    draw = ImageDraw.Draw(sheet)

    tmp_png = episode_dir / "_qc_tmp.png"
    for idx, b in enumerate(beats):
        sample_t = b["t0"] + (b["t1"] - b["t0"]) * 0.72
        surf = _render_frame(beats, total_dur, sample_t, word_chunks=word_chunks)
        surf.write_to_png(str(tmp_png))
        im = Image.open(tmp_png).resize((tile_w, tile_h), Image.Resampling.LANCZOS)
        ox = (idx % cols) * tile_w
        oy = (idx // cols) * tile_h
        sheet.paste(im, (ox, oy))
        draw.rectangle([ox + 10, oy + 10, ox + 260, oy + 44], fill=(0, 0, 0))
        draw.text((ox + 18, oy + 18), f"Shot {idx + 1} ({b['t0']:.1f}s-{b['t1']:.1f}s)", fill=(255, 220, 110))

    if tmp_png.exists():
        tmp_png.unlink()

    qc_path = episode_dir / "qc.png"
    sheet.save(qc_path, optimize=True)
    return qc_path


def render_full_reel(episode_dir: Path, story_path: Path, timing_path: Path, voice_mp3: Path) -> dict[str, Any]:
    """Render 1080x1920 video, generate SFX + ambient music bed, mix at -14 LUFS, and probe output."""
    ffmpeg = require_binary("ffmpeg")
    story = load_json(story_path)
    ve.register_cast(story.get("cast"))
    timing_data = load_json(timing_path)
    beats = _prepare_beats(story, timing_data, episode_dir)
    word_chunks = _load_or_build_word_chunks(episode_dir, timing_data[0])
    total_dur = beats[-1]["t1"]

    raw_video = episode_dir / "_video_raw.mp4"
    sfx_wav = episode_dir / "sfx.wav"
    bgm_wav = episode_dir / "bgm.wav"
    final_mp4 = episode_dir / "reel.mp4"

    cmd_vid = [
        ffmpeg,
        "-y",
        "-v",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgra",
        "-s",
        f"{ve.W}x{ve.H}",
        "-r",
        str(ve.FPS),
        "-i",
        "-",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "15",
        "-pix_fmt",
        "yuv420p",
        str(raw_video),
    ]
    proc = subprocess.Popen(cmd_vid, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    n_frames = max(1, int(math.ceil(total_dur * ve.FPS)))
    for frame_idx in range(n_frames):
        surf = _render_frame(beats, total_dur, frame_idx / ve.FPS, word_chunks=word_chunks)
        proc.stdin.write(bytes(surf.get_data()))
    proc.stdin.close()
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"ffmpeg raw video render failed with code {rc}")

    build_sfx_wav(beats, total_dur, sfx_wav)
    build_music_wav(total_dur, str(story.get("news_category", "env")), bgm_wav)

    # Mix voice + multi-take SFX + sidechain-ducked phone-speaker music bed -> -14 LUFS master
    cmd_mix = [
        ffmpeg,
        "-y",
        "-v",
        "error",
        "-i",
        str(raw_video),
        "-i",
        str(voice_mp3),
        "-i",
        str(sfx_wav),
        "-i",
        str(bgm_wav),
        "-filter_complex",
        "[1:a]asplit=2[vo_mix][vo_sc];"
        "[3:a][vo_sc]sidechaincompress=threshold=0.025:ratio=5:attack=35:release=320:makeup=1.0,volume=0.28[bgm_ducked];"
        "[2:a]volume=0.42[sfx];"
        "[vo_mix][sfx][bgm_ducked]amix=inputs=3:duration=first:dropout_transition=2,loudnorm=I=-14:TP=-1.2:LRA=9[aout]",
        "-map",
        "0:v:0",
        "-map",
        "[aout]",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",
        "-movflags",
        "+faststart",
        "-shortest",
        str(final_mp4),
    ]
    subprocess.run(cmd_mix, check=True)
    if raw_video.exists():
        raw_video.unlink()

    metrics = probe_media(final_mp4)
    return {"reel_mp4": str(final_mp4), "sfx_wav": str(sfx_wav), "bgm_wav": str(bgm_wav), "metrics": metrics}


def main() -> None:
    parser = argparse.ArgumentParser(description="Render 9:16 GrowKaz reel from story.json.")
    parser.add_argument("episode_dir", type=Path, help="Episode directory containing story.json")
    parser.add_argument("--mode", choices=["qc", "full"], required=True)
    args = parser.parse_args()

    ep = args.episode_dir
    story_path = ep / "story.json"
    timing_path = ep / "timing.json"
    voice_mp3 = ep / "voice.mp3"

    if args.mode == "qc":
        qc_path = render_qc_sheet(ep, story_path, timing_path)
        print(f"QC sheet rendered: {qc_path}")
    else:
        res = render_full_reel(ep, story_path, timing_path, voice_mp3)
        print(res)


if __name__ == "__main__":
    main()
