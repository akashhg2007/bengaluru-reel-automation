"""Idempotent YouTube Shorts uploader using YouTube Data API v3 (OAuth 2.0)."""

from __future__ import annotations

import argparse
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import ROOT_DIR, load_env, load_json, sanitize_err, save_json

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def _resolve_path(env_val: str, default_rel: str) -> Path:
    p = Path(env_val or default_rel)
    return p if p.is_absolute() else (ROOT_DIR / p)


def get_youtube_credentials(interactive: bool = False) -> Any:
    """Load, refresh, or interactively obtain YouTube OAuth credentials."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    load_env()
    secret_path = _resolve_path(
        os.environ.get("YOUTUBE_CLIENT_SECRET_PATH", ""), "config/youtube_client_secret.json"
    )
    token_path = _resolve_path(
        os.environ.get("YOUTUBE_TOKEN_PATH", ""), "state/youtube_token.json"
    )

    creds: Credentials | None = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(creds.to_json(), encoding="utf-8")
        return creds

    if not interactive:
        if not secret_path.exists():
            raise RuntimeError(
                f"Missing YouTube OAuth client secret at {secret_path}. "
                "Download your Desktop OAuth JSON from Google Cloud Console first."
            )
        raise RuntimeError(
            f"YouTube OAuth token missing or expired at {token_path}. "
            "Run: uv run python src/upload_youtube.py --auth-only"
        )

    if not secret_path.exists():
        raise FileNotFoundError(
            f"YouTube client secret not found at {secret_path}. Place your OAuth Desktop JSON there first."
        )

    flow = InstalledAppFlow.from_client_secrets_file(str(secret_path), SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(creds.to_json(), encoding="utf-8")
    return creds


def upload_youtube_short(
    episode_dir: Path,
    interactive: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Upload episode_dir/reel.mp4 as a YouTube Short and update upload_receipt.json."""
    load_env()
    receipt_path = episode_dir / "upload_receipt.json"
    receipt = load_json(receipt_path, default={})
    if not force and receipt.get("youtube", {}).get("status") == "uploaded":
        return receipt["youtube"]

    video_path = episode_dir / "reel.mp4"
    story_path = episode_dir / "story.json"
    if not video_path.exists():
        raise FileNotFoundError(f"Video not found: {video_path}")
    story = load_json(story_path)

    title = (story.get("youtube_title") or story.get("title") or "Bengaluru Update #Shorts").strip()
    if "#shorts" not in title.lower():
        title = f"{title[:92]} #Shorts"
    title = title[:100]

    caption = (story.get("caption") or "").strip()
    description = f"{caption}\n\n#Shorts #Bengaluru #NammaBengaluru".strip()
    tags = list(dict.fromkeys(["Shorts", *(story.get("tags") or [])]))[:15]
    privacy = os.environ.get("YOUTUBE_PRIVACY_STATUS", "public").strip().lower()
    category_id = os.environ.get("YOUTUBE_CATEGORY_ID", "27").strip()

    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    creds = get_youtube_credentials(interactive=interactive)
    youtube = build("youtube", "v3", credentials=creds)

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": category_id,
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    response = None
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            media = MediaFileUpload(str(video_path), chunksize=8 * 1024 * 1024, resumable=True, mimetype="video/mp4")
            request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
            response = None
            while response is None:
                _, response = request.next_chunk()
            break
        except HttpError as he:
            last_err = he
            status = getattr(getattr(he, "resp", None), "status", None)
            if status in (500, 502, 503, 504) and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            raise
        except (TimeoutError, OSError) as net_err:
            last_err = net_err
            if attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            raise
    if response is None and last_err is not None:
        raise last_err

    video_id = response["id"]
    actual_privacy = response.get("status", {}).get("privacyStatus", privacy)
    yt_result = {
        "status": "uploaded",
        "video_id": video_id,
        "url": f"https://www.youtube.com/shorts/{video_id}",
        "requested_privacy": privacy,
        "actual_privacy": actual_privacy,
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
    }
    receipt["youtube"] = yt_result
    save_json(receipt_path, receipt)
    return yt_result


def main() -> None:
    parser = argparse.ArgumentParser(description="Upload reel.mp4 to YouTube Shorts.")
    parser.add_argument("episode_dir", nargs="?", type=Path, help="Episode directory containing reel.mp4")
    parser.add_argument("--auth-only", action="store_true", help="Run one-time OAuth browser flow")
    parser.add_argument("--interactive", action="store_true", help="Allow browser auth if token is missing")
    parser.add_argument("--force", action="store_true", help="Re-upload even if receipt exists")
    args = parser.parse_args()

    try:
        if args.auth_only:
            get_youtube_credentials(interactive=True)
            print("YouTube OAuth credentials saved successfully.")
            return
        if not args.episode_dir:
            parser.error("episode_dir is required unless --auth-only is set.")
        res = upload_youtube_short(args.episode_dir, interactive=args.interactive, force=args.force)
        print(res)
    except Exception as e:
        print(f"[YouTube Error] {sanitize_err(e)}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
