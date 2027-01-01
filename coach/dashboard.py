"""Daily training dashboard, served locally or exported as a self-contained snapshot."""
from __future__ import annotations

import datetime as dt
import html
import http.server
import json
import logging
import os
import re as _re
import threading
import webbrowser
from pathlib import Path

from . import garmin_api as G
from . import insights, today_view
from . import paces as P
from . import week as W
from .calendar import Calendar
from .planner import (load_races, rebuilding, compute_week_target, history_start, learn_long_day,
                      monday_of, phase_for, plan_day, week_parts)

log = logging.getLogger(__name__)
PORT = 8765

# Sport types that count as cycling (Garmin + Strava/MyWhoosh variants)
_BIKE_SPORTS = {"bike", "cycling", "virtual_ride", "indoor_cycling", "e_bike_ride"}


def _is_bike(sport: str) -> bool:
    s = sport.lower()
    return s in _BIKE_SPORTS or "cycling" in s or s.startswith("bike")


# ── data helpers ──────────────────────────────────────────────────────────────

_KIND_LABEL: dict[str, str | None] = {
    "5k": "5 km road run",
    "10k": "10 km road run",
    "half": "Half marathon · 21 km",
    "marathon": "Marathon · 42 km",
    "road": None,        # use distance_km from config
    "tri_sprint": "Sprint triathlon",
    "tri_olympic": "Olympic triathlon",
    "tri_half": "70.3",
    "tri_full": "Ironman",
    "tri": "Triathlon",
    "bike": None,        # use distance_km from config
}


def _race_sub(race: dict) -> str:
    """Short distance/type label for the race status card."""
    kind = race.get("kind", "")
    label = _KIND_LABEL.get(kind)
    if label is None:
        dist = race.get("distance_km")
        label = f"{dist:g} km" if dist else kind.replace("_", " ")
    return label


def _race_countdown(cfg: dict, today: dt.date) -> dict | None:
    races = sorted(
        (r for r in cfg.get("races") or []
         if dt.date.fromisoformat(str(r["date"])) >= today),
        key=lambda r: str(r["date"]),
    )
    if not races:
        return None
    r = races[0]
    d = dt.date.fromisoformat(str(r["date"]))
    weeks = (d - today).days / 7
    return {
        "name": r.get("name") or r["kind"].replace("_", " "),
        "date": d.isoformat(),
        "days": (d - today).days,
        "weeks": round(weeks, 1),
        "priority": r.get("priority", "A"),
        "kind": r["kind"],
        "distance_km": r.get("distance_km"),
        "distances": r.get("distances"),
    }


_COACH_PREFIX = _re.compile(r'^(?:[^-·]+\s-\s+)?Coach(?:\s+draft)?\s+·\s+', _re.IGNORECASE)


def _clean_name(name: str) -> str:
    """An activity started from a coach workout is named by Garmin "<city> - <workout name>",
    and cut after ~45 characters ("Winterthur - Coach draft · Easy run 5.5 km +"): show just the
    workout, without the city, the 'Coach' prefix or a dangling '+'."""
    return _re.sub(r'\s*\+\s*$', '', _COACH_PREFIX.sub("", name).strip()).strip()


def _weekly_history(acts: list[dict], today: dt.date, weeks: int = 12) -> list[dict]:
    """[{week_of, run_km, bike_min, swim_m}] for the last `weeks` complete weeks + current."""
    out = []
    mon = monday_of(today)
    for i in range(weeks, -1, -1):  # i=0 is the current (partial) week
        start = mon - dt.timedelta(weeks=i)
        end = start + dt.timedelta(days=7) if i > 0 else today + dt.timedelta(days=1)
        wa = [a for a in acts if start.isoformat() <= a["date"] < end.isoformat()]
        out.append({
            "week_of": start.isoformat(),
            "run_km": round(sum(a["distance_km"] or 0 for a in wa if a["sport"] == "run"), 1),
            "bike_min": round(sum(a.get("duration_min") or 0 for a in wa if _is_bike(a["sport"])), 0),
            "swim_m": round(sum((a.get("swum_m") or (a["distance_km"] or 0) * 1000)
                                for a in wa if a["sport"] == "swim")),
        })
    return out


def _whole_lines(desc: str) -> str:
    """Without the half line left in workouts saved before long texts were shortened by whole
    parts ("Rea…"): back to its last full sentence, or gone. A list of exercises stays."""
    out = []
    for line in desc.splitlines():
        if line.endswith("…") and " · " not in line:
            line = "".join(_re.findall(r".*[.!?](?=\s)", line)[:1])
            if not line:
                continue
        out.append(line)
    return _re.sub(r"\n{3,}", "\n\n", "\n".join(out))


def _workout(cal: Calendar, entry: dict) -> dict:
    try:
        return cal.api.get_workout_by_id(entry["workoutId"]) or {}
    except Exception as e:  # noqa: BLE001
        log.warning("Couldn't read workout %s: %s", entry.get("workoutId"), e)
        return {}


def _full_description(cal: Calendar, entry: dict) -> str:
    return _whole_lines(str(_workout(cal, entry).get("description") or ""))


def _merge_descriptions(items: list[tuple[str, str]]) -> str:
    """The descriptions of a day's sessions as one text, in reading order: what the coach
    says about the day, then each session ("## title" + its own instructions), then what
    they share about you (readiness, sleep, phase). `items`: [(session title, description)]."""
    paras = [[p.strip() for p in (t or "").strip().split("\n\n") if p.strip()] for _, t in items]
    if not paras:
        return ""
    if len(items) == 1:
        return "\n\n".join(paras[0])
    # a paragraph shortened in one session (Garmin's limit) is the same as the full one in another
    everything = [p for ps in paras for p in ps]
    paras = [[max((q for q in everything if q.startswith(p)), key=len) for p in ps] for ps in paras]
    common = {p for ps in paras for p in ps if sum(p in other for other in paras) > 1}
    if all(p in common for ps in paras for p in ps):
        return "\n\n".join(dict.fromkeys(p for ps in paras for p in ps))
    head, tail, body = [], [], []
    for (title, _), ps in zip(items, paras):
        mine = [p for p in ps if p not in common]
        start = ps.index(mine[0]) if mine else 0
        head += ps[:start]
        tail += [p for p in ps[start:] if p in common]
        if mine:
            body.append(f"## {title}\n" + "\n\n".join(mine))
    head = list(dict.fromkeys(head))
    return "\n\n".join(head + body + [p for p in dict.fromkeys(tail) if p not in head])


def _desc_html(desc: str) -> str:
    """Description text as HTML lines; a "## title" line starts a session's section."""
    out = []
    for line in desc.splitlines():
        out.append(f'<strong class="desc-h">{_e(line[3:])}</strong>' if line.startswith("## ") else _e(line))
    return "<br>".join(out)


def _day_rows(cal: Calendar, acts: list[dict], start: dt.date, days: int, today: dt.date,
              drafts: bool = False, full_text: bool = False, project=None,
              horizon: dt.date | None = None, races: dict | None = None,
              race_km: dict | None = None) -> list[dict]:
    """`project(day)` → session titles from the weekly template, used for days after
    `horizon` (the coach only drafts the next few days; the rest isn't planned yet)."""
    out = []
    for i in range(days):
        day = start + dt.timedelta(days=i)
        entries = getattr(cal, "planned", cal.plan)(day)
        draft = not entries and (drafts or day >= today)
        if draft:
            entries = cal.plan(day, draft=True)
        done = [a for a in acts if a["date"] == day.isoformat()]
        # a session done a day early or late belongs to the day you did it: it's shown there, not on its first day
        gone = {a["followed"] for a in acts if a.get("moved_from") == day.isoformat() and a["date"] != day.isoformat()}
        entries = [e for e in entries if e["session"]["title"] not in gone]
        moved = [a["followed"] for a in done if a.get("moved_from")]
        entries_left = [e for e in entries if e["session"]["title"] not in moved]      # moved in Garmin too: once is enough
        planned = moved + [e["session"]["title"] for e in entries_left]
        if not planned and races and day in races:
            planned = [f"RACE: {races[day]}"]          # the race isn't a workout on the watch, but it is the day's plan
        if races and day in races and not entries:      # the race itself: a run covering ≥ 85 % of its distance counts as it
            need = 0.85 * ((race_km or {}).get(day) or 0)
            runs = [a for a in done if a.get("sport") == "run" and (a.get("distance_km") or 0) >= max(need, 3)
                    and not a.get("followed")]
            if runs:
                max(runs, key=lambda a: a["distance_km"])["followed"] = planned[0]
        shown = [a for a in done if (a.get("distance_km") or 0) > 0 or (a.get("duration_min") or 0) > 0]
        projected = False
        if not entries and project and horizon and day > horizon:
            planned, projected = project(day), True
        required = moved + [e["session"]["title"] for e in entries if not e["session"].get("optional")]
        if not entries and races and day in races:
            required = planned[:1]
        followed = {a["followed"] for a in done if a.get("followed")}
        status = ""      # green: did what was planned; yellow: planned but done differently, less or not at all
        if required and day <= today:
            if all(t in followed for t in required):
                status = "ok"
            elif day < today or done:
                status = "partial"
        # Reuse the description fetch for the individual cards and the merged Week text.
        texts, sessions = [], {}
        if full_text:
            for entry in entries:
                workout = _workout(cal, entry) if entry.get("workoutId") else {}
                title = entry["session"]["title"]
                text = _whole_lines(str(workout.get("description") or ""))
                if entry.get("workoutId"):
                    texts.append((title, text))
                sessions[title] = today_view.session(entry, workout, _clean_desc(text))
        removed = [e["session"]["title"] for e in entries if e.get("skipped")]
        unavailable = not any(t not in removed for t in planned) and (day.year, day.month) in getattr(cal, "failed", set())
        out.append({
            "date": day.isoformat(),
            "status": status,
            "weekday": day.strftime("%A"),
            "is_today": day == today,
            "is_past": day < today,
            "projected": projected,
            "planned": planned,
            "description": _merge_descriptions(texts),
            "sessions": sessions,
            # Keep the original plan for reviews and activity matching. The UI shows
            # these superseded sessions separately from what is still scheduled.
            "removed": removed,
            "recorded": [_recorded_activity(a) for a in shown],
            "draft": bool(draft and entries),
            "unavailable": unavailable,
            "followed": [title for title in planned if title in followed],
            "partial": [a["plan_title"] for a in shown if a.get("plan_title") and _act_status(a) == "part"],
            "done": [_done_text(a, " — ", ", ") for a in shown],
            "done_status": [_act_status(a) for a in shown],
        })
    return out


