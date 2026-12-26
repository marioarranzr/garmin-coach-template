"""Garmin Connect access and normalization of the data the coach uses."""
from __future__ import annotations

import datetime as dt
import getpass
import json
import logging
import os
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

RUN_TYPES = {"running", "treadmill_running", "trail_running", "track_running",
             "street_running", "indoor_running", "virtual_run", "ultra_run"}
BIKE_TYPES = {"cycling", "road_biking", "indoor_cycling", "virtual_ride",
              "mountain_biking", "gravel_cycling", "e_bike_fitness", "cyclocross"}
SWIM_TYPES = {"lap_swimming", "open_water_swimming", "swimming"}


# ── helpers ─────────────────────────────────────────────────────────────────
def find_key(obj: Any, key: str) -> Any:
    """Recursively finds the first occurrence of `key` (Garmin often changes the
    shape of its responses, so we don't rely on exact paths)."""
    if isinstance(obj, dict):
        if key in obj and obj[key] is not None:
            return obj[key]
        for v in obj.values():
            r = find_key(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = find_key(v, key)
            if r is not None:
                return r
    return None


def _safe(fn, *args, default=None):
    try:
        return fn(*args)
    except Exception as e:  # noqa: BLE001
        log.warning("Garmin: %s%s failed: %s", getattr(fn, "__name__", fn), args, e)
        return default


MIN_RUN_KM = 3.0      # a "run" shorter than this (a jog to the track, a few strides) isn't a run session


def real_sport(sport: str, distance_km: float) -> str:
    return "other" if sport == "run" and distance_km < MIN_RUN_KM else sport


def sport_of(type_key: str) -> str:
    if type_key in RUN_TYPES or "run" in type_key:
        return "run"
    if type_key in BIKE_TYPES or "cycl" in type_key or "bik" in type_key:
        return "bike"
    if type_key in SWIM_TYPES or "swim" in type_key:
        return "swim"
    if "strength" in type_key or type_key in ("hiit", "indoor_cardio"):
        return "strength"
    return "other"


# ── encrypted tokens (for GitHub Actions) ───────────────────────────────────
TOKENS_ENC = Path(__file__).resolve().parent.parent / "data" / "garmin_tokens.enc"
KEY_ENV = "GARMIN_TOKENS_KEY"


def _fernet(key: str):
    from cryptography.fernet import Fernet
    return Fernet(key.strip().encode())


def cloud_mode() -> bool:
    return bool(os.environ.get(KEY_ENV))


def save_cloud_tokens(api) -> None:
    """Saves the (refreshed) tokens encrypted with the key from the GitHub secret."""
    key = os.environ.get(KEY_ENV)
    if not key:
        return
    TOKENS_ENC.parent.mkdir(parents=True, exist_ok=True)
    TOKENS_ENC.write_bytes(_fernet(key).encrypt(api.client.dumps().encode()))


def export_tokens(tokenstore: str) -> str:
    """Encrypts the tokens from the local login and returns the key for GitHub."""
    from cryptography.fernet import Fernet

    api = connect(tokenstore)  # same checks and messages as a normal run
    key = Fernet.generate_key().decode()
    TOKENS_ENC.parent.mkdir(parents=True, exist_ok=True)
    TOKENS_ENC.write_bytes(_fernet(key).encrypt(api.client.dumps().encode()))
    return key


# ── login ───────────────────────────────────────────────────────────────────
def connect(tokenstore: str, interactive: bool = False):
    from garminconnect import Garmin

    if cloud_mode() and not interactive:
        if not TOKENS_ENC.exists():
            raise SystemExit("data/garmin_tokens.enc is missing: run 'python -m coach export-tokens' on your computer.")
        tokens = _fernet(os.environ[KEY_ENV]).decrypt(TOKENS_ENC.read_bytes()).decode()
        api = Garmin()
        api.login(tokens)
        return api

    path = str(Path(tokenstore).expanduser())
    token_file = Path(path) / "garmin_tokens.json"
    if not interactive:
        if not token_file.exists():
            raise SystemExit(
                f"No saved Garmin session ({token_file} not found).\n"
                "Run 'python -m coach login' first and complete it (email, password, MFA code)."
            )
        api = Garmin()
        try:
            api.login(path)  # uses the saved tokens
        except Exception as e:  # noqa: BLE001
            raise SystemExit(
                f"The saved Garmin session could not be used ({e}).\n"
                "Run 'python -m coach login' again."
            ) from None
        return api

    email = input("Garmin Connect email: ").strip()
    password = getpass.getpass("Password (not stored, nothing shows while typing): ")
    api = Garmin(email, password, prompt_mfa=lambda: input("MFA code: ").strip())
    Path(path).mkdir(parents=True, exist_ok=True)
    api.login(path)
    try:
        api.client.dump(path)
    except Exception:  # noqa: BLE001
        pass
    if not _session_reusable(path):
        raise SystemExit(
            "Logged in, but Garmin didn't return a session that can be saved and reused, "
            "so the daily run wouldn't work.\nUpdate the library and try again: "
            "pip install -U garminconnect"
        )
    return api


def _session_reusable(path: str) -> bool:
    """Checks the saved session file holds reusable tokens (never the password)."""
    import json
    f = Path(path) / "garmin_tokens.json"
    try:
        data = json.loads(f.read_text())
        return bool(data.get("di_token") or data.get("di_refresh_token"))
    except Exception:  # noqa: BLE001
        return False


# ── data ────────────────────────────────────────────────────────────────────
def normalize_activity(a: dict) -> dict:
    start = a.get("startTimeLocal") or a.get("startTimeGMT") or ""
    type_key = (a.get("activityType") or {}).get("typeKey", "")
    return {
        "id": a.get("activityId"),
        "name": a.get("activityName"),
        "date": start[:10],
        "start": str(start).replace(" ", "T")[:19],
        "type": type_key,
        "sport": real_sport(sport_of(type_key), (a.get("distance") or 0) / 1000),
        "distance_km": round((a.get("distance") or 0) / 1000, 2),
        "duration_min": round((a.get("duration") or 0) / 60, 1),
        "avg_hr": a.get("averageHR"),
        "aerobic_te": a.get("aerobicTrainingEffect"),
        "anaerobic_te": a.get("anaerobicTrainingEffect"),
        "load": a.get("activityTrainingLoad"),
        "pool_length_m": _pool_length_m(a),
        # for the dashboard only (the coach's load model doesn't read these)
        "power_w": a.get("avgPower"),
        # best 20 and 60 minutes of a ride, and time actually swimming (for thresholds.py)
        "power_20min": a.get("max20MinPower") or a.get("maxAvgPower_1200"),
        "power_60min": a.get("maxAvgPower_3600"),
        "moving_min": round(a["movingDuration"] / 60, 2) if a.get("movingDuration") else None,
        "vo2max": a.get("vO2MaxValue"),
        "race": ((a.get("eventType") or {}).get("typeKey") or "").lower() == "race",
        "te_label": a.get("trainingEffectLabel"),
        "zones": ([a.get(f"hrTimeInZone_{i}") or 0 for i in range(1, 6)]
                  if any(a.get(f"hrTimeInZone_{i}") for i in range(1, 6)) else None),
        "short_run": sport_of(type_key) == "run" and (a.get("distance") or 0) / 1000 < MIN_RUN_KM,
    }


def _pool_length_m(a: dict) -> float | None:
    """Pool length of a pool swim in metres (Garmin stores it in cm or yard-hundredths)."""
    length = a.get("poolLength")
    if not length:
        return None
    unit = a.get("unitOfPoolLength") or {}
    value = length / (unit.get("factor") or 100.0)
    if "yard" in (unit.get("unitKey") or ""):
        value *= 0.9144
    return round(value, 1)


def fetch_profile_time_zone(api) -> str | None:
    settings = _safe(api.get_userprofile_settings, default={}) or {}
    tz = find_key(settings, "timeZone") or find_key(settings, "timezone")
    return tz if isinstance(tz, str) and "/" in tz else None


def fetch_activities(api, start: dt.date, end: dt.date) -> list[dict]:
    raw = _safe(api.get_activities_by_date, start.isoformat(), end.isoformat(), default=[]) or []
    acts = [normalize_activity(a) for a in raw]
    for a in acts:
        if any(k in (a.get("type") or "") for k in ("ski", "snowboard")):
            _ski_without_lifts(api, a)
    acts.sort(key=lambda a: a["date"])
    return acts


def _ski_without_lifts(api, a: dict) -> None:
    """The activity list adds the lift rides to a ski day (km and time); the activity's own summary,
    as Garmin Connect shows it, counts the runs down. Use the smaller figures from the summary."""
    det = _safe(api.get_activity, a["id"], default={}) or {}
    s = det.get("summaryDTO") or {}
    dist = (s.get("distance") or 0) / 1000
    moving = (s.get("movingDuration") or 0) / 60
    log.info("Ski %s: list %.1f km %.0f' · summary %.1f km, moving %.0f'", a.get("date"),
             a["distance_km"], a["duration_min"], dist, moving)
    if 0 < dist < a["distance_km"]:
        a["distance_km"] = round(dist, 2)
        a["lifts_excluded"] = True
    if 0 < moving < a["duration_min"]:
        a["duration_min"] = round(moving, 1)


def _ts(v) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(v).replace("Z", "").replace(" ", "T")[:19])
    except (TypeError, ValueError):
        return None


