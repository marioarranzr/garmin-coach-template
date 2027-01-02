"""Today cards and week picker for a single offline dashboard snapshot."""
from __future__ import annotations

import datetime as dt
import re
from html import escape
from pathlib import Path

from .calendar import session_from

_UI = Path(__file__).with_name("ui")
CSS = (_UI / "today.css").read_text(encoding="utf-8")
JS = (_UI / "today.js").read_text(encoding="utf-8")
ART = (_UI / "alpine.svg").read_text(encoding="utf-8")
LOGO = ('<svg width="34" height="26" viewBox="0 0 34 26" aria-hidden="true">'
        '<path fill="#ff8551" d="M0 23 12 3h6L6 23zm10 0L22 3h5L15 23zm10 0 7-12 7 12h-6l-1-2-1 2z"/></svg>')
SPORTS = {"bike": "Cycling", "run": "Running", "strength": "Strength", "swim": "Swimming",
          "race": "Race day", "rest": "Recovery", "other": "Training"}


def icon(name: str) -> str:
    return ('<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><use href="#icon-{name}"/></svg>')


def session(entry: dict, workout: dict, text: str) -> dict:
    """Only show a single HR zone when the workout really has one steady step."""
    result = dict(entry["session"], text=text)
    steps = [st for seg in workout.get("workoutSegments") or [] for st in seg.get("workoutSteps") or []]
    if len(steps) == 1:
        step = steps[0]
        for prefix, key in (("targetType", "zoneNumber"), ("secondaryTargetType", "secondaryZoneNumber")):
            if (step.get(prefix) or {}).get("workoutTargetTypeKey") == "heart.rate.zone" and step.get(key):
                result["zone"] = step[key]
    seconds = workout.get("estimatedDurationInSecs")
    if not result.get("duration_min") and isinstance(seconds, (int, float)) and seconds > 0:
        result["duration_min"] = round(seconds / 60)
    return result


def active_titles(day: dict) -> list[str]:
    return [title for title in day["planned"] if title not in day.get("removed", [])]


def plan_changes(day: dict) -> str:
    removed = day.get("removed")
    if not removed:
        return ""
    items = "".join(f"<li>{escape(title)}</li>" for title in removed)
    return ('<details class="plan-changes"><summary>Plan changes</summary>'
            f'<p>Removed from the original plan</p><ul>{items}</ul></details>')


# Only a completed day's snapshot can tell us a session wasn't logged.
# A page left open overnight mustn't turn yesterday's pending workouts into misses.
_OUTCOMES = {"done": ("✓", "Done"), "partial": ("◐", "Partial"), "missing": ("–", "Not logged")}


def _outcome(day: dict, title: str, session: dict) -> str:
    if title in day.get("followed", []):
        return "done"
    if title in day.get("partial", []):
        return "partial"
    if (day.get("is_past") and not session.get("optional") and session.get("kind") != "rest"
            and not day.get("projected") and not day.get("draft")):
        return "missing"
    return ""


def _mark(state: str) -> str:
    if not state:
        return ""
    symbol, label = _OUTCOMES[state]
    return f'<span class="result" title="{label}" aria-label="{label}">{symbol}</span>'


def plan_label(day: dict, title: str) -> str:
    session = day.get("sessions", {}).get(title) or session_from(title)
    state = _outcome(day, title, session)
    if not state:
        return escape(title)
    return f'<span class="outcome-{state}">{escape(title)} {_mark(state)}</span>'


def _cards(day: dict) -> list[dict]:
    cards = []
    for position, title in enumerate(active_titles(day)):
        s = day.get("sessions", {}).get(title) or session_from(title)
        sport = s["sport"] if s["sport"] in SPORTS else "other"
        if s["kind"] == "rest":
            sport = "rest"
        elif title.startswith("RACE: "):
            sport = "race"
        name = title.removeprefix("Optional · ").removesuffix(" (optional)").removeprefix("RACE: ")
        # A duration suffix is different from an interval such as 5×5' tempo.
        if sport in ("bike", "run", "swim", "strength"):
            name = re.sub(r",? \d+(?:\.\d+)?(?:'| km| m)$", "", name)
        metrics = []
        km, minutes = s.get("distance_km"), s.get("duration_min")
        if km:
            metrics.append(f"{km * 1000:g} m" if sport == "swim" else f"{km:g} km")
        if minutes:
            metrics.append(f"{'≈ ' if km else ''}{minutes:g} min")
        if s.get("zone"):
            metrics.append(f"Zone {s['zone']}")
        state = _outcome(day, title, s)
        badge = _OUTCOMES[state][1] if state else "Optional" if s.get("optional") else ""
        cards.append(dict(name=name, sport=sport, metrics=metrics, text=s.get("text", ""), badge=badge, state=state,
                          position=position, minutes=minutes, optional=s.get("optional"), distance=bool(km)))
    if not cards:
        missing = day.get("unavailable")
        cards.append(dict(name="Plan unavailable" if missing else "Rest day", sport="other" if missing else "rest",
                          metrics=["Check Garmin"] if missing else ["No workout scheduled"], text="", badge="", state=""))
    # The next required session takes precedence over optional or finished ones.
    cards.sort(key=lambda c: (c["state"] == "done", bool(c.get("optional"))))
    return cards