PARTIAL_FROM = 0.35      # below this it's not what the day asked for at all


def _act_status(a: dict) -> str:
    """green: did what was planned; yellow: part of it; none: not planned that day, or not what it asked."""
    if a.get("followed"):
        return "ok"
    return "part" if (a.get("plan_score") or 0) >= PARTIAL_FROM else ""


def _recorded_activity(a: dict) -> dict:
    """Actual measurements, kept separate from the workout's estimated duration and distance."""
    sport = _log_sport(a)
    if (a.get("type") or "").lower() in {"walking", "walk", "hiking", "hike"}:
        sport = "walk"
    name = a.get("name") or sport.replace("_", " ").title()
    if _COACH_PREFIX.match(name):
        # A watch activity name can include the planned distance or time.
        name = _re.sub(r",? \d+(?:\.\d+)?(?:'| km| m)(?: \(optional\))?$", "", _clean_name(name))
    if _is_bike(sport):
        sport = "bike"
    elif sport == "strength_training":
        sport = "strength"
    return {"sport": sport, "name": name, "duration_min": a.get("duration_min") or 0,
            "distance_km": a.get("distance_km") or 0, "status": _act_status(a)}


def _done_items(d: dict, sep: str) -> str:
    """The day's activities, each coloured by how it matches the plan."""
    marks = d.get("done_status") or [""] * len(d["done"])
    return sep.join(f'<span class="a-{m or "none"}">{_e(x)}</span>' for x, m in zip(d["done"], marks))


def _done_text(a: dict, sep: str, sep2: str) -> str:
    """"Name — 5.6 km, 33'" (no km for strength and the like)."""
    km = f"{a['distance_km']:g} km{sep2}" if (a.get("distance_km") or 0) > 0 else ""
    return f"{a.get('name') or a['sport']}{sep}{km}{a.get('duration_min') or 0:.0f}'"


def _strength_workouts(cal: Calendar, today: dt.date) -> list[dict]:
    """Every strength workout in the Garmin calendar from a week ago to two weeks ahead,
    drafts or not (whatever the coach's prefix), read from the workout itself."""
    from . import strength as ST
    out, seen = [], set()
    mine = cal.prefix.removesuffix(" ·")          # "Coach": workouts from other apps (RestOrTrain…) aren't ours
    start, end = today - dt.timedelta(days=7), today + dt.timedelta(days=14)
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        for item in cal._month(y, m):
            day, title = str(item.get("date") or "")[:10], str(item.get("title") or "")
            if not (start.isoformat() <= day <= end.isoformat()) or "strength" not in title.lower() \
                    or not title.startswith(mine):
                continue
            wid = item.get("workoutId") or G.find_key(item, "workoutId")
            if not wid or (day, wid) in seen:
                continue
            seen.add((day, wid))
            try:
                blocks = ST.read_workout(cal.api.get_workout_by_id(wid) or {})
            except Exception as e:  # noqa: BLE001
                log.warning("Couldn't read strength workout %s: %s", wid, e)
                blocks = []
            name = title.split("·", 1)[1].strip() if "·" in title else title
            out.append({"date": day, "weekday": dt.date.fromisoformat(day).strftime("%a %d %b"),
                        "title": name, "draft": "draft" in title.lower(), "is_past": day < today.isoformat(),
                        "blocks": blocks})
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    # workouts in the Garmin library that no calendar day has (they can still be on the watch)
    try:
        library = cal.api.get_workouts(0, 200) or []
    except Exception as e:  # noqa: BLE001
        log.warning("Couldn't read the Garmin workout library: %s", e)
        library = []
    have = {w for _, w in seen}
    for w in library:
        name, wid = str(w.get("workoutName") or ""), w.get("workoutId")
        if not wid or wid in have or "strength" not in name.lower() or not name.startswith(mine):
            continue
        if not any(x in name.lower() for x in ("draft", "spare")):
            continue            # the coach's earlier sessions stay in the library as history: not shown
        if any(o["date"] == "9999" and o["title"] == name.split("·", 1)[-1].strip() and o["draft"] == ("draft" in name.lower())
               for o in out):
            continue
        have.add(wid)
        try:
            blocks = ST.read_workout(cal.api.get_workout_by_id(wid) or {})
        except Exception as e:  # noqa: BLE001
            log.warning("Couldn't read strength workout %s: %s", wid, e)
            blocks = []
        out.append({"date": "9999", "weekday": "On your watch", "title": name.split("·", 1)[-1].strip(),
                    "draft": "draft" in name.lower(), "is_past": False, "blocks": blocks})
    return sorted(out, key=lambda x: x["date"])


def _complete_name(cleaned: str, titles: list[str]) -> str:
    """Garmin cuts long names ("Easy run 5.5 km +"): when a workout planned that day
    starts with what's left, show its whole title ("Easy run 5.5 km + 6 strides")."""
    stem = cleaned.strip()
    if not stem:
        return cleaned
    for t in titles:
        if t != stem and t.startswith(stem):
            return t
    return cleaned


def build_data(api, cfg: dict, today: dt.date | None = None) -> dict:
    today = today or dt.datetime.now().date()
    from . import skips, strava as S
    skipped = skips.read(Path(__file__).resolve().parent.parent)
    chart_start = monday_of(today) - dt.timedelta(weeks=12)
    acts = G.fetch_activities(api, chart_start, today)
    acts = S.merge(acts, S.fetch(chart_start, today))[0]
    try:
        from .match import tag_followed
        from . import moves as moves_log
        tag_followed(acts, Calendar(api, cfg, skipped), [today - dt.timedelta(days=i) for i in range(0, 21)],
                     moves=moves_log.read(Path(__file__).resolve().parent.parent))
    except Exception as e:  # noqa: BLE001
        log.warning("Couldn't compare your activities with the plan: %s", e)
    learned = {s: day for s in ("run", "bike") if (day := learn_long_day(acts, today, s))}
    from . import thresholds
    cfg = thresholds.apply(dict(cfg, _learned_days=learned), Path(__file__).resolve().parent.parent, today)
    wt = compute_week_target(acts, today, cfg)
    phase = phase_for(today, cfg)
    P.set_current(P.estimate(cfg, G.fetch_race_predictions(api), wt.get("chronic_km")))

    cal = Calendar(api, cfg, skipped)
    _, tpl, dist, bdist = week_parts(today, cfg, wt)
    led = W.ledger(acts, today, tpl, dist, bdist,
                   quality_ok=not (wt.get("return_mode") or wt.get("after_gap")) and phase.name != "transition", include_today=True)

    mon = monday_of(today)

    def project(day: dt.date) -> list[str]:
        try:
            return [x.title for x in plan_day(day, cfg, wt)[1]]
        except Exception as e:  # noqa: BLE001 — a projection is a nicety
            log.warning("Couldn't project %s: %s", day, e)
            return []
    preview = max(int((cfg.get("garmin") or {}).get("preview_days", 7)), 6)
    horizon = today + dt.timedelta(days=preview)       # the coach drafts up to here
    races = {r.date: r.name for r in load_races(cfg)}
    race_km = {r.date: r.run_leg for r in load_races(cfg)}
    this_week = _day_rows(cal, acts, mon, 7, today, full_text=True, project=project, horizon=horizon, races=races, race_km=race_km)
    upcoming = _day_rows(cal, acts, mon + dt.timedelta(days=7), 7, today, full_text=True,
                         project=project, horizon=horizon, races=races, race_km=race_km)

    # Full activity list for the Log tab
    activities = []
    titles_cache: dict[str, list[str]] = {}

    def planned_titles(day: str) -> list[str]:
        if day not in titles_cache:
            try:
                d = dt.date.fromisoformat(day)
                titles_cache[day] = [e["session"]["title"] for e in (cal.planned(d) or cal.plan(d, draft=True))]
            except Exception as e:  # noqa: BLE001 — a nicety
                log.warning("Couldn't read the plan of %s: %s", day, e)
                titles_cache[day] = []
        return titles_cache[day]

    for a in acts:
        if (a.get("distance_km") or 0) > 0 or (a.get("duration_min") or 0) > 0:
            sport = _log_sport(a)
            raw = a.get("name") or sport.replace("_", " ").title()
            name = _clean_name(raw)
            if _COACH_PREFIX.match(raw) and (a["date"] >= (today - dt.timedelta(weeks=12)).isoformat()):
                name = _complete_name(name, planned_titles(a["date"]))
            activities.append({
                "date": a["date"],
                "sport": sport,
                "name": name,
                "distance_km": a.get("distance_km"),
                "duration_min": a.get("duration_min"),
                "aerobic_te": a.get("aerobic_te"),
            })
    activities.sort(key=lambda x: x["date"], reverse=True)

    strength = _strength_workouts(cal, today)

    # Decisions log: last 14 days with coach reasoning
    decisions = []
    for i in range(14):
        day = today - dt.timedelta(days=i)
        entries = cal.planned(day) or cal.plan(day, draft=True) or []
        day_acts = [a for a in acts if a["date"] == day.isoformat()
                    and ((a.get("distance_km") or 0) > 0 or (a.get("duration_min") or 0) > 0)]
        planned_titles = [e["session"]["title"] for e in entries] if entries else ["Rest"]
        desc = (_full_description(cal, entries[0])
                if entries and entries[0].get("workoutId") else "")
        decisions.append({
            "date": day.isoformat(),
            "weekday": day.strftime("%a %d %b"),
            "is_today": day == today,
            "is_past": day < today,
            "planned": planned_titles,
            "description": desc,
            "done": [_done_text(a, " · ", " · ") for a in day_acts],
            "done_status": [_act_status(a) for a in day_acts],
        })

    # Current week aggregates — include all bike-type sports
    mon_iso = mon.isoformat()
    tmrw_iso = (today + dt.timedelta(days=1)).isoformat()
    cw = [a for a in acts if mon_iso <= a["date"] < tmrw_iso]
    week_current = {
        "run_km": round(sum(a.get("distance_km") or 0 for a in cw if a["sport"] == "run"), 1),
        "bike_min": round(sum(a.get("duration_min") or 0 for a in cw if _is_bike(a["sport"])), 0),
        "swim_m": round(sum((a.get("swum_m") or (a.get("distance_km") or 0) * 1000)
                             for a in cw if a["sport"] == "swim")),
        "strength_count": sum(1 for a in cw if a["sport"] in ("strength_training", "strength")),
    }

    return {
        "generated_at": dt.datetime.now().isoformat(timespec="minutes"),
        "today": today.isoformat(),
        "race": _race_countdown(cfg, today),
        "phase": {"name": phase.name, "returning": rebuilding(phase, wt).rebuild,
                  "describe": rebuilding(phase, wt).describe(), "focus": phase.focus},
        "week_target": {
            "target_km": wt["target_km"],
            "chronic_km": wt["chronic_km"],
            "last_week_km": wt.get("last_week_km"),
            "return_mode": wt.get("return_mode", False),
            "bike_hours": wt.get("bike_hours"),
        },
        "week_so_far": W.summary(led),
        "week_current": week_current,
        "paces": P.current(),
        "history": _weekly_history(acts, today, 12),
        "this_week": this_week,
        "upcoming": upcoming,
        "activities": activities,
        "decisions": decisions,
        "strength": strength,
    }


