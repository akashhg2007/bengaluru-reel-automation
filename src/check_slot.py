"""Stdlib-only guard to check if today's IST slot was already published (safe before uv sync)."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))


def _uploaded_on_active_ist_day(item: dict, today_ist: object) -> bool:
    """Confirm upload happened on/after 06:00 AM IST today so pre-dawn delayed crons don't block today's slots."""
    for plat in ("instagram", "youtube"):
        raw_ts = ((item.get(plat) or {}).get("uploaded_at") or "").strip()
        if not raw_ts:
            continue
        try:
            dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt_ist = dt.astimezone(IST)
            if dt_ist.date() == today_ist and dt_ist.hour >= 6:
                return True
        except Exception:
            continue
    # Fallback when uploaded_at is absent: trust folder date
    return not any((item.get(p) or {}).get("uploaded_at") for p in ("instagram", "youtube"))


def is_slot_done_today(slot: str, history_path: Path | None = None) -> bool:
    path = history_path or (Path(__file__).resolve().parent.parent / "state" / "published_history.json")
    if not path.exists():
        return False
    today_ist = datetime.now(IST).date()
    prefix = f"{today_ist.strftime('%Y-%m-%d')}_{slot}_"
    data = json.loads(path.read_text(encoding="utf-8"))
    for item in data.get("published", []):
        ep = str(item.get("episode_dir", ""))
        ig = (item.get("instagram") or {}).get("status") == "uploaded"
        yt = (item.get("youtube") or {}).get("status") == "uploaded"
        if prefix in ep and (ig or yt) and _uploaded_on_active_ist_day(item, today_ist):
            return True
    return False


if __name__ == "__main__":
    slot = sys.argv[1] if len(sys.argv) > 1 else "morning"
    sys.exit(0 if is_slot_done_today(slot) else 1)
