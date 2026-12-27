"""The numbers behind the dashboard's Today, Goals, Body, Trends and Gear tabs.

Everything is computed here from Garmin, Strava and Withings data (no AI). Daily recovery figures are kept in
`data/coach_log/health.json`, filled a few weeks per run until the history is complete.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import logging
from pathlib import Path

from . import body as B
from . import garmin_api as G
from . import load as L
from . import strava as S
from . import thresholds as TH
from . import withings as WI

log = logging.getLogger(__name__)
HEALTH = "data/coach_log/health.json"
HISTORY_DAYS, BACKFILL_PER_RUN, ACT_WEEKS = 120, 30, 40
TRAINING = "data/coach_log/history.json"      # one small row per training day, back to YEARS ago
YEARS, CHUNK_WEEKS, CHUNKS_PER_RUN = 10, 26, 2


# ── recovery history ─────────────────────────────────────────────────────────
def _read_json(p: Path) -> dict:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _day_health(api, d: dt.date) -> dict | None:
    """One day's recovery figures; None if Garmin didn't answer (try again another run)."""
    ds = d.isoformat()
    stats = G._safe(api.get_stats, ds)
    if stats is None:
        return None
    sleep = (G._safe(api.get_sleep_data, ds, default={}) or {}).get("dailySleepDTO") or {}
    hrv = (G._safe(api.get_hrv_data, ds, default={}) or {}).get("hrvSummary") or {}
    tr = G._safe(api.get_training_readiness, ds, default=[]) or []
    tr = [tr] if isinstance(tr, dict) else tr
    tr = sorted((t for t in tr if isinstance(t, dict) and t.get("score") is not None), key=G._readiness_ts)
    secs = sleep.get("sleepTimeSeconds")
    base = hrv.get("baseline") or {}
    row = {
        "sleep_h": round(secs / 3600, 1) if secs else None,
        "sleep_score": G.find_key(sleep.get("sleepScores") or {}, "value"),
        "hrv": hrv.get("lastNightAvg"),
        "hrv_low": base.get("balancedLow"),
        "hrv_high": base.get("balancedUpper"),
        "rhr": stats.get("restingHeartRate"),
        "stress": stats.get("averageStressLevel"),
        "battery": stats.get("bodyBatteryHighestValue"),
        "readiness": tr[0]["score"] if tr else None,
    }
    return {k: v for k, v in row.items() if isinstance(v, (int, float)) and v >= 0}


def health_history(api, root: Path, today: dt.date, limit: int = BACKFILL_PER_RUN) -> dict[str, dict]:
    p = Path(root) / HEALTH
    rows = _read_json(p)
    before = json.dumps(rows, sort_keys=True)
    wanted = [today, today - dt.timedelta(days=1)]
    older = [today - dt.timedelta(days=n) for n in range(2, HISTORY_DAYS)]
    wanted += [d for d in older if d.isoformat() not in rows][:limit]
    for d in wanted:
        row = _day_health(api, d)
        if row is not None:
            old = rows.get(d.isoformat()) or {}
            rows[d.isoformat()] = {**old, **row}
    pred = G.fetch_race_predictions(api)
    if pred:
        rows.setdefault(today.isoformat(), {})["pred"] = pred
    if json.dumps(rows, sort_keys=True) != before:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rows, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
    return rows


def prediction_history(api, start: dt.date, end: dt.date, strict: bool = False, kind: str = "daily") -> dict[str, dict]:
    """Garmin's daily race predictions between two dates (at most a year apart). strict: errors are raised."""
    fn = getattr(api, "get_race_predictions", None)
    if fn is None:
        return {}
    raw = fn(start.isoformat(), end.isoformat(), kind) if strict else G._safe(fn, start.isoformat(), end.isoformat(), kind)
    out = {}
    for e in raw if isinstance(raw, list) else []:
        day = str(e.get("calendarDate") or e.get("fromCalendarDate") or e.get("month") or e.get("startDate") or "")[:10] \
            if isinstance(e, dict) else ""
        if len(day) == 7:                              # a month: its first day
            day += "-01"
        p = {k: float(e[key]) for k, key in (("5k", "time5K"), ("10k", "time10K"), ("hm", "timeHalfMarathon"),
                                              ("marathon", "timeMarathon")) if isinstance(e.get(key), (int, float)) and e[key] > 0}
        if len(day) == 10 and p:
            out[day] = p
    return out


