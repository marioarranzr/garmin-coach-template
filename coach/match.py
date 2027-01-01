"""Did you follow the planned workout? An activity that reached Garmin or Strava without
"Follow workout" still counts as that day's session when it's close enough to the plan."""
from __future__ import annotations

import datetime as dt

THRESHOLD = 0.85        # share of the plan: ride 55' of a 60' tempo = 0.92, 40' = 0.67


def _ratio(done: float | None, planned: float | None) -> float | None:
    if not done or not planned:
        return None
    return min(done, planned) / max(done, planned)


COOLDOWN_SLACK_MIN = 10     # a cool-down cut short doesn't matter: the main set is the session


def similarity(plan: dict, a: dict) -> float:
    """0..1: same sport, then how close the duration (and the distance, for runs and swims) is.
    A session with a main set (quality, long) can end up to 10' early: the cool-down is optional."""
    sport = lambda x: "strength" if x == "strength_training" else x
    if sport(plan.get("sport")) != sport(a.get("sport")):
        return 0.0
    want = plan.get("duration_min")
    if want and plan.get("intensity") in ("hard", "moderate") and (a.get("duration_min") or 0) < want:
        want = max(want - COOLDOWN_SLACK_MIN, want * 0.5)
        if a["duration_min"] >= want:
            want = a["duration_min"]            # ended inside the cool-down: nothing missing
    if plan.get("sport") == "swim" and plan.get("distance_km") and a.get("distance_km"):
        return round(_ratio(a["distance_km"], plan["distance_km"]) or 0, 2)    # rests make the planned time meaningless
    parts = [r for r in (_ratio(a.get("duration_min"), want),
                         _ratio(a.get("distance_km"), plan.get("distance_km"))
                         if plan.get("sport") in ("run", "swim") else None) if r is not None]
    return round(sum(parts) / len(parts), 2) if parts else 0.0


def tag_followed(acts: list[dict], cal, days: list[dt.date], threshold: float = THRESHOLD,
                 moves: dict | None = None) -> int:
    """Marks the activities that match a session the coach planned that day (or the day before, done a day late): `followed` (its
    title), `match` (0..1) and, for a hard session, `plan_hard` (counts as the week's hard
    session). One activity per planned session, the closest first. Returns how many."""
    n = 0
    moves = moves if moves is not None else {}
    for a in acts:                                   # sessions done ahead of their day, remembered from an earlier run
        mv = moves.get(f"{a['date']}|{a['sport']}")
        if mv and not a.get("followed"):
            a["followed"], a["match"], a["moved_from"], a["done_early"] = mv["title"], 1.0, mv["for"], True
            if mv.get("hard"):
                a["plan_hard"] = True
    missed: list[tuple[dt.date, dict]] = []          # planned sessions nothing matched on their own day
    ahead = max(days) + dt.timedelta(days=1) if days else None     # tomorrow's session, in case you did it today
    for day in [*days, *([ahead] if ahead else [])]:
        entries = getattr(cal, "planned", cal.plan)(day) or (cal.plan(day, draft=True) if day == ahead else [])
        if not entries:
            continue
        today_acts = [a for a in acts if a["date"] == day.isoformat() and not a.get("followed")]
        moved_here = [a["followed"] for a in acts if a["date"] == day.isoformat() and a.get("moved_from")]
        for e in entries:
            plan = e["session"]
            if plan["title"] in moved_here:              # already put on the day you did it (moves.sync)
                moved_here.remove(plan["title"])
                continue
            best = max(((similarity(plan, a), i) for i, a in enumerate(today_acts)), default=(0, -1))
            if best[1] >= 0 and best[0] > 0 and not today_acts[best[1]].get("plan_score"):
                # Keep a partial score tied to its session on multi-workout days.
                today_acts[best[1]]["plan_score"] = best[0]
                today_acts[best[1]]["plan_title"] = plan["title"]
            if best[0] >= threshold:
                a = today_acts.pop(best[1])
                a["followed"], a["match"] = plan["title"], best[0]
                if plan.get("intensity") == "hard":
                    a["plan_hard"] = True
                n += 1
            else:
                missed.append((day, e))
    # Done a day late: what was planned yesterday and not done then counts when you do it today
    # (your own plan for today comes first, so only activities left over are used).
    for day, e in sorted(missed, key=lambda m: m[0]):
        plan = e["session"]
        later = [a for a in acts if a["date"] == (day + dt.timedelta(days=1)).isoformat() and not a.get("followed")]
        best = max(((similarity(plan, a), i) for i, a in enumerate(later)), default=(0, -1))
        if best[1] >= 0 and best[0] >= threshold:
            a = later[best[1]]
            a["followed"], a["match"] = plan["title"], best[0]
            # a session you skipped stays planned on its own day (your note took it out); any other moves to today
            a["late_for" if e.get("skipped") else "moved_from"] = day.isoformat()
            if plan.get("intensity") == "hard":
                a["plan_hard"] = True
            n += 1
        else:                                          # done a day EARLY: yesterday's activity is tomorrow's planned one
            # …only while it's a draft: a plan already made or checked took the day before into account
            made = (e.get("meta") or {}).get("at") or (e.get("meta") or {}).get("eve")
            earlier = [] if made else [
                a for a in acts if a["date"] == (day - dt.timedelta(days=1)).isoformat() and not a.get("followed")]
            best = max(((similarity(plan, a), i) for i, a in enumerate(earlier)), default=(0, -1))
            if best[1] >= 0 and best[0] >= threshold:
                a = earlier[best[1]]
                a["followed"], a["match"], a["moved_from"], a["done_early"] = plan["title"], best[0], day.isoformat(), True
                if plan.get("intensity") == "hard":
                    a["plan_hard"] = True
                # the planned workout leaves the calendar when the plan is redone, so remember the move
                moves[f"{a['date']}|{a['sport']}"] = {"title": plan["title"], "for": day.isoformat(),
                                                      "hard": plan.get("intensity") == "hard"}
                n += 1
    return n
