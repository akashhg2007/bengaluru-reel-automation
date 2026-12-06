"""CLI helper to configure Instagram credentials (IG_USER_ID and IG_ACCESS_TOKEN) in config/secrets.env."""

from __future__ import annotations

import argparse
import http.server
import os
import re
import threading
import urllib.parse
import webbrowser
from typing import Any

import requests

from config import SECRETS_ENV_PATH, load_env, sanitize_err

DEFAULT_META_APP_ID = "1048103591639629"
DEFAULT_REDIRECT_URI = "http://localhost:8765/callback"
FB_SCOPES = "instagram_basic,instagram_content_publish,pages_show_list,pages_read_engagement"


def _graph_ver() -> str:
    return os.environ.get("IG_GRAPH_VERSION", "v21.0").strip()


def _upsert_secrets_env(updates: dict[str, str]) -> None:
    """Update or append key=value entries inside config/secrets.env without printing secrets."""
    SECRETS_ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    text = SECRETS_ENV_PATH.read_text(encoding="utf-8") if SECRETS_ENV_PATH.exists() else ""
    lines = text.splitlines()
    for key, val in updates.items():
        pattern = re.compile(rf"^{re.escape(key)}=")
        replaced = False
        for i, line in enumerate(lines):
            if pattern.match(line):
                lines[i] = f"{key}={val}"
                replaced = True
                break
        if not replaced:
            lines.append(f"{key}={val}")
    SECRETS_ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _exchange_ig_long_lived(short_token: str, app_secret: str) -> str:
    """Exchange a short-lived Instagram Login token for a 60-day long-lived token."""
    resp = requests.get(
        "https://graph.instagram.com/access_token",
        params={
            "grant_type": "ig_exchange_token",
            "client_secret": app_secret,
            "access_token": short_token,
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def _exchange_fb_long_lived(short_token: str, app_id: str, app_secret: str) -> str:
    """Exchange a short-lived Facebook User token for a 60-day long-lived token."""
    resp = requests.get(
        f"https://graph.facebook.com/{_graph_ver()}/oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": app_id,
            "client_secret": app_secret,
            "fb_exchange_token": short_token,
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def _discover_ig_account(token: str) -> dict[str, Any]:
    """Detect whether token is Instagram Login (IGAA) or Facebook Login (EAA) and return account info."""
    ver = _graph_ver()
    if token.startswith("IG"):
        resp = requests.get(
            f"https://graph.instagram.com/{ver}/me",
            params={"fields": "user_id,username,account_type", "access_token": token},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "mode": "instagram_login",
            "ig_user_id": str(data.get("user_id") or data.get("id")),
            "username": data.get("username"),
            "account_type": data.get("account_type"),
        }

    resp = requests.get(
        f"https://graph.facebook.com/{ver}/me/accounts",
        params={"fields": "name,instagram_business_account{id,username}", "access_token": token},
        timeout=30,
    )
    resp.raise_for_status()
    pages = resp.json().get("data", [])
    for page in pages:
        ig_biz = page.get("instagram_business_account")
        if ig_biz and ig_biz.get("id"):
            return {
                "mode": "facebook_login",
                "page_name": page.get("name"),
                "ig_user_id": str(ig_biz["id"]),
                "username": ig_biz.get("username"),
            }
    raise RuntimeError(
        "Facebook token is valid, but no linked Instagram Business/Creator account was found on your Facebook Pages."
    )


def configure_instagram(token: str, app_id: str = "", app_secret: str = "") -> dict[str, Any]:
    """Optionally extend token, discover IG_USER_ID, and save both into config/secrets.env."""
    load_env()
    tok = token.strip()
    if app_secret.strip():
        if tok.startswith("IG"):
            tok = _exchange_ig_long_lived(tok, app_secret.strip())
        elif app_id.strip():
            tok = _exchange_fb_long_lived(tok, app_id.strip(), app_secret.strip())

    info = _discover_ig_account(tok)
    _upsert_secrets_env({"IG_USER_ID": info["ig_user_id"], "IG_ACCESS_TOKEN": tok})
    return info


def run_browser_oauth(app_id: str, app_secret: str, config_id: str = "", port: int = 8765) -> dict[str, Any]:
    """Run direct localhost OAuth dialog (using config_id for Business Login or scope fallback)."""
    ver = _graph_ver()
    redirect_uri = f"http://localhost:{port}/callback"
    captured: dict[str, str] = {}
    done_evt = threading.Event()

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            if "code" in qs:
                captured["code"] = qs["code"][0]
                msg = b"<h2>Meta OAuth succeeded! You can close this tab and return to Antigravity.</h2>"
            else:
                captured["error"] = f"Callback query={parsed.query or '(empty)'}"
                msg = f"<h2>OAuth failed: {captured['error']}</h2>".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(msg)
            done_evt.set()

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.HTTPServer(("127.0.0.1", port), CallbackHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    params: dict[str, str] = {
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
    }
    if config_id.strip():
        params["config_id"] = config_id.strip()
        params["override_default_response_type"] = "true"
    else:
        params["scope"] = FB_SCOPES

    auth_url = f"https://www.facebook.com/{ver}/dialog/oauth?" + urllib.parse.urlencode(params)
    print(f"Opening browser for Meta OAuth approval:\n{auth_url}", flush=True)
    webbrowser.open(auth_url)

    try:
        if not done_evt.wait(timeout=180):
            raise TimeoutError("Timed out waiting 180s for OAuth browser callback on localhost:8765.")
    finally:
        server.shutdown()
        server.server_close()

    if "error" in captured:
        raise RuntimeError(captured["error"])

    tok_resp = requests.get(
        f"https://graph.facebook.com/{ver}/oauth/access_token",
        params={
            "client_id": app_id,
            "redirect_uri": redirect_uri,
            "client_secret": app_secret,
            "code": captured["code"],
        },
        timeout=30,
    )
    tok_resp.raise_for_status()
    short_token = tok_resp.json()["access_token"]
    return configure_instagram(short_token, app_id=app_id, app_secret=app_secret)


def main() -> None:
    parser = argparse.ArgumentParser(description="Auto-configure Instagram credentials in config/secrets.env.")
    parser.add_argument("--token", default="", help="Access token from Meta App Dashboard or Graph API Explorer")
    parser.add_argument("--oauth", action="store_true", help="Run direct browser OAuth flow bypassing Graph API Explorer")
    parser.add_argument("--app-id", default="", help="Meta App ID (defaults to META_APP_ID or 1048103591639629)")
    parser.add_argument("--app-secret", default="", help="Meta App Secret (defaults to META_APP_SECRET)")
    parser.add_argument("--config-id", default="", help="Facebook Login for Business Configuration ID")
    args = parser.parse_args()

    load_env()
    app_id = args.app_id.strip() or os.environ.get("META_APP_ID", DEFAULT_META_APP_ID).strip()
    app_secret = args.app_secret.strip() or os.environ.get("META_APP_SECRET", "").strip()
    config_id = args.config_id.strip() or os.environ.get("META_CONFIG_ID", "").strip()

    try:
        if args.oauth:
            if not app_secret:
                parser.error("--app-secret (or META_APP_SECRET in config/secrets.env) is required with --oauth")
            info = run_browser_oauth(app_id, app_secret, config_id=config_id)
        elif args.token.strip():
            info = configure_instagram(args.token, app_id=app_id, app_secret=app_secret)
        else:
            parser.error("Provide either --token or --oauth --app-secret")
        print(f"Configured Instagram account in config/secrets.env: {info}")
    except Exception as e:
        print(f"[Auth Error] {sanitize_err(e)}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
