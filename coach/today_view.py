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


def _cards(day: dict) -> list[dict]:
    cards = []
    for title in active_titles(day):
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
        badge = ("Done" if title in day.get("followed", []) else "Optional" if s.get("optional") else "")
        cards.append(dict(name=name, sport=sport, metrics=metrics, text=s.get("text", ""), badge=badge,
                          minutes=minutes, optional=s.get("optional"), distance=bool(km)))
    if not cards:
        missing = day.get("unavailable")
        cards.append(dict(name="Plan unavailable" if missing else "Rest day", sport="other" if missing else "rest",
                          metrics=["Check Garmin"] if missing else ["No workout scheduled"], text="", badge=""))
    # The next required session takes precedence over optional or finished ones.
    cards.sort(key=lambda c: (c["badge"] == "Done", bool(c.get("optional"))))
    return cards


def _summary(day: dict, cards: list[dict]) -> str:
    if cards and all(c["badge"] == "Done" for c in cards):
        return "Completed"
    if day.get("projected"):
        return "Projected"
    if day.get("draft"):
        return "Draft"
    if len(cards) > 1:
        done = sum(c["badge"] == "Done" for c in cards)
        if done:
            return f"{done} of {len(cards)} done"
        if all(c.get("minutes") and not c.get("optional") for c in cards):
            approx = "≈ " if any(c["distance"] for c in cards) else ""
            return f'{approx}{sum(c["minutes"] for c in cards):g} min total'
        return f"{len(cards)} sessions"
    return ""


def _hero(card: dict, key: str) -> str:
    sport = card["sport"]
    rider = {"bike": '<use href="#rider"/>', "run": '<use href="#runner"/>'}.get(sport, "")
    numbers = '<i class="sep"></i>'.join(f'<span>{escape(v)}</span>' for v in card["metrics"])
    if card["badge"] == "Done":
        numbers = f'<small>Planned</small>{numbers}' if numbers else ""
    badge = " · " + card["badge"] if card["badge"] else ""
    action = ""
    if card["text"]:
        action = (f'<button class="action" aria-controls="{key}" aria-expanded="false">Workout details'
                  f'<span class="chev">{icon("down")}</span></button>')
    return (f'<div class="hero tone-{sport}">'
            '<svg class="art" viewBox="0 0 720 300" preserveAspectRatio="none" aria-hidden="true">'
            f'<use href="#alpine"/>{rider}</svg>'
            f'<div class="focus"><div class="row sport">{icon(sport)}{SPORTS[sport]}{badge}</div>'
            f'<h1>{escape(card["name"])}</h1><div class="numbers row">{numbers}</div>{action}</div></div>'
            + (f'<div class="steps" id="{key}" hidden>{escape(card["text"])}</div>' if action else ""))


def _extra(card: dict) -> str:
    sport = card["sport"]
    badge = f' <small>{card["badge"]}</small>' if card["badge"] else ""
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
    sport = a["sport"] if a["sport"] in SPORTS else "other"
    return f'<span class="tone-{sport}">{icon(sport)}</span>'


def _recorded(day: dict) -> str:
    activities = day.get("recorded", [])
    minutes = sum(a["duration_min"] for a in activities)
    total = f"{minutes:.0f} min total" if len(activities) > 1 and all(a["duration_min"] for a in activities) else ""
    rows = []
    for a in activities:
        match = {"ok": "Matched plan", "part": "Partial match"}.get(a["status"], "Other activity")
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
    more = "".join(_extra(c) for c in cards[1:])
    # Keep the complete instructions in each disclosure even when a note is long.
    first = (day.get("description") or "").strip().split("\n", 1)[0]
    cue = ""
    if (first.endswith((".", "!", "?")) and not first.startswith(("Draft:", "##", "•", "Readiness ", "Checked ", "Planned "))
            and not day.get("is_past")):
        short = re.split(r"(?<=[.!?])\s+", first, maxsplit=1)[0]
        cue = f'<div class="cue">{icon("note")}<p><strong>Coach</strong> &nbsp;{escape(short)}</p></div>'
    return (f'<article data-only="{date}"{"" if day["is_today"] else " hidden"}>'
            f'<div class="row spread head"><h2><span class="relative">{title}</span>'
            f'<span class="date"><span class="weekday">{date:%a}, </span>{date.day} {date:%b}</span></h2><span class="{meta}">{summary}</span></div>'
            f'<div class="plan">{_hero(cards[0], f"work-{date}")}{more}{cue}{plan_changes(day)}</div>'
            f'{_recorded(day)}</article>')


def _button(day: dict, cards: list[dict]) -> str:
    date = dt.date.fromisoformat(day["date"])
    mini, full = [], []
    for c in cards:
        mark = f'<span class="tone-{c["sport"]}">{icon(c["sport"])}</span>'
        mini.append(mark)
        full.append(f'<span class="row">{mark}{escape(c["name"])}{" (optional)" if c.get("optional") else ""}</span>')
    summary = _summary(day, cards)
    status = icon("check") if summary == "Completed" else ""
    actual = day.get("recorded", [])
    icons = "".join(_activity_icon(a) for a in actual)
    minutes = sum(a["duration_min"] for a in actual)
    if minutes >= 1:
        icons += f'<small>{minutes:.0f} min</small>'
    rows = "".join(f'<span class="row">{_activity_icon(a)}<span>{escape(a["name"])}</span>'
                   f'<small>{actual_metrics(a)}</small></span>' for a in actual)
    if not actual:
        rows = '<span class="empty-log">No activities recorded</span>'
    overview = ", ".join(f'{a["name"]} {actual_metrics(a)}' for a in actual) or "No activities recorded"
    recorded_label = escape(f'{date:%A %d %B}, {overview}')
    titles = active_titles(day) or [cards[0]["name"]]
    label = ", ".join([date.strftime("%A %d %B"), *titles, summary]).strip(", ")
    return (f'<button class="day" data-pick="{date}" aria-pressed="{str(day["is_today"]).lower()}" '
            f'aria-label="{escape(label)}" data-plan="{escape(label)}" data-done="{recorded_label}">'
            f'<span class="dow">{date:%a}</span><span class="num">{date.day}</span>'
            f'<span class="mini schedule">{"".join(mini)}</span><span class="long schedule">{"".join(full)}</span>'
            f'<span class="status schedule">{status}</span>'
            f'<span class="mini log">{icons or "—"}</span><span class="long log">{rows}</span></button>')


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
        hidden = "" if any(d["is_today"] for d in week) else " hidden"
        rails.append(f'<div class="week"{hidden}><div class="row spread head"><h2>This week</h2>'
                     '<button class="jump" hidden aria-label="Back to today">↩ Today</button>'
                     '<div class="modes row" role="group" aria-label="Week view">'
                     '<button data-mode="plan" aria-pressed="true">Plan</button>'
                     '<button data-mode="done" aria-pressed="false">Done</button></div></div>'
                     f'<div class="rail" role="group" aria-label="Choose a training day">{"".join(buttons)}</div></div>')
    return (ART + '<div class="main" aria-live="polite">' + "".join(pages)
            + '<p id="no-day" hidden>No plan for today yet. Update the dashboard to check again.</p></div>'
            + "".join(rails))
