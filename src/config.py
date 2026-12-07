"""Shared configuration, environment loading, and media utility helpers."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT_DIR / "config"
STATE_DIR = ROOT_DIR / "state"
OUTPUT_DIR = ROOT_DIR / "output"
SECRETS_ENV_PATH = CONFIG_DIR / "secrets.env"

_LOCAL_SKILL_DIR = ROOT_DIR / ".agents" / "skills" / "growkaz-cutout-tales"
_GLOBAL_SKILL_DIR = Path(r"C:\Users\admin\.gemini\config\skills\growkaz-cutout-tales")
SKILL_DIR = Path(
    os.environ.get(
        "GROWKAZ_SKILL_DIR",
        str(_LOCAL_SKILL_DIR if _LOCAL_SKILL_DIR.exists() else _GLOBAL_SKILL_DIR),
    )
)
SKILL_SCRIPTS_DIR = SKILL_DIR / "scripts"


def load_env() -> None:
    """Load secrets.env if present without overriding explicit environment variables."""
    if SECRETS_ENV_PATH.exists():
        load_dotenv(SECRETS_ENV_PATH, override=False)


def ensure_skill_scripts_on_path() -> Path:
    """Add growkaz-cutout-tales/scripts to sys.path and verify engine.py exists."""
    if not (SKILL_SCRIPTS_DIR / "engine.py").exists():
        raise FileNotFoundError(
            f"growkaz-cutout-tales skill scripts not found at: {SKILL_SCRIPTS_DIR}"
        )
    scripts_str = str(SKILL_SCRIPTS_DIR)
    if scripts_str not in sys.path:
        sys.path.insert(0, scripts_str)
    return SKILL_SCRIPTS_DIR


def load_json(path: Path, default: Any = None) -> Any:
    """Read UTF-8 JSON file, returning default if file does not exist."""
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: Any) -> None:
    """Write UTF-8 JSON atomically via parent directory creation."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def require_binary(name: str) -> str:
    """Ensure an external CLI binary (ffmpeg, ffprobe) is on PATH."""
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"Required binary '{name}' was not found on PATH.")
    return found


def probe_media(path: Path) -> dict[str, Any]:
    """Inspect a local audio/video file via ffprobe and return key stream metrics."""
    ffprobe = require_binary("ffprobe")
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate",
        "-of",
        "json",
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    raw = json.loads(res.stdout)
    streams = raw.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    dur = float(raw.get("format", {}).get("duration", 0.0))
    fps = None
    if video and video.get("r_frame_rate") and "/" in video["r_frame_rate"]:
        num, den = video["r_frame_rate"].split("/", 1)
        if float(den) > 0:
            fps = round(float(num) / float(den), 2)
    return {
        "duration": round(dur, 3),
        "width": video.get("width") if video else None,
        "height": video.get("height") if video else None,
        "fps": fps,
        "video_codec": video.get("codec_name") if video else None,
        "has_audio": audio is not None,
        "audio_codec": audio.get("codec_name") if audio else None,
    }


def get_gemini_api_keys() -> list[str]:
    """Return ordered unique Gemini API keys (primary first, then backup/pool keys)."""
    load_env()
    raw_cands: list[str] = [
        os.environ.get("GEMINI_API_KEY", ""),
        os.environ.get("GEMINI_API_KEY_BACKUP", ""),
    ]
    pool = os.environ.get("GEMINI_API_KEYS", "")
    if pool:
        raw_cands.extend(pool.split(","))
    keys: list[str] = []
    for cand in raw_cands:
        k = cand.strip().strip('"').strip("'")
        if k and k not in keys:
            keys.append(k)
    return keys


def is_key_quota_or_auth_error(status_code: int | None = None, msg: str = "") -> bool:
    """Detect whether a Gemini error warrants failing over immediately to the backup API key."""
    if status_code in (401, 402, 403, 429):
        return True
    low = msg.lower()
    return any(
        tok in low
        for tok in (
            "quota",
            "credit",
            "billing",
            "exceeded",
            "resource_exhausted",
            "rate limit",
            "api key",
            "unauthorized",
            "permission",
            "429",
            "403",
        )
    )


def sanitize_err(err: Exception | str) -> str:
    """Redact potential API keys or bearer tokens before printing errors."""
    import re

    msg = str(err)
    for secret_name in ("GEMINI_API_KEY", "GEMINI_API_KEY_BACKUP", "IG_ACCESS_TOKEN", "META_APP_SECRET"):
        sec = os.environ.get(secret_name, "").strip()
        if sec and len(sec) >= 8:
            msg = msg.replace(sec, "[REDACTED_SECRET]")
    for k in os.environ.get("GEMINI_API_KEYS", "").split(","):
        k = k.strip()
        if k and len(k) >= 8:
            msg = msg.replace(k, "[REDACTED_SECRET]")
    msg = re.sub(r"AIza[0-9A-Za-z_\-]{20,}", "[REDACTED_KEY]", msg)
    msg = re.sub(r"AQ\.[0-9A-Za-z_\-\.]{20,}", "[REDACTED_KEY]", msg)
    msg = re.sub(r"ya29\.[0-9A-Za-z_\-]+", "[REDACTED_TOKEN]", msg)
    msg = re.sub(r"Bearer\s+[A-Za-z0-9_\-\.]+", "Bearer [REDACTED_TOKEN]", msg, flags=re.I)
    return msg