# ── SVG chart ─────────────────────────────────────────────────────────────────

def _svg_history(history: list[dict]) -> str:
    """Running km bar chart, last 12 weeks."""
    if not history:
        return "<p style='color:var(--muted);font-size:.83rem'>No history yet.</p>"

    n = len(history)
    VW, VH = 800, 110
    chart_bot = 18
    chart_h = VH - chart_bot
    peak = max(h["run_km"] for h in history) or 1
    spacing = VW / n
    bar_w = spacing * 0.7

    parts: list[str] = []
    for i, h in enumerate(history):
        is_cur = i == n - 1
        bar_op = "0.92" if is_cur else "0.62"
        cx = i * spacing + spacing / 2
        x = cx - bar_w / 2
        label = dt.date.fromisoformat(h["week_of"]).strftime("%d/%m")
        if h["run_km"] > 0:
            bh = max((h["run_km"] / peak) * (chart_h - 2), 2)
            parts.append(f'<rect x="{x:.1f}" y="{chart_h - bh:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" fill="var(--run)" opacity="{bar_op}" rx="2" data-km="{h["run_km"]:g}" data-week="{label}" style="cursor:default"/>')
        else:
            parts.append(f'<rect x="{x:.1f}" y="{chart_h - 1:.1f}" width="{bar_w:.1f}" height="1" fill="var(--border)" opacity="0.35"/>')
        parts.append(f'<text x="{cx:.1f}" y="{VH}" text-anchor="middle" fill="var(--fg)" opacity="0.55" font-size="9.5">{label}</text>')

    return (f'<svg viewBox="0 0 {VW} {VH}" width="100%" '
            f'style="display:block;overflow:visible;max-height:{VH}px" aria-hidden="true">'
            + "".join(parts) + "</svg>")



# ── HTML helpers ──────────────────────────────────────────────────────────────

def _e(s: str) -> str:
    return html.escape(str(s))


def _dot(sport: str) -> str:
    cls = sport.lower().replace(" ", "_")
    return f'<span class="dot dot-{_e(cls)}" aria-hidden="true"></span>'


_FOOTER_LINE = _re.compile(
    r"^(?:Checked \d\d:\d\d\.|Activities seen today: \d+\.|Planned the evening before.*|Sports chosen by you:.*|Draft:.*)$")


def _clean_desc(desc: str) -> str:
    """A workout description for the dashboard: without the coach's own bookkeeping lines
    (when it checked, how many activities it had seen, the 'Draft:' notice)."""
    lines = [x for x in (desc or "").strip().splitlines() if not _FOOTER_LINE.match(x.strip())]
    return _re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _day_card(d: dict, compact: bool = False) -> str:
    """Day card: full-width with inline reasoning (compact=True for next-week grid)."""
    day = dt.date.fromisoformat(d["date"])
    day_name = day.strftime("%a")
    day_date = day.strftime("%-d %b") if hasattr(day, "strftime") else day.strftime("%d %b")
    try:
        day_date = day.strftime("%-d %b")  # "13 Oct" without leading zero
    except ValueError:
        day_date = day.strftime("%d %b").lstrip("0")

    planned = " + ".join(_e(p) for p in d["planned"]) or ("Plan unavailable" if d.get("unavailable") else "Rest")

    if d["is_today"]:
        row_cls = "day-today"
        badge = '<span class="today-badge">today</span>'
    elif d["is_past"]:
        row_cls = "day-past"
        badge = ""
    else:
        row_cls = ""
        badge = ""

    if compact:
        row_cls += " day-compact"

    # Done activities
    done_html = ""
    if d["done"]:
        items = _done_items(d, " &nbsp;·&nbsp; ")
        done_html = f'<div class="done-row">&#10003;&nbsp;{items}</div>'
    elif d["is_past"] and not d["planned"]:
        done_html = '<div class="rest-row">Rest</div>'

    # Coach reasoning — strip footer timestamp, move draft notice to end
    reason_html = ""
    if d.get("description"):
        desc = _clean_desc(d["description"])
        if compact:
            reason_html = (
                '<details class="desc-toggle">'
                '<summary>Why</summary>'
                f'<div class="day-reason">{_e(desc)}</div>'
                '</details>'
            )
        else:
            reason_html = f'<div class="day-reason">{_desc_html(desc)}</div>'

    if compact:
        return (
            f'<div class="day-card {row_cls}" data-date="{d["date"]}">'
            f'<div class="day-meta"><span class="day-name">{_e(day_name)}</span>'
            f' <span class="day-date">{_e(day_date)}</span>{badge}</div>'
            f'<div class="day-session">{planned}</div>'
            f'{done_html}'
            f'{reason_html}</div>'
        )

    return (
        f'<div class="day-row {row_cls}" data-date="{d["date"]}">'
        f'<div class="day-label">'
        f'<div class="day-name">{_e(day_name)}</div>'
        f'<div class="day-date">{_e(day_date)}</div>'
        f'{badge}'
        f'</div>'
        f'<div class="day-body">'
        f'<div class="day-session">{planned}</div>'
        f'{done_html}'
        f'{reason_html}'
        f'</div>'
        f'</div>'
    )


def _log_sport(a: dict) -> str:
    """Keep the planner's broad sport categories separate from the Log filters."""
    kind = (a.get("type") or "").lower()
    if kind in {"elliptical", "elliptical_trainer", "elliptical_training"}:
        return "elliptical"
    sport = a.get("sport") or "other"
    if (sport == "other" or kind == "indoor_cardio") and (a.get("name") or "").strip().casefold() in {
            "elliptical", "elíptica", "eliptica"}:
        return "elliptical"
    return sport


def _act_row(a: dict) -> str:
    sport = a["sport"].lower()
    dist = f'{a["distance_km"]:g}&nbsp;km' if a.get("distance_km") else "&#8212;"
    if sport == "swim" and a.get("distance_km"):
        dist = f'{a["distance_km"] * 1000:g}&nbsp;m'
    dur = f'{a["duration_min"]:.0f}&#x2032;' if a.get("duration_min") else "&#8212;"
    te = f'{a["aerobic_te"]:.1f}' if a.get("aerobic_te") else "&#8212;"
    date_str = dt.date.fromisoformat(a["date"]).strftime("%d %b")
    return (
        f'<tr class="act-row" data-sport="{_e(sport)}">'
        f'<td class="act-date">{_e(date_str)}</td>'
        f'<td>{_dot(sport)}{_e(a["name"])}</td>'
        f'<td class="num">{dist}</td>'
        f'<td class="num">{dur}</td>'
        f'<td class="num">{te}</td>'
        f'</tr>'
    )


_FOCUS_LABELS = {
    "short": "short-distance goal (≤ 10 km)",
    "half": "half-marathon goal",
    "marathon": "marathon goal",
}


def _fmt_paces_html(p: dict | str) -> str:
    """Render paces dict as HTML lines with units, skipping marathon pace."""
    if not p or isinstance(p, str):
        return _e(p or "")
    rows = [
        ("5K", "5k", ""),
        ("10K", "10k", ""),
        ("Threshold", "thr", "&nbsp;<span style='opacity:.65;font-size:.85em'>(Zone 4 / tempo, ~1 h effort)</span>"),
        ("Half marathon", "hm", ""),
    ]
    lines = []
    for label, key, note in rows:
        val = p.get(key)
        if val:
            lines.append(f"<span class='pace-lbl'>{label}</span>&nbsp;&nbsp;"
                         f"<strong>{_e(P.fmt(val))}</strong>&nbsp;<span style='opacity:.6'>/km</span>{note}")
    return "<br>".join(lines)


def _status_strip(data: dict) -> str:
    race = data.get("race")
    wt = data["week_target"]
    phase = data["phase"]

    if race:
        race_html = (
            f'<div class="strip-item">'
            f'<div class="strip-lbl">Next race</div>'
            f'<div class="strip-val" style="color:var(--warn)"><span data-race="{_e(str(race["date"]))}">{race["days"]}</span>&nbsp;days</div>'
            f'<div class="strip-sub">{_e(race["name"])}</div>'
            f'<div class="strip-sub" style="opacity:.6">{_e(_race_sub(race))}</div>'
            f'</div>'
        )
    else:
        race_html = (
            '<div class="strip-item">'
            '<div class="strip-lbl">Next race</div>'
            '<div class="strip-val" style="color:var(--muted)">&#8212;</div>'
            '</div>'
        )

    phase_name = phase["name"].replace("_", " ").title()
    focus_label = _FOCUS_LABELS.get(phase.get("focus") or "", phase.get("focus") or "")
    phase_html = (
        f'<div class="strip-item">'
        f'<div class="strip-lbl">Phase</div>'
        f'<div class="strip-val">{_e(phase_name)}</div>'
        f'<div class="strip-sub">{_e(focus_label)}{" · returning from a break" if phase.get("returning") else ""}</div>'
        f'</div>'
    )

    chronic = wt.get("chronic_km") or 0
    last = wt.get("last_week_km") or 0
    target = wt["target_km"]
    delta = round(target - last, 1) if last else 0
    if delta > 0.5:
        delta_html = f'&nbsp;<span style="color:var(--ok)">↑{delta:+g}&nbsp;km vs last week</span>'
    elif delta < -0.5:
        delta_html = f'&nbsp;<span style="color:var(--muted)">↓{abs(delta):g}&nbsp;km vs last week</span>'
    else:
        delta_html = ""
    target_html = (
        f'<div class="strip-item">'
        f'<div class="strip-lbl">Weekly target</div>'
        f'<div class="strip-val">{target:g}&nbsp;km{delta_html}</div>'
        f'<div class="strip-sub">4-week avg&nbsp;{chronic:g}&nbsp;·&nbsp;last&nbsp;{last:g}&nbsp;km</div>'
        f'</div>'
    )

    paces_html = (
        f'<div class="strip-item">'
        f'<div class="strip-lbl">Paces</div>'
        f'<div class="strip-sub" style="margin-top:4px;line-height:2">{_fmt_paces_html(data["paces"])}</div>'
        f'</div>'
    )

    return race_html + phase_html + target_html + paces_html


