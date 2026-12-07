"""Automated visual & audio QA verification for rendered 1080x1920 Reels."""

from __future__ import annotations

import argparse
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageStat

from config import load_json, probe_media, require_binary, save_json


def _extract_frame(ffmpeg: str, video_path: Path, t_sec: float, out_png: Path) -> None:
    cmd = [
        ffmpeg,
        "-y",
        "-ss",
        f"{max(0.0, t_sec):.3f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-q:v",
        "2",
        str(out_png),
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True)


def _measure_volume(ffmpeg: str, video_path: Path) -> dict[str, float]:
    cmd = [ffmpeg, "-i", str(video_path), "-af", "volumedetect", "-f", "null", "-"]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    text = res.stderr or ""
    m_mean = re.search(r"mean_volume:\s*([-+]?\d+(?:\.\d+)?)\s*dB", text)
    m_max = re.search(r"max_volume:\s*([-+]?\d+(?:\.\d+)?)\s*dB", text)
    return {
        "mean_volume_db": float(m_mean.group(1)) if m_mean else -99.0,
        "max_volume_db": float(m_max.group(1)) if m_max else -99.0,
    }


def validate_reel(episode_dir: Path, strict: bool = True) -> dict[str, Any]:
    """Verify visual contrast, frame-0 hook brightness, inter-beat variety, and audio loudness."""
    ffmpeg = require_binary("ffmpeg")
    reel_mp4 = episode_dir / "reel.mp4"
    if not reel_mp4.exists():
        raise FileNotFoundError(f"reel.mp4 not found in {episode_dir}")

    metrics = probe_media(reel_mp4)
    timing_data = load_json(episode_dir / "timing.json", default=[[]])
    aligned = timing_data[0] if isinstance(timing_data, list) and timing_data else []

    timestamps: list[tuple[str, float]] = [("frame0", 0.0)]
    if aligned:
        for i, seg in enumerate(aligned):
            mid = float(seg["t0"]) + (float(seg["t1"]) - float(seg["t0"])) * 0.58
            timestamps.append((f"beat_{i + 1}", mid))
    else:
        dur = float(metrics.get("duration") or 10.0)
        for i, frac in enumerate((0.2, 0.45, 0.7, 0.9)):
            timestamps.append((f"sample_{i + 1}", dur * frac))

    frame_stats: list[dict[str, Any]] = []
    beat_arrays: list[np.ndarray] = []

    frame0_out = episode_dir / "frame0.png"
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        for label, ts in timestamps:
            out_png = frame0_out if label == "frame0" else (tmp / f"{label}.png")
            _extract_frame(ffmpeg, reel_mp4, ts, out_png)
            with Image.open(out_png) as im:
                gray = im.convert("L")
                stat = ImageStat.Stat(gray)
                mean_luma = round(float(stat.mean[0]), 2)
                std_luma = round(float(stat.stddev[0]), 2)
                frame_stats.append(
                    {"label": label, "time": round(ts, 2), "mean_luma": mean_luma, "luma_std": std_luma}
                )
                if label != "frame0":
                    small = gray.resize((135, 240))
                    beat_arrays.append(np.asarray(small, dtype=np.float32))

    min_beat_diff = None
    if len(beat_arrays) >= 2:
        diffs = [float(np.mean(np.abs(beat_arrays[i] - beat_arrays[i - 1]))) for i in range(1, len(beat_arrays))]
        min_beat_diff = round(min(diffs), 2)

    audio = _measure_volume(ffmpeg, reel_mp4)
    warnings: list[str] = []
    errors: list[str] = []

    f0 = frame_stats[0]
    if f0["mean_luma"] < 18.0 or f0["luma_std"] < 12.0:
        errors.append(f"Frame 0 too dark/flat (mean={f0['mean_luma']}, std={f0['luma_std']})")
    for fs in frame_stats[1:]:
        if fs["mean_luma"] < 15.0:
            errors.append(f"{fs['label']} too dark (mean={fs['mean_luma']})")
    if min_beat_diff is not None and min_beat_diff < 3.0:
        warnings.append(f"Low visual change between beats (min_mad={min_beat_diff})")
    if audio["mean_volume_db"] < -35.0:
        errors.append(f"Audio too quiet/silent (mean_volume={audio['mean_volume_db']} dB)")
    elif audio["mean_volume_db"] < -24.0:
        warnings.append(f"Audio slightly quiet (mean_volume={audio['mean_volume_db']} dB)")

    report = {
        "passed": len(errors) == 0,
        "resolution": f"{metrics['width']}x{metrics['height']}",
        "duration": round(float(metrics["duration"]), 2),
        "audio": audio,
        "min_beat_mad": min_beat_diff,
        "frames": frame_stats,
        "warnings": warnings,
        "errors": errors,
    }
    save_json(episode_dir / "qa_report.json", report)
    print(
        f"[QA] passed={report['passed']} dur={report['duration']}s "
        f"vol={audio['mean_volume_db']}/{audio['max_volume_db']}dB "
        f"f0_luma={f0['mean_luma']} min_beat_diff={min_beat_diff}",
        flush=True,
    )
    if strict and errors:
        raise RuntimeError(f"Reel QA failed: {'; '.join(errors)}")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Run visual & audio QA on rendered Reel.")
    parser.add_argument("episode_dir", type=Path)
    parser.add_argument("--no-strict", action="store_true")
    args = parser.parse_args()
    validate_reel(args.episode_dir, strict=not args.no_strict)


if __name__ == "__main__":
    main()