def _summary(day: dict, cards: list[dict]) -> str:
    required = [c for c in cards if not c.get("optional")]
    if cards and all(c["state"] == "done" for c in (required or cards)):
        return "Completed"
    if day.get("projected"):
        return "Projected"
    if day.get("draft"):
        return "Draft"
    if len(cards) > 1:
        done = sum(c["state"] == "done" for c in cards)
        if done:
            return f"{done} of {len(cards)} done"
        if all(c.get("minutes") and not c.get("optional") for c in cards):
            approx = "≈ " if any(c["distance"] for c in cards) else ""
            return f'{approx}{sum(c["minutes"] for c in cards):g} min total'
        return f"{len(cards)} sessions"
    return ""


def _hero(card: dict, key: str, selected: bool) -> str:
    sport = card["sport"]
    rider = {"bike": '<use href="#rider"/>', "run": '<use href="#runner"/>'}.get(sport, "")
    numbers = '<i class="sep"></i>'.join(f'<span>{escape(v)}</span>' for v in card["metrics"])
    target = "Planned" if numbers and card.get("position") is not None and sport != "rest" else ""
    badge = f'<span class="outcome-{card["state"] or "pending"}">· {card["badge"]}</span>' if card["badge"] else ""
    action = ""
    if card["text"]:
        action = (f'<button class="action" aria-controls="{key}" aria-expanded="false">Workout details'
                  f'<span class="chev">{icon("down")}</span></button>')
    return (f'<div class="hero tone-{sport}" id="tile-{key}"{"" if selected else " hidden"}>'
            '<svg class="art" viewBox="0 0 720 300" preserveAspectRatio="none" aria-hidden="true">'
            f'<use href="#alpine"/>{rider}</svg>'
            f'<div class="focus"><div class="row sport">{icon(sport)}{SPORTS[sport]}{badge}</div>'
            f'<h1>{escape(card["name"])}</h1><small class="target">{target}</small>'
            f'<div class="numbers row">{numbers}</div>{action}</div></div>')


def _training_tile(cards: list[dict], date: dt.date) -> str:
    required = [c for c in cards if not c.get("optional")]
    if not required:
        required = [dict(sport="rest", name="Optional training", metrics=["No required session"],
                         state="", badge="", text="")]
    selected = required[0]  # first unfinished session, while the buttons keep calendar order
    tiles, choices, instructions = [], [], []
    for i, c in enumerate(sorted(required, key=lambda c: c.get("position", 0))):
        key = f"work-{date}-{i}"
        tiles.append(_hero(c, key, c is selected))
        if c["text"]:
            instructions.append(f'<div class="steps" id="{key}" hidden>{escape(c["text"])}</div>')
        if len(required) > 1:
            choices.append(f'<button class="tone-{c["sport"]} outcome-{c["state"] or "pending"}" '
                           f'data-session="tile-{key}" aria-pressed="{str(c is selected).lower()}">'
                           f'{icon(c["sport"])}<span>{escape(c["name"])}</span>{_mark(c["state"])}</button>')
    switcher = (f'<div class="sessions" role="group" aria-label="Choose a workout">{"".join(choices)}</div>'
                if choices else "")
    return f'<div class="plan">{"".join(tiles)}{switcher}</div>{"".join(instructions)}'


def _extra(card: dict) -> str:
    sport = card["sport"]
    label = "Optional" + (f' · {card["badge"]}' if card["state"] else "")
    badge = f' <small class="outcome-{card["state"] or "pending"}">{label}</small>'
    row = (f'<span class="tile">{icon(sport)}</span><b>{escape(card["name"])}{badge}</b>'
           f'<span class="time">{escape(" · ".join(card["metrics"]))}</span>')
    cls = f'row second tone-{sport}'
    if not card["text"]:
        return f'<div class="{cls}">{row}</div>'
    return (f'<details><summary class="{cls}">{row}<span class="chev">{icon("down")}</span></summary>'
            f'<div class="steps">{escape(card["text"])}</div></details>')


def actual_metrics(a: dict) -> str:
    km, minutes = a["distance_km"], a["duration_min"]
    parts = []
    if km:
        parts.append(f"{km * 1000:g} m" if a["sport"] == "swim" else f"{km:g} km")
    if minutes:
        parts.append(f"{minutes:.0f} min" if minutes >= 1 else f"{minutes * 60:.0f} sec")
    return " · ".join(parts)


def _activity_icon(a: dict) -> str:
    sport = a["sport"] if a["sport"] in (*SPORTS, "elliptical", "walk") else "other"
    return f'<span class="tone-{sport}">{icon(sport)}</span>'