def _week_progress(data: dict) -> str:
    wt = data["week_target"]
    wc = data.get("week_current", {})
    parts: list[str] = []

    # Running
    run_done = wc.get("run_km", 0) or 0
    run_target = wt["target_km"] or 1
    pct = min(100, round(100 * run_done / run_target))
    parts.append(
        f'<div class="prog-item">'
        f'<div class="prog-sport run">Running</div>'
        f'<div class="prog-labels"><span>{run_done:g}&nbsp;km</span>'
        f'<span>{run_target:g}&nbsp;km target</span></div>'
        f'<div class="prog-track"><div class="prog-fill" style="width:{pct}%;background:var(--run)"></div></div>'
        f'</div>'
    )

    # Cycling (all bike-type sports)
    bike_min = wc.get("bike_min", 0) or 0
    bike_h = wt.get("bike_hours")
    if bike_h or bike_min > 0:
        bike_target_min = (bike_h or 0) * 60
        bpct = min(100, round(100 * bike_min / bike_target_min)) if bike_target_min else 0
        bike_done_str = f'{bike_min:.0f}&#x2032;'
        bike_tgt_str = f'{bike_target_min:.0f}&#x2032; target' if bike_target_min else ""
        prog_fill = (f'<div class="prog-track"><div class="prog-fill" '
                     f'style="width:{bpct}%;background:var(--bike)"></div></div>'
                     if bike_target_min else "")
        parts.append(
            f'<div class="prog-item">'
            f'<div class="prog-sport bike">Cycling</div>'
            f'<div class="prog-labels"><span>{bike_done_str}</span>'
            f'<span>{bike_tgt_str}</span></div>'
            f'{prog_fill}'
            f'</div>'
        )

    # Swimming — always shown, with a target like the other sports (planned swims this week, at least 1)
    swim_m = wc.get("swim_m", 0) or 0
    swim_planned = (data.get("week_so_far") or {}).get("swims")  # e.g. "1 of 2"
    m = _re.match(r"(\d+) of (\d+)", str(swim_planned or ""))
    swim_done, swim_target = (int(m.group(1)), max(1, int(m.group(2)))) if m else (0, 1)
    wpct = min(100, round(100 * swim_done / swim_target))
    parts.append(
        f'<div class="prog-item">'
        f'<div class="prog-sport swim">Swimming</div>'
        f'<div class="prog-labels"><span>{swim_done}&nbsp;of&nbsp;{swim_target}'
        f'{f" &middot; {swim_m:.0f}&nbsp;m" if swim_m else ""}</span>'
        f'<span>{swim_target} target</span></div>'
        f'<div class="prog-track"><div class="prog-fill" style="width:{wpct}%;background:var(--swim)"></div></div>'
        f'</div>'
    )

    # Strength — always show with target 2
    strength_done = wc.get("strength_count", 0) or 0
    strength_target = 2
    spct = min(100, round(100 * strength_done / strength_target))
    parts.append(
        f'<div class="prog-item">'
        f'<div class="prog-sport strength">Strength</div>'
        f'<div class="prog-labels"><span>{strength_done}&nbsp;of&nbsp;{strength_target}</span>'
        f'<span>{strength_target} target</span></div>'
        f'<div class="prog-track"><div class="prog-fill" '
        f'style="width:{spct}%;background:var(--str)"></div></div>'
        f'</div>'
    )

    if not parts:
        return "<p class='empty-note'>No activities yet this week.</p>"
    return "\n".join(parts)


def _why_html(data: dict) -> str:
    phase = data["phase"]
    race = data.get("race")
    wt = data["week_target"]
    cards: list[str] = []

    cards.append(
        f'<div class="why-card">'
        f'<div class="why-lbl">Training focus</div>'
        f'<div class="why-text">{_e(phase["describe"])}</div>'
        f'</div>'
    )

    chronic = wt.get("chronic_km") or 0
    target = wt["target_km"]
    last = wt.get("last_week_km") or 0
    ramp = round(target - chronic, 1) if chronic else 0
    if ramp > 0.5:
        ramp_note = f" (+{ramp:g}&nbsp;km from avg)"
    elif ramp < -0.5:
        ramp_note = f" ({abs(ramp):g}&nbsp;km below avg &mdash; recovery)"
    else:
        ramp_note = " (at average)"
    lines = [
        f'Target: <strong>{target}&nbsp;km</strong>{ramp_note}',
        f'4-week average: {chronic}&nbsp;km',
        f'Last week: {last}&nbsp;km',
    ]
    if wt.get("return_mode"):
        lines.append("Return-to-running: volume builds ~20%/week from a 10&nbsp;km base, no hard sessions yet.")
    if wt.get("after_gap"):
        lines.append(f"Break from running ({wt.get('days_since_run')}&nbsp;days): no hard session and about 85%"
                     " of your usual volume until you run again. Rides and hikes don't count as running.")
    cards.append(
        f'<div class="why-card">'
        f'<div class="why-lbl">Volume logic</div>'
        f'<div class="why-text">{"<br>".join(lines)}</div>'
        f'</div>'
    )

    paces = data.get("paces")
    if paces:
        cards.append(
            f'<div class="why-card">'
            f'<div class="why-lbl">Training paces</div>'
            f'<div class="why-text" style="line-height:2">{_fmt_paces_html(paces)}</div>'
            f'</div>'
        )

    _WS_LABELS = {"swims": "Swims", "long_run": "Long run", "hard_runs": "Quality runs", "long_ride": "Long ride"}
    ws = data.get("week_so_far") or {}
    if ws:
        lines = [f'<div><span style="opacity:.6">{_WS_LABELS.get(k, k.replace("_"," ").title())}:</span>'
                 f'&nbsp;{_e(str(v))}</div>' for k, v in ws.items()]
        cards.append(
            f'<div class="why-card">'
            f'<div class="why-lbl">This week so far</div>'
            f'<div class="why-text">{"".join(lines)}</div>'
            f'</div>'
        )

    return "\n".join(cards)


def _decision_card(d: dict) -> str:
    cls = "dec-today" if d["is_today"] else ""
    planned = " + ".join(_e(p) for p in d["planned"])
    done_html = ""
    if d["done"]:
        items = _done_items(d, " ")
        done_html = f'<div class="dec-done">&#10003; {items}</div>'
    elif d["is_past"]:
        done_html = '<div class="dec-rest">&#8212;</div>'
    desc_html = ""
    if d.get("description"):
        desc_html = (
            '<details class="desc-toggle">'
            '<summary>Coach reasoning</summary>'
            f'<pre class="desc-pre">{_e(d["description"])}</pre>'
            '</details>'
        )
    return (
        f'<div class="dec-card {cls}" data-date="{d["date"]}">'
        f'<div class="dec-hd">'
        f'<span class="dec-date">{_e(d["weekday"])}</span>'
        f'<span class="dec-plan">{planned}</span>'
        f'</div>'
        f'{done_html}{desc_html}</div>'
    )


def _strength_html(data: dict) -> str:
    """Pending strength workouts (today on, drafts or not), one tab per kind of workout
    ("Strength & core", "Strength · power"…): the soonest of each, without the day."""
    groups: dict[str, dict] = {}
    for w in data.get("strength") or []:
        if w["is_past"]:
            continue
        groups.setdefault(_re.sub(r"\s*\d+'$", "", w["title"]).strip(), w)     # sorted by date: the first is the next one
    if not groups:
        return '<p class="muted">No pending strength workouts in your Garmin calendar (it looks two weeks ahead).</p>'
    tabs, panels = [], []
    for n, (name, w) in enumerate(groups.items()):
        on = " active" if n == 0 else ""
        tabs.append(f'<button class="stab{on}" data-st="st{n}" onclick="showStrength(this)">{_e(name)}</button>')
        blocks = []
        for b in w["blocks"]:
            warm = b.get("warmup") or (b["rounds"] > 1 and not any(i["cue"] or i["kg"] for i in b["items"]))
            head = ("Warm-up · " if warm else "") + (f'{b["rounds"]} rounds' if b["rounds"] > 1 else "")
            head += f' · rest {b["rest_s"]}"' if b["rest_s"] and not warm else ""
            rows = []
            for i in b["items"]:
                img = (f'<img src="{_e(i["img"])}" data-alt="{_e(i.get("alt", ""))}" alt="{_e(i["name"])}" loading="lazy" '
                       'onerror="var a=this.dataset.alt;if(a){this.dataset.alt=\'\';this.src=a}else{this.remove()}">'
                       if i["img"] else "")
                what = i["what"] + (" each side" if i["both"] else "") + (f' · {i["kg"]:g} kg' if i["kg"] else "")
                rows.append(f'<div class="ex"><div class="ex-img">{img}</div><div><strong>{_e(i["name"])}</strong>'
                            f'<div class="ex-what">{_e(what)}</div>'
                            + (f'<div class="ex-cue">{_e(i["cue"])}</div>' if i["cue"] else "") + '</div></div>')
            blocks.append(f'<div class="blk"><div class="blk-h">{_e(head.strip(" ·"))}</div>'
                          f'<div class="ex-grid c{min(len(rows), 4) if len(rows) in (1, 2, 3, 4, 8) else 3}">{"".join(rows)}</div></div>')
        draft = ' <span class="badge">draft</span>' if w["draft"] else ""
        panels.append(f'<div class="spanel{on}" id="st{n}"><div class="card"><h3>{_e(w["title"])}{draft}</h3>'
                      + ("".join(blocks) or '<p class="muted">Couldn\'t read the exercises.</p>') + '</div></div>')
    return f'<div class="stabs">{"".join(tabs)}</div>{"".join(panels)}'