def swim_intervals(splits: dict | None) -> dict | None:
    """What you actually swam, from the activity's laps: each swim interval and each
    rest (Garmin records rests as laps with no distance, or as gaps between laps)."""
    laps = (splits or {}).get("lapDTOs") or []
    if not laps:
        return None
    parts, prev_end = [], None
    for lap in sorted(laps, key=lambda x: str(x.get("startTimeGMT") or "")):
        start = _ts(lap.get("startTimeGMT"))
        dur = float(lap.get("duration") or lap.get("elapsedDuration") or 0)
        dist = float(lap.get("distance") or 0)
        if prev_end and start and (start - prev_end).total_seconds() >= 10:
            parts.append({"rest_s": round((start - prev_end).total_seconds())})
        if dist > 0 and lap.get("numberOfActiveLengths", 1) != 0:
            parts.append({"m": round(dist), "s": round(dur)})
        elif dur >= 5:
            parts.append({"rest_s": round(dur)})
        prev_end = start + dt.timedelta(seconds=dur) if start else None
    swims = [x["m"] for x in parts if "m" in x]
    if not swims:
        return None
    # consecutive intervals without a rest of 10"+ between them count as one stretch
    stretch, longest = 0, 0
    for x in parts:
        if "m" in x:
            stretch += x["m"]
            longest = max(longest, stretch)
        else:
            stretch = 0
    rests = [x["rest_s"] for x in parts if "rest_s" in x]
    return {"swum_m": sum(swims), "longest_m": longest, "stops": len(rests), "rest_s": sum(rests),
            "intervals": " · ".join(f"{x['m']} m" if "m" in x else f"rest {x['rest_s']}\"" for x in parts)[:300]}