# ── training history (for the Trends ranges up to 5 years) ─────────────────
def day_rows(acts: list[dict], cfg: dict) -> dict[str, dict]:
    """Per training day: run km (r), longest run (l), ride minutes (b), swim metres (s), strength sessions (t),
    training stress (x), easy-run efficiency (e: [sum, n]) and VO2 max (v)."""
    out: dict[str, dict] = {}
    for a in acts:
        row = out.setdefault(a["date"], {})
        sport, km = a["sport"], a.get("distance_km") or 0
        if sport == "run":
            row["r"] = round(row.get("r", 0) + km, 2)
            row["l"] = max(row.get("l", 0), round(km, 2))
            if a.get("vo2max"):
                row["v"] = max(row.get("v", 0), a["vo2max"])
            if a.get("avg_hr") and (a.get("aerobic_te") or 9) < 3.5 and km >= 3 and a.get("duration_min"):
                e = row.setdefault("e", [0, 0])
                e[0], e[1] = round(e[0] + km * 1000 / a["duration_min"] / a["avg_hr"], 4), e[1] + 1
        elif sport == "bike":
            row["b"] = round(row.get("b", 0) + (a.get("duration_min") or 0))
        elif sport == "swim" and _real_swim(a):
            row["s"] = round(row.get("s", 0) + _swim_m(a))
        elif sport == "strength":
            row["t"] = row.get("t", 0) + 1
        st = L.stress(a, cfg)
        if st:
            row["x"] = round(row.get("x", 0) + st, 1)
    return {d: r for d, r in out.items() if r}


def training_history(api, cfg: dict, root: Path, today: dt.date, recent: list[dict], start: dt.date) -> dict[str, dict]:
    """The recent weeks are rebuilt on every run; older ones are filled in half a year at a time, back to YEARS ago."""
    p = Path(root) / TRAINING
    h = _read_json(p)
    days = {d: r for d, r in (h.get("days") or {}).items() if not start.isoformat() <= d <= today.isoformat()}
    days.update(day_rows(recent, cfg))
    covered = min(dt.date.fromisoformat(h["from"]) if h.get("from") else start, start)
    target = today - dt.timedelta(days=365 * YEARS)
    for _ in range(CHUNKS_PER_RUN):
        if covered <= target:
            break
        lo, hi = max(target, covered - dt.timedelta(weeks=CHUNK_WEEKS)), covered - dt.timedelta(days=1)
        try:
            raw = api.get_activities_by_date(lo.isoformat(), hi.isoformat()) or []
        except Exception as e:  # noqa: BLE001 — try again next run
            log.warning("Couldn't read older activities: %s", e)
            break
        acts = [G.normalize_activity(a) for a in raw]
        acts = S.merge(acts, S.fetch(lo, hi))[0]
        days.update(day_rows(acts, cfg))
        covered = lo
    out = {**h, "from": covered.isoformat(), "days": dict(sorted(days.items()))}
    if out != h:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(out, separators=(",", ":")) + "\n", encoding="utf-8")
    return out["days"]


def prediction_backfill(api, root: Path, today: dt.date, health: dict) -> dict[str, dict]:
    """Garmin's past race predictions, a year per call, back to YEARS ago (kept in the history file)."""
    p = Path(root) / TRAINING
    h = _read_json(p)
    pred = dict(h.get("pred") or {})
    first = min([d for d, r in health.items() if r.get("pred")] or [today.isoformat()])
    if h.get("pred_v") != 3:                         # the first version only asked for daily values: start again
        h.pop("pred_from", None)
    cur = dt.date.fromisoformat(h.get("pred_from") or first)
    target = today - dt.timedelta(days=365 * YEARS)
    for _ in range(CHUNKS_PER_RUN):
        if cur <= target:
            break
        lo = max(target, cur - dt.timedelta(days=180))
        try:
            got = (prediction_history(api, lo, cur - dt.timedelta(days=1), strict=True)
                   or prediction_history(api, lo, cur - dt.timedelta(days=1), strict=True, kind="monthly"))
            if not got:                              # Garmin keeps only about half a year of predictions: stop here
                log.info("No race predictions before %s", cur)
                cur = target
                break
        except Exception as e:  # noqa: BLE001 — try again next run
            log.warning("Couldn't read Garmin's older race predictions: %s", e)
            break
        pred.update({d: {k: round(v) for k, v in x.items()} for d, x in got.items()})
        cur = lo
    if pred != (h.get("pred") or {}) or h.get("pred_from") != cur.isoformat() or h.get("pred_v") != 3:
        h["pred"], h["pred_from"], h["pred_v"] = dict(sorted(pred.items())), cur.isoformat(), 3
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(h, separators=(",", ":")) + "\n", encoding="utf-8")
    return pred