def _recorded(day: dict) -> str:
    activities = day.get("recorded", [])
    minutes = sum(a["duration_min"] for a in activities)
    total = f"{minutes:.0f} min total" if len(activities) > 1 and all(a["duration_min"] for a in activities) else ""
    rows = []
    for a in activities:
        match = {"ok": "Matched plan", "part": "Partial match"}.get(a["status"], "Other activity")
        if a["status"] == "part" and a.get("plan") not in active_titles(day):
            match = "Not in the plan"
        rows.append(f'<div class="row actual">{_activity_icon(a)}'
                    f'<div><b>{escape(a["name"])}</b><small class="a-{a["status"] or "none"}">{match}</small></div>'
                    f'<span class="measured">{actual_metrics(a)}</span></div>')
    if not activities:
        rows.append('<p class="empty-log">No activities recorded</p>')
    return (f'<section class="recorded"><div class="row spread"><h3>Recorded</h3><span>{total}</span></div>'
            + "".join(rows) + '</section>')


def _day(day: dict, cards: list[dict]) -> str:
    date = dt.date.fromisoformat(day["date"])
    title = "Today" if day["is_today"] else date.strftime("%A")
    summary = _summary(day, cards)
    meta = "a-ok" if summary == "Completed" else "meta"
    more = "".join(_extra(c) for c in cards if c.get("optional"))
    # Keep the complete instructions in each disclosure even when a note is long.
    first = (day.get("description") or "").strip().split("\n", 1)[0]
    cue = ""
    if (first.endswith((".", "!", "?")) and not first.startswith(("Draft:", "##", "•", "Readiness ", "Checked ", "Planned "))
            and not day.get("is_past")):
        short = re.split(r"(?<=[.!?])\s+", first, maxsplit=1)[0]
        cue = f'<div class="cue">{icon("note")}<p><strong>Coach</strong> &nbsp;{escape(short)}</p></div>'
    extras = f'<div class="extras">{more}{cue}{plan_changes(day)}</div>' if more or cue or day.get("removed") else ""
    return (f'<article data-only="{date}"{"" if day["is_today"] else " hidden"}>'
            f'<div class="row spread head"><h2><span class="relative">{title}</span>'
            f'<span class="date"><span class="weekday">{date:%a}, </span>{date.day} {date:%b}</span></h2><span class="{meta}">{summary}</span></div>'
            f'{_training_tile(cards, date)}{extras}'
            f'{_recorded(day)}</article>')


def _button(day: dict, cards: list[dict]) -> str:
    date = dt.date.fromisoformat(day["date"])
    mini, full, labels = [], [], []
    # Keep the original order in the picker even as the next session changes.
    for c in sorted(cards, key=lambda card: card.get("position", 0)):
        state = c["state"]
        result = _mark(state)
        name = c["name"] + (" (optional)" if c.get("optional") else "")
        label = name + (f' · {c["badge"]}' if state else "")
        labels.append(label)
        sport = icon(c["sport"])
        mini.append(f'<span class="outcome-{state or "pending"}" title="{escape(label)}">{sport}{result}</span>')
        full.append(f'<span class="row outcome-{state or "pending"}">{sport}{escape(name)}{result}</span>')
    # An activity marked on a session above isn't repeated. If its session isn't there (you took it out of
    # the plan and trained anyway, or did yesterday's), it has its own row: nothing you did goes missing.
    shown = active_titles(day)
    added = []
    for a in day.get("recorded", []):
        if a["status"] and a.get("plan") in shown:
            continue
        metrics = actual_metrics(a)
        sport = SPORTS.get(a["sport"], a["sport"].title())
        label = f"{sport} · {metrics}" if metrics else sport
        labels.append("Extra activity: " + label)
        glyph = _activity_icon(a)
        added.append(f'<span title="{escape(label)}">{glyph}</span>')
        full.append(f'<span class="row extra-activity">{glyph}{escape(metrics)}<span aria-hidden="true">+</span></span>')
    extras = f'<span class="added">{"".join(added)}</span>' if added else ""
    label = ", ".join([date.strftime("%A %d %B"), *labels])
    return (f'<button class="day" data-pick="{date}" aria-pressed="{str(day["is_today"]).lower()}" '
            f'aria-label="{escape(label)}"><span class="dow">{date:%a}</span><span class="num">{date.day}</span>'
            f'<span class="mini">{"".join(mini)}</span>{extras}<span class="long">{"".join(full)}</span></button>')


def plan(data: dict) -> str:
    pages, rails = [], []
    for week in (data["this_week"], data["upcoming"]):
        if not week:
            continue
        buttons = []
        for day in week:
            cards = _cards(day)
            pages.append(_day(day, cards))
            buttons.append(_button(day, cards))
        start, end = (dt.date.fromisoformat(d["date"]) for d in (week[0], week[-1]))
        hidden = "" if any(d["is_today"] for d in week) else " hidden"
        rails.append(f'<div class="week"{hidden}><div class="row spread head"><h2>This week</h2>'
                     f'<span class="meta">{start.day} {start:%b} – {end.day} {end:%b}</span>'
                     '<button class="jump" hidden aria-label="Back to today">↩ Today</button></div>'
                     f'<div class="rail" role="group" aria-label="Choose a training day">{"".join(buttons)}</div></div>')
    return (ART + '<div class="main" aria-live="polite">' + "".join(pages)
            + '<p id="no-day" hidden>No plan for today yet. Update the dashboard to check again.</p></div>'
            + "".join(rails))