def add_swim_details(api, acts: list[dict], since: dt.date) -> None:
    """Adds the swim intervals to the recent pool swims (one extra call per swim)."""
    for a in acts:
        if a["sport"] == "swim" and a.get("id") and a["date"] >= since.isoformat():
            info = swim_intervals(_safe(getattr(api, "get_activity_splits", lambda _i: None), a["id"]))
            if info:
                a.update(info)


def _body_battery_latest(bb_raw) -> float | None:
    """Most recent Body Battery reading of the day."""
    readings = []
    for day in bb_raw or []:
        for entry in (day.get("bodyBatteryValuesArray") or []):
            nums = [x for x in entry[1:] if isinstance(x, (int, float)) and 0 <= x <= 100]
            if nums and isinstance(entry[0], (int, float)):
                readings.append((entry[0], nums[0]))
    return max(readings)[1] if readings else None


def _readiness_ts(e: dict) -> str:
    return str(e.get("timestampLocal") or e.get("timestamp") or e.get("calendarDate") or "")


def _body_battery_wake(bb_raw) -> float | None:
    best = None
    for day in bb_raw or []:
        for entry in (day.get("bodyBatteryValuesArray") or []):
            nums = [x for x in entry[1:] if isinstance(x, (int, float)) and 0 <= x <= 100]
            if nums:
                best = nums[0] if best is None else max(best, nums[0])
    return best