def fitness_series(days: dict[str, dict], today: dt.date) -> list[tuple[str, float, float]]:
    """Fitness (42-day) and fatigue (7-day) from each day's stress, over the whole history."""
    import math
    if not days:
        return []
    kc, ka = 1 - math.exp(-1 / L.CTL_DAYS), 1 - math.exp(-1 / L.ATL_DAYS)
    day, ctl, atl, out = dt.date.fromisoformat(min(days)), 0.0, 0.0, []
    while day <= today:
        v = (days.get(day.isoformat()) or {}).get("x", 0.0)
        ctl, atl = ctl + (v - ctl) * kc, atl + (v - atl) * ka
        out.append((day.isoformat(), round(ctl, 1), round(atl, 1)))
        day += dt.timedelta(days=1)
    return out[L.CTL_DAYS:] if len(out) > 2 * L.CTL_DAYS else out      # the first weeks only warm the averages up


# ── Garmin's own records and the coach's latest reviews ─────────────────────
PR_TYPES = {3: "5 km", 4: "10 km", 5: "Half marathon", 6: "Marathon"}     # running record typeIds (time in seconds)


def records(api) -> list[dict]:
    raw = G._safe(getattr(api, "get_personal_record", lambda: []), default=[]) or []
    out = []
    for r in raw if isinstance(raw, list) else []:
        label = PR_TYPES.get(r.get("typeId")) if isinstance(r, dict) else None
        if label and isinstance(r.get("value"), (int, float)) and r["value"] > 0 \
                and (r.get("activityType") or "running").startswith("running"):
            when = str(r.get("actStartDateTimeLocalFormatted") or r.get("prStartTimeGmtFormatted") or "")[:10]
            out.append({"label": f"Best {label} (Garmin record)", "value": clock(r["value"]), "date": when, "type": r["typeId"]})
    return sorted(out, key=lambda x: x["type"])


def coach_view(root: Path) -> dict:
    """The coach's latest block review and weekly review (written by the AI coach, saved in data/coach_log)."""
    out = {}
    for key, pattern in (("block", "block-*.json"), ("week", "review-*.json")):
        files = sorted((Path(root) / "data/coach_log").glob(pattern))
        if files:
            out[key] = _read_json(files[-1])
            out[key]["file_date"] = files[-1].stem.split("-", 1)[1]
    return out


