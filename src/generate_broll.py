"""Optional 9:16 B-roll video generation via Gemini Omni 1.2 Flash (gemini-omni-1.2-flash)."""

from __future__ import annotations

import argparse
import base64
import os
import time
from pathlib import Path
from typing import Any

from config import get_gemini_api_keys, load_env, probe_media, sanitize_err


def _upload_and_wait(client: Any, image_path: Path) -> tuple[str, str]:
    """Upload a local reference image via Files API and wait until ACTIVE."""
    uploaded = client.files.upload(file=str(image_path))
    name = uploaded.name
    for _ in range(30):
        meta = client.files.get(name=name)
        state = getattr(getattr(meta, "state", None), "name", None) or str(getattr(meta, "state", ""))
        if "ACTIVE" in state.upper():
            return meta.uri, getattr(meta, "mime_type", None) or "image/png"
        if "FAILED" in state.upper():
            raise RuntimeError(f"Gemini Files upload failed for {image_path.name}")
        time.sleep(2)
    raise TimeoutError(f"Timed out waiting for uploaded file {image_path.name} to become ACTIVE")


def generate_broll_clip(
    prompt: str,
    output_mp4: Path,
    duration_sec: int = 5,
    resolution: str = "1080p",
    first_frame: Path | None = None,
    timeout_sec: int = 180,
) -> dict[str, Any]:
    """Generate a silent-ready 9:16 B-roll video clip using gemini-omni-1.2-flash via background polling."""
    keys = get_gemini_api_keys()
    if not keys:
        return {"status": "skipped", "reason": "GEMINI_API_KEY is not set"}

    enabled = os.environ.get("USE_GEMINI_BROLL", "true").strip().lower() in ("1", "true", "yes")
    if not enabled:
        return {"status": "skipped", "reason": "USE_GEMINI_BROLL is disabled"}

    from google import genai
    from google.genai import types

    duration_sec = max(3, min(15, int(duration_sec)))
    model = os.environ.get("GEMINI_VIDEO_MODEL", "gemini-omni-1.2-flash")
    last_reason = "unknown"

    for idx, api_key in enumerate(keys):
        try:
            client = genai.Client(api_key=api_key, http_options=types.HttpOptions(api_version="v1beta", timeout=60_000))
            if first_frame and first_frame.exists():
                uri, mime = _upload_and_wait(client, first_frame)
                inputs: Any = [
                    {"type": "image", "uri": uri, "mime_type": mime},
                    {"type": "text", "text": f"{prompt.strip()}. Use the provided image as the starting frame."},
                ]
            else:
                inputs = prompt.strip()

            interaction = client.interactions.create(
                model=model,
                input=inputs,
                response_format={
                    "type": "video",
                    "aspect_ratio": "9:16",
                    "duration": f"{duration_sec}s",
                    "resolution": resolution,
                    "delivery": "uri",
                },
                background=True,
            )

            deadline = time.monotonic() + timeout_sec
            while getattr(interaction, "status", None) in ("queued", "in_progress", None):
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out after {timeout_sec}s polling {interaction.id}")
                time.sleep(5)
                interaction = client.interactions.get(interaction.id)

            if interaction.status != "completed":
                errs = getattr(interaction, "errors", None) or getattr(interaction, "error", None)
                raise RuntimeError(f"status={interaction.status}, errors={sanitize_err(str(errs))}")

            ov = getattr(interaction, "output_video", None)
            if not ov:
                raise RuntimeError("Empty output_video in Gemini Omni response")

            output_mp4.parent.mkdir(parents=True, exist_ok=True)
            if getattr(ov, "uri", None):
                video_bytes = client.files.download(file=ov.uri)
                output_mp4.write_bytes(video_bytes)
            elif getattr(ov, "data", None):
                output_mp4.write_bytes(base64.b64decode(ov.data))
            else:
                raise RuntimeError("output_video contained neither uri nor data")

            info = probe_media(output_mp4)
            return {
                "status": "ok",
                "model": model,
                "key_index": idx + 1,
                "path": str(output_mp4),
                "interaction_id": getattr(interaction, "id", None),
                "media": info,
            }
        except Exception as e:
            last_reason = sanitize_err(e)
            continue

    return {"status": "failed", "reason": last_reason}


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate a 9:16 B-roll clip via Gemini Omni 1.2 Flash.")
    parser.add_argument("prompt", help="Visual prompt for 9:16 video clip")
    parser.add_argument("--out", type=Path, required=True, help="Output MP4 path")
    parser.add_argument("--duration", type=int, default=5, help="Clip duration in seconds (3..15)")
    parser.add_argument("--resolution", default="1080p", choices=["360p", "720p", "1080p", "4k"])
    parser.add_argument("--first-frame", type=Path, default=None, help="Optional PNG first frame")
    args = parser.parse_args()

    res = generate_broll_clip(
        args.prompt,
        args.out,
        duration_sec=args.duration,
        resolution=args.resolution,
        first_frame=args.first_frame,
    )
    print(res)


if __name__ == "__main__":
    main()
