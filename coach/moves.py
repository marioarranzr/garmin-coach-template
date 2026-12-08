"""Sessions done a day ahead of their planned day (planned Tuesday, done Monday).

When the plan is redone, Tuesday's workout leaves the calendar, so the match would be lost. The move is kept in
`data/coach_log/moves.json` ("<date>|<sport>": title, planned day) so the Week tab keeps showing Monday's session as
the planned one, in green.
"""
from __future__ import annotations

import json
from pathlib import Path

FILE = "data/coach_log/moves.json"


def path(root: Path) -> Path:
    return Path(root) / FILE


def read(root: Path) -> dict:
    try:
        data = json.loads(path(root).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write(root: Path, moves: dict) -> None:
    p = path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(dict(sorted(moves.items())[-60:]), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