def _week_content(data: dict) -> str:
    """The Week tab.

      1. This week: one row per day, Monday to Sunday (past days dimmed, today
         highlighted, today and the days to come with their full description).
      2. Next week: Monday to Sunday in seven columns, titles only.
      3. Context cards.
    """
    this_week = data["this_week"]
    next_week = data["upcoming"]

    parts: list[str] = []
    parts.append('<h2 class="sh">This week</h2>')
    parts.append('<div class="week-list" id="wk-this">')
    parts.extend(_week_row(d) for d in this_week)
    parts.append('</div>')

    if next_week:
        # from Monday 00:00, until the page is updated, next week is this week
        parts.append(f'<div class="week-list" id="wk-roll" data-from="{next_week[0]["date"]}" hidden>')
        parts.extend(_week_row(d) for d in next_week)
        parts.append('</div><div id="wk-next">')
        parts.append('<h2 class="sh">Next week</h2>')
        parts.append('<div class="wk-week wk-next">')
        parts.extend(_week_day_card(d) for d in next_week)
        parts.append('</div></div>')

    parts.append('<h2 class="sh">Context</h2>')
    parts.append(f'<div class="why-grid">{_why_html(data)}</div>')
    return "\n".join(parts)


def _day_parts(d: dict) -> tuple[str, str, str, str]:
    """(css class, badge, planned titles, done line) shared by the week row and cell."""
    if d["is_today"]:
        cls, badge = "day-today", '<span class="today-badge">today</span>'
    elif d["is_past"]:
        cls, badge = "day-past", ""
    else:
        cls, badge = "", ""
    planned = " + ".join(today_view.plan_label(d, t) for t in today_view.active_titles(d))
    planned = planned or ("Plan unavailable" if d.get("unavailable") else "Rest")
    if d.get("projected"):
        planned += ' <span class="proj-tag">projected</span>'
        cls += " projected"
    done_html = ""
    if d.get("recorded"):
        items = "".join(f'<div class="a-{a["status"] or "none"}">{_e(a["name"])} · {today_view.actual_metrics(a)}</div>'
                        for a in d["recorded"])
        done_html = f'<div class="done-row"><small class="muted">Recorded</small>{items}</div>'
    elif d["done"]:
        done_html = f'<div class="done-row">{_done_items(d, "<br>")}</div>'
    return cls, badge, planned, done_html + today_view.plan_changes(d)


def _day_label(d: dict) -> tuple[str, str]:
    day = dt.date.fromisoformat(d["date"])
    return day.strftime("%a"), f"{day.day} {day.strftime('%b')}"


def _week_row(d: dict) -> str:
    """One day of this week as a row: date on the left, session and why on the right
    (not for past days)."""
    cls, badge, planned, done_html = _day_parts(d)
    name, date = _day_label(d)
    reason_html = ""
    if not d["is_past"] and d.get("description"):
        desc = _clean_desc(d["description"])
        if desc:
            reason_html = f'<div class="day-reason">{_desc_html(desc)}</div>'
    return (
        f'<div class="day-row {cls}" data-date="{d["date"]}">'
        f'<div class="day-label"><div class="day-name">{_e(name)}</div>'
        f'<div class="day-date">{_e(date)}</div>{badge}</div>'
        f'<div class="day-body"><div class="day-session">{planned}</div>{done_html}{reason_html}</div>'
        f'</div>'
    )


def _week_day_card(d: dict) -> str:
    """One column of next week: the day and its sessions, titles only."""
    cls, badge, planned, done_html = _day_parts(d)
    name, date = _day_label(d)
    return (
        f'<div class="wk-cell {cls}" data-date="{d["date"]}">'
        f'<div class="wk-cell-hd"><span class="day-name">{_e(name)}</span>'
        f' <span class="day-date">{_e(date)}</span>{badge}</div>'
        f'<div class="day-session">{planned}</div>{done_html}'
        f'</div>'
    )


# ── PAGE template (uses __PLACEHOLDER__ substitution to avoid CSS-brace issues) ──