# ── training numbers ─────────────────────────────────────────────────────────
def _d(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def _between(acts: list[dict], start: dt.date, end: dt.date, sport: str | None = None) -> list[dict]:
    return [a for a in acts if start <= _d(a["date"]) < end and (sport is None or a["sport"] == sport)]


def _swim_m(a: dict) -> float:
    return a.get("swum_m") or (a.get("distance_km") or 0) * 1000


def _real_swim(a: dict) -> bool:
    """Leaves out swims with an unrealistic pace (faster than 1:15 /100 m over the whole swim, rest included):
    usually another activity recorded as a swim, like a paddleboard session."""
    m = _swim_m(a)
    return m > 0 and (a.get("duration_min") or 0) * 60 / (m / 100) >= 75


EASY_LABELS = {"RECOVERY", "AEROBIC_BASE"}
NO_LABEL = {None, "", "UNKNOWN", "NO_BENEFIT", "NONE"}


def easy_share(acts: list[dict], today: dt.date, days: int = 28) -> int | None:
    """% of run and ride time in sessions Garmin labels recovery or aerobic base (its own judgement of each session,
    so it doesn't depend on how the heart-rate zones are set). Sessions without a label (e.g. from Strava) are left out."""
    easy = total = 0.0
    for a in _between(acts, today - dt.timedelta(days=days), today + dt.timedelta(days=1)):
        label = (a.get("te_label") or "").upper() or None
        if a["sport"] in ("run", "bike") and label not in NO_LABEL:
            mins = a.get("duration_min") or 0
            total += mins
            easy += mins if label in EASY_LABELS else 0
    return round(100 * easy / total) if total >= 120 else None


def bricks(acts: list[dict], today: dt.date, days: int = 42) -> int:
    """Runs started within 45 minutes of finishing a ride."""
    n = 0
    recent = _between(acts, today - dt.timedelta(days=days), today + dt.timedelta(days=1))
    for run in (a for a in recent if a["sport"] == "run" and a.get("start")):
        for ride in (a for a in recent if a["sport"] == "bike" and a.get("start") and a["date"] == run["date"]):
            gap = (dt.datetime.fromisoformat(run["start"][:19]) - dt.datetime.fromisoformat(ride["start"][:19])
                   ).total_seconds() / 60 - (ride["duration_min"] or 0)
            if -5 <= gap <= 45:
                n += 1
                break
    return n


def efficiency(acts: list[dict]) -> list[tuple[str, float]]:
    """Metres per heartbeat on easy runs, by week: going up means fitter at the same effort."""
    by_week: dict[str, list[float]] = {}
    for a in acts:
        if a["sport"] == "run" and a.get("avg_hr") and (a.get("aerobic_te") or 9) < 3.5 \
                and (a.get("distance_km") or 0) >= 3 and a.get("duration_min"):
            d = _d(a["date"])
            key = (d - dt.timedelta(days=d.weekday())).isoformat()
            by_week.setdefault(key, []).append(a["distance_km"] * 1000 / a["duration_min"] / a["avg_hr"])
    return [(k, round(sum(v) / len(v), 3)) for k, v in sorted(by_week.items())]


def bests(acts: list[dict], skip_avg: bool = False) -> list[dict]:
    out = []

    def add(label, items, key, fmt, pick=max):
        if items:
            a = pick(items, key=key)
            out.append({"label": label, "value": fmt(a), "date": a["date"]})

    runs = [a for a in acts if a["sport"] == "run" and a.get("duration_min") and a.get("distance_km")]
    add("Longest run", runs, lambda a: a["distance_km"], lambda a: f"{a['distance_km']:g} km")
    for km in (() if skip_avg else (5, 10)):
        add(f"Fastest run of {km} km or more (average)", [a for a in runs if a["distance_km"] >= km],
            lambda a: a["duration_min"] / a["distance_km"],
            lambda a: f"{clock(a['duration_min'] / a['distance_km'] * 60)} /km", min)
    rides = [a for a in acts if a["sport"] == "bike" and a.get("duration_min")]
    add("Longest ride", rides, lambda a: a["duration_min"], lambda a: f"{clock(a['duration_min'] * 60)} h:min:s")
    add("Best average power (20 min or more)", [a for a in rides if a.get("power_w") and a["duration_min"] >= 20],
        lambda a: a["power_w"], lambda a: f"{a['power_w']:.0f} W")
    swims = [a for a in acts if a["sport"] == "swim" and _real_swim(a)]
    add("Longest swim", swims, _swim_m, lambda a: f"{_swim_m(a):.0f} m")
    return out


def clock(seconds: float) -> str:
    s = int(round(seconds))
    h, m, s = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _parse_time(text) -> float | None:
    try:
        sec = 0.0
        for part in str(text).split(":"):
            sec = sec * 60 + float(part)
        return sec or None
    except ValueError:
        return None


# ── goals ────────────────────────────────────────────────────────────────────
def signal(label: str, value: float | None, shown: str, ok: float, building: float, reference: str, tip: str) -> dict:
    state = "unknown" if value is None else "ok" if value >= ok else "building" if value >= building else "gap"
    return {"label": label, "value": shown, "num": value, "state": state, "reference": reference, "tip": tip}


def goals(cfg: dict, acts: list[dict], today: dt.date, pred: dict | None, weight: float | None) -> list[dict]:
    """For each A race ahead: the few signals that say how preparation is going."""
    end = today + dt.timedelta(days=1)
    d28, d42 = today - dt.timedelta(days=27), today - dt.timedelta(days=41)
    r28 = _between(acts, d28, end)
    run_week = sum(a["distance_km"] or 0 for a in r28 if a["sport"] == "run") / 4
    longest = max((a["distance_km"] or 0 for a in _between(acts, d42, end, "run")), default=0)
    runs_week = sum(1 for a in r28 if a["sport"] == "run") / 4
    easy = easy_share(acts, today)
    out = []
    for race in sorted(cfg.get("races") or [], key=lambda r: str(r["date"])):
        day = _d(str(race["date"]))
        kind = race.get("kind", "")
        if day < today or race.get("priority", "A") != "A":
            continue
        g = {"name": race.get("name") or kind, "date": day.isoformat(), "days": (day - today).days,
             "goal": race.get("goal_time"), "predicted": None, "signals": []}
        s = g["signals"]
        if kind == "half":
            if pred and pred.get("hm"):
                g["predicted"] = clock(pred["hm"])
                want = _parse_time(race.get("goal_time"))
                if want:
                    g["gap_s"] = round(pred["hm"] - want)
            s.append(signal("Running per week (4-week average)", run_week, f"{run_week:.1f} km", 32, 20,
                            "over 32 km/week went with faster half marathons",
                            "Build weekly volume gradually, following the plan."))
            s.append(signal("Longest run (last 6 weeks)", longest, f"{longest:g} km", 18, 12,
                            "aim for 18-21 km some weeks before the race",
                            "Grow the Sunday long run step by step."))
            s.append(signal("Runs per week", runs_week, f"{runs_week:.1f}", 2.75, 2,
                            "3 a week, as planned", "Consistency matters more than any single session."))
        elif kind.startswith("tri"):
            swims = sum(1 for a in r28 if a["sport"] == "swim") / 4
            swim_long = max((_swim_m(a) for a in _between(acts, d42, end, "swim") if _real_swim(a)), default=0)
            bike_h = sum(a["duration_min"] or 0 for a in r28 if a["sport"] == "bike") / 60 / 4
            swim_target = {"tri_sprint": 750, "tri_olympic": 1500}.get(kind, 1500)
            s.append(signal("Swims per week (4-week average)", swims, f"{swims:.1f}", 1.5, 0.75,
                            "rule of thumb: 2 a week in the triathlon block",
                            "Start regular swimming before the triathlon block."))
            s.append(signal("Longest swim (last 6 weeks)", swim_long, f"{swim_long:.0f} m", swim_target * 1.3,
                            swim_target * 0.7, f"comfortably beyond the {swim_target} m race swim",
                            "Lengthen one swim a week."))
            s.append(signal("Cycling per week (4-week average)", bike_h, f"{bike_h:.1f} h", 2.5, 1.5,
                            "rule of thumb: 2.5 h or more for a sprint", "Keep two rides a week."))
            s.append(signal("Running per week (4-week average)", run_week, f"{run_week:.1f} km", 18, 12,
                            "rule of thumb: about 20 km for a sprint", "Keep the three runs."))
            b = bricks(acts, today)
            s.append(signal("Bike-to-run sessions (last 6 weeks)", b, str(b), 2, 1,
                            "rule of thumb: a few in the last 8-10 weeks",
                            "Add a short run straight after a ride."))
            if race.get("last_result"):
                g["tri"] = race["last_result"]          # filled in by tri_estimate() in collect()
        if easy is not None:
            s.append(signal("Easy sessions (share of run and ride time, 4 weeks)", easy, f"{easy}%", 70, 55,
                            "Garmin's label for each session (recovery or aerobic base); about 80% easy is the usual "
                            "advice, less in a build with a race", "Keep easy days really easy."))
        out.append(g)
    return out


# ── triathlon: today's estimate from last year's result ─────────────────────
LEGS = {"tri_sprint": (750, 20, 5), "tri_olympic": (1500, 40, 10)}
WINDOW = 56                                            # days of training compared (8 weeks)


def _median(xs: list[float]) -> float | None:
    xs = sorted(xs)
    return (xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2) if xs else None


RIEGEL = 1.06                                          # time grows with distance^1.06 (Riegel)


def swim_form(acts: list[dict], end: dt.date) -> dict:
    """Swims in the WINDOW days up to `end`: median training pace (s/100 m, swims of 400 m+), count and last swim."""
    win = [a for a in _between(acts, end - dt.timedelta(days=WINDOW - 1), end + dt.timedelta(days=1), "swim")
           if _real_swim(a)]
    paces = [a["duration_min"] * 60 / (_swim_m(a) / 100) for a in win if _swim_m(a) >= 400 and a.get("duration_min")]
    every = [a["date"] for a in acts if a["sport"] == "swim" and _real_swim(a) and a["date"] <= end.isoformat()]
    return {"pace": _median(paces) if len(paces) >= 2 else None, "per_week": len(win) / (WINDOW / 7),
            "last": max(every) if every else None}


def bike_form(acts: list[dict], end: dt.date, configured: float | None = None) -> dict:
    """FTP on that day (thresholds.ftp: best 20 or 60 minutes, fading with time) and hours a week over the WINDOW days
    up to it. The average of a whole ride says little: a hilly 3-hour ride with an FTP test in it averages less than a
    short indoor one."""
    from .thresholds import ftp
    rides = _between(acts, end - dt.timedelta(days=WINDOW - 1), end + dt.timedelta(days=1), "bike")
    f = ftp(acts, end, configured)
    return {"ftp": f["value"] if f else None, "basis": f["basis"] if f else "",
            "hours": sum(a.get("duration_min") or 0 for a in rides) / 60 / (WINDOW / 7)}


OFF_BIKE = 1.04                                        # running after the bike: ~4 % slower than fresh (rule of thumb)
RACE_WORDS = re.compile(r"\brace\b(?! ?pace)|lauf\b|\bcarrera|marathon|\b(10|5) ?km?\b|parkrun|wettkampf", re.I)  # "lauf\b": Silvesterlauf


def best_run(acts: list[dict], end: dt.date, days: int = 84) -> dict | None:
    """The best real run effort (3 km+) of the `days` up to `end`, as its 5 km equivalent (Riegel): a race
    (Garmin/Strava event type, or a race-like name) or a hard session (Garmin training effect 4+).
    Easy runs aren't efforts, so they don't count."""
    best = None
    for a in _between(acts, end - dt.timedelta(days=days - 1), end + dt.timedelta(days=1), "run"):
        km, mins = a.get("distance_km") or 0, a.get("duration_min") or 0
        hard = (a.get("race") or RACE_WORDS.search(a.get("name") or "") or (a.get("aerobic_te") or 0) >= 4.0
                or (a.get("anaerobic_te") or 0) >= 2.5)
        if km >= 3 and mins and hard:
            eq = mins * 60 * (5 / km) ** RIEGEL
            if best is None or eq < best["eq5k"]:
                best = {"eq5k": eq, "km": km, "time": mins * 60, "date": a["date"], "name": a.get("name") or "run"}
    return best


def tri_estimate(last: dict, kind: str, acts_now: list[dict], acts_then: list[dict], today: dt.date,
                 pred_now: dict | None, pred_then: dict | None, ftp_w: float | None = None) -> dict:
    """Each leg of last year's race, scaled by how that sport's form changed since then (if the race were today):
    - run: best race or hard run of the last 12 weeks as a fresh 5 km (Riegel), +4 % for running off the bike
      (Garmin's 5 km prediction only when there's no such effort);
    - bike: FTP now against FTP on that day, speed ~ power^(1/3) on the flat, plus up to 3 % for riding fewer hours a
      week than before that race (rule of thumb, like the swim's);
    - swim: training pace (allowed to count for at most 3 % faster: pool sets are a weak race predictor), plus a
      penalty for weeks without swimming and for swimming less often than before last year's race (rule of thumb)."""
    then = dt.date.fromisoformat(str(last["date"]))
    before = then - dt.timedelta(days=1)
    swim_m, bike_km, run_km = LEGS.get(kind, LEGS["tri_sprint"])
    out = {"date": then.isoformat(), "legs": []}

    def leg(name, last_s, ratio, basis, pace):
        est = last_s * ratio if ratio else last_s
        out["legs"].append({"leg": name, "last": last_s, "est": round(est), "known": ratio is not None,
                            "basis": basis, "pace_last": pace(last_s), "pace_est": pace(est)})

    # swim
    sn, st = swim_form(acts_now, today), swim_form(acts_then, before)
    if sn["last"] or sn["pace"]:
        pace_ratio = min(max(sn["pace"] / st["pace"], 0.97), 1.10) if sn["pace"] and st["pace"] else 1.0
        weeks_off = (today - dt.date.fromisoformat(sn["last"])).days / 7 if sn["last"] else 8
        off = min(0.10, 0.02 * max(0.0, weeks_off - 1))
        less = 0.04 * (1 - min(1.0, sn["per_week"] / st["per_week"])) if st["per_week"] else 0.0
        bits = [f"training pace {clock(sn['pace'])} vs {clock(st['pace'])} /100 m" if sn["pace"] and st["pace"] else
                "too few recent swims to compare pace",
                f"{weeks_off:.0f} weeks since the last swim (+{off:.0%})" if off else "",
                f"{sn['per_week']:.1f} swims a week vs {st['per_week']:.1f} then (+{less:.0%})" if less >= 0.005 else ""]
        leg("Swim", _parse_time(last["swim"]), pace_ratio * (1 + off + less), "; ".join(b for b in bits if b),
            lambda s: f"{clock(s / (swim_m / 100))} /100 m")
    else:
        leg("Swim", _parse_time(last["swim"]), None, "no swims recorded: last year's time kept",
            lambda s: f"{clock(s / (swim_m / 100))} /100 m")
    # bike
    bn, bt = bike_form(acts_now, today, ftp_w), bike_form(acts_then, before, ftp_w)
    ratio, basis = None, "no ride power to compare: last year's time kept"
    if bn["ftp"] and bt["ftp"]:
        less = 0.03 * (1 - min(1.0, bn["hours"] / bt["hours"])) if bt["hours"] else 0.0
        ratio = (bt["ftp"] / bn["ftp"]) ** (1 / 3) * (1 + less)
        basis = f"FTP about {bn['ftp']} W now vs {bt['ftp']} W then" + (
            f"; {bn['hours']:.1f} h a week on the bike vs {bt['hours']:.1f} h then (+{less:.0%})" if less >= 0.005 else "")
    leg("Bike", _parse_time(last["bike"]), ratio, basis, lambda s: f"{bike_km / (s / 3600):.1f} km/h")
    # run: today's 5 km form from a real effort, plus the cost of running off the bike
    en = best_run(acts_now, today)
    rn = (pred_now or {}).get("5k")
    last_run = _parse_time(last["run"])
    if en:
        target = en["eq5k"] * (run_km / 5) ** RIEGEL * OFF_BIKE
        ratio = target / last_run
        basis = (f"best effort of the last 12 weeks: {en['name']} {en['km']:.1f} km in {clock(en['time'])} "
                 f"({_day_short(en['date'])}) ≈ {clock(en['eq5k'])} for 5 km fresh, +4 % off the bike")
    elif rn:
        ratio = rn * (run_km / 5) ** RIEGEL * OFF_BIKE / last_run
        basis = f"no race or hard run in 12 weeks: Garmin's 5 km prediction {clock(rn)} (optimistic), +4 % off the bike"
    else:
        ratio, basis = None, "no hard run or prediction: last year's time kept"
    leg("Run", _parse_time(last["run"]), ratio, basis, lambda s: f"{clock(s / run_km)} /km")
    total_last = _parse_time(last["total"])
    trans = max(0.0, total_last - sum(x["last"] for x in out["legs"]))
    out["legs"].append({"leg": "Transitions", "last": round(trans), "est": round(trans), "known": True,
                        "basis": "kept as last year", "pace_last": "", "pace_est": ""})
    out["total_last"], out["total_est"] = round(total_last), round(sum(x["est"] for x in out["legs"]))
    return out


def _day_short(iso: str) -> str:
    return dt.date.fromisoformat(iso).strftime("%d %b %Y").lstrip("0")


# ── week on week ─────────────────────────────────────────────────────────────
WEEK = 7


def _at(points: list[tuple[str, float]], day: dt.date) -> float | None:
    """The latest value on or before `day` (within 10 days)."""
    vals = [(d, v) for d, v in points if v is not None and d <= day.isoformat()
            and d >= (day - dt.timedelta(days=10)).isoformat()]
    return vals[-1][1] if vals else None


def _avg(points: list[tuple[str, float]], end: dt.date, days: int = WEEK) -> float | None:
    lo = (end - dt.timedelta(days=days - 1)).isoformat()
    vals = [v for d, v in points if lo <= d <= end.isoformat() and v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def change(label: str, now, before, better: str | None, kind: str = "num", unit: str = "", note: str = "") -> dict:
    """One week-on-week change. better: "up", "down" or None (neither is better, shown grey)."""
    return {"label": label, "now": now, "before": before, "better": better, "kind": kind, "unit": unit, "note": note}


def week_changes(acts: list[dict], health: dict, body: list[dict], fitness: list, vo2: list, preds: list,
                 eff: list, today: dt.date) -> list[dict]:
    ago = today - dt.timedelta(days=WEEK)
    end = today + dt.timedelta(days=1)

    def km(start, stop):
        return round(sum(a["distance_km"] or 0 for a in _between(acts, start, stop, "run")), 1)

    def longest(day):
        return max((a["distance_km"] or 0 for a in _between(acts, day - dt.timedelta(days=41), day + dt.timedelta(days=1), "run")),
                   default=0)

    def hs(key):
        return [(d, r.get(key)) for d, r in sorted(health.items())]

    ctl = [(d, c) for d, c, _ in fitness]
    hm = [(d, p["hm"]) for d, p in preds if p.get("hm")]
    k10 = [(d, p["10k"]) for d, p in preds if p.get("10k")]
    weight = [(r["date"], r.get("weight_kg")) for r in body]
    muscle = [(r["date"], r.get("muscle_kg")) for r in body]
    run_now, run_before = km(today - dt.timedelta(days=WEEK - 1), end), km(ago - dt.timedelta(days=WEEK - 1), ago + dt.timedelta(days=1))
    ramp = (run_now - run_before) / run_before if run_before else 0
    out = [
        change("Predicted half marathon", _at(hm, today), _at(hm, ago), "down", "time"),
        change("Predicted 10 km", _at(k10, today), _at(k10, ago), "down", "time"),
        change("VO2 max (running)", _at(vo2, today), _at(vo2, ago), "up"),
        change("Fitness (42-day load)", _at(ctl, today), _at(ctl, ago), "up"),
        # more running is good, but a jump of more than ~30 % in a week is a classic injury risk: shown amber
        change("Running, last 7 days", run_now, run_before, "up" if ramp <= 0.3 or run_before < 10 else "caution", unit=" km",
               note="big jump: build gradually" if ramp > 0.3 and run_before >= 10 else ""),
        change("Longest run (6 weeks)", longest(today), longest(ago), "up", unit=" km"),
        change("Aerobic efficiency", _at(eff, today), _at(eff, ago), "up", note="metres per heartbeat, easy runs"),
        change("HRV (7-day average)", _avg(hs("hrv"), today), _avg(hs("hrv"), ago), "up", unit=" ms", kind="int"),
        change("Resting heart rate (7-day avg)", _avg(hs("rhr"), today), _avg(hs("rhr"), ago), "down", unit=" bpm"),
        change("Sleep (7-day average)", _avg(hs("sleep_h"), today), _avg(hs("sleep_h"), ago), "up", unit=" h"),
        change("Weight (7-day average)", _avg(weight, today), _avg(weight, ago), None, unit=" kg"),
        change("Muscle mass (7-day average)", _avg(muscle, today), _avg(muscle, ago), "up", unit=" kg"),
    ]
    return [c for c in out if c["now"] is not None]


# ── everything together ──────────────────────────────────────────────────────
def collect(api, cfg: dict, today: dt.date, root: Path) -> dict:
    start = today - dt.timedelta(weeks=ACT_WEEKS)
    acts = G.fetch_activities(api, start, today)
    acts = S.merge(acts, S.fetch(start, today))[0]
    thresholds = TH.update(cfg, root, acts, today)
    cfg = TH.apply(cfg, root, today)
    health = health_history(api, root, today)
    if WI.configured():
        rows = B.read(root)
        old = rows and rows[0]["date"] <= (today - dt.timedelta(days=330)).isoformat()
        B.add(root, WI.fetch(today - dt.timedelta(days=60 if old else 365 * YEARS)))   # all of it once, then recent
        if (cfg.get("withings") or {}).get("to_garmin"):
            B.to_garmin(api, root, today)
    weighins = [r for r in B.read(root) if r["date"] <= today.isoformat()]
    weight = next((r["weight_kg"] for r in reversed(weighins) if r.get("weight_kg")), None)
    older = prediction_backfill(api, root, today, health)
    preds = sorted({**older, **{d: r["pred"] for d, r in health.items() if r.get("pred")}}.items())
    pred = preds[-1][1] if preds else None

    days = training_history(api, cfg, root, today, acts, start)
    fitness = fitness_series(days, today)

    effs = efficiency(acts)
    vo2 = sorted({a["date"]: a["vo2max"] for a in acts if a["sport"] == "run" and a.get("vo2max")}.items())
    ago = today - dt.timedelta(days=WEEK)
    pred_then = next((p for d, p in reversed(preds) if d <= ago.isoformat()), None)
    goals_now, goals_then = goals(cfg, acts, today, pred, weight), goals(cfg, acts, ago, pred_then, weight)
    for g in goals_now:                       # triathlon: today's estimate from last year's result
        race = next((r for r in cfg.get("races") or [] if (r.get("name") or r.get("kind")) == g["name"]), {})
        last = race.get("last_result")
        if last:
            try:
                d0 = dt.date.fromisoformat(str(last["date"]))
                lo = d0 - dt.timedelta(days=84)
                then_acts = S.merge(G.fetch_activities(api, lo, d0), S.fetch(lo, d0))[0]
                pred_at = prediction_history(api, d0 - dt.timedelta(days=10), d0)
                pred_race = pred_at[max(pred_at)] if pred_at else next(
                    (r["pred"] for dd, r in sorted(health.items(), reverse=True) if dd <= d0.isoformat() and r.get("pred")), None)
                g["tri"] = tri_estimate(last, race.get("kind", ""), acts, then_acts, today, pred, pred_race,
                                        (cfg.get("athlete") or {}).get("ftp_config_w")
                                        or (cfg.get("athlete") or {}).get("ftp_w"))
                for x in g["tri"]["legs"]:
                    print(f"Triathlon estimate · {x['leg']}: {clock(x['est'])} (last {clock(x['last'])}) · {x['basis']}")
            except Exception as e:  # noqa: BLE001 — a nicety
                log.warning("Couldn't estimate the triathlon: %s", e)
                g.pop("tri", None)
    for g in goals_now:                       # each signal's value a week ago, for its coloured change
        then = next((x for x in goals_then if x["name"] == g["name"]), None)
        if then:
            before = {s["label"]: s.get("num") for s in then["signals"]}
            for s in g["signals"]:
                s["before"] = before.get(s["label"])
            if pred and pred_then and pred.get("hm") and pred_then.get("hm"):
                g["predicted_change_s"] = round(pred["hm"] - pred_then["hm"])
    return {
        "today": today.isoformat(),
        "changes": week_changes(acts, health, weighins, fitness, vo2, preds, effs, today),
        "health": health,
        "body": weighins,
        "form": L.fitness(acts, today, cfg),
        "legs": L.leg_fatigue(acts, today, cfg),
        "fitness": fitness,
        "days": days,
        "goals": goals_now,
        "thresholds": dict(thresholds, ftp_used=(cfg.get("athlete") or {}).get("ftp_w")),
        "efficiency": effs,
        "vo2max": vo2,
        "predicted_hm": [(d, p["hm"]) for d, p in preds if p.get("hm")],
        "records": (recs := records(api)),
        "bests": bests(acts, skip_avg=bool(recs)),
        "coach": coach_view(root),
    }
