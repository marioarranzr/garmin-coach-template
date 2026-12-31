"""Sessions done a day ahead of their planned day (planned Tuesday, done Monday).

When the plan is redone, Tuesday's workout leaves the calendar, so the match would be lost. The move is kept in
`data/coach_log/moves.json` ("<date>|<sport>": title, planned day) so the Week tab keeps showing Monday's session as
the planned one, in green.
"""
from __future__ import annotations

import datetime as dt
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


def rebuild(title: str, meta: dict, phase, wk: int):
    """The session behind a title ("Long run 9 km"), to put it on the day you did it."""
    from dataclasses import replace
    from .calendar import session_from
    from .planner import make_bike, make_run, make_swim
    from .strength import make_strength
    x = session_from(title, meta)
    if x["sport"] == "run":
        s = make_run(x["kind"], x["distance_km"] or 5, phase, wk)
    elif x["sport"] == "bike":
        s = make_bike(x["kind"], phase, x["duration_min"], wk)
    elif x["sport"] == "swim":
        s = make_swim(x["kind"], phase)
    elif x["sport"] == "strength":
        s = make_strength(x["kind"], phase, wk)
    else:
        return None
    return replace(s, title=title)


def sync(api, cfg: dict, root: Path, now: dt.datetime, notes_api=None, strava_http=None) -> list[str]:
    """A session you did a day early or late moves, in Garmin and in Todoist, to the day you did it (the Week tab
    shows the same). Looks at today and yesterday; runs before anything is planned. Returns what it moved."""
    from . import garmin_api as G, strava as S
    from .calendar import Calendar, fit, footer
    from .match import tag_followed
    from .notes import move_task
    from . import skips, thresholds
    from .planner import phase_for, set_ftp, set_venues, week_index
    from .strength import set_loads
    from .workouts import to_garmin
    cfg = thresholds.apply(cfg, root, now.date())
    for set_up in (set_ftp, set_loads, set_venues):
        set_up(cfg)
    today = now.date()
    recent = [today - dt.timedelta(days=1), today]
    since = today - dt.timedelta(days=3)
    acts, _ = S.merge(G.fetch_activities(api, since, today),
                      S.fetch(since, today, **({"http": strava_http} if strava_http else {})))
    if not any(a["date"] >= recent[0].isoformat() for a in acts):
        return []
    cal, log_ = Calendar(api, cfg, skips.read(root)), read(root)
    before = dict(log_)
    tag_followed(acts, cal, [today - dt.timedelta(days=i) for i in (3, 2, 1, 0)], moves=log_)
    if log_ != before:
        write(root, log_)
    out = []
    for a in acts:
        day = dt.date.fromisoformat(a["date"])
        if not a.get("moved_from") or day not in recent:
            continue
        title, origin = a["followed"], dt.date.fromisoformat(a["moved_from"])
        old = [e for draft in (False, True) for e in cal.planned(origin, draft=draft) if e["session"]["title"] == title]
        if not any(e["session"]["title"] == title for e in cal.plan(day)):
            phase = phase_for(day, cfg)
            meta = (old[0]["meta"] if old else {}) or {"min": round(a["duration_min"])}
            s = rebuild(title, meta, phase, week_index(origin, cfg))
            if s is None or not s.steps:
                continue
            body = f"Planned for {origin:%A}, done on {day:%A}.\n\n{s.brief or s.detail}"
            G.upload_and_schedule(api, to_garmin(s, cfg, fit(body, footer(phase.describe(), now, True))), day.isoformat())
            out.append(title)
        G.remove_uploaded(api, old)                  # only once it's on its new day
        skips.forget(root, origin.isoformat(), title)
        move_task(cfg, title, origin, day, api=notes_api)
    return out