def fetch_race_predictions(api) -> dict | None:
    """Garmin's predicted race times (seconds), which follow your VO2 max."""
    raw = _safe(getattr(api, "get_race_predictions", lambda: None))
    if not raw:
        return None
    if isinstance(raw, list):
        raw = raw[-1] if raw else {}
    out = {k: find_key(raw, key) for k, key in (("5k", "time5K"), ("10k", "time10K"),
                                                 ("hm", "timeHalfMarathon"), ("marathon", "timeMarathon"))}
    out = {k: float(v) for k, v in out.items() if isinstance(v, (int, float)) and v > 0}
    return out or None


def fetch_wellness(api, d: dt.date) -> dict:
    ds = d.isoformat()
    yday = (d - dt.timedelta(days=1)).isoformat()
    w: dict[str, Any] = {}

    sleep = _safe(api.get_sleep_data, ds, default={}) or {}
    dto = sleep.get("dailySleepDTO") or {}
    w["sleep_score"] = find_key(dto.get("sleepScores") or {}, "value")
    secs = dto.get("sleepTimeSeconds")
    w["sleep_hours"] = round(secs / 3600, 1) if secs else None

    hrv = _safe(api.get_hrv_data, ds, default={}) or {}
    s = hrv.get("hrvSummary") or {}
    w["hrv_last_night"] = s.get("lastNightAvg")
    w["hrv_weekly_avg"] = s.get("weeklyAvg")
    w["hrv_status"] = s.get("status")
    base = s.get("baseline") or {}
    w["hrv_baseline_low"] = base.get("balancedLow")
    w["hrv_baseline_high"] = base.get("balancedUpper")

    stats = _safe(api.get_stats, ds, default={}) or {}
    w["rhr"] = stats.get("restingHeartRate")
    w["steps_today"] = stats.get("totalSteps")
    w["rhr_7d"] = stats.get("lastSevenDaysAvgRestingHeartRate")
    bb = _safe(api.get_body_battery, ds, default=[])
    w["body_battery_wake"] = _body_battery_wake(bb) or stats.get("bodyBatteryHighestValue")
    w["body_battery_now"] = _body_battery_latest(bb) or stats.get("bodyBatteryMostRecentValue")

    # when the watch last uploaded to Garmin Connect: everything is only as fresh as this
    dev = _safe(api.get_device_last_used, default={}) or {}
    ts = find_key(dev, "lastUsedDeviceUploadTime")
    w["last_sync"] = (dt.datetime.fromtimestamp(ts / 1000).isoformat(timespec="minutes")
                      if isinstance(ts, (int, float)) and ts > 0 else None)

    stats_y = _safe(api.get_stats, yday, default={}) or {}
    w["stress_yesterday"] = stats_y.get("averageStressLevel")

    tr = _safe(api.get_training_readiness, ds, default=[]) or []
    if isinstance(tr, dict):
        tr = [tr]
    tr = [t for t in tr if isinstance(t, dict) and t.get("score") is not None]
    tr = sorted(tr, key=_readiness_ts)   # Garmin updates it during the day (e.g. after a workout)
    w["training_readiness"] = tr[0].get("score") if tr else None          # morning value
    w["training_readiness_level"] = tr[0].get("level") if tr else None
    w["training_readiness_now"] = tr[-1].get("score") if tr else None     # latest value

    ts = _safe(api.get_training_status, ds, default={}) or {}
    w["acwr"] = find_key(ts, "dailyAcuteChronicWorkloadRatio")
    w["acute_load"] = find_key(ts, "dailyTrainingLoadAcute")
    w["chronic_load"] = find_key(ts, "dailyTrainingLoadChronic")
    w["training_status"] = find_key(ts, "trainingStatusFeedbackPhrase")
    return w


