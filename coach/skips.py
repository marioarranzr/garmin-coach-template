"""Sessions a day had planned and you skipped.

When you write "no bike today", the plan is redone and the ride leaves the Garmin calendar and the watch. The day had
it planned all the same, so it's kept in `data/coach_log/skipped.json` ("<date>": [{title, meta}]): the dashboard, the
reviews and the next plans still know, and done the day after it counts as that session done late.
"""
from __future__ import annotations

import json
from pathlib import Path

FILE = "data/coach_log/skipped.json"


def read(root: Path) -> dict:
    try:
        data = json.loads((Path(root) / FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write(root: Path, skips: dict) -> None:
    p = Path(root) / FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    kept = {k: v for k, v in sorted(skips.items())[-120:] if v}
    p.write_text(json.dumps(kept, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def update(root: Path, day: str, dropped: list[dict], planned: list[str]) -> None:
    """`dropped`: calendar entries that left the day; `planned`: the titles it has now (no longer skipped)."""
    skips = read(root)
    before = json.dumps(skips, sort_keys=True)
    gone = {e["title"]: e for e in skips.get(day, []) if e["title"] not in planned}
    gone.update({e["session"]["title"]: {"title": e["session"]["title"], "meta": e.get("meta") or {}} for e in dropped})
    skips[day] = list(gone.values())
    if json.dumps({k: v for k, v in skips.items() if v}, sort_keys=True) != before:
        write(root, skips)


def forget(root: Path, day: str, title: str) -> None:
    """A skipped session you did after all, on another day: it's shown there."""
    skips = read(root)
    if any(e["title"] == title for e in skips.get(day, [])):
        skips[day] = [e for e in skips[day] if e["title"] != title]
        write(root, skips)
