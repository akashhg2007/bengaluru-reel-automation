"""Idempotent Instagram Reels uploader supporting both Facebook Login (resumable) and Instagram Login (video_url)."""

from __future__ import annotations

import argparse
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from config import load_env, load_json, sanitize_err, save_json


def _raise_for_meta(resp: requests.Response, stage: str) -> None:
    if not resp.ok:
        raise RuntimeError(f"Instagram {stage} HTTP {resp.status_code}: {resp.text}")


def _is_ig_login_token(token: str) -> bool:
    return token.strip().startswith("IG")


def _graph_base(token: str) -> str:
    ver = os.environ.get("IG_GRAPH_VERSION", "v21.0").strip()
    host = "graph.instagram.com" if _is_ig_login_token(token) else "graph.facebook.com"
    return f"https://{host}/{ver}"


def _require_ig_creds() -> tuple[str, str]:
    load_env()
    ig_user_id = os.environ.get("IG_USER_ID", "").strip()
    token = os.environ.get("IG_ACCESS_TOKEN", "").strip()
    if not token:
        raise RuntimeError(
            "Missing IG_ACCESS_TOKEN in config/secrets.env. "
            "Run: uv run python src/auth_instagram.py --token <YOUR_TOKEN>"
        )
    if not ig_user_id and not _is_ig_login_token(token):
        raise RuntimeError(
            "Missing IG_USER_ID in config/secrets.env. "
            "Run: uv run python src/auth_instagram.py --token <YOUR_TOKEN>"
        )
    return ig_user_id, token


def check_ig_account() -> dict[str, Any]:
    """Verify Instagram Graph API credentials for either Instagram Login or Facebook Login."""
    ig_user_id, token = _require_ig_creds()
    base = _graph_base(token)
    if _is_ig_login_token(token):
        resp = requests.get(
            f"{base}/me",
            params={"fields": "user_id,username,account_type", "access_token": token},
            timeout=30,
        )
    else:
        resp = requests.get(
            f"{base}/{ig_user_id}",
            params={"fields": "id,username", "access_token": token},
            timeout=30,
        )
    resp.raise_for_status()
    return resp.json()