# ── calendar ────────────────────────────────────────────────────────────────
def _strip_secondary(steps: list) -> None:
    for st in steps:
        for k in ("secondaryTargetType", "secondaryZoneNumber"):
            st.pop(k, None)
        _strip_secondary(st.get("workoutSteps") or [])


def _upload(api, workout_json: dict):
    """Power + heart-rate targets; if Garmin refuses the second target, upload with power only."""
    try:
        return api.upload_workout(workout_json)
    except Exception as e:  # noqa: BLE001
        if "secondaryTargetType" not in json.dumps(workout_json):
            raise
        log.warning("Garmin refused the heart-rate second target (%s); uploading power only.", e)
        for seg in workout_json.get("workoutSegments") or []:
            _strip_secondary(seg.get("workoutSteps") or [])
        return api.upload_workout(workout_json)


def upload_and_schedule(api, workout_json: dict, date_str: str) -> dict:
    res = _upload(api, workout_json)
    wid = find_key(res, "workoutId")
    sched = api.schedule_workout(wid, date_str)
    sid = find_key(sched, "workoutScheduleId") or find_key(sched, "scheduledWorkoutId")
    return {"workoutId": wid, "scheduleId": sid, "name": workout_json.get("workoutName")}


def remove_uploaded(api, uploads: list[dict]) -> None:
    for u in uploads or []:
        if u.get("scheduleId"):
            _safe(api.unschedule_workout, u["scheduleId"])
        if u.get("workoutId"):
            _safe(api.delete_workout, u["workoutId"])


def refresh_spares(api, base: str, workouts: list[dict]) -> list[str]:
    """Spare workouts for the watch's list (not on any day): the old ones go, the new ones are
    uploaded without a date, so there's always one more than planned to pick."""
    prefix = f"{base} spare ·"
    for w in _safe(api.get_workouts, 0, 200, default=[]) or []:
        if str(w.get("workoutName") or "").startswith(prefix) and w.get("workoutId"):
            _safe(api.delete_workout, w["workoutId"])
    ids = []
    for wj in workouts:
        res = api.upload_workout(wj)
        ids.append(str(find_key(res, "workoutId")))
    return ids


def purge_leftovers(api, cal, today: dt.date, keep: set | None = None) -> int:
    """Delete the coach's workouts that no calendar day uses any more (a draft whose delete
    failed would still show on the watch, e.g. last week's "Strength · lower body"), and any
    "Rest / mobility" workout from the days ahead (a rest day has no workout). Returns how many. `keep`: workout ids just uploaded (the calendar may not show them yet)."""
    prefixes = (cal.prefix, cal.draft_prefix)
    used, rest = {str(k) for k in (keep or ())}, []
    y, m = (today - dt.timedelta(days=62)).year, (today - dt.timedelta(days=62)).month
    end = today + dt.timedelta(days=45)
    while (y, m) <= (end.year, end.month):
        for item in cal._month(y, m):
            wid = item.get("workoutId") or find_key(item, "workoutId")
            if wid:
                used.add(str(wid))
            title = str(item.get("title") or "")
            day = str(item.get("date") or "")[:10]
            if title.startswith(cal.draft_prefix) and (day < today.isoformat() or "rest / mobility" in title.lower()):
                rest.append({"workoutId": wid, "scheduleId": item.get("id") or find_key(item, "workoutScheduleId")})
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    if getattr(cal, "failed", None) or not (used - {str(k) for k in (keep or ())}):
        # a month of the calendar couldn't be read, or it shows none of the coach's workouts: we can't tell
        # which workouts are in use, so delete nothing (a wrong guess would wipe the plan)
        log.warning("Not cleaning up Garmin workouts: the calendar couldn't be read reliably.")
        return 0
    remove_uploaded(api, rest)
    gone = len(rest)
    for w in _safe(api.get_workouts, 0, 200, default=[]) or []:
        name, wid = str(w.get("workoutName") or ""), w.get("workoutId")
        if wid and name.startswith(prefixes) and str(wid) not in used:
            _safe(api.delete_workout, wid)
            gone += 1
    return gone