_PAGE = (
    '<!doctype html>\n'
    '<html lang="en">\n'
    '<head>\n'
    '<meta charset="utf-8">\n'
    '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">\n'
    '<meta name="theme-color" content="#0d1218">\n'
    '<meta name="apple-mobile-web-app-capable" content="yes">\n'
    '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">\n'
    '<meta name="apple-mobile-web-app-title" content="Coach">\n'
    '<title>Garmin Coach</title>\n'
    '<style>\n'
    ':root {\n'
    '  --bg:     #0d1218;\n'
    '  --s1:     #171d24;\n'
    '  --s2:     #222c36;\n'
    '  --border: #2b343e;\n'
    '  --fg:     #f6f7f5;\n'
    '  --muted:  #a6b0b8;\n'
    '  --dim:    #8e9aa6;\n'
    '  --accent: #ff9162;\n'
    '  --run:    #81dfba;\n'
    '  --bike:   #ff9162;\n'
    '  --swim:   #81ceff;\n'
    '  --str:    #bfabff;\n'
    '  --warn:   #f0a030;\n'
    '  --ok:     #81dfba;\n'
    '  color-scheme: dark;\n'
    '}\n'
    '*,*::before,*::after { box-sizing: border-box; margin: 0; padding: 0; }\n'
    'html,body {\n'
    '  background: var(--bg); color: var(--fg);\n'
    '  font-family: -apple-system,"SF Pro Text","Segoe UI",system-ui,sans-serif;\n'
    '  font-size: 16px; line-height: 1.55; min-height: 100%;\n'
    '}\n'
    '.app {\n'
    '  max-width: 1120px; margin: 0 auto;\n'
    '  padding-left: max(16px, env(safe-area-inset-left,0px));\n'
    '  padding-right: max(16px, env(safe-area-inset-right,0px));\n'
    '  padding-block: 0 64px;\n'
    '}\n'
    '.hdr {\n'
    '  display: flex; align-items: center; gap: 10px; flex-wrap: wrap;\n'
    '  padding-block: max(14px,env(safe-area-inset-top,0px)) 11px; border-bottom: 1px solid var(--border);\n'
    '}\n'
    '.hdr-title{display:flex;align-items:center;gap:7px;font-size:23px;font-weight:720;letter-spacing:-.035em}\n'
    '.hdr-meta{margin-left:auto;display:flex;align-items:center;gap:10px;flex-wrap:wrap}\n'
    '.hdr-ts{color:var(--muted);font-size:13px}\n'
    '.hdr-ts:before{content:"";display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--ok);margin-right:7px}\n'
    'body:has(#stale:not([hidden])) .hdr-ts:before{background:var(--warn)}\n'
    'button,summary{touch-action:manipulation}\n'
    ':focus-visible{outline:3px solid var(--swim);outline-offset:-3px}\n'
    '.stale { margin: 10px 0; padding: 8px 12px; border: 1px solid var(--border); border-radius: 8px; color: var(--muted); font-size: .8rem; }\n'
    '.btn { text-decoration: none; display: inline-block;\n'
    '  background: var(--s1); border: 1px solid var(--border); color: var(--fg);\n'
    '  border-radius: 6px; padding: 4px 10px; font-size: .77rem;\n'
    '  cursor: pointer; transition: background .15s;\n'
    '}\n'
    '.btn:hover { background: var(--s2); }\n'
    '.strip {\n'
    '  display: grid; grid-template-columns: repeat(auto-fill,minmax(160px,1fr));\n'
    '  gap: 10px; padding: 14px 0 0;\n'
    '}\n'
    '.strip-item {\n'
    '  background: var(--s1); border: 1px solid var(--border);\n'
    '  border-radius: 10px; padding: 11px 14px;\n'
    '}\n'
    '.strip-lbl {\n'
    '  color: var(--muted); font-size: .66rem; font-weight: 600;\n'
    '  text-transform: uppercase; letter-spacing: .07em; margin-bottom: 4px;\n'
    '}\n'
    '.strip-val { font-size: 1.25rem; font-weight: 700; letter-spacing: -.02em; line-height: 1.2; font-variant-numeric: tabular-nums; }\n'
    '.strip-sub { color: var(--muted); font-size: .75rem; margin-top: 3px; }\n'
    '.badge{font-size:.65rem;font-weight:600;padding:1px 7px;border-radius:99px;background:var(--s2);color:var(--muted);vertical-align:middle}\n'
    '.ex-grid{display:grid;gap:14px 12px;margin-top:8px;justify-content:start}.c1{grid-template-columns:minmax(0,230px)}.c2{grid-template-columns:repeat(2,minmax(0,230px))}.c3{grid-template-columns:repeat(3,minmax(0,230px))}.c4{grid-template-columns:repeat(4,minmax(0,230px))}\n'
    '.ex{min-width:0}\n'
    '.ex-img{width:100%;aspect-ratio:4/3;border-radius:8px;background:var(--s2);overflow:hidden;margin-bottom:6px}\n'
    '.ex-img img{width:100%;height:100%;object-fit:cover;display:block}\n'
    '.ex strong{font-size:.9rem}\n'
    '.ex-what{font-size:.85rem;font-variant-numeric:tabular-nums}\n'
    '.ex-cue{font-size:.78rem;color:var(--muted)}\n'
    '.blk-h{font-size:.72rem;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);margin-top:10px}\n'
    '.card{background:var(--s1);border:1px solid var(--border);border-radius:12px;padding:14px 16px;margin-bottom:14px}\n'
    '.card h3{margin:0 0 4px;font-size:.95rem}\n'
    '.muted{color:var(--muted)}\n'
    '.stabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px}\n'
    '.stab{border:1px solid var(--border);background:var(--s1);color:var(--muted);border-radius:99px;padding:6px 14px;font-size:.82rem;cursor:pointer}\n'
    '.stab.active{background:var(--s2);color:var(--fg)}\n'
    '.spanel{display:none}.spanel.active{display:block}\n'
    '.tabs {\n'
    '  display: flex; gap: 2px; padding-block: 9px;\n'
    '  border-bottom: 1px solid var(--border); margin-bottom: 20px;\n'
    '  overflow-x: auto; scrollbar-width: none;\n'
    '}\n'
    '.tabs::-webkit-scrollbar { display: none; }\n'
    '.tab {\n'
    '  background: none; border: none; color: var(--muted); cursor: pointer;\n'
    '  font-size: .9rem; font-weight: 550; padding: 9px 14px; border-radius: 8px;\n'
    '  transition: all .15s; white-space: nowrap;\n'
    '}\n'
    '.tab:hover { color: var(--fg); background: var(--s1); }\n'
    '.tab.active { color: var(--accent); background: #ff916216; }\n'
    '.section { display: none; }\n'
    '.section.active { display: block; }\n'
    '.sh {\n'
    '  font-size: .71rem; font-weight: 600; text-transform: uppercase;\n'
    '  letter-spacing: .08em; color: var(--muted);\n'
    '  margin: 24px 0 12px; padding-bottom: 6px;\n'
    '  border-bottom: 1px solid var(--border);\n'
    '}\n'
    '.sh-note {\n'
    '  font-size: .65rem; font-weight: 400; text-transform: none;\n'
    '  letter-spacing: 0; opacity: 0.6; margin-left: 6px;\n'
    '}\n'
    '.wk-draft .day-card { opacity: 0.8; }\n'
    '.week-list { display: flex; flex-direction: column; }\n'
    '.day-row {\n'
    '  display: grid; grid-template-columns: 72px 1fr; gap: 14px;\n'
    '  padding: 13px 0; border-bottom: 1px solid var(--border);\n'
    '}\n'
    '.day-row.day-past { opacity: .72; }\n'
    '.day-row.day-past .day-reason { display: none; }\n'
    '[hidden] { display: none !important; }\n'
    '.a-ok { color: var(--ok); }\n'
    '.a-part { color: var(--warn); }\n'
    '.a-none { color: var(--fg); }\n'
    '.day-row.day-today {\n'
    '  background: color-mix(in srgb,var(--accent) 7%,transparent);\n'
    '  border-radius: 8px; padding: 13px 10px; margin: 0 -10px;\n'
    '  border-bottom-color: transparent;\n'
    '}\n'
    '.day-label { display: flex; flex-direction: column; gap: 2px; padding-top: 1px; }\n'
    '.day-name { font-weight: 600; font-size: .92rem; }\n'
    '.day-date { color: var(--muted); font-size: .73rem; }\n'
    '.today-badge {\n'
    '  background: color-mix(in srgb,var(--accent) 18%,transparent);\n'
    '  color: var(--accent); border-radius: 99px; padding: 1px 6px;\n'
    '  font-size: .62rem; font-weight: 600; text-transform: uppercase;\n'
    '  letter-spacing: .05em; margin-top: 3px; display: inline-block;\n'
    '}\n'
    '.day-body { min-width: 0; }\n'
    '.day-session { display: inline-block; font-weight: 500; font-size: .86rem; line-height: 1.35; margin-bottom: 8px; padding: 4px 11px; border: 1px solid var(--muted); border-radius: 9px; color: var(--fg); }\n'
    '.done-row { color: var(--fg); font-size: .93rem; font-weight: 500; margin-bottom: 4px; }\n'
    '.rest-row { color: var(--dim); font-size: .78rem; margin-bottom: 4px; }\n'
    '.day-reason {\n'
    '  color: var(--muted); font-size: .78rem; line-height: 1.6;\n'
    '  margin-top: 2px;\n'
    '}\n'
    '.wk-grid {\n'
    '  display: grid; grid-template-columns: repeat(auto-fill,minmax(112px,1fr));\n'
    '  gap: 8px; margin-bottom: 20px;\n'
    '}\n'
    '/* Mon→Sun week row */\n'
    '.wk-week {\n'
    '  display: grid;\n'
    '  grid-template-columns: repeat(7, 1fr);\n'
    '  gap: 8px; margin-bottom: 24px; overflow-x: auto;\n'
    '}\n'
    '.wk-cell {\n'
    '  background: var(--s1); border: 1px solid var(--border);\n'
    '  border-radius: 10px; padding: 10px 12px; font-size: .8rem;\n'
    '  min-width: 100px;\n'
    '}\n'
    '.wk-cell.day-today  { border-color: var(--accent); }\n'
    '.wk-cell.day-past   { opacity: .6; }\n'
    '.wk-cell-hd {\n'
    '  display: flex; align-items: baseline; gap: 4px; flex-wrap: wrap;\n'
    '  margin-bottom: 5px;\n'
    '}\n'
    '.wk-cell-hd .day-name { font-weight: 600; font-size: .88rem; }\n'
    '.wk-cell-hd .day-date { color: var(--muted); font-size: .7rem; }\n'
    '.wk-cell-hd .today-badge { font-size: .58rem; }\n'
    '.wk-next .wk-cell { opacity: .75; }\n'
    '.proj-tag { color: var(--muted); font-size: .62rem; font-weight: 500; font-style: italic; margin-left: 4px; }\n'
    '.wk-cell.projected .day-session { color: var(--muted); }\n'
    '.day-row.projected .day-session { color: var(--muted); }\n'
    '.day-reason { max-width: 78ch; }\n'
    '.desc-h { color: var(--fg); font-weight: 600; }\n'
    '.day-card {\n'
    '  background: var(--s1); border: 1px solid var(--border);\n'
    '  border-radius: 10px; padding: 10px 12px; font-size: .8rem;\n'
    '}\n'
    '.day-card.day-today { border-color: var(--accent); }\n'
    '.day-card.day-past  { opacity: .7; }\n'
    '.day-meta {\n'
    '  display: flex; align-items: center; gap: 5px; flex-wrap: wrap;\n'
    '  margin-bottom: 5px;\n'
    '}\n'
    '.day-meta .day-name { font-weight: 600; font-size: .85rem; }\n'
    '.day-meta .day-date { color: var(--muted); font-size: .7rem; }\n'
    '.day-meta .today-badge { font-size: .58rem; }\n'
    '.day-session { font-weight: 500; line-height: 1.35; font-size: .8rem; }\n'
    '.day-card .done-row { font-size: .73rem; margin-top: 4px; }\n'
    '.prog-grid {\n'
    '  display: flex; flex-wrap: nowrap; gap: 10px; margin-bottom: 20px; overflow-x: auto;\n'
    '}\n'
    '.prog-item { flex: 1 1 0; min-width: 130px; }\n'
    '.prog-item {\n'
    '  background: var(--s1); border: 1px solid var(--border);\n'
    '  border-radius: 10px; padding: 12px 14px; box-sizing: border-box;\n'
    '}\n'
    '.prog-sport {\n'
    '  font-size: .7rem; font-weight: 600; text-transform: uppercase;\n'
    '  letter-spacing: .06em; margin-bottom: 7px;\n'
    '}\n'
    '.prog-sport.run      { color: var(--run); }\n'
    '.prog-sport.bike     { color: var(--bike); }\n'
    '.prog-sport.swim     { color: var(--swim); }\n'
    '.prog-sport.strength { color: var(--str); }\n'
    '.prog-labels {\n'
    '  display: flex; justify-content: space-between;\n'
    '  font-size: .72rem; color: var(--muted); margin-bottom: 6px;\n'
    '  font-variant-numeric: tabular-nums;\n'
    '}\n'
    '.prog-track { background: var(--s2); border-radius: 99px; height: 5px; overflow: hidden; }\n'
    '.prog-fill { height: 100%; border-radius: 99px; transition: width .4s ease; }\n'
    '.hist-chart {\n'
    '  background: var(--s1); border: 1px solid var(--border);\n'
    '  border-radius: 10px; padding: 14px 16px; margin-bottom: 20px;\n'
    '}\n'
    '.act-filters { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 12px; }\n'
    '.filter-btn {\n'
    '  background: var(--s1); border: 1px solid var(--border); border-radius: 99px;\n'
    '  color: var(--muted); font-size: .75rem; padding: 3px 10px;\n'
    '  cursor: pointer; transition: all .15s;\n'
    '}\n'
    '.filter-btn:hover { color: var(--fg); }\n'
    '.filter-btn.active                     { background: var(--s2); color: var(--fg); }\n'
    '.filter-btn.active[data-sport=all]     { color: var(--accent); border-color: var(--accent); }\n'
    '.filter-btn.active[data-sport=run]     { color: var(--run);    border-color: var(--run); }\n'
    '.filter-btn.active[data-sport=bike]    { color: var(--bike);   border-color: var(--bike); }\n'
    '.filter-btn.active[data-sport=swim]    { color: var(--swim);   border-color: var(--swim); }\n'
    '.filter-btn.active[data-sport=strength]{ color: var(--str);    border-color: var(--str); }\n'
    '.filter-btn.active[data-sport=elliptical]{color:#64d5d7;border-color:currentColor}\n'
    '.dot-elliptical{background:#64d5d7}\n'
    '.act-wrap { overflow-x: auto; }\n'
    '.act-table { width: 100%; border-collapse: collapse; font-size: .81rem; }\n'
    '.act-table th {\n'
    '  color: var(--muted); font-weight: 500; font-size: .67rem; text-transform: uppercase;\n'
    '  letter-spacing: .05em; padding: 0 10px 8px; text-align: left;\n'
    '}\n'
    '.act-table th.num,td.num { text-align: right; font-variant-numeric: tabular-nums; color: var(--muted); }\n'
    '.act-table td { padding: 7px 10px; border-top: 1px solid var(--border); vertical-align: middle; }\n'
    '.act-date { color: var(--muted); font-size: .75rem; white-space: nowrap; font-variant-numeric: tabular-nums; }\n'
    '.dot {\n'
    '  display: inline-block; width: 7px; height: 7px; border-radius: 50%;\n'
    '  margin-right: 6px; flex-shrink: 0;\n'
    '}\n'
    '.dot-run    { background: var(--run); }\n'
    '.dot-bike,.dot-cycling,.dot-virtual_ride,.dot-indoor_cycling { background: var(--bike); }\n'
    '.dot-swim,.dot-swimming,.dot-open_water_swimming             { background: var(--swim); }\n'
    '.dot-strength,.dot-strength_training                         { background: var(--str); }\n'
    '.why-grid {\n'
    '  display: grid; grid-template-columns: repeat(auto-fill,minmax(235px,1fr));\n'
    '  gap: 12px; margin-bottom: 20px;\n'
    '}\n'
    '.why-card {\n'
    '  background: var(--s1); border: 1px solid var(--border);\n'
    '  border-radius: 10px; padding: 14px 16px;\n'
    '}\n'
    '.why-lbl {\n'
    '  color: var(--muted); font-size: .67rem; font-weight: 600;\n'
    '  text-transform: uppercase; letter-spacing: .07em; margin-bottom: 5px;\n'
    '}\n'
    '.why-title { font-size: .97rem; font-weight: 600; margin-bottom: 5px; }\n'
    '.why-text { color: var(--muted); font-size: .82rem; line-height: 1.65; }\n'
    '.why-text strong { color: var(--fg); font-weight: 600; }\n'
    '.dec-list { display: flex; flex-direction: column; gap: 8px; margin-bottom: 20px; }\n'
    '.dec-card {\n'
    '  background: var(--s1); border: 1px solid var(--border);\n'
    '  border-radius: 10px; padding: 11px 14px;\n'
    '}\n'
    '.dec-card.dec-today { border-color: var(--accent); }\n'
    '.dec-hd { display: flex; align-items: baseline; gap: 10px; margin-bottom: 4px; }\n'
    '.dec-date { color: var(--muted); font-size: .72rem; min-width: 78px; flex-shrink: 0; font-variant-numeric: tabular-nums; }\n'
    '.dec-plan { font-weight: 500; font-size: .85rem; min-width: 0; }\n'
    '.dec-done { font-size: .77rem; color: var(--fg); margin-top: 3px; display: flex; flex-wrap: wrap; gap: 6px; }\n'
    '.dec-rest { color: var(--dim); font-size: .77rem; margin-top: 3px; }\n'
    '.done-item { }\n'
    '.desc-toggle { margin-top: 6px; }\n'
    '.desc-toggle summary { color: var(--muted); font-size: .72rem; cursor: pointer; user-select: none; }\n'
    '.desc-toggle summary:hover { color: var(--fg); }\n'
    '.desc-pre {\n'
    '  white-space: pre-wrap; font-size: .72rem; font-family: inherit; color: var(--fg);\n'
    '  background: var(--s2); border: 1px solid var(--border); border-radius: 6px;\n'
    '  padding: 8px 10px; margin-top: 6px; line-height: 1.5;\n'
    '}\n'
    '.empty-note { color: var(--muted); font-size: .83rem; }\n'
    '@media (max-width: 600px) {\n'
    '  .hdr-meta .btn[data-repo]{display:none}\n'
    '  .prog-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}\n'
    '  .prog-item{min-width:0;padding:11px}.prog-labels{flex-wrap:wrap;gap:4px}\n'
    '  .act-table td,.act-table th{padding-inline:5px} .act-table td:nth-child(2){overflow-wrap:anywhere}\n'
    '  .act-table th{font-size:.6rem} .filter-btn{min-height:32px}\n'
    '  .hist-chart text{font-size:23px}.hist-chart text:not(:nth-of-type(3n+1)){display:none}\n'
    '}\n'
    '@media (max-width:700px){.ex-grid:not(.c1){grid-template-columns:repeat(2,minmax(0,1fr))}.ex{overflow-wrap:anywhere}}\n'
    '.plan-changes{padding:12px 0;font-size:14px;line-height:1.55;color:var(--muted)}\n'
    '.plan-changes summary{cursor:pointer;color:var(--fg);font-weight:550}\n'
    '.plan-changes ul{padding-left:20px;margin-top:6px}\n'
    '@media (max-width: 500px) {\n'
    '  .strip { grid-template-columns: repeat(2,minmax(0,1fr)); overflow-wrap:anywhere }\n'
    '  #week .strip-item{padding:11px} #week .strip-val span:not([data-race]){display:block;font-size:13px;margin:5px 0}\n'
    '  #week .pace-lbl{display:inline-block} #week .day-body{overflow-wrap:anywhere}\n'
    '  .hdr-meta { gap:6px } .btn{min-height:36px;max-width:125px} .hdr-ts{font-size:12px}\n'
    '  .strip-val { font-size: 1.1rem; }\n'
    '  .day-row { grid-template-columns: 56px 1fr; gap: 8px; }\n'
    '  .wk-grid { grid-template-columns: repeat(auto-fill,minmax(90px,1fr)); gap: 6px; }\n'
    '  .why-grid { grid-template-columns: 1fr; }\n'
    '  .tabs { padding-block:5px; margin-bottom:14px; gap:0; justify-content:space-between; }\n'
    '  .tab { padding: 12px 6px; font-size: .8rem; flex-shrink:0 }\n'
    '}\n'
    '@media(max-width:375px){.hdr-title{font-size:20px;gap:3px}.hdr-title svg{width:26px}.hdr{gap:4px}.btn{padding:4px 6px}.tab{padding-inline:5px}}\n'
    '#chart-tip {\n'
    '  position:fixed;background:var(--surface);border:1px solid var(--border);\n'
    '  color:var(--fg);font-size:.8rem;padding:4px 10px;border-radius:6px;\n'
    '  pointer-events:none;display:none;white-space:nowrap;z-index:100;\n'
    '  box-shadow:0 2px 8px rgba(0,0,0,.4);\n'
    '}\n'
    '</style>\n'
    '</head>\n'
    '<body data-generated="__GENERATED_ISO__">\n'
    '<div class="app">\n'
    '<div id="stale" class="stale" hidden></div>\n'
    '\n'
    '<header class="hdr">\n'
    '  <span class="hdr-title">' + today_view.LOGO + 'Coach</span>\n'
    '  <div class="hdr-meta">\n'
    '    <span class="hdr-ts" title="__GENERATED_ISO__">Updated __GENERATED_AT__</span>\n'
    '    __REFRESH__\n'
    '  </div>\n'
    '</header>\n'
    '\n'
    '\n'
    '<nav class="tabs" aria-label="Dashboard">\n'
    '__TABS_BEFORE__'
    '  <button class="tab" data-tab="week" onclick="showTab(this)">Week</button>\n'
    '__TABS_AFTER__'
    '  <button class="tab"        data-tab="log"  onclick="showTab(this)">Log</button>\n'
    '  <button class="tab"        data-tab="strength" onclick="showTab(this)">Strength</button>\n'
    '</nav>\n'
    '\n'
    '<!-- Tab: Week -->\n'
    '__SECTIONS__'
    '<section id="week" class="section">\n'
    '<div class="strip">__STATUS_STRIP__</div>\n'
    '__WEEK_CONTENT__\n'
    '</section>\n'
    '\n'
    '<section id="strength" class="section">\n'
    '__STRENGTH__\n'
    '</section>\n'
    '\n'
    '<!-- Tab: Log -->\n'
    '<section id="log" class="section">\n'
    '  <h2 class="sh">Running volume &mdash; last 12 weeks</h2>\n'
    '  <div class="hist-chart">__HISTORY__</div>\n'
    '  <h2 class="sh">This week</h2>\n'
    '  <div class="prog-grid">__WEEK_PROGRESS__</div>\n'
    '  <div class="act-filters">\n'
    '    <button class="filter-btn active" data-sport="all"      onclick="filterActs(this)">All</button>\n'
    '    <button class="filter-btn"        data-sport="run"      onclick="filterActs(this)">Running</button>\n'
    '    <button class="filter-btn"        data-sport="bike"     onclick="filterActs(this)">Cycling</button>\n'
    '    <button class="filter-btn"        data-sport="swim"     onclick="filterActs(this)">Swimming</button>\n'
    '    <button class="filter-btn"        data-sport="strength" onclick="filterActs(this)">Strength</button>\n'
    '__ELLIPTICAL_FILTER__'
    '  </div>\n'
    '  <div class="act-wrap">\n'
    '    <table class="act-table">\n'
    '      <thead><tr>\n'
    '        <th>Date</th><th>Activity</th>\n'
    '        <th class="num">Distance</th><th class="num">Duration</th><th class="num" title="Training Effect (aerobic load, 0–5)">Eff.</th>\n'
    '      </tr></thead>\n'
    '      <tbody>__ACT_ROWS__</tbody>\n'
    '    </table>\n'
    '  </div>\n'
    '</section>\n'
    '\n'
    '<div id="chart-tip"></div>\n'
    '</div>\n'
    '\n'
    '<script>\n'
    '(function(){\n'
    '  // The page is a snapshot, but the day isn\'t: everything that says "today" follows the clock (Zurich time).\n'
    '  // Checked every minute and when you come back to the tab, so an open page changes at midnight too.\n'
    '  var shown="";\n'
    '  function days(a,b){return Math.round((Date.parse(b)-Date.parse(a))/864e5);}\n'
    '  function each(q,f){Array.prototype.forEach.call(document.querySelectorAll(q),f);}\n'
    '  function followClock(){\n'
    '   try {\n'
    '    var zt=new Intl.DateTimeFormat("en-CA",{timeZone:"Europe/Zurich"}).format(new Date());\n'
    '    if(zt===shown) return;\n'
    '    shown=zt;\n'
    '    var g=document.body.dataset.generated||"", old=g && g.slice(0,10)<zt;\n'
    '    var s=document.getElementById("stale");\n'
    '    s.textContent="Last updated "+g.replace("T"," ")+". Today\'s session is as planned then; this morning\'s check may still adjust it.";\n'
    '    s.hidden=!old;\n'
    '    each("[data-date]",function(el){\n'
    '      var dd=el.dataset.date, isT=dd===zt, isP=dd<zt;\n'
    '      var pre=el.classList.contains("dec-card")?"dec-":"day-";\n'
    '      el.classList.remove("day-today","day-past","dec-today");\n'
    '      if(isT) el.classList.add(pre+"today"); else if(isP && pre==="day-") el.classList.add("day-past");\n'
    '      var b=el.querySelector(".today-badge");\n'
    '      if(isT && !b){var h=el.querySelector(".day-label")||el.querySelector(".wk-cell-hd")||el.querySelector(".day-meta");\n'
    '        if(h){var sp=document.createElement("span");sp.className="today-badge";sp.textContent="today";h.appendChild(sp);}}\n'
    '      if(!isT && b) b.remove();\n'
    '    });\n'
    '    if(window.coachToday) window.coachToday(zt);\n'
    '    var roll=document.getElementById("wk-roll");\n'
    '    if(roll){var on=zt>=roll.dataset.from; roll.hidden=!on;\n'
    '      document.getElementById("wk-this").hidden=on; document.getElementById("wk-next").hidden=on;}\n'
    '    each("[data-race]",function(el){var n=days(zt,el.dataset.race); if(n>=0) el.textContent=n;});\n'
    '   } catch(e) {}\n'
    '  }\n'
    '  each(".tab",function(b){b.setAttribute("aria-pressed",String(b.classList.contains("active")));});\n'
    '  followClock(); setInterval(followClock,60000);\n'
    '  document.addEventListener("visibilitychange",followClock);\n'
    '  var tip=document.getElementById("chart-tip");\n'
    '  document.querySelectorAll(".hist-chart rect[data-km]").forEach(function(r){\n'
    '    r.addEventListener("mouseenter",function(){\n'
    '      tip.textContent=r.dataset.km+" km · "+r.dataset.week;\n'
    '      tip.style.display="block";\n'
    '    });\n'
    '    r.addEventListener("mousemove",function(e){\n'
    '      tip.style.left=(e.clientX+14)+"px";\n'
    '      tip.style.top=(e.clientY-32)+"px";\n'
    '    });\n'
    '    r.addEventListener("mouseleave",function(){tip.style.display="none";});\n'
    '  });\n'
    '})();\n'
    'function showTab(btn) {\n'
    '  document.querySelectorAll(".tab").forEach(b => b.classList.remove("active"));\n'
    '  document.querySelectorAll(".section").forEach(s => s.classList.remove("active"));\n'
    '  btn.classList.add("active");\n'
    '  document.getElementById(btn.dataset.tab).classList.add("active");\n'
    '  btn.scrollIntoView({inline:"nearest",block:"nearest"});\n'
    '  document.querySelectorAll(".tab").forEach(b => b.setAttribute("aria-pressed", String(b===btn)));\n'
    '  if(btn.dataset.tab==="today" && window.coachToday) window.coachToday();\n'
    '}\n'
    'function showStrength(btn) {\n'
    '  document.querySelectorAll(".stab").forEach(b => b.classList.remove("active"));\n'
    '  document.querySelectorAll(".spanel").forEach(p => p.classList.remove("active"));\n'
    '  btn.classList.add("active");\n'
    '  document.getElementById(btn.dataset.st).classList.add("active");\n'
    '}\n'
    'function filterActs(btn) {\n'
    '  document.querySelectorAll(".filter-btn").forEach(b => b.classList.remove("active"));\n'
    '  btn.classList.add("active");\n'
    '  const sport = btn.dataset.sport;\n'
    '  document.querySelectorAll("tr.act-row").forEach(row => {\n'
    '    const rs = (row.dataset.sport || "").toLowerCase();\n'
    '    const match = sport === "all" || rs === sport || rs.startsWith(sport)\n'
    '      || (sport === "bike" && (rs.includes("cycling") || rs.includes("virtual") || rs.includes("indoor")));\n'
    '    row.style.display = match ? "" : "none";\n'
    '  });\n'
    '}\n'
    '</script>\n'
    '</body>\n'
    '</html>'
)