def _upload_temp_gcs(video_path: Path, bucket: str) -> tuple[str, str]:
    """Upload reel.mp4 temporarily to a GCS bucket for Instagram Login video_url fetching."""
    obj_name = f"ig-reels-tmp/{int(time.time())}_{video_path.name}"
    gs_uri = f"gs://{bucket}/{obj_name}"
    env = dict(os.environ, CLOUDSDK_METRICS_ENVIRONMENT="datacloud.antigravity")
    subprocess.run(["gcloud", "storage", "cp", str(video_path), gs_uri], check=True, env=env)
    signed = subprocess.run(
        ["gcloud", "storage", "sign-url", gs_uri, "--duration=15m", "--http-verb=GET"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    for line in signed.stdout.splitlines():
        if "signed_url:" in line.lower():
            return line.split(":", 1)[1].strip(), gs_uri
    public_url = f"https://storage.googleapis.com/{bucket}/{obj_name}"
    return public_url, gs_uri


def _cleanup_temp_gcs(gs_uri: str | None) -> None:
    if not gs_uri:
        return
    try:
        env = dict(os.environ, CLOUDSDK_METRICS_ENVIRONMENT="datacloud.antigravity")
        subprocess.run(["gcloud", "storage", "rm", gs_uri], check=False, env=env)
    except Exception:
        pass


def _pick_thumb_offset_ms(episode_dir: Path, thumb_offset_ms: int | None = None) -> int:
    """Choose a vibrant cover frame timestamp (ms) in Beat 1 after initial overlays pop in."""
    if thumb_offset_ms is not None and thumb_offset_ms >= 0:
        return int(thumb_offset_ms)
    env_val = os.environ.get("IG_THUMB_OFFSET_MS", "").strip()
    if env_val:
        return max(0, int(env_val))

    timing_path = episode_dir / "timing.json"
    story_path = episode_dir / "story.json"
    try:
        timing_data = load_json(timing_path)
        aligned = timing_data[0] if isinstance(timing_data, list) and timing_data else []
        story = load_json(story_path, default={})
        beats = story.get("beats", [])
        chosen_idx = 0
        for idx, b in enumerate(beats[: len(aligned)]):
            if b.get("bg") != "plain":
                chosen_idx = idx
                break
        if aligned:
            seg = aligned[chosen_idx]
            t0 = float(seg.get("t0", 0.0))
            t1 = float(seg.get("t1", max(t0 + 2.5, 4.0)))
            dur = max(0.5, t1 - t0)
            target_s = t0 + min(max(1.4, dur * 0.60), max(0.5, dur - 0.45))
            return max(500, int(round(target_s * 1000)))
    except Exception:
        pass
    return 2000


def upload_instagram_reel(
    episode_dir: Path,
    force: bool = False,
    video_url: str = "",
    thumb_offset_ms: int | None = None,
) -> dict[str, Any]:
    """Upload episode_dir/reel.mp4 as an Instagram Reel and publish it."""
    ig_user_id, token = _require_ig_creds()
    if not ig_user_id and _is_ig_login_token(token):
        ig_user_id = str(check_ig_account().get("user_id"))

    receipt_path = episode_dir / "upload_receipt.json"
    receipt = load_json(receipt_path, default={})
    if not force and receipt.get("instagram", {}).get("status") == "uploaded":
        return receipt["instagram"]

    video_path = episode_dir / "reel.mp4"
    story_path = episode_dir / "story.json"
    if not video_path.exists():
        raise FileNotFoundError(f"Video not found: {video_path}")
    story = load_json(story_path)
    caption = (story.get("caption") or story.get("title") or "").strip()[:2200]
    share_to_feed = os.environ.get("IG_SHARE_TO_FEED", "true").strip().lower() in ("1", "true", "yes")
    resolved_thumb_ms = _pick_thumb_offset_ms(episode_dir, thumb_offset_ms=thumb_offset_ms)

    base = _graph_base(token)
    temp_gs_uri: str | None = None

    try:
        if _is_ig_login_token(token):
            public_url = video_url.strip() or os.environ.get("IG_PUBLIC_VIDEO_URL", "").strip()
            gcs_bucket = os.environ.get("IG_GCS_BUCKET", "").strip()
            if not public_url and gcs_bucket:
                public_url, temp_gs_uri = _upload_temp_gcs(video_path, gcs_bucket)
            if not public_url:
                raise RuntimeError(
                    "Instagram Login tokens (graph.instagram.com) require a public video_url "
                    "(or set IG_GCS_BUCKET in config/secrets.env for automatic GCS signed URL hosting), "
                    "whereas Facebook Login tokens (graph.facebook.com) upload local files directly."
                )
            init_resp = requests.post(
                f"{base}/{ig_user_id}/media",
                data={
                    "media_type": "REELS",
                    "video_url": public_url,
                    "caption": caption,
                    "thumb_offset": str(resolved_thumb_ms),
                    "share_to_feed": "true" if share_to_feed else "false",
                    "access_token": token,
                },
                timeout=45,
            )
            init_resp.raise_for_status()
            container_id = init_resp.json()["id"]
        else:
            # Facebook Login supports direct local binary Resumable Upload via rupload.facebook.com.
            # Retry with a brand-new container if rupload rejects a stale/unpropagated container ID.
            file_bytes = video_path.read_bytes()
            container_id = ""
            last_up_resp: requests.Response | None = None
            last_up_exc: Exception | None = None
            for container_attempt in range(4):
                try:
                    init_resp = requests.post(
                        f"{base}/{ig_user_id}/media",
                        data={
                            "media_type": "REELS",
                            "upload_type": "resumable",
                            "caption": caption,
                            "thumb_offset": str(resolved_thumb_ms),
                            "share_to_feed": "true" if share_to_feed else "false",
                            "access_token": token,
                        },
                        timeout=45,
                    )
                    _raise_for_meta(init_resp, "media_init")
                    init_data = init_resp.json()
                    container_id = init_data["id"]
                    upload_uri = init_data["uri"]

                    # Wait for Meta edge container propagation before binary upload
                    time.sleep(5.0 + container_attempt * 4.0)
                    up_resp = requests.post(
                        upload_uri,
                        headers={
                            "Authorization": f"OAuth {token}",
                            "offset": "0",
                            "file_size": str(len(file_bytes)),
                            "Content-Type": "application/octet-stream",
                        },
                        data=file_bytes,
                        timeout=300,
                    )
                    last_up_resp = up_resp
                    if up_resp.ok:
                        break
                    print(
                        f"[Instagram] rupload attempt {container_attempt + 1} failed HTTP {up_resp.status_code}: {up_resp.text}; retrying with fresh container...",
                        flush=True,
                    )
                except requests.RequestException as exc:
                    last_up_exc = exc
                    last_up_resp = None
                    print(
                        f"[Instagram] rupload network error on attempt {container_attempt + 1} ({sanitize_err(exc)}); retrying with fresh container...",
                        flush=True,
                    )
                time.sleep(5.0 * (container_attempt + 1))
            else:
                if last_up_resp is not None:
                    _raise_for_meta(last_up_resp, "rupload")
                raise RuntimeError(f"Instagram rupload failed after retries: {last_up_exc}") from last_up_exc

        # Poll container until FINISHED
        status_code = "IN_PROGRESS"
        for _ in range(40):
            try:
                st_resp = requests.get(
                    f"{base}/{container_id}",
                    params={"fields": "status_code,status", "access_token": token},
                    timeout=30,
                )
            except requests.RequestException:
                time.sleep(5)
                continue
            _raise_for_meta(st_resp, "container_status")
            st_json = st_resp.json()
            status_code = st_json.get("status_code", "UNKNOWN")
            if status_code == "FINISHED":
                break
            if status_code in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"Instagram container processing failed: {st_json}")
            time.sleep(5)
        else:
            raise TimeoutError(
                f"Timed out waiting for Instagram media container {container_id} (last={status_code})"
            )

        # Brief settle after FINISHED + network-resilient publish retry
        time.sleep(3)
        pub_resp: requests.Response | None = None
        last_pub_exc: Exception | None = None
        for attempt in range(3):
            try:
                pub_resp = requests.post(
                    f"{base}/{ig_user_id}/media_publish",
                    data={"creation_id": container_id, "access_token": token},
                    timeout=60,
                )
                if pub_resp.ok:
                    break
            except requests.RequestException as exc:
                last_pub_exc = exc
                pub_resp = None
            time.sleep(5 * (attempt + 1))
        if pub_resp is None:
            raise RuntimeError(f"Instagram media_publish failed after retries: {last_pub_exc}") from last_pub_exc
        _raise_for_meta(pub_resp, "media_publish")
        media_id = pub_resp.json()["id"]

        permalink = None
        try:
            meta_resp = requests.get(
                f"{base}/{media_id}",
                params={"fields": "permalink", "access_token": token},
                timeout=20,
            )
            if meta_resp.ok:
                permalink = meta_resp.json().get("permalink")
        except Exception:
            pass

        ig_result = {
            "status": "uploaded",
            "container_id": container_id,
            "media_id": media_id,
            "permalink": permalink,
            "thumb_offset_ms": resolved_thumb_ms,
            "uploaded_at": datetime.now(timezone.utc).isoformat(),
        }
        receipt["instagram"] = ig_result
        save_json(receipt_path, receipt)
        return ig_result
    finally:
        _cleanup_temp_gcs(temp_gs_uri)


def main() -> None:
    parser = argparse.ArgumentParser(description="Upload reel.mp4 to Instagram Reels via Meta Graph API.")
    parser.add_argument("episode_dir", nargs="?", type=Path, help="Episode directory containing reel.mp4")
    parser.add_argument("--check", action="store_true", help="Verify Instagram credentials")
    parser.add_argument("--force", action="store_true", help="Re-upload even if receipt exists")
    parser.add_argument("--video-url", default="", help="Public video URL (optional for Instagram Login tokens)")
    parser.add_argument("--thumb-offset-ms", type=int, default=None, help="Reel cover frame offset in milliseconds")
    args = parser.parse_args()

    try:
        if args.check:
            print(check_ig_account())
            return
        if not args.episode_dir:
            parser.error("episode_dir is required unless --check is set.")
        res = upload_instagram_reel(
            args.episode_dir,
            force=args.force,
            video_url=args.video_url,
            thumb_offset_ms=args.thumb_offset_ms,
        )
        print(res)
    except Exception as e:
        print(f"[Instagram Error] {sanitize_err(e)}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
