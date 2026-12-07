"""Stdlib-only guard to check if today's IST slot was already published (safe before uv sync)."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))


def is_slot_done_today(slot: str, history_path: Path | None = None) -> bool:
    path = history_path or (Path(__file__).resolve().parent.parent / "state" / "published_history.json")
    if not path.exists():
        return False
    today_ist = datetime.now(IST).strftime("%Y-%m-%d")
    prefix = f"{today_ist}_{slot}_"
    data = json.loads(path.read_text(encoding="utf-8"))
    for item in data.get("published", []):
        ep = str(item.get("episode_dir", ""))
        ig = (item.get("instagram") or {}).get("status") == "uploaded"
        yt = (item.get("youtube") or {}).get("status") == "uploaded"
        if prefix in ep and (ig or yt):
            return True
    return False


if __name__ == "__main__":
    slot = sys.argv[1] if len(sys.argv) > 1 else "morning"
    sys.exit(0 if is_slot_done_today(slot) else 1)