# ── render ────────────────────────────────────────────────────────────────────

_UPDATE_JS = """<script>
function updateData(btn){
  var repo=btn.dataset.repo, tok="";
  try{tok=localStorage.getItem("gh_token")||"";}catch(e){}
  if(!tok){
    tok=(prompt("One-time setup. Paste a GitHub fine-grained token with Actions: Read and write on "+repo+" (it stays in this browser only).")||"").trim();
    if(!tok)return;
    try{localStorage.setItem("gh_token",tok);}catch(e){}
  }
  var H={Authorization:"Bearer "+tok,Accept:"application/vnd.github+json"}, api="https://api.github.com/repos/"+repo+"/actions/";
  var label=btn.innerHTML, WAIT=30*60000;
  function say(m){btn.innerHTML=m;}
  function fail(m){say(m);btn.disabled=false;setTimeout(function(){say(label);},6000);}
  function runs(){return fetch(api+"runs?event=workflow_dispatch&per_page=5",{headers:H}).then(function(x){
    if(x.status===401||x.status===403||x.status===404){try{localStorage.removeItem("gh_token");}catch(e){} throw "token";}
    return x.json();}).then(function(j){return j.workflow_runs||[];});}
  function watch(id,n){            // wait for that run to finish, then reload
    if(n>40)return fail("Taking long: reload in a minute");
    runs().then(function(rs){
      var run=rs.find(function(w){return w.id===id;});
      if(run&&run.status==="completed"){say("Done, loading&hellip;");published(0);}
      else setTimeout(function(){watch(id,n+1);},5000);
    }).catch(function(e){if(e==="token")fail("Token not valid: click again");else setTimeout(function(){watch(id,n+1);},5000);});
  }
  // the host may take a minute to serve the new page: reload when it changes, or after 90 s (nothing new)
  function stamp(){return fetch(location.href,{method:"HEAD",cache:"no-store"}).then(function(x){
    return x.headers.get("etag")||x.headers.get("last-modified")||"";}).catch(function(){return "";});}
  var before=stamp();
  function published(n){Promise.all([before,stamp()]).then(function(s){
    if((n>0&&s[1]&&s[1]!==s[0])||n>=18)location.reload(); else setTimeout(function(){published(n+1);},5000);});}
  btn.disabled=true; say("Updating&hellip;");
  runs().then(function(rs){
    // one update every 30 minutes: a run started in that time (maybe by a double click) is the update
    var recent=rs.find(function(w){return Date.now()-new Date(w.created_at)<WAIT;});
    if(recent){
      if(recent.status==="completed"){say("Updated "+Math.round((Date.now()-new Date(recent.updated_at))/60000)+" min ago");setTimeout(function(){location.reload();},1500);}
      else watch(recent.id,0);
      return;
    }
    var t0=new Date(Date.now()-60000).toISOString();
    return fetch(api+"workflows/coach.yml/dispatches",{method:"POST",headers:H,
          body:JSON.stringify({ref:"main",inputs:{dashboard_only:"true"}})}).then(function(r){
      if(r.status===401||r.status===403||r.status===404){try{localStorage.removeItem("gh_token");}catch(e){} return fail("Token not valid: click again");}
      if(r.status!==204)return fail("Couldn't start ("+r.status+")");
      setTimeout(function wait(k){
        runs().then(function(rs2){
          var run=rs2.find(function(w){return w.created_at>=t0;});
          if(run)watch(run.id,0); else if(k<40)setTimeout(function(){wait(k+1);},3000); else fail("Started: reload in a minute");
        }).catch(function(){if(k<40)setTimeout(function(){wait(k+1);},3000); else fail("No connection");});
      },3000,0);
    });
  }).catch(function(e){fail(e==="token"?"Token not valid: click again":"No connection");});
}
</script>"""


def _refresh_button() -> str:
    """The page is a snapshot from the last run. On GitHub, the button starts a dashboard-only run
    (needs a GitHub token you paste once; it stays in your browser), waits for it and reloads.
    Anywhere else it reloads the page."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if repo:
        return (f'<button class="btn" data-repo="{_e(repo)}" onclick="updateData(this)">&#8635;&nbsp;Update data</button>'
                + _UPDATE_JS)
    return '<button class="btn" onclick="location.reload()">&#8635;&nbsp;Refresh</button>'


def _insight_tabs(data: dict, private: bool) -> tuple[str, str, str]:
    """Today and the extra tabs available when the metrics were collected."""
    ins = data.get("insights")
    from . import insights_html as IH

    def tab(key: str, label: str, on: bool = False) -> str:
        return (f'<button class="tab{" active" if on else ""}" data-tab="{key}" onclick="showTab(this)">'
                f'{label}</button>\n')

    session = today_view.plan(data)
    pages = [("today", IH.today_tab(ins, private, session) if ins else f'<div class="layout">{session}</div>')]
    after = ""
    if ins:
        pages.append(("goals", IH.goals_tab(ins, private)))
        after += tab("goals", "Goals")
        if private:
            pages.append(("body", IH.body_tab(ins)))
            after += tab("body", "Body")
        pages.append(("trends", IH.trends_tab(ins, private)))
        after += tab("trends", "Trends")
    sections = "".join(f'<section id="{k}" class="section{" active" if k == "today" else ""}">{v}</section>\n'
                       for k, v in pages)
    return tab("today", "Today", True), after, sections + f"<style>{IH.CSS}{today_view.CSS}</style>{IH.JS}<script>{today_view.JS}</script>"


def render_html(data: dict, private: bool = True) -> str:
    """`private`: the page is only yours (local, or password-locked), so it may show sleep, HRV and body data."""
    if not private:
        # Garmin descriptions include free-form advice about sleep, injuries and readiness.
        # Omit it from both views of an unlocked export, including hidden day panels.
        data = dict(data)
        for week in ("this_week", "upcoming"):
            data[week] = [dict(d, description="", sessions={t: dict(s, text="") for t, s in d.get("sessions", {}).items()})
                          for d in data[week]]
    before, after, sections = _insight_tabs(data, private)
    elliptical = any(a["sport"] == "elliptical" for a in data["activities"])
    elliptical_filter = '<button class="filter-btn" data-sport="elliptical" onclick="filterActs(this)">Elliptical</button>'
    page = (
        _PAGE
        .replace("__TABS_BEFORE__", before)
        .replace("__TABS_AFTER__", after)
        .replace("__GENERATED_ISO__", _e(data["generated_at"]))
        .replace("__GENERATED_AT__", _e(data["generated_at"][-5:]))
        .replace("__REFRESH__", _refresh_button())
        .replace("__STATUS_STRIP__", _status_strip(data))
        .replace("__WEEK_CONTENT__", _week_content(data))
        .replace("__STRENGTH__", _strength_html(data))
        .replace("__HISTORY__", _svg_history(data["history"]))
        .replace("__WEEK_PROGRESS__", _week_progress(data))
        .replace("__ELLIPTICAL_FILTER__", elliptical_filter if elliptical else "")
        .replace("__ACT_ROWS__", "\n".join(_act_row(a) for a in data["activities"]))
    )
    # last, so nothing inside these sections is read as a placeholder; the chart tooltip lives further down the page
    page = page.replace("__SECTIONS__", sections)
    return page


# ── server ────────────────────────────────────────────────────────────────────

def serve(root: Path, port: int = PORT, open_browser: bool = True) -> None:
    import yaml
    cfg = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8"))
    tokens = (cfg.get("garmin") or {}).get("tokenstore", "~/.garminconnect")
    api = G.connect(tokens)

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            path = self.path.split("?")[0]
            try:
                data = build_data(api, cfg)
                data["insights"] = insights.collect(api, cfg, dt.date.fromisoformat(data["today"]), root)
                if path == "/api/data":
                    body = json.dumps(data, default=str, ensure_ascii=False).encode("utf-8")
                    ctype = "application/json; charset=utf-8"
                else:
                    body = render_html(data).encode("utf-8")
                    ctype = "text/html; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:  # noqa: BLE001
                log.exception("Dashboard request failed")
                msg = f"<pre>Error: {html.escape(str(e))}</pre>".encode()
                self.send_response(500)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(msg)

        def log_message(self, fmt, *args):  # noqa: A002
            pass

    server = http.server.HTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}"
    print(f"Dashboard running at {url} (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
