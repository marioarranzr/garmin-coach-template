"""Offline tests: a fake Garmin with different scenarios.
Run:  python -m pytest -q tests   (or  python tests/test_scenarios.py)"""
import contextlib
import datetime as dt
import re
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import yaml  # noqa: E402

from coach import engine  # noqa: E402
from coach.planner import plan_day, phase_for  # noqa: E402
from coach.workouts import to_garmin  # noqa: E402

# the tests never call the real Claude or Todoist APIs
for _k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "TODOIST_API_TOKEN"):
    os.environ.pop(_k, None)

CFG = yaml.safe_load((Path(__file__).resolve().parent / "test_config.yaml").read_text(encoding="utf-8"))


def act(date, typ, km, mins, aero=2.5, anae=0.5, load=None):
    return {"activityId": hash((date, typ, km)) % 10**8, "activityName": typ, "startTimeLocal": f"{date} 07:00:00",
            "activityType": {"typeKey": typ}, "distance": km * 1000, "duration": mins * 60,
            "averageHR": 140, "aerobicTrainingEffect": aero, "anaerobicTrainingEffect": anae,
            "activityTrainingLoad": load or mins * 1.2}


class FakeGarmin:
    """Garmin, including a calendar. Instances created inside the same
    `fresh()` block share one calendar, like hourly runs on the same account."""
    shared = None

    def __init__(self, today, good=True, extra_yesterday=0.0, swims=True, synced=True, steps=0, today_acts=(),
                 bb_now=None, tr_now=None, last_sync=None):
        self.today = today
        self.good = good
        self.synced = synced          # False: last night's sleep hasn't reached Garmin yet
        self.steps = steps            # steps so far today (you're up and wearing the watch)
        self.bb_now, self.tr_now = bb_now, tr_now   # later in the day, e.g. after a workout
        self.last_sync = last_sync                  # datetime of the watch's last upload
        self.uploaded, self.scheduled, self.deleted = [], [], []
        self.cal = FakeGarmin.shared if FakeGarmin.shared is not None else {"items": [], "workouts": {}}
        acts = []
        for k in range(1, 36):
            d = today - dt.timedelta(days=k)
            wd = d.weekday()
            if wd in (1, 3, 5):
                acts.append(act(d.isoformat(), "running", 7, 42))
            if wd == 6:
                acts.append(act(d.isoformat(), "running", 12, 72))
            if wd == 2:
                acts.append(act(d.isoformat(), "road_biking", 25, 60))
            if wd == 0 and swims and k > 14:
                acts.append(act(d.isoformat(), "lap_swimming", 1.5, 40))
        y = (today - dt.timedelta(days=1)).isoformat()
        if extra_yesterday:
            acts = [a for a in acts if not a["startTimeLocal"].startswith(y)]
            acts.append(act(y, "running", 6 + extra_yesterday, 70, aero=4.2, anae=2.8))
        self.acts = acts + list(today_acts)

    def get_activities_by_date(self, s, e):
        return [a for a in self.acts if s <= a["startTimeLocal"][:10] <= e]

    def get_activity_splits(self, activity_id):
        return (getattr(self, "splits", {}) or {}).get(activity_id)

    def get_sleep_data(self, d):
        if not self.synced:
            return {"dailySleepDTO": {"sleepTimeSeconds": None, "sleepScores": None}}
        return {"dailySleepDTO": {"sleepTimeSeconds": (7.8 if self.good else 5.2) * 3600,
                                  "sleepScores": {"overall": {"value": 85 if self.good else 48}}}}

    def get_hrv_data(self, d):
        return {"hrvSummary": {"lastNightAvg": 62 if self.good else 41, "weeklyAvg": 60,
                               "status": "BALANCED" if self.good else "LOW",
                               "baseline": {"balancedLow": 52, "balancedUpper": 70}}}

    def get_stats(self, d):
        return {"totalSteps": self.steps, "restingHeartRate": 48 if self.good else 57, "lastSevenDaysAvgRestingHeartRate": 49,
                "averageStressLevel": 24 if self.good else 48, "bodyBatteryHighestValue": 88 if self.good else 35}

    def get_body_battery(self, d):
        v = 88 if self.good else 35
        values = [[1, v - 20], [2, v]] + ([[3, self.bb_now]] if self.bb_now is not None else [])
        return [{"bodyBatteryValuesArray": values}]

    def get_device_last_used(self):
        if not self.last_sync:
            return {}
        return {"lastUsedDeviceUploadTime": int(self.last_sync.timestamp() * 1000)}

    def get_training_readiness(self, d):
        morning = {"score": 82 if self.good else 22, "level": "HIGH" if self.good else "LOW",
                   "timestampLocal": f"{d}T07:10:00"}
        later = [{"score": self.tr_now, "level": "LOW", "timestampLocal": f"{d}T12:30:00"}] if self.tr_now else []
        return later + [morning]          # Garmin doesn't promise any order

    def get_training_status(self, d):
        return {"mostRecentTrainingStatus": {"latestTrainingStatusData": {"123": {
            "trainingStatusFeedbackPhrase": "PRODUCTIVE",
            "acuteTrainingLoadDTO": {"dailyAcuteChronicWorkloadRatio": 1.1}}}}}

    def upload_workout(self, w):
        json.dumps(w)  # must be serializable
        assert len(w["description"]) <= 1000
        self.uploaded.append(w)
        wid = len(self.cal["workouts"]) + 1
        self.cal["workouts"][wid] = w
        return {"workoutId": wid}

    def schedule_workout(self, wid, date):
        self.scheduled.append((wid, date))
        w = self.cal["workouts"][wid]
        self.cal["items"].append({"id": 1000 + wid, "itemType": "workout", "workoutId": wid, "date": date,
                                  "title": w["workoutName"], "sportTypeKey": w["sportType"]["sportTypeKey"]})
        return {"workoutScheduleId": 1000 + wid}

    def get_scheduled_workouts(self, year, month):
        return {"calendarItems": [i for i in self.cal["items"] if i["date"].startswith(f"{year}-{month:02d}")]}

    def get_workout_by_id(self, wid):
        return self.cal["workouts"][int(wid)]

    def unschedule_workout(self, sid):
        self.deleted.append(("sched", sid))
        self.cal["items"] = [i for i in self.cal["items"] if i["id"] != sid]

    def delete_workout(self, wid):
        self.deleted.append(("w", wid))
        self.cal["items"] = [i for i in self.cal["items"] if i["workoutId"] != wid]


@contextlib.contextmanager
def fresh():
    """A new Garmin account: every FakeGarmin made inside shares one calendar."""
    FakeGarmin.shared = {"items": [], "workouts": {}}
    real_root = engine.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            engine.ROOT = Path(tmp)          # the coach's saved weeks, reviews and moves: never the real ones
            yield tmp
    finally:
        engine.ROOT = real_root
        FakeGarmin.shared = None


def _run(day, **kw):
    api = FakeGarmin(day, **kw)
    with fresh() as tmp:
        res = engine.run_day(api, CFG, day, upload=True)
    return api, res


def test_good_day_follows_plan():
    day = dt.date(2026, 10, 13)  # Tuesday → quality
    api, res = _run(day)
    assert res["readiness"]["level"] == "green"
    assert any(s.kind == "run_quality" for s in res["final"])
    assert api.uploaded and api.scheduled[0][1] == "2026-10-13"


def test_bad_day_goes_to_rest():
    day = dt.date(2026, 10, 13)
    api, res = _run(day, good=False)
    assert res["readiness"]["level"] == "red"
    assert [s.kind for s in res["final"]] == ["rest"]


def test_overdid_yesterday_cuts_today():
    day = dt.date(2026, 10, 15)  # Thursday (Wednesday: bike, no run planned)
    api, res = _run(day, extra_yesterday=4)
    titles = " ".join(res["notes"])
    assert "more than planned" in titles or "intens" in titles.lower() or res["readiness"]["score"] < 80


def test_swims_are_optional_until_the_triathlon_block():
    day = dt.date(2026, 10, 16)  # Friday → swim, but the next goals are running races
    api, res = _run(day, swims=False)
    swims = [s for s in res["final"] if s.sport == "swim"]
    assert swims and all(s.optional and not s.priority for s in swims)
    assert swims[0].title.endswith(" (optional)") and swims[0].detail.startswith("Optional: swim if you feel like it")
    assert "priority" not in res["report"].lower()
    # skipping an optional swim isn't "missed"
    from coach.readiness import compliance
    assert compliance([s.to_dict() for s in swims], [])["missed"] == []


def test_no_swims_marks_priority_in_the_triathlon_block():
    day = dt.date(2027, 5, 13)   # Thursday, 6 weeks before the sprint triathlon → endurance swim
    api, res = _run(day, swims=False)
    assert any(s.priority and not s.optional for s in res["final"] if s.sport == "swim")


def test_phases():
    assert phase_for(dt.date(2026, 10, 12), CFG).name == "base"
    assert phase_for(dt.date(2026, 11, 20), CFG).name == "specific"
    assert phase_for(dt.date(2026, 12, 10), CFG).name == "race_week"
    # the 8.5 km race is priority B: 3-day mini taper and 2 days of recovery
    assert phase_for(dt.date(2026, 12, 8), CFG).name != "taper"
    assert phase_for(dt.date(2026, 12, 10), CFG).label == "Mini taper (B race)"
    assert phase_for(dt.date(2026, 12, 15), CFG).name == "transition"
    assert phase_for(dt.date(2026, 12, 16), CFG).name == "base"
    assert phase_for(dt.date(2027, 3, 20), CFG).name == "peak"
    assert phase_for(dt.date(2027, 4, 15), CFG).name == "transition"
    assert phase_for(dt.date(2027, 5, 10), CFG).focus == "tri"
    assert phase_for(dt.date(2026, 11, 20), CFG).label == "8.5 km specific"


def test_three_runs_and_one_swim_per_week():
    kinds = []
    for i in range(7):
        kinds += [s.kind for s in plan_day(dt.date(2026, 10, 12) + dt.timedelta(days=i), CFG, 25)[1]]
    assert sum(k.startswith("run_") for k in kinds) == 3
    assert sum(k.startswith("swim_") for k in kinds) == 1


def test_cloud_tokens_roundtrip(monkeypatch=None):
    import os
    from cryptography.fernet import Fernet
    from coach import garmin_api as G
    key = Fernet.generate_key().decode()
    os.environ[G.KEY_ENV] = key
    old = G.TOKENS_ENC
    with fresh() as tmp:
        G.TOKENS_ENC = Path(tmp) / "t.enc"
        class C:  # fake client
            def dumps(self): return '{"di_token": "a", "di_refresh_token": "b", "di_client_id": "c"}'
        class A: client = C()
        G.save_cloud_tokens(A())
        assert b"di_token" not in G.TOKENS_ENC.read_bytes()
        assert "di_refresh_token" in G._fernet(key).decrypt(G.TOKENS_ENC.read_bytes()).decode()
    G.TOKENS_ENC = old
    del os.environ[G.KEY_ENV]


def test_all_sessions_build_json():
    for i in range(0, 300, 3):
        d = dt.date(2026, 10, 12) + dt.timedelta(days=i)
        _, sess = plan_day(d, CFG, 35)
        for s in sess:
            if s.steps:
                w = to_garmin(s, CFG, "x")
                assert w["workoutSegments"][0]["workoutSteps"]



def test_return_to_running_mode():
    """Mostly cycling, ~4 km/week of running: start at 10 km, no hard sessions."""
    from coach.planner import compute_week_target
    mon = dt.date(2026, 10, 12)
    acts = [{"date": (mon - dt.timedelta(days=d)).isoformat(), "sport": "run", "distance_km": 4.2,
             "duration_min": 25} for d in (8, 15, 22)] + \
           [{"date": (mon - dt.timedelta(days=d)).isoformat(), "sport": "run", "distance_km": 4.2,
             "duration_min": 25} for d in (25,)]
    wt = compute_week_target(acts, mon, CFG)
    assert wt["return_mode"] and wt["target_km"] == 10
    kinds, km = [], 0
    for i in range(7):
        sess = plan_day(mon + dt.timedelta(days=i), CFG, wt["target_km"], True)[1]
        kinds += [s.kind for s in sess]
        km += sum(s.distance_km or 0 for s in sess if s.sport == "run")
    assert "run_quality" not in kinds
    assert km <= 12.5
    # next week, after running 10 km: ~20 % more
    acts2 = acts + [{"date": (mon + dt.timedelta(days=d)).isoformat(), "sport": "run",
                     "distance_km": 10 / 3, "duration_min": 20} for d in (1, 3, 6)]
    wt2 = compute_week_target(acts2, mon + dt.timedelta(days=7), CFG)
    assert wt2["return_mode"] and 11.5 <= wt2["target_km"] <= 12.5


def test_setup_wizard_writes_a_working_config():
    """Scripted answers → config.yaml + workflow time zone, usable by the planner."""
    import shutil
    from coach import setup_wizard
    d1 = (dt.date.today() + dt.timedelta(days=120)).isoformat()
    d2 = (dt.date.today() + dt.timedelta(days=200)).isoformat()
    d3 = (dt.date.today() + dt.timedelta(days=250)).isoformat()
    answers = iter([
        "1 2 3 4 5 6 7 9",                     # change the proposed settings
        "3", "4", "sun", "mon", "5:30", "America/New_York", "06:30", "never",
        "",                                    # accept the reviewed settings
        "City half", "3", d1, "A",             # name → type → date → priority
        "Lake sprint", "6", d2, "",            # default priority A
        "Alpine fondo", "8", "120", "2400", d3, "b",
        "",                                    # done with races
    ])
    with fresh() as tmp:
        root = Path(tmp)
        wf = root / ".github" / "workflows"
        wf.mkdir(parents=True)
        shutil.copy(Path(__file__).resolve().parent.parent / ".github" / "workflows" / "coach.yml", wf)
        setup_wizard.run(root, ask=lambda prompt: next(answers), suggestions={"pool": 50})
        cfg = yaml.safe_load((root / "config.yaml").read_text())
        flow = (wf / "coach.yml").read_text()
    assert [r["kind"] for r in cfg["races"]] == ["half", "tri_sprint", "bike"]
    assert cfg["races"][2]["elevation_m"] == 2400 and cfg["races"][2]["priority"] == "B"
    assert cfg["athlete"]["easy_pace_min_per_km"] == 5.5 and cfg["athlete"]["pool_length_m"] == 50
    assert cfg["athlete"]["no_runs_on_consecutive_days"] is True
    runs = [k for day in cfg["weekly_templates"]["run_focus"].values() for k in day if k.startswith("run_")]
    assert len(runs) == 4
    assert "cycling" in cfg["weekly_templates"]
    assert "TZ: America/New_York" in flow and '"17,47 1-3,10-15 * * *"' in flow     # 06:30 morning, 21:00 evening
    assert cfg["garmin"]["morning_check"] == "06:30" and cfg["garmin"]["evening_plan"] == "21:00"
    for i in range(0, 260, 3):   # the planner accepts it for the whole season
        plan_day(dt.date.today() + dt.timedelta(days=i), cfg, 30)


def test_setup_accepts_proposed_settings_with_enter():
    """With suggestions from Garmin, pressing Enter keeps them; only races are typed."""
    from coach import setup_wizard
    d1 = (dt.date.today() + dt.timedelta(days=90)).isoformat()
    answers = iter(["", "Gran fondo", "", "150", "2000", d1, "", ""])
    sug = {"found": ["x"], "sport": "bike", "run_days": 1, "long_day": "sat", "rest_day": "mon",
           "pace": "5:20", "tz": "Europe/Zurich", "pool": 25}
    with fresh() as tmp:
        setup_wizard.run(Path(tmp), ask=lambda prompt: next(answers), suggestions=sug)
        cfg = yaml.safe_load((Path(tmp) / "config.yaml").read_text())
    assert cfg["athlete"]["sports"] == "bike" and cfg["races"][0]["kind"] == "bike"
    cyc = cfg["weekly_templates"]["cycling"]
    assert cyc["sat"] == ["bike_long"] and cyc["mon"] == ["rest"]
    assert sum(k.startswith("run_") for day in cyc.values() for k in day) == 1


def test_setup_suggestions_from_garmin_history():
    """12 weeks of runs, rides and pool swims → sensible suggested answers."""
    from coach.garmin_api import normalize_activity
    from coach.setup_wizard import suggest_from_activities
    raw, start = [], dt.date(2026, 7, 20)  # a Monday
    for w in range(12):
        mon = start + dt.timedelta(weeks=w)
        raw.append(act((mon + dt.timedelta(days=1)).isoformat(), "running", 8, 44, aero=2.6))    # Tue easy 5:30/km
        raw.append(act((mon + dt.timedelta(days=3)).isoformat(), "running", 6, 27, aero=4.1))    # Thu hard
        raw.append(act((mon + dt.timedelta(days=6)).isoformat(), "running", 14, 79, aero=2.9))   # Sun long
        raw.append(act((mon + dt.timedelta(days=5)).isoformat(), "road_biking", 60, 150))
        swim = act((mon + dt.timedelta(days=2)).isoformat(), "lap_swimming", 2, 45)
        swim.update(poolLength=5000.0, unitOfPoolLength={"unitKey": "meter", "factor": 100.0})
        raw.append(swim)
    sug = suggest_from_activities([normalize_activity(a) for a in raw], "Europe/Zurich")
    assert sug["sport"] == "tri"          # swims + rides → triathlon
    assert sug["run_days"] == 3
    assert sug["long_day"] == "sun"
    assert sug["rest_day"] == "mon"       # the only day with nothing logged
    assert sug["pace"] == "5:34"          # median of the easy runs (5:30 and 5:39/km); the hard run is excluded
    assert sug["pool"] == 50
    assert sug["tz"] == "Europe/Zurich"
    assert suggest_from_activities([], None) == {"found": []}
    # mostly riding → cyclist, long-ride day from the longest rides
    rides = [act((start + dt.timedelta(weeks=w, days=d)).isoformat(), "road_biking", km, mins)
             for w in range(8) for d, km, mins in ((1, 30, 70), (3, 35, 80), (5, 90, 220))]
    sug = suggest_from_activities([normalize_activity(a) for a in rides])
    assert sug["sport"] == "bike" and sug["long_day"] == "sat"


def _cycling_cfg():
    import copy
    cfg = copy.deepcopy(CFG)
    cfg["races"] = [{"name": "Alpine gran fondo", "date": dt.date(2027, 6, 27), "kind": "bike",
                     "distance_km": 120, "elevation_m": 2400, "priority": "A"}]
    cfg["weekly_templates"]["cycling"] = {
        "mon": ["rest"], "tue": ["bike_quality"], "wed": ["run_easy"], "thu": ["bike_quality"],
        "fri": ["bike_easy"], "sat": ["bike_long"], "sun": ["run_strides"]}
    return cfg


def test_cycling_event_plan():
    """Hilly 120 km / 2400 m event: long rides grow from your current longest ride, with climbing work."""
    from coach.planner import compute_week_target, phase_for
    cfg = _cycling_cfg()
    mon = dt.date(2027, 3, 1)
    rides = [{"date": (mon - dt.timedelta(days=d)).isoformat(), "sport": "bike", "distance_km": 50,
              "duration_min": 120} for d in (2, 9, 16, 23)] + \
            [{"date": (mon - dt.timedelta(days=d)).isoformat(), "sport": "bike", "distance_km": 25,
              "duration_min": 60} for d in (5, 12, 19, 26)]
    wt = compute_week_target(rides, mon, cfg)
    assert wt["bike_chronic_hours"] == 3.0 and wt["longest_ride_min"] == 120 and wt["ride_speed_kmh"] == 25.0
    assert phase_for(mon, cfg).focus == "bike" and phase_for(mon, cfg).race.hilly
    week = [s for i in range(7) for s in plan_day(mon + dt.timedelta(days=i), cfg, wt)[1]]
    long_ride = next(s for s in week if s.kind == "bike_long")
    assert long_ride.duration_min <= 120 * 1.15          # never more than +15 % over your longest recent ride
    assert sum(s.kind == "bike_quality" for s in week) == 2
    assert sum(s.sport == "run" for s in week) == 2       # running kept as maintenance
    # peak phase on a hilly course: climbing reps and a long ride with climbing blocks
    peak_mon = dt.date(2027, 6, 7)
    wt_peak = dict(wt, longest_ride_min=300, bike_hours=10)
    peak = [s for i in range(7) for s in plan_day(peak_mon + dt.timedelta(days=i), cfg, wt_peak)[1]]
    assert any("climb" in s.title.lower() for s in peak if s.kind == "bike_quality")
    lr = next(s for s in peak if s.kind == "bike_long")
    assert lr.duration_min >= 240 and any(st["type"] == "repeat" for st in lr.steps)
    # race day and the day before
    assert plan_day(dt.date(2027, 6, 26), cfg, wt)[1][0].title == "Openers ride 45'"
    assert plan_day(dt.date(2027, 6, 27), cfg, wt)[1][0].sport == "bike"
    # every session of the season converts to a Garmin workout
    for i in range(0, 130, 2):
        for s in plan_day(mon + dt.timedelta(days=i), cfg, wt)[1]:
            if s.steps:
                assert to_garmin(s, cfg, "x")["workoutSegments"][0]["workoutSteps"]


def test_scheduled_runs_wait_for_sleep_data():
    """Hourly morning runs: wait while the watch hasn't synced, plan once, then stop."""
    day = dt.date(2026, 10, 13)
    at = lambda h, m=0: dt.datetime.combine(day, dt.time(h, m))
    with fresh() as tmp:
        asleep = FakeGarmin(day, synced=False)
        res = engine.run_day(asleep, CFG, day, wait_for_sleep=True, now=at(7))
        assert res["status"] == "waiting" and not asleep.uploaded

        awake = FakeGarmin(day)                                   # synced after waking up
        res = engine.run_day(awake, CFG, day, wait_for_sleep=True, now=at(9))
        assert res["status"] == "planned" and awake.uploaded

        later = FakeGarmin(day)
        res = engine.run_day(later, CFG, day, wait_for_sleep=True, now=at(10))
        assert res["status"] == "done" and not later.uploaded and not later.deleted

        manual = FakeGarmin(day)                                  # "Run workflow" by hand: re-plans
        res = engine.run_day(manual, CFG, day, now=at(10, 30))
        assert res["status"] == "planned" and manual.uploaded

    with fresh() as tmp:                    # never synced: plan at the deadline
        api = FakeGarmin(day, synced=False)
        res = engine.run_day(api, CFG, day, wait_for_sleep=True, now=at(10, 3))
        assert res["status"] == "planned" and api.uploaded and "no sleep data from last night" in res["report"]
        res = engine.run_day(FakeGarmin(day, synced=False), CFG, day, wait_for_sleep=True, now=at(11))
        assert res["status"] == "done"        # still no sleep data: don't re-upload the same thing
        res = engine.run_day(FakeGarmin(day), CFG, day, wait_for_sleep=True, now=at(12))
        assert res["status"] == "done"        # sleep arrived late: today's workout no longer changes

    with fresh() as tmp:                    # up and walking, but no sleep recorded
        api = FakeGarmin(day, synced=False, steps=1800)
        res = engine.run_day(api, CFG, day, wait_for_sleep=True, now=at(8))
        assert res["status"] == "planned" and api.uploaded and "recorded no sleep" in res["report"]


def test_long_run_never_below_recent_longest_run():
    """Return-to-running from a cycling block: a recent 6 km run sets the long-run floor."""
    sunday = dt.date(2026, 10, 18)                       # base phase
    wt = {"target_km": 10, "return_mode": True, "longest_run_km": 6.0}
    long_run = next(s for s in plan_day(sunday, CFG, wt)[1] if s.kind == "run_long")
    assert long_run.distance_km == 6.5                   # +10 % over 6 km, not 4 km
    import copy
    cfg = copy.deepcopy(CFG)
    cfg["min_long_run_km"] = 8                           # athlete's own minimum
    long_run = next(s for s in plan_day(sunday, cfg, wt)[1] if s.kind == "run_long")
    assert long_run.distance_km == 8
    # tapering still wins over the floor
    taper_sunday = dt.date(2027, 4, 4)
    taper_long = next(s for s in plan_day(taper_sunday, cfg, dict(wt, target_km=15))[1] if s.kind == "run_long")
    assert taper_long.distance_km < 8


def test_planning_later_in_the_day_counts_what_you_already_did():
    """Sunday afternoon re-plan after a 30 km morning ride: the run stays, easy; a done run isn't re-added."""
    sunday = dt.date(2026, 10, 18)
    ride = act(sunday.isoformat(), "road_biking", 30, 75)
    with fresh() as tmp:
        api = FakeGarmin(sunday, today_acts=[ride])
        res = engine.run_day(api, CFG, sunday)
        runs = [s for s in res["final"] if s.sport == "run"]
        assert runs and any("keep this run easy" in n for n in res["notes"])
    run_done = act(sunday.isoformat(), "running", 9, 50)
    with fresh() as tmp:
        api = FakeGarmin(sunday, today_acts=[run_done])
        res = engine.run_day(api, CFG, sunday)
        assert not [s for s in res["final"] if s.sport == "run"] and not api.uploaded
        assert "Already done today" in " ".join(res["notes"]) and "Nothing left for today" in res["report"]


def test_learns_long_run_day_from_recent_weeks():
    """Longest run on Wednesday in 3 of 4 weeks → the week rotates so the long run is on Wednesday."""
    from coach.planner import learn_long_day, template_for, phase_for, key_day
    mon = dt.date(2026, 10, 26)
    def runs(long_offsets):
        out = []
        for k, off in enumerate(long_offsets, 1):
            wk = mon - dt.timedelta(weeks=k)
            out.append({"date": (wk + dt.timedelta(days=off)).isoformat(), "sport": "run", "distance_km": 9, "duration_min": 50})
            out.append({"date": (wk + dt.timedelta(days=(off + 2) % 7)).isoformat(), "sport": "run", "distance_km": 5, "duration_min": 28})
        return out
    assert learn_long_day(runs([2, 2, 6, 2]), mon) == "wed"          # 3 of 4 on Wednesday
    assert learn_long_day(runs([2, 6, 6, 2]), mon) is None           # no clear pattern: keep the plan
    cfg = dict(CFG, _learned_days={"run": "wed"})
    phase = phase_for(mon, cfg)
    tpl, base = template_for(phase, cfg), template_for(phase, CFG)
    assert key_day(tpl, "run_long") == 2 and key_day(base, "run_long") == 6
    # spacing is preserved: quality is still 2 days after the long run
    assert key_day(tpl, "run_quality") == (key_day(tpl, "run_long") + 2) % 7
    # the daily report explains the move
    with fresh() as tmp:
        api = FakeGarmin(mon)
        api.acts = [a for a in api.acts if a["activityType"]["typeKey"] != "running"]
        for a in runs([2, 2, 2, 6]):
            api.acts.append(act(a["date"], "running", a["distance_km"], a["duration_min"]))
        res = engine.run_day(api, CFG, mon)
        assert any("instead of Sunday" in n for n in res["notes"])


def test_setup_rerun_keeps_current_settings_and_races():
    """Re-running setup starts from config.yaml: Enter + Enter keeps everything, including tweaks."""
    import shutil
    from coach import setup_wizard
    future = (dt.date.today() + dt.timedelta(days=60)).isoformat()
    with fresh() as tmp:
        root = Path(tmp)
        wf = root / ".github" / "workflows"
        wf.mkdir(parents=True)
        shutil.copy(Path(__file__).resolve().parent.parent / ".github" / "workflows" / "coach.yml", wf)
        first = iter(["3", "4", "sun", "mon", "", "Zürcher Silvesterlauf", "5", "8.5", future, "B", ""])
        setup_wizard.run(root, ask=lambda p: next(first), suggestions={})
        cfg_file = root / "config.yaml"
        cfg_file.write_text(cfg_file.read_text().replace("min_long_run_km: 0", "min_long_run_km: 8"))
        prompts = []
        again = iter(["", ""])
        sug = {"found": ["x"], "sport": "tri", "run_days": 3, "long_day": "wed", "rest_day": "thu", "pace": "5:18"}
        setup_wizard.run(root, ask=lambda p: prompts.append(p) or next(again), suggestions=sug)
        cfg = yaml.safe_load(cfg_file.read_text())
    assert cfg["races"][0]["name"] == "Zürcher Silvesterlauf" and cfg["races"][0]["priority"] == "B"
    assert cfg["min_long_run_km"] == 8
    assert cfg["weekly_templates"]["run_focus"]["sun"] == ["run_long"]     # kept Sunday, not Garmin's Wednesday
    assert cfg["weekly_templates"]["run_focus"]["mon"] == ["rest"]
    assert any("keep them" in p for p in prompts) and not any("Race 1 name" in p for p in prompts)


def test_one_line_why():
    """The report and the watch description start with one short reason for today's workout."""
    day = dt.date(2026, 10, 13)
    cases = [
        (FakeGarmin(day), "Building your base for"),
        (FakeGarmin(day, good=False), "Rest today: low HRV with a raised resting HR"),
    ]
    sunday = dt.date(2026, 10, 18)
    cases.append((FakeGarmin(sunday, today_acts=[act(sunday.isoformat(), "road_biking", 30, 95)]),
                  "Keep it easy: you already did a 30 km ride today."))
    for api, expected in cases:
        with fresh() as tmp:
            res = engine.run_day(api, CFG, api.today)
        line = res["report"].splitlines()[2]
        assert expected in line, line
        assert line.count(".") <= 2 and len(line) < 180          # one short sentence
        assert api.uploaded[0]["description"].startswith(line.strip("*"))
    with fresh() as tmp:                   # B race: mini taper wording
        res = engine.run_day(FakeGarmin(dt.date(2026, 12, 11)), CFG, dt.date(2026, 12, 11))
    assert "A few easy days before Autumn 8.5 km race" in res["report"]


def test_moderate_ride_today_is_counted():
    """A 30 km / 55' easy ride this morning: listed in the report, and today's run stays easy."""
    sunday = dt.date(2026, 10, 18)
    ride = act(sunday.isoformat(), "road_biking", 30, 55, aero=2.2)
    with fresh() as tmp:
        api = FakeGarmin(sunday, today_acts=[ride])
        res = engine.run_day(api, CFG, sunday)
    assert "Done today so far: road_biking (30 km, 55')" in res["report"]
    assert "Keep it easy: you already did a 30 km ride today." in res["report"]
    assert "(scores " in res["report"] and "→" not in res["report"].split("## Yesterday")[0]


def test_readiness_is_the_morning_one_all_day():
    """Woke at Body Battery 88 / Training Readiness 82. Later the watch shows 40 / 35
    (a ride, or just the day going on): readiness still uses the waking values."""
    sunday = dt.date(2026, 10, 18)
    with fresh() as tmp:
        morning = engine.run_day(FakeGarmin(sunday), CFG, sunday)
    assert "- Body Battery: 88" in morning["report"] and "- Training Readiness: 82" in morning["report"]
    ride = act(sunday.isoformat(), "road_biking", 30, 58, aero=2.3)
    with fresh() as tmp:
        later = engine.run_day(FakeGarmin(sunday, today_acts=[ride], bb_now=40, tr_now=35), CFG, sunday)
    assert "now: 40" not in later["report"] and "now: 35" not in later["report"]
    assert "- Body Battery: 88" in later["report"]
    assert later["readiness"]["score"] == morning["readiness"]["score"]
    with fresh() as tmp:
        tired = engine.run_day(FakeGarmin(sunday, bb_now=20, tr_now=30), CFG, sunday)
    assert tired["readiness"]["score"] == morning["readiness"]["score"]


def test_load_ratio_counts_running_only():
    """Lots of riding on top of a steady every-other-day run pattern isn't an injury risk."""
    from coach.readiness import own_acwr, compute
    d = dt.date(2026, 10, 20)
    def a(days_ago, sport, mins):
        return {"date": (d - dt.timedelta(days=days_ago)).isoformat(), "sport": sport,
                "duration_min": mins, "load": mins * 1.2}
    acts = [a(i, "run", 40) for i in range(1, 29, 2)]      # a 40' run every other day for 4 weeks
    acts += [a(i, "bike", 90) for i in range(1, 7)]        # a big week on the bike
    ratio = own_acwr(acts, d)
    assert ratio is not None and ratio < 1.3, ratio
    r = compute({"acwr": 1.72}, {"acwr_own": ratio})       # Garmin's all-sport ratio is ignored
    assert not any("injury" in x for x in r["reasons"]), r["reasons"]
    r = compute({}, {"acwr_own": 2.58})                     # a fast build-up is stated, not called an injury risk
    assert any("2.6× your 4-week average" in x for x in r["reasons"]) and not any("injury" in x for x in r["reasons"])


def test_report_shows_watch_sync_and_warns_when_stale():
    day = dt.date(2026, 10, 13)
    now = dt.datetime.combine(day, dt.time(16, 0))
    with fresh() as tmp:
        res = engine.run_day(FakeGarmin(day, last_sync=now - dt.timedelta(minutes=20)), CFG, day, now=now)
    assert "last sync: Tue 15:40" in res["report"] and "⚠️" not in res["report"]
    with fresh() as tmp:
        res = engine.run_day(FakeGarmin(day, last_sync=now - dt.timedelta(hours=9)), CFG, day, now=now)
    assert "Your watch last synced 9 h ago" in res["report"]


def test_heavy_multisport_block_shortens_the_long_run():
    """4 days of big rides: even with green morning numbers, the long run is cut (min_long_run_km included)."""
    import copy
    sunday = dt.date(2026, 10, 18)
    cfg = copy.deepcopy(CFG)
    cfg["min_long_run_km"] = 8
    api = FakeGarmin(sunday, today_acts=[act(sunday.isoformat(), "road_biking", 30, 57, aero=2.4)])
    recent = {(sunday - dt.timedelta(days=k)).isoformat() for k in (1, 2, 3)}
    api.acts = [a for a in api.acts if a["startTimeLocal"][:10] not in recent]
    for k, km, mins in ((3, 50, 120), (2, 40, 90), (1, 92, 207)):
        api.acts.append(act((sunday - dt.timedelta(days=k)).isoformat(), "road_biking", km, mins, aero=3.0))
    with fresh() as tmp:
        res = engine.run_day(api, cfg, sunday)
    long_run = next(s for s in res["final"] if s.kind == "run_long")
    assert long_run.distance_km <= 13 * 0.7 and any("Long run cut to" in n for n in res["notes"])
    # a returning runner whose long run comes only from min_long_run_km (8 km) ends up below it
    from coach.adjust import adjust
    from coach.planner import make_run, phase_for
    r = {"level": "green", "score": 74, "flags": {"heavy_block": True}}
    out, _ = adjust([make_run("run_long", 8, phase_for(sunday, cfg))], r,
                    {"recent_load": {"hours": 7.9, "ratio": 2.9}}, phase_for(sunday, cfg), [])
    assert out[0].distance_km == 5.5
    why = res["report"].splitlines()[2]
    assert why.startswith("**Shorter and easier: you've trained") and "your usual" in why, why


# ── AI coach and Todoist notes (fakes, no network) ─────────────────────────
class FakeTodoist:
    """Inbox notes: (time "hh:mm" today or a datetime, text[, already done[, recurring]])."""
    def __init__(self, notes):
        from types import SimpleNamespace as NS
        self.day = None
        self.notes = notes
        self.NS = NS
        self.completed = []
        self.updated = []
        self.labels = {}
        self.projects, self.plan = [], []

    def update_task(self, task_id, **kw):
        self.updated.append((task_id, kw))
        if "labels" in kw:
            self.labels[task_id] = kw["labels"]
        for t in getattr(self, "plan", []):
            if t.id == task_id:
                for k in ("description", "content"):
                    setattr(t, k, kw.get(k, getattr(t, k)))
        return True

    def _items(self):
        for i, n in enumerate(self.notes):
            when, text = n[0], n[1]
            if isinstance(when, str):
                when = dt.datetime.combine(self.day, dt.time(*map(int, when.split(":"))))
            done = (len(n) > 2 and n[2]) or f"t{i}" in self.completed
            due = self.NS(is_recurring=True, string="every thu") if len(n) > 3 and n[3] else None
            labels = self.labels.get(f"t{i}", list(n[4]) if len(n) > 4 else [])
            yield self.NS(id=f"t{i}", content=text, description="", project_id="inbox", created_at=when,
                          due=due, labels=labels), done

    def get_projects(self):
        yield [self.NS(id="p1", name="Work", is_inbox_project=False),
               self.NS(id="inbox", name="Inbox", is_inbox_project=True)] + self.projects

    def get_tasks(self, project_id=None, label=None):
        if project_id != "inbox":
            yield [t for t in self.plan if t.project_id == project_id and (not label or label in t.labels)
                   and t.id not in self.completed]
            return
        yield [t for t, done in self._items() if not done]

    def add_project(self, name):
        self.projects.append(self.NS(id=f"p{len(self.projects) + 2}", name=name, is_inbox_project=False))
        return self.projects[-1]

    def add_task(self, content, project_id=None, due_date=None, labels=None, description=None):
        self.plan.append(self.NS(id=f"plan{len(self.plan)}", content=content, project_id=project_id,
                                 due_date=due_date, labels=labels or [], description=description))
        return self.plan[-1]

    def delete_task(self, task_id):
        self.plan = [t for t in self.plan if t.id != task_id]

    def get_completed_tasks_by_completion_date(self, since, until):
        assert since.tzinfo is not None and until.tzinfo is not None
        work = self.NS(id="w1", content="finish report", description="", project_id="p1",
                       created_at=dt.datetime.combine(self.day, dt.time(7)), labels=[])
        yield [t for t, done in self._items() if done] + [work]

    def complete_task(self, task_id):
        self.completed.append(task_id)
        return True


NO_SCHEDULE = {"unavailable": [], "moves": [], "no_swim_until": "", "summary": "", "preferences": [],
               "notes_used": []}


class FakeClaude:
    """The day's decision answers `answer`; the schedule question answers `schedule`."""
    provider = "anthropic"

    def __init__(self, answer=None, fail=False, schedule=None):
        from types import SimpleNamespace as NS
        self.answer, self.fail, self.requests = answer, fail, []
        self.schedule, self.schedule_requests = schedule or NO_SCHEDULE, []
        self.messages = NS(create=self._create)

    def _create(self, **kw):
        from types import SimpleNamespace as NS
        from coach.ai import SCHEDULE_SYSTEM
        if kw.get("system") == SCHEDULE_SYSTEM:
            self.schedule_requests.append(kw)
            return NS(content=[NS(type="text", text=json.dumps(self.schedule))])
        self.requests.append(kw)
        if self.fail:
            raise RuntimeError("overloaded")
        return NS(content=[NS(type="text", text=json.dumps(self.answer))])


class FakeOpenAI:
    provider = "openai"

    def __init__(self, answer=None, fail=False, schedule=None):
        from types import SimpleNamespace as NS
        self.answer, self.fail, self.requests = answer, fail, []
        self.schedule, self.schedule_requests = schedule or NO_SCHEDULE, []
        self.chat = NS(completions=NS(create=self._create))

    def _create(self, **kw):
        from types import SimpleNamespace as NS
        if kw["response_format"]["json_schema"]["name"] == "schedule_changes":
            self.schedule_requests.append(kw)
            return NS(choices=[NS(message=NS(content=json.dumps(self.schedule), refusal=None))])
        self.requests.append(kw)
        if self.fail:
            raise RuntimeError("rate limited")
        return NS(choices=[NS(message=NS(content=json.dumps(self.answer), refusal=None))])


def _ai_day(answer=None, notes=(), fail=False, now=None, wait=False, api=None,
            client_cls=None, upload=True, todo=None):
    day = dt.date(2026, 10, 18)                     # Sunday: long run planned
    todo = todo or FakeTodoist(list(notes))
    todo.day = day
    claude = (client_cls or FakeClaude)(answer, fail)
    api = api or FakeGarmin(day)
    res = engine.run_day(api, CFG, day, notes_api=todo, ai_client=claude,
                         now=now or dt.datetime.combine(day, dt.time(9)), wait_for_sleep=wait, upload=upload)
    res["todo"] = todo
    return res, claude, api


def test_ai_coach_can_choose_rest_from_your_note():
    answer = {"decision": "rest", "sessions": [{"kind": "rest", "distance_km": None, "minutes": None}],
              "why": "Rest today: you mention knee pain, and running on it risks a longer layoff.",
              "coach_note": "Ice it and see how it feels tomorrow; an easy swim is fine if it doesn't hurt.",
              "notes_used": ["t0"]}
    with fresh() as tmp:
        res, claude, api = _ai_day(answer, notes=[("07:40", "knee hurts a bit"), ("08:05", "buy milk")])
    assert [s.kind for s in res["final"]] == ["rest"]
    rep = res["report"]
    assert rep.splitlines()[2] == "**Rest today: you mention knee pain, and running on it risks a longer layoff.**"
    assert "Decided by the AI coach" in rep and "“knee hurts a bit” (07:40)" in rep and "Taken into account" in rep
    sent = json.loads(claude.requests[0]["messages"][0]["content"].split("\n", 1)[1])
    assert sent["athlete_notes_today"][0]["text"] == "knee hurts a bit"
    assert sent["rule_proposal_today"] and sent["activities_last_3_weeks"] and sent["weekly_summary"]
    # a rest day is no workout on the watch: it's in the Todoist plan, which marks it as planned
    assert not api.uploaded
    task = next(t for t in res["todo"].plan if t.due_date == dt.date(2026, 10, 18))
    assert task.content == "Rest / mobility 20'" and task.description.startswith("Rest today")
    assert "Checked 09:00." in task.description
    assert res["todo"].completed == ["t0"]                  # the knee note, not "buy milk"
    # so the next scheduled run that morning knows it's done (and doesn't plan it again)
    with fresh():
        again = engine.run_day(api, CFG, dt.date(2026, 10, 18), notes_api=res["todo"], ai_client=FakeClaude(answer),
                               now=dt.datetime(2026, 10, 18, 9, 47), wait_for_sleep=True)
    assert again["status"] == "done" and "Rest / mobility" in again["report"]


def test_ai_coach_cannot_exceed_the_plan():
    answer = {"decision": "adjust", "why": "Feeling strong, go long.", "coach_note": "", "notes_used": [],
              "sessions": [{"kind": "run_long", "distance_km": 25, "minutes": None},
                           {"kind": "bike_quality", "distance_km": None, "minutes": 90}]}
    with fresh() as tmp:
        res, _, _ = _ai_day(answer)
    long_run = next(s for s in res["final"] if s.kind == "run_long")
    assert long_run.distance_km <= 13                       # the rule proposal's long run
    assert not any(s.kind == "bike_quality" for s in res["final"])
    assert any("Safety limit" in n for n in res["notes"])


def test_ai_failure_falls_back_to_rules():
    with fresh() as tmp:
        res, _, api = _ai_day(fail=True)
    assert any(s.kind == "run_long" for s in res["final"]) and api.uploaded
    assert "AI coach unavailable today (overloaded): rule-based plan used." in res["report"]


def test_new_note_after_planning_triggers_replan():
    answer = {"decision": "keep", "sessions": [{"kind": "run_long", "distance_km": 13, "minutes": None}],
              "why": "As planned.", "coach_note": "", "notes_used": []}
    with fresh() as tmp:
        day = dt.date(2026, 10, 18)
        at = lambda h: dt.datetime.combine(day, dt.time(h))
        res, _, _ = _ai_day(answer, notes=[("07:40", "slept ok")], wait=True, now=at(8))
        assert res["status"] == "planned"
        res, _, _ = _ai_day(answer, notes=[("07:40", "slept ok")], wait=True, now=at(9))
        assert res["status"] == "done"                      # nothing new
        res, claude, _ = _ai_day(answer, notes=[("07:40", "slept ok"), ("09:20", "legs very heavy")], wait=True, now=at(10))
        assert res["status"] == "planned"                   # new note → re-planned with it
        assert "legs very heavy" in claude.requests[0]["messages"][0]["content"]


def test_ai_never_adds_training_to_a_rest_day():
    from coach import ai
    from coach.planner import make_rest, phase_for
    phase = phase_for(dt.date(2026, 10, 19), CFG)
    out, _ = ai.apply_limits([{"kind": "bike_easy", "distance_km": None, "minutes": 45},
                              {"kind": "swim_technique", "distance_km": None, "minutes": None}],
                             [make_rest()], phase, 0)
    assert [s.kind for s in out] == ["rest"]


def test_openai_provider_and_note_completion():
    """OpenAI decides; only the training note is completed, and only on real runs."""
    answer = {"decision": "adjust", "sessions": [{"kind": "run_easy", "distance_km": 5, "minutes": None}],
              "why": "Easy 5 km: you say your legs feel heavy after the rides.", "coach_note": "Keep it chatty.",
              "notes_used": ["t1", "nonexistent"]}
    notes = [("07:10", "call the bank"), ("07:45", "legs heavy")]
    with fresh() as tmp:
        res, oai, _ = _ai_day(answer, notes=notes, client_cls=FakeOpenAI)
        assert [s.kind for s in res["final"]] == ["run_easy"] and res["final"][0].distance_km == 5
        assert oai.requests[0]["response_format"]["json_schema"]["strict"] is True
        assert res["todo"].completed == ["t1"]                    # not "call the bank", not unknown ids
        assert "Completed in Todoist: 1 note(s)" in res["report"]
        # a later re-plan the same day still knows the note it already used (it's completed in Todoist)
        res["todo"].notes.append(("09:30", "feeling better"))
        later, oai2, _ = _ai_day(answer, todo=res["todo"], client_cls=FakeOpenAI,
                                 now=dt.datetime.combine(dt.date(2026, 10, 18), dt.time(10)))
        sent = json.loads(oai2.requests[0]["messages"][1]["content"].split("\n", 1)[1])
        assert [(n["created"][11:16], n["text"]) for n in sent["earlier_notes_today"]] == [("07:45", "legs heavy")]
    with fresh() as tmp:                     # dry run: nothing completed
        res, _, _ = _ai_day(answer, notes=notes, client_cls=FakeOpenAI,
                            upload=False)
        assert res["todo"].completed == []


def test_ai_provider_selection():
    from coach import ai
    cfg = {"ai": {"provider": "auto"}}
    os.environ["OPENAI_API_KEY"] = "x"
    try:
        assert ai.provider(cfg) == "openai" and ai.model_for(cfg, "openai") == "gpt-5.5"
        os.environ["ANTHROPIC_API_KEY"] = "y"
        assert ai.provider({"ai": {"provider": "anthropic"}}) == "anthropic"
        assert ai.provider({"ai": {"enabled": False}}) is None
    finally:
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ.pop("ANTHROPIC_API_KEY", None)
    assert ai.provider(cfg) is None


def test_notes_from_the_last_14_hours_open_and_done():
    """At 08:00: last night's 22:00 note counts, a 40-day-old open one doesn't; done notes are context, not re-completed."""
    from coach.notes import recent_notes
    day = dt.date(2026, 10, 18)
    yesterday = day - dt.timedelta(days=1)
    todo = FakeTodoist([(dt.datetime.combine(day - dt.timedelta(days=40), dt.time(17)), "ancient note"),
                        (dt.datetime.combine(yesterday, dt.time(22)), "very tired after the ride"),
                        ("06:50", "slept badly", True),          # you ticked it off yourself
                        ("07:30", "left calf tight")])
    todo.day = day
    os.environ["TODOIST_API_TOKEN"] = "x"
    try:
        notes = recent_notes(CFG, dt.datetime.combine(day, dt.time(8)), api=todo)
    finally:
        os.environ.pop("TODOIST_API_TOKEN", None)
    assert [(n["text"], n["done"]) for n in notes] == [
        ("very tired after the ride", False), ("slept badly", True), ("left calf tight", False)]
    assert notes[0]["time"] == "Sat 22:00" and notes[2]["time"] == "07:30"
    answer = {"decision": "adjust", "sessions": [{"kind": "run_easy", "distance_km": 4, "minutes": None}],
              "why": "Easy 4 km: tight calf and a tiring ride yesterday.", "coach_note": "",
              "notes_used": ["t1", "t2", "t3"]}                   # t2 is already done
    with fresh() as tmp:
        res, claude, _ = _ai_day(answer, todo=todo,
                                 now=dt.datetime.combine(day, dt.time(8)))
    sent = json.loads(claude.requests[0]["messages"][0]["content"].split("\n", 1)[1])
    assert [n["text"] for n in sent["athlete_notes_today"]] == ["very tired after the ride", "left calf tight"]
    assert [(n["created"][11:16], n["text"]) for n in sent["earlier_notes_today"]] == [("06:50", "slept badly")]
    assert sorted(todo.completed) == ["t1", "t3"]                 # open ones it used; not the done one
    assert "“slept badly” (06:50, already done)" in res["report"]


def test_an_unread_open_note_counts_however_old_and_the_diary_needs_no_label():
    from coach.notes import recent_notes, diary
    day = dt.date(2026, 10, 18)
    todo = FakeTodoist([(dt.datetime.combine(day - dt.timedelta(days=2), dt.time(21)), "paro de correr hasta el viernes")])
    todo.day = day
    os.environ["TODOIST_API_TOKEN"] = "x"
    try:
        notes = recent_notes(CFG, dt.datetime.combine(day, dt.time(8)), api=todo)
    finally:
        os.environ.pop("TODOIST_API_TOKEN", None)
    assert [n["text"] for n in notes] == ["paro de correr hasta el viernes"]


def test_update_command_keeps_your_settings():
    """`coach update` on a "Use this template" copy: latest code, your config/data/schedule kept."""
    import shutil
    import subprocess
    from coach.update import run as update
    root = Path(__file__).resolve().parent.parent
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@x"),      # CI machines have no git identity
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@x")):
        os.environ.setdefault(k, v)
    git = lambda cwd, *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@x", *a],
                                         cwd=cwd, check=True, capture_output=True, text=True)
    with fresh() as tmp:
        tpl, mine = Path(tmp) / "template", Path(tmp) / "mine"
        for d in (tpl, mine):
            shutil.copytree(root / "coach", d / "coach", ignore=shutil.ignore_patterns("__pycache__"))
            (d / ".github" / "workflows").mkdir(parents=True)
            shutil.copy(root / ".github" / "workflows" / "coach.yml", d / ".github" / "workflows")
            shutil.copy(root / "config.yaml", d)
            git(d, "init", "-q", "-b", "main")
            git(d, "add", "-A")
            git(d, "commit", "-qm", "Initial commit")          # unrelated histories, like the template button
        import re
        cfg = re.sub(r"min_long_run_km: \S+", "min_long_run_km: 9", (mine / "config.yaml").read_text())
        cfg = re.sub(r'morning_check: "[^"]*"', 'morning_check: "08:00"', cfg)           # the test's own times, not the repo's
        cfg = re.sub(r'wait_for_sleep_until: "[^"]*"', 'wait_for_sleep_until: "10:00"', cfg)
        (mine / "config.yaml").write_text(cfg)
        wf = mine / ".github" / "workflows" / "coach.yml"
        flow = re.sub(r"TZ: \S+", "TZ: Asia/Tokyo", wf.read_text(), count=1)
        wf.write_text(re.sub(r'- cron: "[^"]*"', '- cron: "0 22-23,0-1 * * *"', flow, count=1))
        (mine / "data").mkdir()
        (mine / "data" / "garmin_tokens.enc").write_text("secret")
        git(mine, "add", "-A")
        git(mine, "commit", "-qm", "My setup")
        (tpl / "coach" / "why.py").write_text((tpl / "coach" / "why.py").read_text() + "\n# improved\n")
        twf = tpl / ".github" / "workflows" / "coach.yml"
        twf.write_text(twf.read_text().replace("TODOIST_API_TOKEN:", "NEW_SECRET: x\n      TODOIST_API_TOKEN:"))
        git(tpl, "commit", "-qam", "Improvement")
        assert update(mine, url=str(tpl)) == 0
        assert "min_long_run_km: 9" in (mine / "config.yaml").read_text()
        assert (mine / "data" / "garmin_tokens.enc").read_text() == "secret"
        flow = wf.read_text()
        # the schedule follows config.yaml's times in your time zone (08:00 check, 21:00 plan in Tokyo)
        assert "TZ: Asia/Tokyo" in flow and '"17,47 0-1,12-13,23 * * *"' in flow and "NEW_SECRET" in flow
        assert (mine / "coach" / "why.py").read_text().endswith("# improved\n")
        assert update(mine, url=str(tpl)) == 0                    # already up to date


def test_recurring_note_is_really_completed():
    """A note Todoist made recurring would just move to its next date: its date is removed first."""
    answer = {"decision": "rest", "sessions": [{"kind": "rest", "distance_km": None, "minutes": None}],
              "why": "Rest: heavy legs.", "coach_note": "", "notes_used": ["t0", "t1"]}
    with fresh() as tmp:
        res, _, _ = _ai_day(answer, notes=[("07:40", "legs heavy", False, True), ("07:50", "slept badly")])
    todo = res["todo"]
    assert todo.updated == [("t0", {"labels": ["coach"], "due_string": "no date"}),   # date removed: recurring
                            ("t1", {"labels": ["coach"]})]
    assert sorted(todo.completed) == ["t0", "t1"]


def test_training_diary_feeds_later_decisions():
    """A note used on Sunday is labelled in Todoist and comes back in the AI's notes_history on
    Wednesday, with what was trained around it and what the coach planned (from Garmin)."""
    sunday, wednesday = dt.date(2026, 10, 18), dt.date(2026, 10, 21)
    answer = {"decision": "keep", "sessions": [{"kind": "run_long", "distance_km": 10, "minutes": None}],
              "why": "As planned.", "coach_note": "", "notes_used": ["t0"]}
    with fresh():
        todo = FakeTodoist([(dt.datetime(2026, 10, 18, 7, 40), "legs heavy after two long rides"),
                            (dt.datetime(2026, 10, 18, 7, 50), "buy milk", True)])   # done by you: still one of your notes
        todo.day = sunday
        engine.run_day(FakeGarmin(sunday), CFG, sunday, notes_api=todo, ai_client=FakeClaude(answer),
                       now=dt.datetime.combine(sunday, dt.time(8)))
        assert todo.completed == ["t0"] and todo.labels["t0"] == ["coach"]
        todo.day = wednesday
        claude = FakeClaude(dict(answer, notes_used=[]))
        res = engine.run_day(FakeGarmin(wednesday), CFG, wednesday, notes_api=todo,
                             ai_client=claude, now=dt.datetime.combine(wednesday, dt.time(8)))
    sent = json.loads(claude.requests[0]["messages"][0]["content"].split("\n", 1)[1])
    hist = sent["notes_history"]
    assert [h["note"] for h in hist] == ["legs heavy after two long rides", "buy milk"]
    assert hist[0]["trained_day_before"] and hist[0]["readiness"] is not None
    assert [t.split(" ")[0] for t in hist[0]["coach_plan_that_day"]] == ["Long"]
    assert "Coach memory: 2 of your notes" in res["report"]


def test_yesterday_is_read_back_from_the_garmin_calendar():
    """No files: yesterday's plan is read from the workouts the coach put in the Garmin calendar."""
    from coach.calendar import Calendar
    mon, tue = dt.date(2026, 10, 12), dt.date(2026, 10, 13)
    with fresh():
        api = FakeGarmin(mon, good=False)                  # a bad day: Monday's plan gets cut
        first = engine.run_day(api, CFG, mon, now=dt.datetime(2026, 10, 12, 7, 42))
        back = Calendar(api, CFG).plan(mon)
        res = engine.run_day(FakeGarmin(tue), CFG, tue)
    uploaded = [s for s in first["final"] if s.steps]
    assert [e["session"]["kind"] for e in back] == [s.kind for s in uploaded]
    assert all(e["meta"]["r"] == first["readiness"]["score"] and e["meta"]["at"] == "07:42" for e in back)
    # everything that was planned, not just the running km
    assert f"- Planned: {' + '.join(s.title for s in uploaded)}" in res["report"]


def test_dashboard_hides_half_a_line_from_older_workouts():
    from coach.dashboard import _whole_lines
    assert _whole_lines("Session.\n\nRea…\n\nHalf marathon base") == "Session.\n\nHalf marathon base"
    assert _whole_lines("First. Second one. Thi…\n\nBase") == "First. Second one.\n\nBase"
    assert _whole_lines("2×: Plank 30\" · Dead b…") == "2×: Plank 30\" · Dead b…"
    assert _whole_lines("Nothing cut.\n\nBase") == "Nothing cut.\n\nBase"


def test_readiness_shows_once_even_if_one_session_lost_it():
    from coach import dashboard as D
    ready, base = "Readiness 74/100 · Ready\n• HRV low.\n• Load up.", "Half marathon base"
    head = "Why.\n\nFirst advice. Second advice."
    run, bike = f"{head}\n\n4 km in Z2.\n\n{ready}\n\n{base}", f"{head}\n\n5x5 in Z3.\n\n{ready}\n\n{base}"
    want = f"{head}\n\n## Run\n4 km in Z2.\n\n## Bike\n5x5 in Z3.\n\n## Core\nPlank.\n\n{ready}\n\n{base}"
    for core in (f"{head}\n\nPlank.\n\n{base}",                                               # cut off
                 f"Why.\n\nFirst advice.\n\nPlank.\n\nReadiness 74/100 · Ready\n\n{base}"):     # shortened
        assert D._merge_descriptions([("Run", run), ("Bike", bike), ("Core", core)]) == want
        assert D._merge_descriptions([("Core", core), ("Run", run), ("Bike", bike)]).count("Readiness") == 1


def test_descriptions_are_read_without_errors():
    from coach import dashboard as D
    class _Api:
        def get_workout_by_id(self, _): return {"description": "Session.\n\nRea…\n\nBase"}
    class _Cal: api = _Api()
    assert D._full_description(_Cal(), {"workoutId": 1}) == "Session.\n\nBase"


def test_long_descriptions_drop_whole_parts_never_half_words():
    from coach.calendar import fit, footer, read_description
    from coach.strength import make_strength
    s = make_strength("strength_core", engine.phase_for(dt.date(2026, 10, 14), CFG), 0)
    r = {"score": 74, "label": "🟢 Ready for the plan", "reasons": ["HRV is below your normal range.", "Load is up."]}
    foot = footer("Half marathon base (deload week) — Zürich Halbmarathon in 102 days", dt.datetime(2026, 12, 30, 7, 30), True, seen=0)
    note = " ".join(f"Advice sentence number {i} for the day, kept whole." for i in range(12))
    body = engine._workout_description(s, r, [], "Why today.", note, room=1000 - len(foot) - 2)
    desc = fit(body, foot)
    assert len(desc) <= 1000 and "…" not in desc
    assert s.brief in desc and "Readiness 74/100 · Ready for the plan" in desc and "Why today." in desc
    assert read_description(desc)["r"] == 74 and read_description(desc)["at"] == "07:30"
    assert "Advice sentence number 0 for the day, kept whole." in desc
    # with room for everything, nothing goes
    assert "• Load is up." in engine._workout_description(s, r, [], "Why today.", "Short.")
    assert fit("One line.\n" * 200, "").endswith("One line.")


def test_workout_description_is_readable_and_read_back():
    from coach.calendar import fit, footer, read_description, session_from
    desc = fit("x" * 2000, footer("Base — 10K in 60 days", dt.datetime(2026, 10, 11, 18, 31), False))
    assert len(desc) <= 1000 and "coach:" not in desc
    assert read_description(desc) == {"sr": 0, "at": "18:31"}
    api = FakeGarmin(dt.date(2026, 10, 18))
    with fresh():
        res = engine.run_day(api, CFG, dt.date(2026, 10, 18))
    text = api.uploaded[0]["description"]
    assert "coach:" not in text and "\n\nReadiness " in text and text.endswith(".")
    assert read_description(text)["r"] == res["readiness"]["score"]
    for title, kind, km in [("Quality · 5×1 km, 8 km", "run_quality", 8), ("Long run 12.5 km", "run_long", 12.5),
                            ("Easy run 6 km + 6 strides", "run_strides", 6), ("Easy ride 60'", "bike_easy", None),
                            ("Swim 12×100 hard", "swim_css", None), ("Rest / mobility 20'", "rest", None)]:
        got = session_from(title)
        assert (got["kind"], got["distance_km"]) == (kind, km), title


def test_plan_is_pushed_to_your_phone_when_a_topic_is_set():
    sent = []
    day = dt.date(2026, 10, 18)
    with fresh():
        os.environ.pop("NTFY_TOPIC", None)
        engine.run_day(FakeGarmin(day), CFG, day, poster=lambda url, p: sent.append(p))
        assert sent == []                                   # off unless you set it up
        os.environ["NTFY_TOPIC"] = "coach-test-topic"
        try:
            res = engine.run_day(FakeGarmin(day), CFG, day, poster=lambda url, p: sent.append((url, p)))
            engine.run_day(FakeGarmin(day), CFG, day, upload=False, poster=lambda url, p: sent.append(p))
        finally:
            os.environ.pop("NTFY_TOPIC")
    assert len(sent) == 1                                   # dry runs don't notify
    url, p = sent[0]
    assert url == "https://ntfy.sh" and p["topic"] == "coach-test-topic"
    assert p["title"].startswith("Today: Long run") and "Readiness" in p["message"]   # manual re-run, same plan
    assert "Sent to your phone and watch" in res["report"]


def _with_preview(days=6):
    return dict(CFG, garmin=dict(CFG["garmin"], preview_days=days))


def test_long_run_done_early_in_the_week_is_not_repeated():
    sunday = dt.date(2026, 10, 18)
    api = FakeGarmin(sunday)
    sat = "2026-10-17"
    api.acts = [a for a in api.acts if not a["startTimeLocal"].startswith(sat)] + [act(sat, "running", 13, 78)]
    with fresh():
        res = engine.run_day(api, CFG, sunday)
    assert not any(s.kind == "run_long" for s in res["final"])
    assert any(s.kind == "run_easy" for s in res["final"])
    assert "already did your long run this week (Saturday, 13 km), so this is an easy run of 8 km instead" in res["report"] and "more than planned" not in res["report"]
    assert "long run done Saturday, 13 km" in res["report"]


def test_rest_after_an_early_long_run_doesnt_mention_an_easy_run():
    cfg = dict(_with_preview(), athlete=dict(CFG["athlete"], no_runs_on_consecutive_days=True))
    for d in (dt.date(2026, 10, 18), dt.date(2026, 10, 17)):      # Sunday itself, and Sunday as Saturday's draft
        api = FakeGarmin(d)
        sat = "2026-10-17"
        api.acts = [a for a in api.acts if not a["startTimeLocal"].startswith(sat)] + [act(sat, "running", 13, 78)]
        with fresh():
            res = engine.run_day(api, cfg, d)
        assert "so this is an easy run" not in res["report"] and "Easy run: you already did" not in res["report"], d
        assert "you don't run two days in a row" in res["report"], d


def test_swim_done_earlier_in_the_week_is_dropped():
    friday = dt.date(2026, 10, 16)                       # template: technique swim on Friday
    api = FakeGarmin(friday)
    api.acts.append(act("2026-10-13", "lap_swimming", 1.5, 40))
    with fresh():
        res = engine.run_day(api, CFG, friday)
    assert not any(s.sport == "swim" for s in res["final"])
    assert "already swum 1× this week (1 planned), so this swim is dropped" in res["report"]
    assert "No swim: you've already swum as often as planned this week." in res["report"]


def test_quality_skipped_on_tuesday_moves_to_a_later_green_day():
    thursday = dt.date(2026, 10, 15)                     # template: Tuesday quality, Thursday strides
    api = FakeGarmin(thursday)
    api.acts = [a for a in api.acts if not a["startTimeLocal"].startswith("2026-10-13")]   # skipped Tuesday
    with fresh():
        res = engine.run_day(api, CFG, thursday)
    assert any(s.kind == "run_quality" for s in res["final"])
    assert "skipped this week's quality session" in res["report"]
    api = FakeGarmin(thursday)                           # Tuesday was run (moderate TE): no second quality
    with fresh():
        res = engine.run_day(api, CFG, thursday)
    assert not any(s.kind == "run_quality" for s in res["final"])


def test_drafts_show_the_week_ahead_and_are_replaced():
    monday = dt.date(2026, 10, 12)
    cfg = _with_preview(6)
    with fresh():
        api = FakeGarmin(monday)
        res = engine.run_day(api, cfg, monday, now=dt.datetime(2026, 10, 12, 8))
        drafts = [i for i in api.cal["items"] if i["title"].startswith("Coach draft ·")]
        assert sorted({i["date"] for i in drafts}) == [f"2026-10-{n}" for n in range(13, 19)]
        assert any(i["date"] == "2026-10-18" and "Long run" in i["title"] for i in drafts)
        assert "## Coming up" in res["report"] and "Drafts for the next 6 days" in res["report"]
        # the next morning: Tuesday's draft becomes the real workout, the drafts are redrawn once
        tue = dt.date(2026, 10, 13)
        api2 = FakeGarmin(tue)
        engine.run_day(api2, cfg, tue, now=dt.datetime(2026, 10, 13, 8))
        items = api2.cal["items"]
        on_tue = [i["title"] for i in items if i["date"] == "2026-10-13"]
        assert on_tue and all(t.startswith("Coach ·") for t in on_tue)
        for day in ("2026-10-14", "2026-10-18"):
            assert len([i for i in items if i["date"] == day]) == len({i["title"] for i in items if i["date"] == day})
        assert any(i["date"] == "2026-10-18" for i in items)
        assert not any(i["date"] == "2026-10-19" for i in items)   # Monday is a rest day: no workout for it


def test_drafts_follow_the_week_when_you_train_early():
    """Long run done on Saturday → Sunday's draft is an easy run, already on Saturday's plan."""
    saturday = dt.date(2026, 10, 17)
    api = FakeGarmin(saturday, today_acts=[act("2026-10-17", "running", 13, 78)])
    with fresh():
        res = engine.run_day(api, _with_preview(2), saturday, now=dt.datetime(2026, 10, 17, 18))
        sunday = [i["title"] for i in api.cal["items"] if i["date"] == "2026-10-18"]
    assert sunday and not any("Long run" in t for t in sunday), sunday


def test_evening_plans_tomorrow_and_the_morning_checks_it():
    """21:00: tomorrow's real workout from today's training. 08:00: checked with the sleep data;
    unchanged → no notification, changed → 'Changed:'. Scheduled runs act by local time."""
    sat, sun = dt.date(2026, 10, 17), dt.date(2026, 10, 18)
    sent = []
    poster = lambda url, p: sent.append(p["title"])
    os.environ["NTFY_TOPIC"] = "t"
    try:
        with fresh():
            # Saturday evening, after a 13 km long run today: Sunday's long run isn't repeated
            api = FakeGarmin(sat, today_acts=[act(sat.isoformat(), "running", 13, 78)])
            res = engine.scheduled(api, CFG, dt.datetime(2026, 10, 17, 21, 4), poster=poster)
            assert res["status"] == "planned" and "## Tomorrow" in res["report"]
            sun_items = [i for i in api.cal["items"] if i["date"] == "2026-10-18"]
            assert sun_items and all(i["title"].startswith("Coach ·") for i in sun_items)
            assert not any("Long run" in i["title"] for i in sun_items)
            desc = api.cal["workouts"][sun_items[0]["workoutId"]]["description"]
            assert "Planned the evening before (Sat 21:04)" in desc and "checked again in the morning" in desc
            assert "Readiness" not in desc            # no sleep data yet: the morning check adds it
            assert sent and sent[-1].startswith("Tomorrow: ")
            # a second evening trigger an hour later does nothing
            assert engine.scheduled(FakeGarmin(sat), CFG, dt.datetime(2026, 10, 17, 22, 2))["status"] == "done"
            # Sunday 07:05 (winter: the UTC cron hits 7:00 local): too early
            assert engine.scheduled(FakeGarmin(sun), CFG, dt.datetime(2026, 10, 18, 7, 5))["status"] == "early"
            # 08:03, good night: last night's plan stands, quietly
            n = len(sent)
            api = FakeGarmin(sun)
            api.acts = [a for a in api.acts if not a["startTimeLocal"].startswith("2026-10-17")] + \
                [act("2026-10-17", "running", 13, 78)]
            res = engine.scheduled(api, CFG, dt.datetime(2026, 10, 18, 8, 3), poster=poster)
            assert res["status"] == "planned" and "Last night's plan still stands" in res["report"]
            assert len(sent) == n
            # 09:00: already checked
            assert engine.scheduled(FakeGarmin(sun), CFG, dt.datetime(2026, 10, 18, 9))["status"] == "done"
        with fresh():
            engine.scheduled(FakeGarmin(sat), CFG, dt.datetime(2026, 10, 17, 21, 4), poster=poster)
            bad = FakeGarmin(sun, good=False)                    # a bad night: the plan changes, and says so
            res = engine.scheduled(bad, CFG, dt.datetime(2026, 10, 18, 8, 3), poster=poster)
            assert "Changed from last night's plan" in res["report"] and sent[-1].startswith("Changed: ")
    finally:
        os.environ.pop("NTFY_TOPIC")


def test_ai_gets_the_season_and_the_coming_days_evening_and_morning():
    """The AI sees every upcoming race, the phases until the next one, how the weeks are built and
    the next days of the plan; in the evening it plans tomorrow without sleep data."""
    sat = dt.date(2026, 10, 17)
    keep = {"decision": "keep", "sessions": [{"kind": "run_long", "distance_km": 12, "minutes": None}],
            "why": "Long run as planned.", "coach_note": "", "notes_used": []}
    claude = FakeClaude(keep)
    with fresh():
        res = engine.run_day(FakeGarmin(sat, synced=False), CFG, sat + dt.timedelta(days=1), evening=True,
                             ai_client=claude, now=dt.datetime(2026, 10, 17, 21))
    assert res["status"] == "planned" and "Planned without sleep data" not in res["report"]
    sent = json.loads(claude.requests[0]["messages"][0]["content"].split("\n", 1)[1])
    assert sent["planning"] == "tomorrow" and sent["today"] == "2026-10-18"
    season = sent["season"]
    assert [r["name"] for r in season["races"]] == ["Autumn 8.5 km race", "Spring half marathon",
                                                    "Summer sprint triathlon"]
    assert season["races"][2]["swim_bike_run_km"] == [0.75, 20, 5] and "not maintenance" in season["goal"]
    assert season["phases_by_week"][0]["week_of"] == "2026-10-12" and season["athlete"]["run_days_per_week"] == 3
    assert len(sent["coming_days"]) >= 6 and sent["coming_days"][0]["date"] == "2026-10-19"
    assert "Decided by the AI coach" in res["report"]
    from coach.ai import SYSTEM
    assert "coming_days" in SYSTEM and "season" in SYSTEM


def test_manual_run_after_the_evening_time_plans_tomorrow():
    from coach import __main__ as M, garmin_api as G
    real = (G.connect, G.save_cloud_tokens, M.dt)
    calls = []

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 17, 21, 30)

    class DT:
        datetime, date, timedelta, time = Clock, dt.date, dt.timedelta, dt.time
    try:
        G.connect, G.save_cloud_tokens, M.dt = (lambda *a, **k: "api"), (lambda a: None), DT
        M.run_day = lambda api, cfg, d, **kw: calls.append((d, kw.get("evening"))) or {"report": ""}
        M.main(["run", "--auto", "--dry-run", "--config", "tests/test_config.yaml"])
    finally:
        G.connect, G.save_cloud_tokens, M.dt = real
        from coach.engine import run_day
        M.run_day = run_day
    assert calls == [(dt.date(2026, 10, 18), True)]


def test_schedule_is_local_time_all_year():
    from coach.setup_wizard import cron_for
    assert cron_for("08:00", "Europe/Zurich", "10:00", "21:00") == "17,47 6-9,19-21 * * *"
    assert cron_for("08:00", "UTC", "10:00", "21:00") == "17,47 8-10,21-22 * * *"
    assert cron_for("08:00", "Australia/Sydney", "10:00", "21:00") == "17,47 0,10-12,21-23 * * *"


def test_long_and_custom_triathlons():
    from coach import setup_wizard
    from coach.planner import load_races, parse_legs
    assert parse_legs("1.5-40-10") == (1.5, 40.0, 10.0) and parse_legs("1,9/90/21,1") == (1.9, 90.0, 21.1)
    assert parse_legs("1.5-40") is None
    d1 = (dt.date.today() + dt.timedelta(days=150)).isoformat()
    d2 = (dt.date.today() + dt.timedelta(days=300)).isoformat()
    answers = iter(["1", "3", "", "Lake 70.3", "9", d1, "A", "Club tri", "11", "1.5-40", "1-30-7.5", d2, "B", ""])
    with fresh() as tmp:
        setup_wizard.run(Path(tmp), ask=lambda p: next(answers), suggestions={})
        cfg = yaml.safe_load((Path(tmp) / "config.yaml").read_text())
    assert [r["kind"] for r in cfg["races"]] == ["tri_half", "tri"]
    assert cfg["races"][1]["distances"] == "1-30-7.5"
    races = load_races(cfg)
    assert races[0].legs == (1.9, 90, 21.1) and races[1].legs == (1.0, 30.0, 7.5)
    # a 70.3 builds the long run towards ~18 km and the long ride beyond 2 h
    phase = phase_for(dt.date.fromisoformat(d1) - dt.timedelta(days=40), cfg)
    assert phase.focus == "tri" and phase.long_cap_km == 18
    from coach.planner import make_bike
    assert make_bike("bike_long", phase).duration_min > 120


def test_quality_runs_target_paces_from_your_fitness():
    from coach import paces as P
    from coach.planner import Phase, make_run
    from coach.workouts import to_garmin
    p = P.estimate(CFG, {"5k": 1325, "10k": 2760, "hm": 6120}, chronic_km=25)
    assert P.fmt(p["5k"]) == "4:25" and P.fmt(p["10k"]) == "4:36" and "race predictor" in p["source"]
    P.set_current(p)
    s = make_run("run_quality", 8, Phase("short", "base", "x", None, None, 1, False, 14), 0)
    assert s.title.startswith("Quality · Rolling 400s") and "400 m at 4:25/km, 400 m at 5:01/km" in s.detail
    steps = to_garmin(s, CFG, "x")["workoutSegments"][0]["workoutSteps"]
    assert steps[1]["endCondition"]["conditionTypeKey"] == "lap.button"        # after the warm-up: LAP to start
    rep = steps[2]["workoutSteps"][0]
    assert rep["targetType"]["workoutTargetTypeKey"] == "pace.zone"
    assert 1000 / rep["targetValueTwo"] < p["5k"] < 1000 / rep["targetValueOne"]
    over = make_run("run_quality", 9, Phase("short", "base", "x", None, None, 1, False, 14), 1)
    assert "1 km at 4:43/km, 1 km at 4:25/km" in over.detail          # over-unders
    # no prediction: estimated from the easy pace; little running lately: 3 % easier
    q = P.estimate(CFG, None, chronic_km=5)
    assert "easy pace" in q["source"] and "3 % easier" in q["source"]
    # a stale prediction far from the easy pace is ignored
    assert "easy pace" in P.estimate(CFG, {"5k": 900}, 25)["source"]


def test_notes_about_the_week_rearrange_it():
    """'Can't train on Sunday' (Tuesday): Sunday becomes rest and the long run moves, today and on
    later days too (the note is re-read from the Todoist diary). The week shows in Todoist."""
    tue, wed = dt.date(2026, 10, 13), dt.date(2026, 10, 14)
    sched = dict(NO_SCHEDULE, unavailable=["2026-10-18"], summary="No training on Sunday: long run moved.",
                 notes_used=["t0"])
    keep = {"decision": "keep", "sessions": [{"kind": "run_quality", "distance_km": 9, "minutes": None}],
            "why": "As planned.", "coach_note": "", "notes_used": []}
    cfg = _with_preview(7)
    with fresh():
        todo = FakeTodoist([(dt.datetime(2026, 10, 13, 7, 30), "I can't train on Sunday, family lunch"),
                            (dt.datetime(2026, 10, 13, 7, 40), "buy milk")])
        todo.day = tue
        todo.add_task("my own reminder", project_id=None)          # not in the plan project: untouched
        claude = FakeClaude(keep, schedule=sched)
        api = FakeGarmin(tue)
        res = engine.run_day(api, cfg, tue, notes_api=todo, ai_client=claude, now=dt.datetime(2026, 10, 13, 8))
        sent = json.loads(claude.schedule_requests[0]["messages"][0]["content"].split("\n", 1)[1])
        assert [n["text"] for n in sent["open_notes"]][0].startswith("I can't train on Sunday")
        sunday = [i["title"] for i in api.cal["items"] if i["date"] == "2026-10-18"]
        assert sunday == []                    # rest: no workout in Garmin
        long_day = [i["date"] for i in api.cal["items"] if "Long run" in i["title"]]
        assert long_day and long_day[0] < "2026-10-18"
        assert "## Your notes about the week" in res["report"] and "No training: Sun 18/10" in res["report"]
        assert todo.completed == ["t0"] and todo.labels["t0"] == ["coach"]        # not "buy milk"
        plan = [t for t in todo.plan if "coach-plan" in t.labels]
        assert len(plan) == 8 and plan[0].due_date == tue and plan[-1].due_date == dt.date(2026, 10, 20)
        assert "The next 8 days are in your Todoist" in res["report"]
        # Wednesday: the note is now in the diary (done, labelled) and still applies
        todo.day = wed
        claude2 = FakeClaude(keep, schedule=dict(sched, notes_used=[]))
        engine.run_day(FakeGarmin(wed), cfg, wed, notes_api=todo, ai_client=claude2,
                       now=dt.datetime(2026, 10, 14, 8))
        sent = json.loads(claude2.schedule_requests[0]["messages"][0]["content"].split("\n", 1)[1])
        assert any("can't train on Sunday" in e["text"] for e in sent["earlier_notes"])
        open_plan = [t for t in todo.plan if "coach-plan" in t.labels and t.id not in todo.completed]
        assert len(open_plan) == 8 and open_plan[0].due_date == wed          # replaced, not added
        done = [t for t in todo.plan if t.id in todo.completed]
        assert [t.due_date for t in done] == [tue]                           # yesterday: completed, not overdue
    # unknown or out-of-range dates and note ids from the AI are ignored
    from coach import ai
    bad = FakeClaude(schedule=dict(NO_SCHEDULE, unavailable=["2025-01-01", "soon"], notes_used=["zzz"],
                                   moves=[{"kind": "run_long", "date": "2026-10-17"}]))
    out = ai.schedule_changes(CFG, {"today": "2026-10-13", "until": "2026-10-26", "open_notes": []}, client=bad)
    assert out["unavailable"] == set() and out["notes_used"] == [] and out["moves"] == [("run_long", dt.date(2026, 10, 17))]


def test_evening_notification_lists_the_week():
    sat = dt.date(2026, 10, 17)
    sent = []
    os.environ["NTFY_TOPIC"] = "t"
    try:
        with fresh():
            engine.scheduled(FakeGarmin(sat), _with_preview(7), dt.datetime(2026, 10, 17, 21, 2),
                             poster=lambda url, p: sent.append(p))
    finally:
        os.environ.pop("NTFY_TOPIC")
    assert sent[0]["title"].startswith("Tomorrow: ")
    msg = sent[0]["message"]
    assert "Next:" not in msg and ";" not in msg.split("\n\n")[-1]
    days = msg.split("\n\n")[-1].splitlines()                    # the 6 days after tomorrow, one per line
    assert len(days) == 7 and all(d[:3] in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun") and d[3] == ":"
                                  for d in days), days


def test_doubles_and_race_specific_long_runs():
    """Performance weeks: run intervals + a recovery spin on the same day, both uploaded;
    long runs in build/specific phases finish at goal pace."""
    from coach import paces as P
    from coach.planner import Phase, make_run
    tue = dt.date(2026, 10, 13)
    cfg = dict(CFG, weekly_templates=dict(CFG["weekly_templates"],
                                          run_focus=dict(CFG["weekly_templates"]["run_focus"],
                                                         tue=["run_quality", "bike_spin"],
                                                         wed=["bike_quality"])))
    with fresh():
        api = FakeGarmin(tue)
        res = engine.run_day(api, cfg, tue)
    kinds = [s.kind for s in res["final"]]
    assert kinds == ["run_quality", "bike_spin"]
    assert [w["workoutName"] for w in api.uploaded] == [f"Coach · {s.title}" for s in res["final"]]
    assert res["final"][1].title == "Recovery spin 35'"
    P.set_current(P.estimate(CFG, {"5k": 1325, "10k": 2760, "hm": 6120}, 25))
    lr = make_run("run_long", 16, Phase("half", "build", "x", None, None, 1, False, 18))
    assert lr.steps[-1]["pace"] == "hm" and "last 2.5 km at half-marathon pace (4:50/km)" in lr.detail
    base = make_run("run_long", 16, Phase("half", "base", "x", None, None, 1, False, 18))
    assert all(st.get("pace") is None for st in base.steps)
    # a tired (orange) day keeps the recovery spin as it is
    from coach.adjust import adjust
    from coach.planner import make_bike
    out, _ = adjust([make_bike("bike_spin", Phase("short", "base", "x", None, None, 1, False, 14))],
                    {"level": "orange", "score": 40, "reasons": [], "flags": {}}, {}, 
                    Phase("short", "base", "x", None, None, 1, False, 14), [])
    assert out[0].kind == "bike_spin"


def test_evening_ticks_off_today_so_tomorrow_is_on_top():
    from coach.notes import PLAN_MARK
    mon = dt.date(2026, 10, 12)
    with fresh():
        todo = FakeTodoist([])
        todo.day = mon
        engine.run_day(FakeGarmin(mon), _with_preview(7), mon, notes_api=todo, now=dt.datetime(2026, 10, 12, 8))
        assert min(t.due_date for t in todo.plan) == mon
        engine.scheduled(FakeGarmin(mon), _with_preview(7), dt.datetime(2026, 10, 12, 21, 3), notes_api=todo)
    open_plan = [t for t in todo.plan if t.id not in todo.completed]
    assert min(t.due_date for t in open_plan) == mon + dt.timedelta(days=1)
    assert [t.due_date for t in todo.plan if t.id in todo.completed] == [mon]
    assert all(t.description.endswith(PLAN_MARK) for t in open_plan)


def test_easy_runs_not_shorter_than_your_usual_run():
    """Back to running after a cycling block: one 6 km run last week (after a long ride), long-run
    minimum 8 km. The old split gave 10 km = 8 km long run + 2 × 4 km; now no run is under 6 km."""
    tue = dt.date(2026, 10, 13)
    api = FakeGarmin(tue)
    api.acts = [act("2026-10-04", "road_biking", 90, 210), act("2026-10-04", "running", 6, 36),
                act("2026-10-08", "road_biking", 40, 90), act("2026-09-27", "road_biking", 70, 160),
                act("2026-09-20", "running", 4.2, 26)]
    cfg = dict(CFG, min_long_run_km=8, weekly_templates=dict(CFG["weekly_templates"],
               run_focus=dict(CFG["weekly_templates"]["run_focus"], tue=["run_quality", "bike_spin"])))
    with fresh():
        res = engine.run_day(api, cfg, tue)
    run = next(s for s in res["final"] if s.sport == "run")
    assert run.distance_km >= 5, run.title          # your usual 6 km run, maybe trimmed by readiness
    assert "Week raised from 10 to" in res["report"] and "usual run lately (" in res["report"]
    from coach.planner import compute_week_target
    wt = compute_week_target([a | {} for a in [
        {"date": "2026-10-04", "sport": "run", "distance_km": 6, "duration_min": 36}]], tue, cfg)
    assert wt["return_mode"] and wt["typical_run_km"] == 6


def test_lasting_preferences_are_kept_in_todoist_and_reach_the_ai():
    tue, wed = dt.date(2026, 10, 13), dt.date(2026, 10, 14)
    keep = {"decision": "keep", "sessions": [{"kind": "run_easy", "distance_km": 6, "minutes": None}],
            "why": "As planned.", "coach_note": "", "notes_used": []}
    with fresh():
        todo = FakeTodoist([(dt.datetime(2026, 10, 13, 12, 30), "next time give me 1 minute before the strides")])
        todo.day = tue
        pref = ["Walk or jog easy for 1' before the strides."]
        claude = FakeClaude(keep, schedule=dict(NO_SCHEDULE, preferences=pref, notes_used=["t0"]))
        res = engine.run_day(FakeGarmin(tue), CFG, tue, notes_api=todo, ai_client=claude,
                             now=dt.datetime(2026, 10, 13, 13))
        assert "## Saved to your coach preferences" in res["report"] and pref[0] in res["report"]
        assert todo.completed == ["t0"]
        task = next(t for t in todo.plan if t.content == "📌 Coach preferences")
        assert task.description == "• " + pref[0] and task.due_date is None
        # the next day: read back from Todoist, passed to both AI questions
        todo.day = wed
        claude2 = FakeClaude(keep, schedule=dict(NO_SCHEDULE, preferences=pref))
        res = engine.run_day(FakeGarmin(wed), CFG, wed, notes_api=todo, ai_client=claude2,
                             now=dt.datetime(2026, 10, 14, 8))
        sent = json.loads(claude2.requests[0]["messages"][0]["content"].split("\n", 1)[1])
        assert sent["athlete_preferences"] == pref
        assert len([t for t in todo.plan if t.content == "📌 Coach preferences"]) == 1
        assert "<summary>What the AI coach saw</summary>" in res["report"] and '"athlete_preferences"' in res["report"]
    from coach.planner import Phase, make_run
    strides = make_run("run_strides", 6, Phase("short", "base", "x", None, None, 1, False, 14))
    assert strides.steps[2] == {"type": "recovery", "end": "time", "value": 60, "zone": 1}


def test_strides_run_beeps_at_the_distance_and_waits_for_the_lap_button():
    """Easy run + strides: the watch beeps at the distance but doesn't stop the run (an open step follows),
    then 1' rest, then it waits for LAP before the strides; Garmin gets lap.button steps without a value."""
    from coach.planner import Phase, make_run, steps_km, describe_steps
    from coach.workouts import to_garmin
    s = make_run("run_strides", 6, Phase("short", "base", "x", None, None, 1, False, 14))
    assert [st.get("end") for st in s.steps] == ["distance", "lap", "time", "lap", None], s.steps
    assert s.steps[0]["zone"] == 2 and s.steps[1]["zone"] == 2          # running on stays in Z2
    assert "beeps at" in s.detail and "press LAP" in s.detail and steps_km(s.steps) > 5
    g = to_garmin(s, CFG, "x")["workoutSegments"][0]["workoutSteps"]
    assert [x["endCondition"]["conditionTypeKey"] for x in g[:4]] == ["distance", "lap.button", "time", "lap.button"]
    assert g[1]["endConditionValue"] is None and g[3]["endConditionValue"] is None
    assert g[0]["endConditionValue"] == s.steps[0]["value"] and g[1]["description"].endswith("LAP to finish")
    assert "Press LAP" in describe_steps(s.steps)
    # a quality run: LAP after the warm-up, and the estimated distance doesn't change
    q = make_run("run_quality", 8, Phase("short", "base", "x", None, None, 1, False, 14), 0)
    assert q.steps[1]["end"] == "lap" and q.steps[0]["type"] == "warmup"


def test_rides_are_at_least_30_minutes():
    """'I could swim today' → AI picks a swim + 20' spin: the spin becomes 30'."""
    wed = dt.date(2026, 10, 14)
    answer = {"decision": "adjust", "why": "Easy swim and spin.", "coach_note": "", "notes_used": [],
              "sessions": [{"kind": "swim_technique", "distance_km": 1.3, "minutes": None},
                           {"kind": "bike_spin", "distance_km": None, "minutes": 20}]}
    cfg = dict(CFG, weekly_templates=dict(CFG["weekly_templates"],
               run_focus=dict(CFG["weekly_templates"]["run_focus"], wed=["bike_quality"])))
    with fresh():
        res = engine.run_day(FakeGarmin(wed), cfg, wed, ai_client=FakeClaude(answer))
    spin = next(s for s in res["final"] if s.sport == "bike")
    assert spin.duration_min == 30 and "shorter rides aren't worth" in res["report"]


def test_ride_to_the_pool_is_not_training():
    """A recorded 10' ride to the pool doesn't count as today's planned ride or as yesterday's."""
    wed = dt.date(2026, 10, 14)
    cfg = dict(CFG, weekly_templates=dict(CFG["weekly_templates"],
               run_focus=dict(CFG["weekly_templates"]["run_focus"], wed=["bike_quality"])))
    api = FakeGarmin(wed, today_acts=[act("2026-10-14", "road_biking", 3, 10)])
    with fresh():
        res = engine.run_day(api, cfg, wed)
    assert any(s.sport == "bike" for s in res["final"]) and "Already done today" not in res["report"]
    from coach.readiness import compliance
    c = compliance([{"title": "Bike 5×5' tempo", "sport": "bike", "kind": "bike_quality", "intensity": "hard"}],
                   [{"sport": "bike", "name": "ride", "distance_km": 3, "duration_min": 10}])
    assert c["missed"] == ["Bike 5×5' tempo"]


def test_swims_build_up_from_what_you_actually_swam():
    """Planned 1300 m, swam 300 m, rest, 100 m, rest, 100 m: the next swim is sized to that."""
    from coach.garmin_api import swim_intervals
    laps = {"lapDTOs": [
        {"startTimeGMT": "2026-10-14T10:00:00", "duration": 420, "distance": 300, "numberOfActiveLengths": 12},
        {"startTimeGMT": "2026-10-14T10:07:00", "duration": 30, "distance": 0, "numberOfActiveLengths": 0},
        {"startTimeGMT": "2026-10-14T10:07:30", "duration": 140, "distance": 100, "numberOfActiveLengths": 4},
        {"startTimeGMT": "2026-10-14T10:11:00", "duration": 140, "distance": 100, "numberOfActiveLengths": 4},
    ]}
    info = swim_intervals(laps)
    assert info["swum_m"] == 500 and info["longest_m"] == 300 and info["stops"] == 2
    assert info["intervals"].startswith('300 m · rest 30" · 100 m · rest 70"')
    fri = dt.date(2026, 10, 23)                          # next Friday: optional technique swim
    api = FakeGarmin(fri, swims=False)
    swim_act = act("2026-10-14", "lap_swimming", 0.5, 20)
    api.acts.append(swim_act)
    api.splits = {swim_act["activityId"]: laps}
    claude = FakeClaude({"decision": "keep", "sessions": [{"kind": "swim_technique", "distance_km": 0.6,
                                                          "minutes": None}],
                         "why": "x", "coach_note": "", "notes_used": []})
    with fresh():
        res = engine.run_day(api, CFG, fri, ai_client=claude)
    sw = next(s for s in res["final"] if s.sport == "swim")
    assert sw.distance_km <= 0.6 and "Build-up swim" in sw.title and "×100" in sw.detail
    sent = json.loads(claude.requests[0]["messages"][0]["content"].split("\n", 1)[1])
    done = next(a for a in sent["activities_last_3_weeks"] if a["sport"] == "swim" and a["date"] == "2026-10-14")
    assert done["swum_m"] == 500 and done["stops"] == 2 and sent["swim_capacity"]["cap_m"] == 600
    from coach.readiness import compliance
    c = compliance([{"title": "Technique swim 1300 m", "sport": "swim", "kind": "swim_technique", "intensity": "easy",
                     "distance_km": 1.3}], [{"sport": "swim", "name": "Pool", "distance_km": 0.5, "duration_min": 20}])
    assert c["vs_plan"] == [{"planned": "Technique swim 1300 m", "planned_km": 1.3, "planned_min": None,
                             "done_km": 0.5, "done_min": 20}]
    # no recent swims: a short restart, not 1300 m
    from coach.planner import swim_capacity
    assert swim_capacity([], fri)["cap_m"] == 600


def test_strength_sessions_for_a_home_gym():
    from coach import strength as S
    from coach.planner import Phase
    from coach.workouts import to_garmin
    from coach.adjust import adjust
    S.set_loads({"strength": {"loads": {"front_squat": 32, "hip_thrust": 12, "dumbbell": 10}, "max_bar_kg": 48}})
    base = Phase("short", "base", "x", None, None, 1, False, 14)
    s = S.make_strength("strength", base, 0)
    assert s.sport == "strength" and "Front squat · 8 reps @ 32 kg" in s.detail and "Front squat 8 @ 32 kg" in s.brief and 25 <= s.duration_min <= 65
    assert "Front squat · 8 reps @ 34 kg" in S.make_strength("strength", base, 2).detail      # +2 kg a week
    assert S.make_strength("strength", base, 0).detail != S.make_strength("strength", base, 1).detail      # the block waves: reps change week to week
    assert S.make_strength("strength_core", base, 0).detail != S.make_strength("strength_core", base, 2).detail
    assert "Deload" in S.make_strength("strength", base, 3).detail or "Deload" in str(S.make_strength("strength", base, 3).tip)
    assert "@ 32 kg" in S.make_strength("strength", base, 3).detail                           # deload week
    S.set_loads({"strength": {"loads": {"front_squat": 46}, "max_bar_kg": 48}})
    assert "@ 48 kg" in S.make_strength("strength", base, 2).detail                           # what you can load
    power = S.make_strength("strength", Phase("half", "build", "x", None, None, 1, False, 18), 0)
    assert power.title.startswith("Strength · power") and "Box jump" in power.detail
    assert S.make_strength("strength", Phase("short", "taper", "x", None, None, 1, False, 11)).kind == "strength_core"
    w = to_garmin(s, CFG, "x")
    assert w["sportType"]["sportTypeKey"] == "strength_training" and w["estimatedDurationInSecs"] == s.duration_min * 60
    step = w["workoutSegments"][0]["workoutSteps"][1]["workoutSteps"][0]
    # each exercise is Garmin's own: the watch shows its name, counts the reps and shows the weight
    assert step["endCondition"]["conditionTypeKey"] == "reps" and step["endConditionValue"] == 8
    assert (step["category"], step["exerciseName"]) == ("SQUAT", "BARBELL_FRONT_SQUAT")
    assert step["weightValue"] == 32000.0 and step["weightUnit"]["unitKey"] == "kilogram"
    assert "Bar on the front of the shoulders" in step["description"]      # how to do it
    from coach.strength import HOW
    assert all(len(v) <= 100 for v in HOW.values())
    core = S.make_strength("strength_core", base, 0)
    assert "• Prone Y raise: Face down, forehead on a towel" in core.how
    assert all(f"• Prone {x} raise · 8 reps" in core.detail for x in "YTW")      # 8 of each
    # one side at a time: a step per side on the watch; alternating: one set counting both
    calf = [x for st in s.steps for x in st.get("steps", []) if x.get("note", "").startswith("Single-leg calf")]
    assert [x["note"] for x in calf] == ["Single-leg calf raise · 24 reps: 12 one side, then 12 the other @ 10 kg"]
    assert all(x["value"] == 24 and x["how"].startswith("12+12 · 10 kg · ") for x in calf)      # one step, 12 + 12
    assert "• Single-leg calf raise · 24 reps: 12 one side, then 12 the other @ 10 kg" in s.detail and "Single-leg calf raise 12+12 @ 10 kg" in s.brief
    assert [x["value"] for st in s.steps for x in st.get("steps", []) if x.get("note", "").startswith("Side plank")] == [40, 40]   # timed: still one step per side
    assert "• Single-arm snatch · 20 reps, alternating hands (switch at the floor) @ 10 kg" in core.detail and "Single-arm snatch 20 alt. @ 10 kg" in core.brief
    from coach.strength import GARMIN_EXERCISE
    from garminconnect.exercises import _RAW
    known = {(r[1], r[2]) for r in _RAW}             # rows may gain trailing fields in newer garminconnect
    assert all(e in ("", c) or (c, e) in known for c, e in GARMIN_EXERCISE.values())     # (PLYO, PLYO) is the generic one
    # tired: lower-body strength becomes strength & core (amber) or is dropped (orange)
    amber, _ = adjust([s], {"level": "amber", "score": 60, "reasons": [], "flags": {}}, {}, base, [])
    assert [x.kind for x in amber] == ["strength_core"]
    orange, _ = adjust([s], {"level": "orange", "score": 40, "reasons": [], "flags": {}}, {}, base, [])
    assert not any(x.sport == "strength" for x in orange)
    # in a week: uploaded next to the bike intervals
    wed = dt.date(2026, 10, 14)
    cfg = dict(CFG, weekly_templates=dict(CFG["weekly_templates"],
               run_focus=dict(CFG["weekly_templates"]["run_focus"], wed=["bike_quality", "strength"])))
    with fresh():
        api = FakeGarmin(wed)
        res = engine.run_day(api, cfg, wed)
    assert [x.sport for x in res["final"]] == ["bike", "strength"]
    assert any(u["workoutName"].startswith("Coach · Strength") for u in api.uploaded)
    from coach.calendar import session_from
    assert session_from("Strength & core 33'")["kind"] == "strength_core"


def test_late_evening_run_after_midnight_still_plans_the_day():
    """GitHub ran the 21:00 schedule at 01:14: today isn't planned yet, so it's planned now."""
    wed = dt.date(2026, 10, 14)
    with fresh():
        res = engine.scheduled(FakeGarmin(wed), CFG, dt.datetime(2026, 10, 14, 1, 14))
        assert res["status"] == "planned" and "## Tomorrow" in res["report"]
        # planned: a later early run does nothing, and the morning check revisits it
        assert engine.scheduled(FakeGarmin(wed), CFG, dt.datetime(2026, 10, 14, 1, 47))["status"] == "early"


def test_plan_lists_only_what_to_train_and_strength_reads_line_by_line():
    wed = dt.date(2026, 10, 14)
    cfg = dict(CFG, weekly_templates=dict(CFG["weekly_templates"],
               run_focus=dict(CFG["weekly_templates"]["run_focus"], wed=["bike_quality", "strength"])))
    api = FakeGarmin(wed, today_acts=[act("2026-10-14", "lap_swimming", 0.5, 20)])
    api.acts[-1]["activityName"] = "Lunch Swim"
    todo = FakeTodoist([])
    todo.day = wed
    with fresh():
        engine.run_day(api, cfg, wed, notes_api=todo, now=dt.datetime(2026, 10, 14, 13, 37))
    task = next(t for t in todo.plan if t.due_date == wed)
    assert task.content.startswith("Bike") and "Lunch Swim" not in task.content     # an unplanned swim isn't listed
    lines = task.description.splitlines()
    assert "• Front squat · 8 reps @ 30 kg" in lines
    assert any(x.startswith("3 rounds (90\" rest") for x in lines)
    from coach.notify import message
    from coach.planner import make_rest
    title, _ = message([make_rest()], "", "", {"score": 70}, done=["Technique swim 1300 m"])
    assert title == "Today: Technique swim 1300 m + Rest / mobility 20'"


def test_replanning_keeps_sessions_already_done():
    """Morning plan: swim + bike. You swim, then the plan is updated at noon: the swim stays in the
    calendar as it was (done), only what's left is replaced."""
    wed = dt.date(2026, 10, 14)
    cfg = dict(CFG, weekly_templates=dict(CFG["weekly_templates"],
               run_focus=dict(CFG["weekly_templates"]["run_focus"], wed=["swim_technique", "bike_quality"])))
    todo = FakeTodoist([])
    todo.day = wed
    with fresh():
        api = FakeGarmin(wed)
        engine.run_day(api, cfg, wed, now=dt.datetime(2026, 10, 14, 8), notes_api=todo)
        swim_item = next(i for i in api.cal["items"] if i["date"] == "2026-10-14" and "swim" in i["title"].lower())
        later = FakeGarmin(wed, today_acts=[act("2026-10-14", "lap_swimming", 0.5, 20)])
        res = engine.run_day(later, cfg, wed, now=dt.datetime(2026, 10, 14, 13, 37), notes_api=todo)
        today = [i for i in later.cal["items"] if i["date"] == "2026-10-14"]
        assert swim_item in today                                   # untouched
        assert ("sched", swim_item["id"]) not in later.deleted
        assert "Kept as they were (already done today)" in res["report"]
    task = next(t for t in todo.plan if t.due_date == wed and t.id not in todo.completed)
    assert "swim" in task.content.lower() and "✓" not in task.content and "done" not in task.content.lower()


def test_intervals_start_with_the_run_to_the_track_or_path():
    from coach import paces as P
    from coach.planner import Phase, make_run, set_venues
    from coach.workouts import to_garmin
    P.set_current(P.estimate(CFG, {"5k": 1325, "10k": 2760, "hm": 6120}, 25))
    set_venues({"athlete": {"track_warmup_km": 2.5, "path_warmup_km": 3}})
    try:
        track = make_run("run_quality", 9, Phase("short", "base", "x", None, None, 1, False, 14), 0)   # rolling 400s
        lines = track.detail.splitlines()
        assert lines[0] == "2.5 km easy (easy run to the track)" and lines[-2] == "2.5 km easy (easy run home)"
        assert track.steps[0]["end"] == "distance" and track.steps[0]["value"] == 2500
        assert 8 <= track.distance_km <= 10
        path = make_run("run_quality", 10, Phase("half", "build", "x", None, None, 1, False, 18), 0)  # cruise intervals
        assert path.detail.startswith("3 km easy (easy run to your flat path)")
        step = to_garmin(track, CFG, "x")["workoutSegments"][0]["workoutSteps"][0]
        assert step["endCondition"]["conditionTypeKey"] == "distance" and step["description"] == "easy run to the track"
    finally:
        set_venues({})
    assert make_run("run_quality", 9, Phase("short", "base", "x", None, None, 1, False, 14), 0).detail.startswith("15' easy")


def test_rest_day_has_no_workout_but_is_planned_once():
    """Monday is a rest day: nothing goes to the watch, and the later evening runs
    know it's planned (from its Todoist task) instead of planning it again."""
    sun, mon = dt.date(2026, 10, 18), dt.date(2026, 10, 19)
    with fresh():
        todo = FakeTodoist([])
        todo.day = sun
        api = FakeGarmin(sun)
        res = engine.scheduled(api, CFG, dt.datetime(2026, 10, 18, 21, 17), notes_api=todo, ai_client=FakeClaude())
        assert [s.kind for s in res["final"]] == ["rest"]
        assert not [i for i in api.cal["items"] if i["date"] == mon.isoformat()]
        task = next(t for t in todo.plan if t.due_date == mon)
        assert "Planned the evening before" in task.description
        again = engine.scheduled(api, CFG, dt.datetime(2026, 10, 18, 21, 47), notes_api=todo, ai_client=FakeClaude())
        assert again["status"] == "done" and "already planned" in again["report"]


def test_rides_only_in_strava_count_as_training():
    """A MyWhoosh ride reaches Strava but not Garmin: the coach reads Strava, adds
    it (not the ones Garmin already has) and today's planned ride is done."""
    from coach import strava as S
    d = dt.date(2026, 10, 14)
    calls = []

    def http(url, data=None, token=None):
        calls.append(url)
        if "oauth" in url:
            return {"access_token": "a", "refresh_token": "r"}
        return [{"id": 1, "name": "MyWhoosh ride", "sport_type": "VirtualRide", "start_date_local": "2026-10-14T16:00:00Z",
                 "distance": 30000, "moving_time": 55 * 60, "average_heartrate": 135, "average_watts": 180},
                # the same run as Garmin's (started 2' later on the phone): not added twice
                {"id": 2, "name": "Morning run", "sport_type": "Run", "start_date_local": "2026-10-13T07:02:00Z",
                 "distance": 7000, "moving_time": 42 * 60}]
    old = {k: os.environ.get(k) for k in S.ENV + ("GARMIN_TOKENS_KEY",)}
    try:
        for k in S.ENV:
            os.environ[k] = "x"
        os.environ.pop("GARMIN_TOKENS_KEY", None)
        with fresh():
            api = FakeGarmin(d)
            base = engine.run_day(api, CFG, d, now=dt.datetime(2026, 10, 14, 17), upload=False,
                                  strava_http=lambda *a, **k: [] if "athlete" in a[0] else {"access_token": "a"})
            res = engine.run_day(api, CFG, d, now=dt.datetime(2026, 10, 14, 17), upload=False, strava_http=http)
    finally:
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    assert [s.sport for s in base["final"]] == ["bike"]          # without it: today's ride still to do
    assert not any(s.sport == "bike" for s in res["final"])      # with it: done
    assert "Only in Strava (not in Garmin), counted as training: Wed MyWhoosh ride (55')" in res["report"]
    assert "Morning run" not in res["report"].split("Only in Strava")[1]
    garmin = [{"date": "2026-10-13", "start": "2026-10-13T07:00:00", "sport": "run", "duration_min": 42}]
    merged, extra = S.merge(garmin, [S.normalize({"sport_type": "Run", "start_date_local": "2026-10-13T07:02:00Z",
                                                  "moving_time": 2520})])
    assert len(merged) == 1 and not extra


def test_a_checked_day_stays_as_planned_even_after_training():
    """Once today's plan was checked, later runs during the day never change it (you may be
    training it right now): only a new note or a manual re-plan does."""
    d = dt.date(2026, 10, 14)                         # Wednesday: a ride in the plan
    sent = []
    with fresh():
        todo = FakeTodoist([])
        todo.day = d
        first = engine.run_day(FakeGarmin(d), CFG, d, notes_api=todo, now=dt.datetime(2026, 10, 14, 8),
                               wait_for_sleep=True, poster=lambda *a: sent.append(a))
        assert any(s.sport == "bike" for s in first["final"])
        task = next(t for t in todo.plan if t.due_date == d)
        assert "Checked 08:00." in task.description and "Activities seen today: 0." in task.description
        quiet = engine.run_day(FakeGarmin(d), CFG, d, notes_api=todo, now=dt.datetime(2026, 10, 14, 13),
                               wait_for_sleep=True)
        assert quiet["status"] == "done" and "stays as planned" in quiet["report"]
        ride = act("2026-10-14", "road_biking", 25, 60)
        again = engine.run_day(FakeGarmin(d, today_acts=[ride]), CFG, d, notes_api=todo,
                               now=dt.datetime(2026, 10, 14, 16), wait_for_sleep=True)
        assert again["status"] == "done" and "stays as planned" in again["report"]


def test_a_session_you_skip_stays_on_record_as_planned():
    """"No bike today" in a note: the ride leaves the watch, but the day still had it planned."""
    from coach import dashboard as D, skips
    from coach.calendar import Calendar
    from coach.match import tag_followed
    d = dt.date(2026, 10, 14)                         # Wednesday: a ride (and strength) in the plan
    rest = {"decision": "rest", "sessions": [{"kind": "rest", "distance_km": None, "minutes": None}],
            "why": "Heavy legs: rest.", "coach_note": "", "notes_used": ["t0"]}
    with fresh() as tmp:
        todo = FakeTodoist([])
        todo.day = d
        first = engine.run_day(FakeGarmin(d), CFG, d, notes_api=todo, now=dt.datetime(2026, 10, 14, 8), wait_for_sleep=True)
        titles = [s.title for s in first["final"]]
        todo.notes.append(("19:06", "heavy legs, I won't ride today"))
        class WithList(FakeGarmin):
            def get_workouts(self, start, limit): return []
        engine.run_day(WithList(d), dict(CFG, garmin=dict(CFG.get("garmin") or {}, preview_days=3)), d, notes_api=todo,
                       ai_client=FakeClaude(rest),
                       now=dt.datetime(2026, 10, 14, 21), wait_for_sleep=True)
        cal = Calendar(FakeGarmin(d), CFG, skips.read(Path(tmp)))
        assert not cal.plan(d) and sorted(e["session"]["title"] for e in cal.planned(d)) == sorted(titles)
        row = D._day_rows(cal, [], d, 1, d + dt.timedelta(days=1))[0]
        assert sorted(row["planned"]) == sorted(titles) and row["status"] == "partial"
        # done the day after, it counts as that session done late
        ride = next(e["session"] for e in cal.planned(d) if e["session"]["sport"] == "bike")
        late = {"date": "2026-10-15", "sport": "bike", "distance_km": 25, "duration_min": ride["duration_min"]}
        tag_followed([late], cal, [d])
        assert late["followed"] == ride["title"] and late["late_for"] == "2026-10-14" and not late.get("moved_from")
        rows = D._day_rows(cal, [late], d, 2, d + dt.timedelta(days=1))
        assert ride["title"] in rows[0]["planned"] and ride["title"] not in rows[1]["planned"]   # planned once, on its day
        assert rows[1]["done_status"] == ["ok"]
        # until it's done, it waits in the watch's list; taken out of the next day's plan it isn't skipped twice
        nxt = d + dt.timedelta(days=1)
        assert ride["title"] in [e["title"] for e in skips.pending(Path(tmp), nxt, [])]
        assert ride["title"] not in [e["title"] for e in skips.pending(Path(tmp), nxt, [late])]
        skips.update(Path(tmp), nxt.isoformat(), [{"session": ride, "meta": {}}], [])
        assert nxt.isoformat() not in skips.read(Path(tmp))
        names = [w["workoutName"] for w in FakeGarmin.shared["workouts"].values()]
        assert f"Coach spare · {ride['title']}" in names, names
        # planned again: no longer skipped
        skips.update(Path(tmp), "2026-10-14", [], titles)
        assert skips.read(Path(tmp)) == {}


def test_a_note_saying_i_can_run_moves_a_run_onto_that_day():
    """"Tomorrow I can run", written Wednesday: Thursday's rest day gets the week's next run."""
    from coach.planner import apply_constraints
    tpl = CFG["weekly_templates"]["run_focus"]
    mon, thu = dt.date(2026, 10, 12), dt.date(2026, 10, 15)
    days = apply_constraints(dict(tpl, thu=["rest"], fri=["run_strides"]), mon,
                             {"moves": [("run", thu)]}, today=thu)
    assert days["thu"] == ["run_strides"] and days["fri"] == ["rest"]


def test_a_note_naming_the_sports_of_a_day_makes_that_day_exactly_those():
    """Tuesday evening, "tomorrow I want to swim and run": Wednesday had a ride and strength;
    it becomes a swim and a run, nothing else."""
    from coach.planner import apply_constraints
    mon, tue, wed = dt.date(2026, 10, 19), dt.date(2026, 10, 20), dt.date(2026, 10, 21)
    tpl = {"mon": ["swim_technique"], "tue": ["bike_spin"], "wed": ["bike_quality", "strength"],
           "thu": ["rest"], "fri": ["rest"], "sat": ["bike_long"], "sun": ["run_long"]}
    days = apply_constraints(tpl, mon, {"day_plan": [{"date": wed, "sports": ["swim", "run"]}]}, today=tue)
    assert days["wed"] == ["swim_technique", "run_easy"]
    assert days["sat"] == ["bike_long"] and days["sun"] == ["run_long"]         # the rest of the week is untouched
    # a sport already planned keeps its specific kind
    days = apply_constraints(tpl, mon, {"day_plan": [{"date": wed, "sports": ["bike"]}]}, today=tue)
    assert days["wed"] == ["bike_quality"]
    # a past day is never touched
    days = apply_constraints(tpl, mon, {"day_plan": [{"date": mon, "sports": ["run"]}]}, today=tue)
    assert days["mon"] == ["swim_technique"]
    # and the day's sessions really are those
    cfg = dict(CFG, _constraints={"day_plan": [{"date": wed, "sports": ["swim", "run"]}]}, _today=tue)
    sports = sorted({x.sport for x in plan_day(wed, cfg, 30)[1]})
    assert sports == ["run", "swim"], sports


def test_a_note_written_after_the_evening_plan_replans_tomorrow():
    from coach.calendar import read_description
    tue, wed = dt.date(2026, 10, 20), dt.date(2026, 10, 21)
    meta = read_description("Easy ride 40'\nPlanned the evening before (Tue 20:15); checked again in the morning.")
    assert meta["eve"] == 1 and meta["eve_at"] == "20:15"
    plan = [{"meta": meta, "name": "Easy ride 40'"}]
    notes = [{"id": "1", "done": False, "created": "2026-10-20T20:10:00", "text": "before"},
             {"id": "2", "done": False, "created": "2026-10-20T21:00:00", "text": "tomorrow swim and run"}]
    now = dt.datetime(2026, 10, 20, 21, 5)
    import coach.engine as E
    orig = E.recent_notes
    E.recent_notes = lambda cfg, now, api=None: notes
    try:
        fresh = E.new_notes_since_evening_plan(CFG, now, plan, wed)
        assert [n["id"] for n in fresh] == ["2"]
        assert E.new_notes_since_evening_plan(CFG, now, [{"meta": {"eve": 1}}], wed) == []   # no time: up to date
    finally:
        E.recent_notes = orig


def test_alternate_day_run_isnt_blocked_below_weekly_volume():
    """Runs on Mon and Wed (not Tue/Thu) with the week far from its volume: Friday's run stays."""
    from coach import week as W
    from coach.planner import make_run
    fri = dt.date(2026, 12, 11)
    tpl = {"mon": ["swim_technique"], "tue": ["run_easy"], "wed": ["bike_easy"], "thu": ["rest"],
           "fri": ["run_easy"], "sat": ["bike_easy"], "sun": ["run_long"]}
    acts = [{"date": "2026-12-07", "sport": "run", "distance_km": 5.5, "duration_min": 35, "aerobic_te": 2.5},
            {"date": "2026-12-09", "sport": "run", "distance_km": 4.7, "duration_min": 30, "aerobic_te": 2.5}]
    led = W.ledger(acts, fri, tpl, {"easy": 5.5, "long": 9}, None)
    phase = plan_day(fri, CFG, 30)[0]
    out, notes, why = W.apply([make_run("run_easy", 4, phase)], led, phase, {"easy": 5.5})
    assert [s.kind for s in out] == ["run_easy"], notes


def test_a_run_moved_earlier_isnt_run_again():
    """Friday's run moved to Thursday (rest day) by a note: on Friday the week has
    had its runs (Tuesday, Thursday), so Friday stays without a run."""
    from coach import week as W
    from coach.planner import make_run
    fri = dt.date(2026, 10, 16)
    tpl = {"mon": ["swim_technique"], "tue": ["run_quality"], "wed": ["bike_quality"], "thu": ["rest"],
           "fri": ["run_strides"], "sat": ["bike_long"], "sun": ["run_long"]}
    acts = [{"date": "2026-10-13", "sport": "run", "distance_km": 8, "duration_min": 45, "aerobic_te": 3.9},
            {"date": "2026-10-15", "sport": "run", "distance_km": 8.7, "duration_min": 48, "aerobic_te": 2.8}]
    led = W.ledger(acts, fri, tpl, {"easy": 6, "long": 12}, None)
    phase = plan_day(fri, CFG, 30)[0]
    out, notes, why = W.apply([make_run("run_strides", 7.8, phase)], led, phase, {"easy": 6})
    assert [s.kind for s in out] == ["rest"] and "already run 2×" in notes[0]
    # an ordinary week (only Tuesday's run so far): Friday's run stays
    led = W.ledger(acts[:1], fri, tpl, {"easy": 6, "long": 12}, None)
    assert [s.kind for s in W.apply([make_run("run_strides", 7.8, phase)], led, phase, {"easy": 6})[0]] == ["run_strides"]


def test_no_runs_on_consecutive_days_unless_a_note_asks():
    from coach import week as W
    from coach.planner import make_run, make_bike
    fri = dt.date(2026, 10, 16)
    cfg = dict(CFG, athlete=dict(CFG["athlete"], no_runs_on_consecutive_days=True))
    phase = plan_day(fri, CFG, 30)[0]
    ran = [{"date": "2026-10-15", "sport": "run", "distance_km": 8.7, "duration_min": 48}]
    plan = [make_run("run_strides", 7.8, phase), make_bike("bike_spin", phase, 30)]
    out, notes, why = W.no_back_to_back_runs(plan, fri, ran, cfg)
    assert [s.sport for s in out] == ["bike"] and "you ran yesterday" in notes[0] and why
    assert W.no_back_to_back_runs(plan, fri, ran, CFG)[0] == plan                # rule off
    noted = dict(cfg, _constraints={"moves": [("run", fri)]})                    # "I can run Friday"
    assert W.no_back_to_back_runs(plan, fri, ran, noted)[0] == plan
    assert W.no_back_to_back_runs([plan[0]], fri, ran, cfg)[0][0].kind == "rest"


def test_dashboard_builds_and_renders_without_error():
    """The local dashboard's data and HTML render from a plain FakeGarmin day,
    including a day that has an uploaded workout (full description shown)."""
    from coach import dashboard as D
    d = dt.date(2026, 10, 16)
    with fresh():
        api = FakeGarmin(d)
        engine.run_day(api, CFG, d, now=dt.datetime(2026, 10, 16, 8))     # puts today's workout in the calendar
        data = D.build_data(api, CFG, d)
    assert data["today"] == d.isoformat()
    assert data["race"] and data["race"]["days"] >= 0
    assert data["phase"]["name"]
    assert len(data["this_week"]) == 7 and len(data["history"]) == 13
    today_row = next(r for r in data["this_week"] if r["date"] == d.isoformat())
    assert today_row["is_today"] and today_row["planned"]
    html_out = D.render_html(data)
    assert "<html" in html_out and today_row["planned"][0] in html_out
    assert data["race"]["name"] in html_out


def test_today_tab_has_both_weeks_for_the_picker_and_midnight_rollover():
    from coach import dashboard as D, insights as I
    d = dt.date(2026, 10, 17)
    with fresh():
        api = FakeGarmin(d)
        engine.run_day(api, CFG, d, now=dt.datetime(2026, 10, 17, 8))
        data = D.build_data(api, CFG, d)
    days = [r["date"] for r in data["this_week"] + data["upcoming"]]
    from coach import insights_html as IH
    keep = IH.today_tab, IH.goals_tab, IH.trends_tab
    try:
        IH.today_tab, IH.goals_tab, IH.trends_tab = (lambda i, p, session: session), (lambda *a: ""), (lambda *a: "")
        data["insights"] = {"x": 1}
        page = D.render_html(data, private=False)
    finally:
        IH.today_tab, IH.goals_tab, IH.trends_tab = keep
    assert [x for x in re.findall(r'data-only="([^"]+)"', page)] == days and len(days) == 14
    assert re.findall(r'data-only="([^"]+)">', page) == [d.isoformat()]          # only today is visible


def test_today_sessions_keep_targets_and_private_notes_separate():
    from coach import dashboard as D, planner as P, strength as S, today_view as T
    d = dt.date(2026, 10, 16)
    ph = phase_for(d, CFG)
    with fresh():
        api = FakeGarmin(d)
        spin, core = P.make_bike("bike_spin", ph, 30), S.make_strength("strength_core", ph, 0)
        for session, instruction in [(spin, "Ride <easy>."), (core, "Core block.")]:
            workout = to_garmin(session, CFG, f"Fresh legs.\n\n{instruction}\n\nReadiness 77/100\nChecked 07:30.")
            api.schedule_workout(api.upload_workout(workout)["workoutId"], d.isoformat())
        data = D.build_data(api, CFG, d)
    row = next(r for r in data["this_week"] if r["is_today"])
    assert row["sessions"][spin.title]["zone"] == 1
    assert row["description"].count("Fresh legs.") == 1
    private, public = D.render_html(data), D.render_html(data, private=False)
    assert "30 min" in private and "Zone 1" in private and f"{30 + core.duration_min:g} min total" in private
    assert "Ride &lt;easy&gt;" in private and "<easy>" not in private
    assert "Core block." in private and "Checked 07:30." not in private
    assert "Readiness 77" not in public and "Fresh legs." not in public and "Zone 1" in public
    assert D.render_html(data) == private
    row["followed"] = [spin.title]
    cards = T._cards(row)
    assert cards[0]["sport"] == "strength" and cards[1]["badge"] == "Done"
    assert T._summary(row, cards) == "1 of 2 done"
    day = T._day(row, cards)
    assert day.count('data-session=') == 2 and 'class="row second' not in day
    assert 'class="hero tone-bike" id="tile-work-2026-10-16-0" hidden' in day
    assert 'class="hero tone-strength" id="tile-work-2026-10-16-1">' in day
    row["planned"].append("Technique swim 800 m (optional)")
    cards = T._cards(row)
    day = T._day(row, cards)
    assert day.count('data-session=') == 2 and 'class="row second tone-swim"' in day
    assert "Optional" in day.split('class="extras"')[1]
    row["followed"].append(core.title)
    assert T._summary(row, T._cards(row)) == "Completed"


def test_today_does_not_invent_workouts_or_targets():
    from coach import today_view as T
    assert T._cards({"planned": []})[0]["name"] == "Rest day"
    assert T._cards({"planned": [], "unavailable": True})[0]["name"] == "Plan unavailable"
    assert T._cards({"planned": ["RACE: City 5 km"]})[0]["name"] == "City 5 km"
    bike, swim = T._cards({"planned": ["Technique swim 800 m (optional)", "Bike 5×5' tempo"]})
    assert bike["name"] == "Bike 5×5' tempo" and not bike["metrics"]
    assert swim["badge"] == "Optional" and swim["metrics"] == ["800 m"]
    assert T._summary({"draft": True}, [bike]) == "Draft"
    assert T._summary({"projected": True}, [bike]) == "Projected"
    step = {"targetType": {"workoutTargetTypeKey": "heart.rate.zone"}, "zoneNumber": 2}
    workout = {"workoutSegments": [{"workoutSteps": [step, dict(step, zoneNumber=4)]}]}
    assert "zone" not in T.session({"session": {}}, workout, "")


def test_skipped_workouts_stay_in_the_week_list_as_not_done():
    from coach import dashboard as D, today_view as T
    from coach.calendar import Calendar
    day = dt.date(2026, 10, 14)
    titles = ["Recovery spin 30'", "Strength & core 28'"]
    cal = Calendar(FakeGarmin(day), CFG, {day.isoformat(): [{"title": title} for title in titles]})
    row = D._day_rows(cal, [], day, 1, day, full_text=True)[0]
    assert row["planned"] == titles and row["removed"] == titles
    assert T.active_titles(row) == [] and T._cards(row)[0]["name"] == "Rest day"       # nothing left to do today
    page = T.plan({"this_week": [row], "upcoming": []})
    rail = page.split('class="rail"')[1]
    assert "Plan changes" not in page and "No activities recorded" in page
    for view in (rail, D._week_row(row)):
        assert "Recovery spin" in view and "Strength &amp; core" in view and view.count('aria-label="Not done"') >= 2
    assert "Rest day" not in rail
    assert ".outcome-partial{--result:var(--accent)}" in T.CSS and ".outcome-skipped{--result:var(--muted)}" in T.CSS
    # a past day shows its whole plan everywhere; what you did is marked on its session
    row.update(is_today=False, is_past=True, partial=titles[1:])
    assert [(c["name"], c["badge"]) for c in T._cards(row)] == [("Recovery spin", "Not done"), ("Strength & core", "Partial")]
    row.update(is_today=True, is_past=False, partial=[], removed=titles[:1])
    assert [c["name"] for c in T._cards(row)] == ["Strength & core"]
    row["unavailable"], row["removed"] = True, titles
    assert T._cards(row)[0]["name"] == "Plan unavailable"


def test_dashboard_shows_each_activity_with_actual_measurements():
    from coach import dashboard as D, today_view as T
    from coach.calendar import Calendar
    day = dt.date(2026, 10, 15)
    activities = [
        dict(date=day.isoformat(), name="Pool Swim", sport="swim", distance_km=.6, duration_min=13, followed="Swim"),
        dict(date=day.isoformat(), name="Elliptical <easy>", sport="other", distance_km=0, duration_min=30),
        dict(date=day.isoformat(), name="Coach · Strength & core 28'", sport="strength", duration_min=6, plan_score=.5),
    ]
    row = D._day_rows(Calendar(FakeGarmin(day), CFG), activities, day, 1, day)[0]
    assert [a["name"] for a in row["recorded"]] == ["Pool Swim", "Elliptical <easy>", "Strength & core"]
    page = T.plan({"this_week": [row], "upcoming": []})
    assert 'data-mode=' not in page and "49 min total" in page
    assert "Matched plan" in page and "Partial match" in page and "Other activity" in page
    picker = T._button(row, T._cards(row))
    assert picker.count("extra-activity") == 3 and picker.count('class="added"') == 1
    assert "Elliptical &lt;easy&gt;" not in picker and "Pool Swim" not in picker and "Strength &amp; core" not in picker
    for view in (page, D._week_row(row)):
        assert "600 m · 13 min" in view and "30 min" in view and "6 min" in view
        assert "Elliptical &lt;easy&gt;" in view and "<easy>" not in view


def test_dashboard_colours_individual_sessions_and_leaves_open_workouts_neutral():
    from coach import dashboard as D, match, today_view as T
    from coach.calendar import session_from
    date = dt.date(2026, 10, 15)
    titles = ["Easy run 5 km", "Recovery spin 40'", "Strength & core 30'", "Technique swim 800 m (optional)"]

    class Cal:
        def plan(self, d, draft=False):
            return [{"session": session_from(t)} for t in titles] if d == date else []

    acts = [dict(date=str(date), sport="run", distance_km=5, duration_min=27),
            dict(date=str(date), sport="bike", duration_min=20),
            dict(date=str(date), sport="other", duration_min=30)]
    match.tag_followed(acts, Cal(), [date])
    for today, strength in [(date, ""), (date + dt.timedelta(days=1), "missing")]:
        row = D._day_rows(Cal(), acts, date, 1, today)[0]
        cards = T._cards(row)
        states = {c["sport"]: c["state"] for c in cards}
        assert states == {"run": "done", "bike": "partial", "strength": strength, "swim": ""}
        for view in (T._button(row, cards), D._week_row(row)):
            assert "outcome-done" in view and "outcome-partial" in view
            assert ("outcome-missing" in view) == bool(strength)
            assert "data-mode" not in view
    acts[1]["followed"] = "Another ride"
    row = D._day_rows(Cal(), acts, date, 1, date)[0]
    assert not row["partial"]  # an activity matched elsewhere cannot count twice


def test_extra_run_shows_only_metrics_in_the_picker():
    from coach import dashboard as D, today_view as T
    run = D._recorded_activity(dict(sport="run", name="City Park Run", distance_km=7, duration_min=38))
    row = dict(date="2026-10-15", planned=[], is_today=False, recorded=[run])
    picker = T._button(row, T._cards(row))
    assert "City Park Run" not in picker and "City Park Run" in T._recorded(row)
    assert "Extra activity: Running · 7 km · 38 min" in picker and "#icon-run" in picker
    assert re.sub(r"<[^>]+>", "", picker.split('class="row extra-activity">')[1]) == "7 km · 38 min+"


def test_extra_elliptical_below_a_matched_swim():
    from coach import dashboard as D, today_view as T
    swim = "Technique swim 800 m"
    row = dict(date="2026-10-15", planned=[swim], is_today=False, followed=[swim],
               recorded=[D._recorded_activity(dict(sport="swim", name="Pool Swim", followed=swim, distance_km=.8)),
                         D._recorded_activity(dict(sport="other", type="elliptical", name="Gym", duration_min=30))])
    picker = T._button(row, T._cards(row))
    assert picker.index("#icon-swim") < picker.index('class="added"') < picker.index("#icon-elliptical")
    assert picker.count("#icon-elliptical") == 2 and "Gym" not in picker
    assert "Elliptical · 30 min" in picker and "</span>30 min<span" in picker
    assert "Pool Swim" not in picker and "outcome-done" in picker
    row["recorded"].pop()
    assert 'class="added"' not in T._button(row, T._cards(row))


def test_training_on_a_day_you_took_as_rest_still_shows_in_the_week():
    from coach import dashboard as D, today_view as T
    core = "Strength & core 28'"
    lower = dict(D._recorded_activity(dict(sport="strength", name="Strength · lower", duration_min=53, plan_title=core)),
                 status="part")
    row = dict(date="2026-10-16", planned=[core], removed=[core], partial=[core], is_today=False, is_past=True,
               recorded=[lower])
    picker = T._button(row, T._cards(row, whole=True))
    assert "outcome-partial" in picker and "Strength &amp; core" in picker and 'class="added"' not in picker
    assert "Strength · lower" in T._recorded(row)
    late = dict(D._recorded_activity(dict(sport="bike", name="Ride", duration_min=60, followed="Bike 5×5' tempo")), status="ok")
    day = dict(date="2026-10-16", planned=["Technique swim 800 m"], is_today=False, recorded=[late])
    assert "Extra activity: Cycling · 60 min" in T._button(day, T._cards(day))     # yesterday's ride, done today


def test_log_only_offers_elliptical_when_recorded():
    from coach import dashboard as D, strava
    date = dt.date(2026, 10, 15)
    button = 'class="filter-btn" data-sport="elliptical"'
    with fresh():
        api = FakeGarmin(date)
        api.acts.append(act(str(date), "indoor_cardio", 0, 25))
        assert button not in D.render_html(D.build_data(api, CFG, date))
        api.acts.append(dict(act(str(date), "elliptical", 0, 30), activityName="Gym"))
        data = D.build_data(api, CFG, date)
        page = D.render_html(data)
        assert page.count(button) == 1 and page.count('class="act-row" data-sport="elliptical"') == 1
        assert D._log_sport(strava.normalize({"sport_type": "Elliptical", "name": "Gym"})) == "elliptical"
        assert D._log_sport({"sport": "other", "name": "Elíptica"}) == "elliptical"
        assert D._log_sport({"sport": "run", "name": "Elliptical"}) == "run"


def test_the_coach_is_told_what_you_asked_for_and_you_are_told_what_it_understood():
    from coach import notify
    from coach.ai import build_context
    wed, thu = dt.date(2026, 10, 21), dt.date(2026, 10, 22)
    cfg = dict(CFG, _constraints={"day_plan": [{"date": thu, "sports": ["swim", "rest"]}],
                                  "moves": [("run_quality", thu), ("bike_long", wed)]})
    assert engine._requested_sports(cfg, thu) == ["swim", "run"] and engine._requested_sports(cfg, wed) == ["bike"]
    assert engine._requested_sports(CFG, thu) == []
    phase, final = plan_day(thu, CFG, 30)
    ctx = build_context(thu, phase, {"target_km": 30}, {}, {"score": None, "level": "green", "reasons": []},
                        {}, final, final, [], [], [], "", asked_today=["run"])
    assert ctx["athlete_asked_for_the_day_planned"] == ["run"]
    # the notification says what was understood, or that the notes couldn't be read
    assert engine._notes_line({"summary": "Run moved to Thursday.", "moves": [("run", dt.date(2026, 10, 22))]}) == "From your notes: run on Thu 22/10."
    warn = engine._notes_line({"error": "overloaded"})
    assert "couldn't read your notes" in warn
    title, body = notify.message(final, "Why.", "", {"score": None}, "Tomorrow", notes_line=warn)
    assert warn in body and body.index("Why.") < body.index(warn)


def test_notes_line_uses_only_current_dates_not_the_ai_sentence():
    import datetime as dt
    from coach.engine import _notes_line
    sc = {"summary": "Move the run to 2026-10-22.", "moves": [], "unavailable": set(), "day_plan": []}
    assert _notes_line(sc) == ""
    sc = {"summary": "Move the run to 2026-10-22.", "moves": [("run", dt.date(2026, 10, 30))]}
    assert _notes_line(sc) == "From your notes: run on Fri 30/10." and "2026" not in _notes_line(sc)


def test_cut_activity_names_are_completed_from_the_planned_workout():
    from coach.dashboard import _complete_name
    assert _complete_name("Easy run 5.5 km", ["Easy run 5.5 km + 6 strides"]) == "Easy run 5.5 km + 6 strides"
    assert _complete_name("Easy run 5.5 km", ["Strength & core 47'"]) == "Easy run 5.5 km"
    assert _complete_name("Easy run 5.5 km", []) == "Easy run 5.5 km"


def test_a_break_from_running_means_no_quality_and_no_build():
    from coach.planner import compute_week_target
    def run(day, km=8): return {"date": day.isoformat(), "sport": "run", "distance_km": km, "duration_min": km * 6}
    d = dt.date(2026, 10, 30)
    base = [run(d - dt.timedelta(days=k), 8) for k in (9, 11, 13, 15, 17, 19, 21, 23, 25)]
    gap = compute_week_target(base, d, {})
    assert gap["after_gap"] and gap["days_since_run"] == 9
    assert gap["target_km"] <= max(gap["chronic_km"] * 0.85, 15) + 0.1
    assert compute_week_target(base + [run(d - dt.timedelta(days=1))], d, {})["after_gap"]   # only one run back
    fresh = compute_week_target(base + [run(d - dt.timedelta(days=1)), run(d - dt.timedelta(days=3))], d, {})
    assert not fresh["after_gap"]


def test_phase_stays_and_the_break_is_shown_next_to_it():
    from coach.planner import phase_for, rebuilding
    cfg = {"races": [{"name": "Zürcher Silvesterlauf", "date": "2026-12-13", "kind": "road", "distance_km": 8.5, "priority": "A"}]}
    ph = phase_for(dt.date(2026, 11, 9), cfg)
    b = rebuilding(ph, {"after_gap": True})
    assert b.rebuild and b.name == "specific" and b.label == ph.label
    assert "returning from a break" in b.describe() and b.describe().startswith(ph.label)
    assert not rebuilding(ph, {}).rebuild
    assert not rebuilding(phase_for(dt.date(2026, 12, 5), cfg), {"after_gap": True}).rebuild


def test_the_break_ends_after_two_runs_in_a_week():
    from coach.planner import compute_week_target
    def run(day): return {"date": day.isoformat(), "sport": "run", "distance_km": 8, "duration_min": 48}
    base = [run(dt.date(2026, 10, 1) + dt.timedelta(days=k)) for k in (0, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20)]
    one_back = base + [run(dt.date(2026, 11, 3))]
    assert compute_week_target(one_back, dt.date(2026, 11, 9), {})["after_gap"]        # 6 days since the last run
    assert not compute_week_target(one_back + [run(dt.date(2026, 11, 8))], dt.date(2026, 11, 9), {})["after_gap"]  # two runs
    two = one_back + [run(dt.date(2026, 11, 9))]
    assert not compute_week_target(two, dt.date(2026, 11, 10), {})["after_gap"]          # 3 Nov and 9 Nov: two runs in 7 days
    assert compute_week_target(one_back, dt.date(2026, 11, 7), {})["after_gap"]          # one run in 7 days after a break


def test_strength_cues_are_short_spanish_and_the_warmup_is_plain_timed_steps():
    from coach.planner import Phase
    from coach import strength as S
    from coach.workouts import to_garmin
    cfg = {"strength": {"language": "es"}}
    S.set_loads(cfg)
    try:
        ph = Phase("short", "base", "x", None, None, 1, False, 14)
        for kind in ("strength", "strength_core"):
            s = S.make_strength(kind, ph, 0)
            w = to_garmin(s, {}, "d")
            def flat(steps):
                for st in steps:
                    yield from flat(st["workoutSteps"]) if "workoutSteps" in st else [st]
            steps = list(flat(w["workoutSegments"][0]["workoutSteps"]))
            assert all(len(x.get("description", "")) <= 60 for x in steps), [x["description"] for x in steps if len(x.get("description", "")) > 60]
            assert any(x.get("exerciseName") == "WALKING_LUNGE" and x["endCondition"]["conditionTypeKey"] == "time"
                       and x["description"].startswith("Paso largo") for x in steps)   # timed, with its Garmin exercise and cue (as before)
            assert all("exerciseName" in x for x in steps if x["endCondition"]["conditionTypeKey"] == "reps")
            assert s.how.startswith("Cómo hacerlo")
            # the written description stays English (web, Todoist); only the watch's cues are Spanish
            assert "rounds" in s.detail and "rondas" not in s.detail and "descanso" not in s.brief
            assert len(s.brief) < 700 and len(s.brief) < len(s.detail)
            assert "Pull-up" in s.detail or kind == "strength"                        # names stay in English
    finally:
        S.set_loads({})
    en = S.make_strength("strength", Phase("short", "base", "x", None, None, 1, False, 14), 0)
    assert en.how.startswith("How to")


def test_no_shoulders_in_the_strength_session_on_a_swim_day():
    from coach import strength as S
    from coach.planner import Phase, make_swim, make_rest
    S.set_loads({})
    ph = Phase("short", "base", "x", None, None, 1, False, 14)
    core = S.make_strength("strength_core", ph, 0)
    assert "Pull-up" in core.detail and "Prone Y raise" in core.detail
    swim = make_swim("swim_technique", ph, asked=True)
    out = S.spare_shoulders([swim, core], ph, 0)
    s = next(x for x in out if x.sport == "strength")
    assert "Swim day" in s.detail and s.title.startswith("Strength & core")
    for word in ("Pull-up", "Prone", "row", "Press-up", "snatch", "Side plank", "Superman", "side bend"):
        assert word.lower() not in s.detail.lower(), word
    assert S.spare_shoulders([core], ph, 0, swam=True)[0].detail == s.detail           # swum earlier today
    assert S.spare_shoulders([core], ph, 0)[0] is core                                  # no swim: unchanged
    opt = make_swim("swim_technique", ph, asked=False)
    assert "(optional)" in opt.title and S.spare_shoulders([opt, core], ph, 0)[1] is core      # an optional swim doesn't count
    lower = S.make_strength("strength", ph, 0)
    assert S.spare_shoulders([swim, lower], ph, 0)[1] is lower                          # lower body stays


def test_activity_names_from_coach_workouts_are_shown_clean():
    from coach.dashboard import _clean_name
    assert _clean_name("Winterthur - Coach draft · Easy run 5.5 km +") == "Easy run 5.5 km"
    assert _clean_name("Winterthur - Coach · Easy run 8 km + 6 strides") == "Easy run 8 km + 6 strides"
    assert _clean_name("Coach draft · Strength & core 47'") == "Strength & core 47'"
    assert _clean_name("Winterthur Cycling") == "Winterthur Cycling" and _clean_name("Pool Swim") == "Pool Swim"


def test_week_so_far_counts_what_you_did_today():
    """A swim this morning shows in "This week so far" on the dashboard; the planner's own count
    (what to do today) still only looks at the days before."""
    from coach import week as W
    wed = dt.date(2026, 10, 21)
    tpl = {"mon": ["rest"], "tue": ["run_quality"], "wed": ["swim_technique", "run_easy"], "thu": ["rest"],
           "fri": ["rest"], "sat": ["bike_long"], "sun": ["run_long"]}
    swim = {"date": wed.isoformat(), "sport": "swim", "distance_km": 1.1, "duration_min": 29}
    before = W.ledger([swim], wed, tpl, {"easy": 6, "long": 12}, None)
    assert before["swims"] == 0 and W.summary(before)["swims"] == "0 of 1"
    now = W.ledger([swim], wed, tpl, {"easy": 6, "long": 12}, None, include_today=True)
    assert now["swims"] == 1 and W.summary(now)["swims"] == "1 of 1"


def test_dashboard_week_rows_and_projected_days():
    """This week is one row per day; days past the coach's drafts show the template's
    plan as 'projected' instead of 'Rest'; sessions of a day share one description."""
    from coach import dashboard as D
    d = dt.date(2026, 10, 20)
    with fresh():
        api = FakeGarmin(d)
        data = D.build_data(api, CFG, d)
    assert all(r["projected"] is False for r in data["this_week"])           # drafts cover the next days
    far = [r for r in data["upcoming"] if r["date"] > (d + dt.timedelta(days=7)).isoformat()]
    assert far and all(r["projected"] for r in far)
    assert any(r["planned"] and r["planned"] != ["Rest / mobility 20'"] for r in far)   # not all "Rest"
    html_out = D.render_html(data)
    assert html_out.count('class="day-row ') == 14 and 'id="wk-roll"' in html_out and 'class="wk-week wk-next"' in html_out   # no separate today card
    row = D._week_row({"date": "2026-10-20", "is_today": True, "is_past": False, "projected": False,
                       "planned": ["Recovery spin 30'"], "done": [], "description": "Why today.\n\nHow."})
    assert "day-today" in row and "today-badge" in row and "Why today." in row and "How." in row
    past = D._week_row({"date": "2026-10-19", "is_today": False, "is_past": True, "projected": False,
                        "planned": [], "done": [], "description": "Old text."})
    assert "Old text." not in past                                        # past days stay short
    assert "projected" in html_out
    # two sessions in a day: the day's story, then each session, then what they share
    foot = "Readiness 85/100\n• Running load is 2.6× your 4-week average.\n\nPhase line\nPlanned the evening before (Tue 21:05)."
    swim = "Why.\n\nCoach note.\n\nSwim detail.\n\n" + foot
    run = "Why.\n\nCoach note.\n\n6.5 km in Z2.\n\n" + foot
    merged = D._merge_descriptions([("Swim 800 m (optional)", swim), ("Easy run 6.5 km", run)])
    order = [merged.index(x) for x in ("Why.", "Coach note.", "## Swim 800 m (optional)", "Swim detail.",
                                       "## Easy run 6.5 km", "6.5 km in Z2.", "Readiness 85/100", "Phase line")]
    assert order == sorted(order) and merged.count("Why.") == 1 and merged.count("Readiness 85/100") == 1, merged
    assert D._merge_descriptions([("Easy run", run)]) == run.strip()               # one session: as written
    assert '<strong class="desc-h">Easy run 6.5 km</strong>' in D._desc_html("## Easy run 6.5 km\nx")
    clean = D._clean_desc(merged)
    assert "Planned the evening" not in clean and "Phase line" in clean
    assert D._clean_desc("Draft: the coach plans this day.\nX\nChecked 08:03.\nActivities seen today: 0.") == "X"


def test_a_swim_asked_for_in_a_note_stays_a_real_session_in_the_morning_check():
    """Tuesday evening: "tomorrow swim and run" → Wednesday's swim isn't an optional extra.
    Wednesday morning, with no note left to read, the swim is still that session."""
    tue, wed = dt.date(2026, 10, 20), dt.date(2026, 10, 21)
    sched = dict(NO_SCHEDULE, day_plan=[{"date": wed.isoformat(), "sports": ["swim", "run"]}], notes_used=["t0"])
    keep = {"decision": "keep", "sessions": [{"kind": "swim_technique", "distance_km": 0.8, "minutes": None},
                                             {"kind": "run_easy", "distance_km": 6, "minutes": None}],
            "why": "Swim and an easy run.", "coach_note": "", "notes_used": []}
    with fresh():
        todo = FakeTodoist([(dt.datetime(2026, 10, 20, 21, 0), "tomorrow swim and run")])
        todo.day = tue
        api = FakeGarmin(tue)
        eve = engine.run_day(api, CFG, wed, evening=True, notes_api=todo, ai_client=FakeClaude(keep, schedule=sched),
                             now=dt.datetime(2026, 10, 20, 21, 5))
        swim = [s for s in eve["final"] if s.sport == "swim"]
        assert swim and not swim[0].optional and "(optional)" not in swim[0].title, [s.title for s in eve["final"]]
        titles = [i["title"] for i in api.cal["items"] if i["date"] == wed.isoformat()]
        assert any("swim" in t.lower() for t in titles) and not any("(optional)" in t for t in titles), titles
        morning = engine.run_day(api, CFG, wed, wait_for_sleep=True, notes_api=FakeTodoist([]),
                                 ai_client=FakeClaude(keep, schedule=NO_SCHEDULE), now=dt.datetime(2026, 10, 21, 7, 0))
        swim = [s for s in morning["final"] if s.sport == "swim"]
        assert swim and not swim[0].optional and "(optional)" not in swim[0].title, [s.title for s in morning["final"]]
        assert sorted({s.sport for s in morning["final"]}) == ["run", "swim"], [s.title for s in morning["final"]]
    # an ordinary (unasked) swim outside the triathlon block is still optional, and says so once
    day = dt.date(2026, 10, 16)
    api, res = _run(day, swims=False)
    sw = [s for s in res["final"] if s.sport == "swim"][0]
    assert sw.title.endswith(" (optional)") and sw.detail.count("ptional") == 1 and "Silvesterlauf" not in sw.detail


def test_what_you_chose_for_a_day_survives_later_checks_and_manual_runs():
    """Tuesday evening "tomorrow swim and run". Afterwards nothing is new: the morning check and a manual
    run leave Wednesday as it is, and even a forced re-plan without the note keeps swim + run."""
    from coach.calendar import footer, read_description
    tue, wed = dt.date(2026, 10, 20), dt.date(2026, 10, 21)
    assert read_description(footer("Phase.", dt.datetime(2026, 10, 20, 21, 5), True, True, None, ["swim", "run"]))["asked"] == ["swim", "run"]
    assert "asked" not in read_description(footer("Phase.", dt.datetime(2026, 10, 20, 21, 5), True, True))
    sched = dict(NO_SCHEDULE, day_plan=[{"date": wed.isoformat(), "sports": ["swim", "run"]}], notes_used=["t0"])
    keep = {"decision": "keep", "sessions": [{"kind": "swim_technique", "distance_km": 0.8, "minutes": None},
                                             {"kind": "run_easy", "distance_km": 6, "minutes": None}],
            "why": "Swim and an easy run.", "coach_note": "", "notes_used": []}
    with fresh():
        todo = FakeTodoist([(dt.datetime(2026, 10, 20, 21, 0), "tomorrow swim and run")])
        todo.day = tue
        api = FakeGarmin(tue)
        engine.run_day(api, CFG, wed, evening=True, notes_api=todo, ai_client=FakeClaude(keep, schedule=sched),
                       now=dt.datetime(2026, 10, 20, 21, 5))
        wid = [i["workoutId"] for i in api.cal["items"] if i["date"] == wed.isoformat()][0]
        assert "Sports chosen by you: swim, run." in api.cal["workouts"][wid]["description"]
        # the morning check, a note-less AI that knows nothing: same day
        morning = engine.run_day(api, CFG, wed, wait_for_sleep=True, notes_api=FakeTodoist([]),
                                 ai_client=FakeClaude(keep, schedule=NO_SCHEDULE), now=dt.datetime(2026, 10, 21, 7, 0))
        assert sorted({x.sport for x in morning["final"]}) == ["run", "swim"]
        before = sorted(i["title"] for i in api.cal["items"] if i["date"] == wed.isoformat())
        # a manual run with nothing new leaves it alone
        again = engine.run_day(api, CFG, wed, keep_if_unchanged=True, notes_api=FakeTodoist([]),
                               ai_client=FakeClaude(keep, schedule=NO_SCHEDULE), now=dt.datetime(2026, 10, 21, 7, 1))
        assert again["status"] == "done"
        assert before == sorted(i["title"] for i in api.cal["items"] if i["date"] == wed.isoformat())
        # forced: planned again, and the swim and the run are still there
        forced = engine.run_day(api, CFG, wed, notes_api=FakeTodoist([]), now=dt.datetime(2026, 10, 21, 7, 2))
        assert sorted({x.sport for x in forced["final"]}) == ["run", "swim"], [x.title for x in forced["final"]]
        # a new note about that day wins over what was kept
        todo2 = FakeTodoist([(dt.datetime(2026, 10, 21, 7, 5), "today only a run")])
        todo2.day = wed
        sched2 = dict(NO_SCHEDULE, day_plan=[{"date": wed.isoformat(), "sports": ["run"]}], notes_used=["t0"])
        new = engine.run_day(api, CFG, wed, keep_if_unchanged=True, notes_api=todo2,
                             ai_client=FakeClaude(dict(keep, sessions=keep["sessions"][1:]), schedule=sched2),
                             now=dt.datetime(2026, 10, 21, 7, 10))
        assert [x.sport for x in new["final"]] == ["run"], [x.title for x in new["final"]]


def test_only_the_planned_day_has_a_real_workout_no_duplicates_ahead():
    """A real workout left on a later day without the coach's footer (e.g. a week
    planned in advance) is removed, so a day never shows a workout and its draft."""
    from coach import garmin_api as G
    from coach.workouts import to_garmin
    from coach.planner import make_run
    d = dt.date(2026, 10, 19)
    with fresh():
        api = FakeGarmin(d)
        phase = plan_day(d, CFG, 30)[0]
        G.upload_and_schedule(api, to_garmin(make_run("run_easy", 6, phase), CFG, "pre-planned"), "2026-10-22")
        engine.run_day(api, CFG, d, now=dt.datetime(2026, 10, 19, 8))
        on_thu = [i["title"] for i in api.cal["items"] if i["date"] == "2026-10-22"]
    assert not any(t.startswith("Coach · ") for t in on_thu)


def test_strength_tab_reads_workouts_back_from_garmin():
    from coach import dashboard as D, strength as ST, workouts as WK
    from coach.planner import Phase
    ST.set_loads({"strength": {"language": "es"}})
    ph = Phase("run", "base", "b", None, None, 1.0, False, 10)
    blocks = ST.read_workout(WK.to_garmin(ST.make_strength("strength", ph, 5), {}, "d"))
    items = [i for b in blocks for i in b["items"]]
    front = next(i for i in items if i["name"] == "Front squat")
    assert front["kg"] == 30 and front["what"] == "9 reps" and front["cue"].startswith("Barra") and front["img"]
    assert next(i for i in items if i["name"] == "Bulgarian split squat (rear foot on box)")["what"] == "9 + 9 reps"   # one step, split shown
    assert next(i for i in items if i["name"] == "Side plank")["both"]               # timed: left + right steps = one row
    html = D._strength_html({"strength": [{"date": "2026-11-18", "weekday": "Wed 18 Nov", "title": "Strength · lower 52'",
                                           "draft": True, "is_past": False, "blocks": blocks}]})
    assert "draft" in html and "Front squat" in html and "30 kg" in html and "each side" in html
    assert html.count('<img src="data:image/') == len(items)
    assert "data-alt=" not in html and "raw.githubusercontent.com" not in html
    two = [{"date": d, "weekday": d, "title": "Strength & core %d'" % m, "draft": False, "is_past": p, "blocks": blocks}
           for d, m, p in (("2026-11-09", 33, True), ("2026-11-16", 47, False), ("2026-11-23", 47, False))]
    two.append(dict(two[1], date="2026-11-18", title="Strength · power 37'"))
    tabbed = D._strength_html({"strength": two})
    assert tabbed.count('data-st=') == 2 and "Strength &amp; core" in tabbed and "Strength · power" in tabbed
    assert "2026-11-09" not in tabbed and "33'" not in tabbed                  # past ones and repeats are left out
    assert "No pending strength" in D._strength_html({"strength": []})
    ST.set_loads({})


def test_leftover_coach_workouts_are_removed_from_garmin():
    from coach import garmin_api as G
    from coach.calendar import Calendar

    class Api:
        deleted, unscheduled = [], []
        def get_scheduled_workouts(self, y, m):
            return {"calendarItems": [] if (y, m) != (2026, 11) else [
                {"itemType": "workout", "date": "2026-11-18", "title": "Coach draft · Strength · power 37'", "workoutId": 2, "id": 20},
                {"itemType": "workout", "date": "2026-11-14", "title": "Coach draft · Rest / mobility 20'", "workoutId": 3, "id": 30},
                {"itemType": "workout", "date": "2026-11-12", "title": "Coach · Easy run 5 km", "workoutId": 4, "id": 40},
                {"itemType": "workout", "date": "2026-11-11", "title": "Coach draft · Strength · lower body 52'", "workoutId": 7, "id": 70}]}
        def get_workouts(self, start, limit):
            return [{"workoutId": i, "workoutName": n} for i, n in (
                (1, "Coach draft · Strength · lower body 52'"), (2, "Coach draft · Strength · power 37'"),
                (3, "Coach draft · Rest / mobility 20'"), (4, "Coach · Easy run 5 km"), (5, "My own workout"), (6, "Coach · Just uploaded"), (7, "Coach draft · Strength · lower body 52'"))]
        def delete_workout(self, wid): self.deleted.append(wid)
        def unschedule_workout(self, sid): self.unscheduled.append(sid)
    api = Api()
    n = G.purge_leftovers(api, Calendar(api, {}), dt.date(2026, 11, 12), keep={"6"})
    assert sorted(api.deleted) == [1, 3, 7] and sorted(api.unscheduled) == [30, 70] and n == 3    # old "lower" + the rest draft; not what's used or kept


def test_bike_sessions_say_the_watts_when_ftp_is_set():
    from coach import planner as P
    ph = P.Phase("run", "base", "b", None, None, 1.0, False, 10)
    try:
        P.set_ftp({"athlete": {"ftp_w": 265}})
        assert [P.watts(z) for z in (2, 3, 4)] == ["147-199 W", "200-239 W", "240-278 W"]   # as Strava's zones
        q = P.make_bike("bike_quality", ph)
        assert "Z3 200-239 W" in q.detail and "FTP 265" in q.detail
        assert any(st.get("note") == "Z3 · 200-239 W" for x in q.steps for st in (x["steps"] if x["type"] == "repeat" else [x]))
        P.set_ftp({})
        assert "Power" not in P.make_bike("bike_quality", ph).detail
    finally:
        P.set_ftp({})


def test_bike_steps_target_power_with_heart_rate_second_and_fall_back():
    from coach import planner as P, workouts as WK, garmin_api as G
    ph = P.Phase("run", "base", "b", None, None, 1.0, False, 10)
    try:
        P.set_ftp({"athlete": {"ftp_w": 265}})
        wj = WK.to_garmin(P.make_bike("bike_quality", ph), {}, "d")
        st = [x for x in wj["workoutSegments"][0]["workoutSteps"][1]["workoutSteps"]][0]
        assert st["targetType"]["workoutTargetTypeKey"] == "power.zone" and (st["targetValueOne"], st["targetValueTwo"]) == (200.0, 239.0)
        assert st["secondaryTargetType"]["workoutTargetTypeKey"] == "heart.rate.zone" and st["secondaryZoneNumber"] == 3
        P.set_ftp({})
        wj2 = WK.to_garmin(P.make_bike("bike_quality", ph), {}, "d")
        assert "secondaryTargetType" not in str(wj2) and "heart.rate.zone" in str(wj2)     # no FTP: heart rate only
    finally:
        P.set_ftp({})

    class Api:
        calls = []
        def upload_workout(self, w):
            self.calls.append("secondaryTargetType" in str(w))
            if self.calls[-1]: raise RuntimeError("400")
            return {"workoutId": 5}
    api = Api()
    G._upload(api, wj)
    assert api.calls == [True, False]


def test_an_activity_close_to_the_plan_counts_as_that_session_even_without_follow_workout():
    from coach import match as M, week as W
    from coach.calendar import session_from

    class Cal:
        def plan(self, day, draft=False):
            return [{"session": session_from("Bike 4×8' threshold", {"min": 60})}] if day == dt.date(2026, 11, 18) else []
    s = session_from("Bike 4×8' threshold", {"min": 60})
    assert M.similarity(s, {"sport": "bike", "duration_min": 57}) >= 0.9 and M.similarity(s, {"sport": "run", "duration_min": 60}) == 0
    ride = {"date": "2026-11-18", "sport": "bike", "duration_min": 58, "distance_km": 30, "source": "strava"}
    short = {"date": "2026-11-18", "sport": "bike", "duration_min": 20, "distance_km": 8}
    assert M.tag_followed([ride, short], Cal(), [dt.date(2026, 11, 18)]) == 1
    assert ride["followed"] and not short.get("followed")
    assert ride["plan_hard"] and W._hard(ride)      # the planned hard ride counts as the week's hard session
    assert M.similarity(s, {"sport": "bike", "duration_min": 40}) < M.THRESHOLD
    assert M.similarity(s, {"sport": "bike", "duration_min": 52}) >= M.THRESHOLD     # cool-down skipped: still done
    easy = session_from("Easy ride 60'", {"min": 60})
    assert M.similarity(easy, {"sport": "bike", "duration_min": 45}) < M.THRESHOLD   # an easy ride has no main set to protect


def test_a_session_done_a_day_late_counts_as_the_planned_one():
    from coach import match as M
    from coach.calendar import session_from

    class Cal:
        def plan(self, day, draft=False):
            return [{"session": session_from("Easy ride 60'", {"min": 60})}] if day == dt.date(2026, 11, 25) else []
    late = {"date": "2026-11-26", "sport": "bike", "duration_min": 58, "distance_km": 25}
    swim = {"date": "2026-11-25", "sport": "swim", "duration_min": 40, "distance_km": 1.5}
    assert M.tag_followed([late, swim], Cal(), [dt.date(2026, 11, 25), dt.date(2026, 11, 26)]) == 1
    assert late["followed"] and late["moved_from"] == "2026-11-25" and not swim.get("followed")
    # a day too late (two days) doesn't count, and a ride that was today's own plan keeps priority
    far = {"date": "2026-11-27", "sport": "bike", "duration_min": 58, "distance_km": 25}
    assert M.tag_followed([far], Cal(), [dt.date(2026, 11, 25), dt.date(2026, 11, 27)]) == 0


def test_swapped_long_run_and_quality_days_swap_the_sessions():
    from coach import week as W
    from coach.planner import make_run
    tpl = {"mon": ["rest"], "tue": ["run_long"], "wed": ["bike_easy"], "thu": ["rest"],
           "fri": ["run_quality"], "sat": ["bike_easy"], "sun": ["rest"]}
    dist = {"easy": 5, "long": 12, "quality": 7}
    # the quality session was done early, on the long-run day: the later quality slot gets the long run
    fri = dt.date(2026, 10, 16)
    ph = plan_day(fri, CFG, 30)[0]
    hard = [{"date": "2026-10-13", "sport": "run", "distance_km": 8, "duration_min": 50, "aerobic_te": 4.2}]
    led = W.ledger(hard, fri, tpl, dist, None, quality_days={"2026-10-13"})
    out, notes, why = W.apply([make_run("run_quality", 7, ph)], led, ph, dist, 0)
    assert [s.kind for s in out] == ["run_long"] and "Long run" in why
    # the long run was done early, on the quality day: the long-run slot gets the quality session
    tue = dt.date(2026, 10, 13)
    tpl2 = dict(tpl, tue=["run_quality"], fri=["run_long"])
    ph2 = plan_day(fri, CFG, 30)[0]
    longrun = [{"date": "2026-10-13", "sport": "run", "distance_km": 12, "duration_min": 70, "aerobic_te": 3.0}]
    led2 = W.ledger(longrun, fri, tpl2, dist, None)
    out2, _, why2 = W.apply([make_run("run_long", 12, ph2)], led2, ph2, dist, 0)
    assert [s.kind for s in out2] == ["run_quality"] and "Quality" in why2


def test_notification_lists_the_day_it_is_about_before_the_coming_days():
    from coach import notify
    from coach.planner import make_rest
    ahead = [(dt.date(2026, 11, 29), None, [make_rest()], [])]
    _, body = notify.message([make_rest()], "", "", {"score": 70}, "Today", ahead=ahead, day=dt.date(2026, 11, 28))
    lines = body.splitlines()
    assert lines[-2].startswith("Sat: ") and lines[-1].startswith("Sun: ")


def test_status_tab_swim_has_a_target_and_bar_like_the_other_sports():
    from coach import dashboard as DB
    data = {"week_target": {"target_km": 15, "bike_hours": 3}, "week_current": {"swim_m": 2530, "run_km": 0, "bike_min": 0},
            "week_so_far": {"swims": "2 of 1"}}
    html_ = DB._week_progress(data)
    assert "2&nbsp;of&nbsp;1 &middot; 2530&nbsp;m" in html_ and "1 target" in html_ and "var(--swim)" in html_
    none = DB._week_progress(dict(data, week_current={"swim_m": 0}, week_so_far={}))
    assert "0&nbsp;of&nbsp;1</span>" in none


def test_a_session_done_a_day_early_counts_and_the_move_is_remembered():
    from coach import match as M
    from coach.calendar import session_from

    class Cal:
        def plan(self, day, draft=False):
            return [{"session": session_from("Easy run 5.5 km", {"km": 5.5})}] if day == dt.date(2026, 12, 8) else []
    run = {"date": "2026-12-07", "sport": "run", "duration_min": 33, "distance_km": 5.4}
    moves = {}
    assert M.tag_followed([run], Cal(), [dt.date(2026, 12, 7), dt.date(2026, 12, 8)], moves=moves) == 1
    assert run["followed"] and run["done_early"] and run["moved_from"] == "2026-12-08"
    assert moves == {"2026-12-07|run": {"title": "Easy run 5.5 km", "for": "2026-12-08", "hard": False}}
    # next run: the planned Tuesday workout is gone from the calendar, the stored move still marks Monday's run
    class Empty:
        def plan(self, day, draft=False):
            return []
    again = {"date": "2026-12-07", "sport": "run", "duration_min": 33, "distance_km": 5.4}
    M.tag_followed([again], Empty(), [dt.date(2026, 12, 7), dt.date(2026, 12, 8)], moves=moves)
    assert again["followed"] == "Easy run 5.5 km"


def test_strength_rotates_exercises_week_by_week_and_uses_the_box():
    from coach import strength as ST
    ST.set_loads({})
    ph = phase_for(dt.date(2026, 10, 5), CFG)
    weeks = [(ST.make_strength("strength", ph, w).detail, ST.make_strength("strength_core", ph, w).detail) for w in range(12)]
    for low, core in weeks:                      # never two copies of one exercise in a session
        for text in (low, core):
            lines = [l.split(" · ")[0] for l in text.splitlines() if l.startswith("• ")]
            assert len(lines) == len(set(lines)), lines
    names = {l[2:].split(" · ")[0] for low, core in weeks for l in (low + core).splitlines() if l.startswith("• ")}
    assert len(names) >= 38
    for name in names:                           # everything has a Garmin name, a cue in both languages
        assert name in ST.GARMIN_EXERCISE and name in ST.HOW and name in ST.HOW_ES and len(ST.HOW[name]) <= 100, name
    for name in ("Box drop and stick", "Lateral step-up onto box", "Press-up, feet on the box", "Plank, feet on the box",
                 "Goblet squat", "Romanian deadlift", "Chin-up", "Arnold press", "Curtsy lunge"):
        assert name in names, name
    # the next week's session is not the same one again
    assert all(weeks[w][0] != weeks[w + 1][0] and weeks[w][1] != weeks[w + 1][1] for w in range(11))


def test_day_before_a_race_is_an_easy_spin_when_the_run_is_dropped_and_race_day_shows_in_the_week():
    from coach import week as W, dashboard as D
    from coach.planner import make_run, Phase
    ph = Phase("run", "race_week", "Mini taper (B race)", None, 1, 0.8, False, 8)
    led = {"hard_runs": 0, "long_run": None, "runs": 3, "strength": 0, "swims": 0, "long_ride": None, "hard_rides": 0,
           "planned": {"runs": 2, "run_quality": 0, "run_long": 0, "swims": 0, "strength": 0, "bike_quality": 0}}
    class Cal:
        def plan(self, day, draft=False):
            return []
    day = dt.date(2026, 12, 13)
    rows = D._day_rows(Cal(), [], day, 1, dt.date(2026, 12, 9), races={day: "Silvesterlauf"})
    assert rows[0]["planned"] == ["RACE: Silvesterlauf"]


def test_dashboard_update_button_runs_the_workflow_from_the_page():
    import os
    from coach import dashboard as D
    old = os.environ.pop("GITHUB_REPOSITORY", None)
    try:
        assert "location.reload" in D._refresh_button()
        os.environ["GITHUB_REPOSITORY"] = "me/garmin-coach"
        b = D._refresh_button()
        assert 'data-repo="me/garmin-coach"' in b and "Update data" in b and "dashboard_only" in b
        assert "30*60000" in b       # one update every 30 minutes
    finally:
        os.environ.pop("GITHUB_REPOSITORY", None)
        if old: os.environ["GITHUB_REPOSITORY"] = old


def test_week_days_are_green_when_the_plan_was_followed_and_yellow_when_not():
    from coach import dashboard as D, match as M
    from coach.calendar import session_from
    plans = {"2026-11-17": "Easy run 6.5 km", "2026-11-18": "Bike 5×5' tempo", "2026-11-16": "Easy run 5 km", "2026-11-19": "Easy run 5 km"}
    mins = {"2026-11-17": 40, "2026-11-18": 60, "2026-11-16": 30, "2026-11-19": 30}

    class Cal:
        def plan(self, day, draft=False):
            t = plans.get(day.isoformat())
            return [{"session": session_from(t, {"min": mins[day.isoformat()]}, 6.5 if "6.5" in t else None), "workoutId": None}] if t and not draft else []
    acts = [{"date": "2026-11-17", "sport": "run", "distance_km": 3.38, "duration_min": 20, "name": "Run"},
            {"date": "2026-11-18", "sport": "bike", "distance_km": 30, "duration_min": 58, "name": "Ride"}]
    M.tag_followed(acts, Cal(), [dt.date(2026, 11, 16) + dt.timedelta(days=i) for i in range(3)])
    rows = {r["date"]: r for r in D._day_rows(Cal(), acts, dt.date(2026, 11, 16), 4, dt.date(2026, 11, 18))}
    assert rows["2026-11-18"]["status"] == "ok" and rows["2026-11-17"]["status"] == "partial"
    assert rows["2026-11-16"]["status"] == "partial" and rows["2026-11-19"]["status"] == ""    # planned, nothing done / still to come
    assert rows["2026-11-18"]["done_status"] == ["ok"] and rows["2026-11-17"]["done_status"] == ["part"]
    assert 'class="a-ok"' in D._week_row(rows["2026-11-18"]) and 'class="a-part"' in D._week_row(rows["2026-11-17"])
    assert D._act_status({"sport": "run"}) == "" and D._act_status({"plan_score": 0.2}) == ""      # not planned / not what was asked
    assert "5×5' tempo" and session_from("Bike 5×5' tempo")["duration_min"] is None       # not 5 minutes


def test_planned_length_comes_from_the_garmin_workout_not_the_title():
    from coach.calendar import Calendar

    class Api:
        def get_scheduled_workouts(self, y, m):
            return {"calendarItems": [{"itemType": "workout", "date": "2026-11-18", "title": "Coach · Bike 5×5' tempo", "workoutId": 9}]} if (y, m) == (2026, 11) else {}
        def get_workout_by_id(self, wid): return {"description": "x", "estimatedDurationInSecs": 3900}
    e = Calendar(Api(), {}).plan(dt.date(2026, 11, 18))[0]
    assert e["session"]["duration_min"] == 65


def test_cleanup_deletes_nothing_when_the_calendar_cant_be_read():
    from coach import garmin_api as G
    from coach.calendar import Calendar

    class Api:
        deleted = []
        def get_scheduled_workouts(self, y, m): raise RuntimeError("429")
        def get_workouts(self, start, limit): return [{"workoutId": 1, "workoutName": "Coach · Easy run 5 km"}]
        def delete_workout(self, wid): self.deleted.append(wid)
        def unschedule_workout(self, sid): pass
    api = Api()
    assert G.purge_leftovers(api, Calendar(api, {}), dt.date(2026, 11, 18)) == 0 and api.deleted == []


def test_a_swim_done_as_two_blocks_still_counts_when_the_distance_matches():
    from coach import match as M
    from coach.calendar import session_from
    s = session_from("Build-up swim 1100 m (optional)", {"min": 45})
    assert s["sport"] == "swim" and s["distance_km"] == 1.1
    assert M.similarity(s, {"sport": "swim", "distance_km": 1.1, "duration_min": 23}) == 1.0     # 600 + 500 m, no rests
    assert M.similarity(s, {"sport": "swim", "distance_km": 0.5, "duration_min": 12}) < 0.5


def test_no_running_until_a_date_drops_the_runs_and_keeps_the_rest():
    from coach import planner as P
    mon = dt.date(2026, 11, 23)
    tpl = {"mon": ["swim_technique"], "tue": ["run_strides", "bike_spin"], "wed": ["bike_quality"], "thu": ["rest"],
           "fri": ["run_strides", "strength_core"], "sat": ["bike_long"], "sun": ["run_long"]}
    out = P.apply_constraints(tpl, mon, {"no_run_until": dt.date(2026, 11, 26)}, dt.date(2026, 11, 23))
    assert out["tue"] == ["bike_spin"] and out["fri"] == ["run_strides", "strength_core"] and out["sun"] == ["run_long"]
    out2 = P.apply_constraints({"tue": ["run_easy"]} | {d: [] for d in ("mon", "wed", "thu", "fri", "sat", "sun")}, mon,
                               {"no_run_until": dt.date(2026, 11, 26)}, dt.date(2026, 11, 23))
    assert out2["tue"] == ["bike_easy"]                       # no running: the aerobic work moves to the bike
    out3 = P.apply_constraints({"tue": ["run_easy", "strength_core"], "wed": ["rest"]} | {d: [] for d in ("mon", "thu", "fri", "sat", "sun")},
                               mon, {"no_run_until": dt.date(2026, 11, 26)}, dt.date(2026, 11, 23))
    assert out3["tue"] == ["strength_core", "bike_easy"] and out3["wed"] == ["rest"]      # rest days stay rest


def test_spare_strength_workouts_replace_the_old_ones_and_stay_off_the_calendar():
    from coach import garmin_api as G

    class Api:
        deleted, uploaded = [], []
        def get_workouts(self, start, limit):
            return [{"workoutId": 1, "workoutName": "Coach spare · Strength & core 30'"},
                    {"workoutId": 2, "workoutName": "Coach · Easy run 5 km"}]
        def delete_workout(self, wid): self.deleted.append(wid)
        def upload_workout(self, wj):
            self.uploaded.append(wj); return {"workoutId": 100 + len(self.uploaded)}
    api = Api()
    ids = G.refresh_spares(api, "Coach", [{"workoutName": "Coach spare · A"}, {"workoutName": "Coach spare · B"}])
    assert api.deleted == [1] and ids == ["101", "102"]


def test_strength_tab_also_shows_library_workouts_no_calendar_day_has():
    from coach import dashboard as D, strength as ST, workouts as WK
    from coach.calendar import Calendar
    from coach.planner import Phase
    ph = Phase("run", "base", "b", None, None, 1.0, False, 10)
    ST.set_loads({})
    wj = WK.to_garmin(ST.make_strength("strength", ph, 1), {}, "d")

    class Api:
        def get_scheduled_workouts(self, y, m):
            return {"calendarItems": [] if (y, m) != (2026, 11) else [
                {"itemType": "workout", "date": "2026-11-18", "title": "Coach draft · Strength · power 37'", "workoutId": 2, "id": 20}]}
        def get_workouts(self, start, limit):
            return [{"workoutId": 2, "workoutName": "Coach draft · Strength · power 37'"},
                    {"workoutId": 1, "workoutName": "Coach draft · Strength · lower body 52'"},
                    {"workoutId": 9, "workoutName": "My strength thing"}]
        def get_workout_by_id(self, wid): return wj
    api = Api()
    got = D._strength_workouts(Calendar(api, {}), dt.date(2026, 11, 12))
    assert [w["title"] for w in got] == ["Strength · power 37'", "Strength · lower body 52'"]
    html = D._strength_html({"strength": got})
    assert "Strength · power" in html and "Strength · lower body" in html and html.count('data-st=') == 2
    assert "My strength thing" not in html


def make_run_for_test(ph):
    from coach.planner import make_run
    return make_run("run_easy", 6, ph)


def test_every_strength_exercise_has_a_garmin_name_the_watch_can_show():
    from coach import strength as ST
    for name, (cat, key) in ST.GARMIN_EXERCISE.items():
        if name in ST.WARMUP_MOVES:          # plain timed steps: no Garmin exercise at all
            continue
        assert key, f"{name} has no Garmin exercise name: the watch would show 'Go'"


def test_a_short_jog_isnt_a_run_and_strength_done_yesterday_isnt_repeated():
    from coach import garmin_api as G, week as W, dashboard as D
    from coach.planner import Phase, make_rest
    from coach.strength import make_strength
    jog = G.normalize_activity({"activityType": {"typeKey": "running"}, "distance": 1700, "duration": 600,
                                "startTimeLocal": "2026-11-13 08:00:00"})
    run = G.normalize_activity({"activityType": {"typeKey": "running"}, "distance": 6200, "duration": 2000,
                               "startTimeLocal": "2026-11-13 08:00:00"})
    assert jog["sport"] == "other" and run["sport"] == "run"
    ph = Phase("run", "base", "b", None, None, 1.0, False, 10)
    fri = dt.date(2026, 11, 13)
    acts = [{"date": "2026-11-12", "sport": "strength", "name": "Strength", "distance_km": 0, "duration_min": 47}]
    led = W.ledger(acts, fri, {"friday": ["strength_core"]}, {}, None)
    assert led["strength_yesterday"] and led["strength"] == 1
    out, notes, why = W.apply([make_strength("strength_core", ph, 1)], led, ph, {})
    assert [s.kind for s in out] == ["rest"] and "no strength today" in notes[0]
    led = W.ledger([], fri, {"friday": ["strength_core"]}, {}, None)
    assert [s.kind for s in W.apply([make_strength("strength_core", ph, 1)], led, ph, {})[0]] == ["strength_core"]
    assert D._done_text(acts[0], " — ", ", ") == "Strength — 47'"
    sun = [{"date": "2026-11-15", "sport": "strength", "name": "Strength · power", "distance_km": 0, "duration_min": 43}]
    mon = W.ledger(sun, dt.date(2026, 11, 16), {"monday": ["strength_core"]}, {}, None)       # last week's Sunday, on a Monday
    assert mon["strength_yesterday"]
    assert [s.kind for s in W.apply([make_strength("strength_core", ph, 1)], mon, ph, {})[0]] == ["rest"]
    assert jog["short_run"] and not run["short_run"]
    notes = []
    kept = engine.account_for_today([make_run_for_test(ph)], [jog], ph, notes)
    assert kept == [] and "a test, not a run" in notes[0]


def test_run_override_sets_an_easy_run_for_that_day_only():
    from coach.planner import Phase, make_run, run_override
    from coach.strength import make_strength
    ph = Phase("run", "base", "b", None, None, 1.0, False, 10)
    d = dt.date(2026, 11, 27)
    cfg = {"run_override": {"2026-11-27": 4}}
    out = run_override([make_strength("strength_core", ph, 1)], d, cfg, ph)
    assert [s.kind for s in out][0] == "run_easy" and out[0].distance_km == 4 and any(s.sport == "strength" for s in out)
    out = run_override([make_run("run_long", 11, ph)], dt.date(2026, 11, 27), cfg, ph)
    assert len(out) == 1 and out[0].kind == "run_easy" and out[0].distance_km == 4
    other = [make_run("run_long", 11, ph)]
    assert run_override(other, dt.date(2026, 11, 28), cfg, ph) == other

def test_ski_day_counts_only_the_runs_down_not_the_lifts():
    from coach import strava as S
    g = [{"date": "2026-11-24", "start": "2026-11-24T11:05:00", "sport": "other", "type": "resort_skiing",
          "distance_km": 41.0, "duration_min": 232}]
    s = [{"date": "2026-11-24", "start": "2026-11-24T11:10:42", "sport": "other", "type": "alpineski",
          "distance_km": 22.63, "duration_min": 94.8}]
    allacts, extra = S.merge(g, s)
    assert extra == [] and len(allacts) == 1
    assert allacts[0]["distance_km"] == 22.63 and allacts[0]["duration_min"] == 94.8
    # no Strava twin: Garmin's own numbers stay
    assert S.merge(g, [])[0][0]["distance_km"] == 41.0

def test_garmin_ski_day_uses_the_summary_without_lifts():
    from coach import garmin_api as G
    class Api:
        def get_activities_by_date(self, a, b):
            return [{"activityId": 1, "startTimeLocal": "2026-11-24 11:05:00", "distance": 41000, "duration": 13920,
                     "activityType": {"typeKey": "resort_skiing"}}]
        def get_activity(self, i): return {"summaryDTO": {"distance": 22650, "movingDuration": 5700}}
    got = G.fetch_activities(Api(), dt.date(2026, 11, 24), dt.date(2026, 11, 24))
    assert got[0]["distance_km"] == 22.65 and got[0]["duration_min"] == 95.0

def test_day_check_uses_the_cheaper_model_and_calls_are_costed():
    from coach import ai
    cfg = {"ai": {"openai_model": "gpt-5.5", "openai_day_model": "gpt-5.4-mini"}}
    assert ai.model_for(cfg, "openai") == "gpt-5.5" and ai.model_for(cfg, "openai", "day") == "gpt-5.4-mini"
    assert ai.model_for({"ai": {"openai_model": "gpt-5.5"}}, "openai", "day") == "gpt-5.5"
    assert ai.model_for({}, "openai", "day") == "gpt-5.4-mini"
    assert ai.model_for({"ai": {}}, "anthropic", "day") == "claude-sonnet-5-5"
    ai.USAGE.clear(); ai._record("gpt-5.5", "t", 10000, 1000)
    assert abs(ai.USAGE[0]["usd"] - 0.08) < 1e-6 and "1 calls" in ai.usage_summary()
    ai.USAGE.clear()

def test_load_model_scores_every_sport_and_flags_leg_fatigue():
    from coach import load as L
    d = dt.date(2026, 11, 25)
    ski = {"date": "2026-11-24", "sport": "other", "type": "resort_skiing", "name": "Parsenn Ski",
           "duration_min": 95, "avg_hr": 120}
    assert 0 < L.stress(ski) < 100 and L.leg_factor(ski) == 0.9
    ride = {"date": "2026-11-20", "sport": "bike", "duration_min": 60, "avg_power": 265}
    assert L.stress(ride, {"athlete": {"ftp_w": 265}}) == 100.0          # an hour at FTP
    assert L.stress({"sport": "run", "duration_min": 0}) == 0
    base = [{"date": (d - dt.timedelta(days=n)).isoformat(), "sport": "run", "duration_min": 40, "avg_hr": 145}
            for n in range(4, 30, 2)]
    quiet = L.leg_fatigue(base, d)
    after_ski = L.leg_fatigue(base + [ski], d)
    assert after_ski["index"] > quiet["index"] and after_ski["level"] in ("raised", "high")
    s = L.summary(base + [ski, ride], d)
    assert set(s["by_sport"]) == {"run", "bike", "other"} and s["overall"]["ctl"] > 0
    assert L.fitness([], d)["ctl"] == 0

def _design_cfg(**ai_extra):
    return dict(CFG, ai=dict(CFG.get("ai") or {}, enabled=True, provider="anthropic", week_design=True, **ai_extra))


def test_week_design_validation_catches_unsafe_weeks():
    from coach import design as DS
    from coach.planner import phase_for, template_for
    cfg = _design_cfg()
    d = dt.date(2026, 10, 19)
    phase = phase_for(d, cfg)
    base = {w: list(v) for w, v in template_for(phase, cfg).items()}
    assert DS.validate(base, base, cfg, {}, phase, d) == []
    bad = {w: list(v) for w, v in base.items()}
    bad["mon"] = ["run_easy"]
    assert any("rest day" in p for p in DS.validate(bad, base, cfg, {}, phase, d))
    bad = {w: list(v) for w, v in base.items()}
    bad["mon"] = bad["mon"] + ["run_long"]
    assert DS.validate(bad, base, cfg, {}, phase, d)                     # one long run too many
    assert any("quality" in p for p in DS.validate(base, base, cfg, {"return_mode": True}, phase, d)) or \
        "run_quality" not in sum(base.values(), [])


def test_week_design_is_saved_used_for_the_plan_and_falls_back_when_unsafe(tmp_path=None):
    import tempfile, os
    from pathlib import Path
    from coach import design as DS
    from coach.planner import phase_for, template_for, week_parts, WEEKDAYS
    os.environ["ANTHROPIC_API_KEY"] = "x"
    cfg = _design_cfg()
    d = dt.date(2026, 10, 19)
    phase = phase_for(d, cfg)
    base = {w: list(v) for w, v in template_for(phase, cfg).items()}
    mine = {w: list(v) for w, v in base.items()}
    mine["sat"], mine["fri"] = base["fri"], base["sat"]          # a swap that keeps every rule

    class Client:
        provider = "anthropic"
        def __init__(self, days): self.days, self.n = days, 0
        def _create(self, **kw):
            from types import SimpleNamespace as NS
            self.n += 1
            body = {"days": [{"day": w, "sessions": self.days[w], "purpose": "p"} for w in WEEKDAYS],
                    "intent": "Easy week after skiing", "risks": ["heel"], "changes_vs_template": "swapped Fri/Sat"}
            return NS(content=[NS(type="text", text=json.dumps(body))])
        @property
        def messages(self):
            from types import SimpleNamespace as NS
            return NS(create=self._create)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        c, info = DS.ensure(cfg, root, d, {"target_km": 20}, [], [], [], {}, client=Client(mine), prov="anthropic")
        assert info and info["intent"].startswith("Easy week") and (root / "data/coach_log/week-2026-10-19.json").exists()
        _, tpl, _, _ = week_parts(d, c, {"target_km": 20})
        assert tpl["sat"] == mine["sat"] and tpl["fri"] == mine["fri"]
        # a later run only reads the saved design: no new AI call
        cl2 = Client(mine)
        c2, info2 = DS.ensure(cfg, root, d, {"target_km": 20}, [], [], [], {}, client=cl2, prov="anthropic")
        assert info2 is None and cl2.n == 0 and week_parts(d, c2, {"target_km": 20})[1]["sat"] == mine["sat"]
    with tempfile.TemporaryDirectory() as tmp:
        broken = {w: list(v) for w, v in base.items()}
        broken["mon"] = ["run_easy"]                                 # breaks the rest day rule, twice
        cl = Client(broken)
        c, info = DS.ensure(cfg, Path(tmp), d, {"target_km": 20}, [], [], [], {}, client=cl, prov="anthropic")
        assert not info.get("used") and info.get("problems") and cl.n == 2       # asked, retried, gave up
        assert week_parts(d, c, {"target_km": 20})[1] == dict(base) or week_parts(d, c, {"target_km": 20})[1]["mon"] == ["rest"]
        saved = [json.loads(f.read_text()) for f in Path(tmp).rglob("*.json")]
        assert len(saved) == 1 and "days" not in saved[0] and saved[0]["failed_on"] == d.isoformat()   # only the failure note
    # switched off (the default): nothing is asked
    cl = Client(mine)
    assert DS.ensure(CFG, Path("/nonexistent"), d, {}, [], [], [], {}, client=cl, prov="anthropic")[1] is None and cl.n == 0

def test_week_review_is_written_once_saved_and_fed_to_the_next_design():
    import tempfile, os
    from pathlib import Path
    from types import SimpleNamespace as NS
    from coach import review as RV, design as DS
    os.environ["ANTHROPIC_API_KEY"] = "x"
    cfg = dict(_design_cfg(), ai=dict(_design_cfg()["ai"], weekly_review=True))
    d = dt.date(2026, 11, 23)                                   # the week after the one reviewed
    acts = [{"date": "2026-11-17", "sport": "bike", "name": "Ride", "distance_km": 30, "duration_min": 60, "avg_hr": 140},
            {"date": "2026-11-21", "sport": "run", "name": "Run", "distance_km": 6, "duration_min": 36, "avg_hr": 150}]
    seen = []

    class Client:
        provider = "anthropic"
        @property
        def messages(self):
            def create(**kw):
                seen.append(kw)
                body = {"verdict": "mixed", "summary": "Rode well, one run.", "went_well": ["ride"], "concerns": ["only 1 run"],
                        "next_week": ["easy 4 km first"], "load_comment": "ctl low"}
                return NS(content=[NS(type="text", text=json.dumps(body))])
            return NS(create=create)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        planned = lambda day: [{"title": "Easy run", "kind": "run_easy"}] if day.weekday() == 5 else []   # noqa: E731
        rec = RV.ensure(cfg, root, d, acts, planned, [{"date": "2026-11-19", "text": "heel hurts"}], lambda m: None,
                        client=Client(), prov="anthropic")
        assert rec and rec["verdict"] == "mixed" and (root / "data/coach_log/review-2026-11-16.json").exists()
        ctx = json.loads(seen[0]["messages"][0]["content"].split("(JSON):\n", 1)[1])
        assert ctx["week_of"] == "2026-11-16" and ctx["totals"]["run"]["km"] == 6.0
        assert any(day["planned"] == ["Easy run"] for day in ctx["days"])
        assert RV.ensure(cfg, root, d, acts, planned, [], lambda m: None, client=Client(), prov="anthropic") is None
        assert len(seen) == 1                                    # once per week
        # nothing happened that week: no review
        assert RV.ensure(cfg, Path(tmp) / "x", d, [], planned, [], lambda m: None, client=Client(), prov="anthropic") is None
        # the next design reads it
        ctx2 = DS._context(cfg, d, {}, __import__("coach.planner", fromlist=["x"]).phase_for(d, cfg), acts, {}, [], [], {},
                           review=RV.read(root, dt.date(2026, 11, 16)))
        assert ctx2["last_week_review"]["next_week"] == ["easy 4 km first"]
    # off by default
    assert RV.ensure(_design_cfg(), Path("/nonexistent"), d, acts, planned, [], lambda m: None) is None

def test_body_data_is_saved_summarised_and_flags_muscle_loss():
    import tempfile
    from pathlib import Path
    from coach import body
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        assert body.summary(root, dt.date(2026, 11, 24)) is None
        assert body.add(root, [{"date": "2026-10-20", "weight_kg": 75.2, "muscle_kg": 63.9, "fat_kg": 8.2},
                               {"date": "2026-11-24", "weight_kg": 75.2, "muscle_kg": 62.9, "fat_kg": 8.9, "visceral": 1.8},
                               {"date": "2026-11-25", "note": "no numbers"}]) == 2
        assert body.add(root, [{"date": "2026-11-24", "weight_kg": 75.2, "muscle_kg": 62.9, "fat_kg": 8.9, "visceral": 1.8}]) == 0
        s = body.summary(root, dt.date(2026, 11, 24))
        assert s["latest"]["muscle_kg"] == 62.9 and s["change_since"]["muscle_kg"] == -1.0 and s["change_since"]["fat_kg"] == 0.7
        assert s["flags"] and "muscle" in s["flags"][0]


def test_scale_notes_become_body_entries():
    from types import SimpleNamespace as NS
    from coach import ai
    body = {"unavailable": [], "moves": [], "no_swim_until": "", "no_run_until": "", "day_plan": [], "summary": "",
            "preferences": [], "notes_used": ["7"], "body": [
                {"date": "2026-11-24", "weight_kg": 75.2, "muscle_kg": 62.9, "fat_kg": None, "fat_pct": None, "lean_kg": None,
                 "water_kg": 43.6, "bone_kg": None, "visceral": None, "bmr_kcal": None},
                {"date": "2025-01-01", "weight_kg": 80, "fat_kg": None, "fat_pct": None, "muscle_kg": None, "lean_kg": None,
                 "water_kg": None, "bone_kg": None, "visceral": None, "bmr_kcal": None}]}
    cl = FakeClaude(schedule=body)
    out = ai.schedule_changes(CFG, {"today": "2026-11-24", "weekday": "Tuesday", "until": "2026-12-07",
                                    "open_notes": [{"id": "7", "created": "2026-11-24T08:00", "text": "scale 75.2 muscle 62.9"}],
                                    "earlier_notes": [], "current_preferences": []}, client=cl, prov="anthropic")
    assert [e["date"] for e in out["body"]] == ["2026-11-24"] and out["notes_used"] == ["7"]      # a date from 2025 is ignored


def test_block_review_is_due_after_four_weekly_reviews_or_a_race_and_feeds_the_design():
    import tempfile, os
    from pathlib import Path
    from types import SimpleNamespace as NS
    from coach import block as BL
    os.environ["ANTHROPIC_API_KEY"] = "x"
    cfg = dict(_design_cfg(), ai=dict(_design_cfg()["ai"], block_review=True))
    d = dt.date(2026, 12, 21)
    seen = []

    class Client:
        provider = "anthropic"
        @property
        def messages(self):
            def create(**kw):
                seen.append(kw)
                body = {"assessment": "Rebuilt the base.", "fitness_trend": "ctl up", "priorities": ["3 runs"],
                        "avoid": ["quality runs"], "tests": [], "message": "Good block."}
                return NS(content=[NS(type="text", text=json.dumps(body))])
            return NS(create=create)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "data/coach_log").mkdir(parents=True)

        def review(week):
            (root / f"data/coach_log/review-{week}.json").write_text(json.dumps(
                {"week_of": week, "verdict": "mixed", "summary": "s", "went_well": [], "concerns": [], "next_week": [],
                 "load_comment": ""}))
        for w in ("2026-11-16", "2026-11-23", "2026-11-30"):
            review(w)
        assert BL.ensure(cfg, root, d, [], client=Client(), prov="anthropic") is None       # only 3 reviews, no race last week
        review("2026-12-07")
        rec = BL.ensure(cfg, root, d, [], client=Client(), prov="anthropic")
        assert rec and rec["covers_to"] == "2026-12-07" and rec["priorities"] == ["3 runs"] and len(seen) == 1
        for f in (root / "data/coach_log").glob("block-*.json"):      # "created" is the real clock: pin it to the test's day
            f.write_text(f.read_text().replace(rec["created"], d.isoformat() + "T08:00"))
        assert BL.latest(root, d)["assessment"] == "Rebuilt the base."
        # the week after a race (Silvesterlauf 13 Dec) a block review is due even with fewer reviews
        with tempfile.TemporaryDirectory() as t2:
            r2 = Path(t2)
            (r2 / "data/coach_log").mkdir(parents=True)
            (r2 / "data/coach_log/review-2026-12-07.json").write_text(json.dumps({"week_of": "2026-12-07", "verdict": "mixed",
                "summary": "s", "went_well": [], "concerns": [], "next_week": [], "load_comment": ""}))
            assert BL.due(cfg, r2, dt.date(2026, 12, 14)) and not BL.due(cfg, r2, dt.date(2026, 12, 21))
        assert BL.ensure(cfg, root, d, [], client=Client(), prov="anthropic") is None       # covered now
        from coach import design as DS
        assert DS._block(root, d)["avoid"] == ["quality runs"]
    # off by default
    assert BL.ensure(_design_cfg(), Path("/nonexistent"), d, [], client=Client(), prov="anthropic") is None

def test_week_design_ignores_past_days_in_return_mode_and_doesnt_retry_a_failure_the_same_day():
    import tempfile, os
    from pathlib import Path
    from types import SimpleNamespace as NS
    from coach import design as DS
    from coach.planner import phase_for, template_for, WEEKDAYS
    os.environ["ANTHROPIC_API_KEY"] = "x"
    cfg = _design_cfg()
    d = dt.date(2026, 10, 21)                                    # a Wednesday: Monday and Tuesday are over
    phase = phase_for(d, cfg)
    base = {w: list(v) for w, v in template_for(phase, cfg).items()}
    past_quality = {w: list(v) for w, v in base.items()}
    past_quality["tue"] = ["run_quality"]                        # a past day keeps the template's quality run
    past_quality["thu"], past_quality["fri"] = ["rest"], [k for k in base["fri"] if not k.startswith("run_")] or ["rest"]
    wt = {"return_mode": True}
    bad_today = {w: list(v) for w, v in past_quality.items()}
    bad_today["wed"] = ["run_quality"]
    assert DS.validate(past_quality, base, cfg, wt, phase, d) == [] or not any("quality" in p for p in DS.validate(past_quality, base, cfg, wt, phase, d))
    assert any("quality" in p for p in DS.validate(bad_today, base, cfg, wt, phase, d))
    calls = []

    class Client:
        provider = "anthropic"
        @property
        def messages(self):
            def create(**kw):
                calls.append(1)
                body = {"days": [{"day": w, "sessions": bad_today[w], "purpose": "p"} for w in WEEKDAYS], "intent": "i",
                        "risks": [], "changes_vs_template": "none"}
                return NS(content=[NS(type="text", text=json.dumps(body))])
            return NS(create=create)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _, info = DS.ensure(cfg, root, d, wt, [], [], [], {}, client=Client(), prov="anthropic")
        assert not info.get("used") and len(calls) == 2
        _, again = DS.ensure(cfg, root, d, wt, [], [], [], {}, client=Client(), prov="anthropic")
        assert again is None and len(calls) == 2                 # not asked again the same day
        DS.ensure(cfg, root, d + dt.timedelta(days=1), wt, [], [], [], {}, client=Client(), prov="anthropic")
        assert len(calls) == 4                                   # but tomorrow it tries again

def test_strength_done_ahead_of_the_plan_takes_the_place_of_the_next_planned_one():
    from coach import week as W
    from coach.planner import Phase, make_run
    from coach.strength import make_strength
    ph = Phase("run", "base", "b", None, None, 1.0, False, 10)
    tpl = {"mon": ["strength_core"], "tue": ["run_easy"], "wed": ["bike_easy"], "thu": ["strength"], "fri": ["strength_core"],
           "sat": ["bike_long"], "sun": ["run_long"]}
    dist = {"long": 10, "quality": 0, "easy": 5, "brick": 0}
    mon = dt.date(2026, 11, 23)
    acts = [{"date": "2026-11-23", "sport": "strength", "distance_km": 0, "duration_min": 30},        # Monday: as planned
            {"date": "2026-11-24", "sport": "strength", "distance_km": 0, "duration_min": 30}]       # Tuesday: ahead of the plan
    wed = dt.date(2026, 11, 26)                                             # Thursday: a day after no strength
    led = W.ledger(acts, wed, tpl, dist, None)
    sessions, notes, _ = W.apply([make_strength("strength", ph, 1)], led, ph, dist)
    assert not [s for s in sessions if s.sport == "strength"]               # Thursday's session is the one done Tuesday
    # nothing done ahead: Thursday's strength stays
    led2 = W.ledger(acts[:1], wed, tpl, dist, None)
    kept, _, _ = W.apply([make_strength("strength", ph, 1)], led2, ph, dist)
    assert [s for s in kept if s.sport == "strength"]

def test_design_rejects_runs_during_a_requested_running_stop():
    from coach import design as DS
    d = dt.date(2026, 11, 25)
    cfg = dict(CFG, _constraints={"no_run_until": dt.date(2026, 11, 26)})
    base = {w: ["bike_easy"] for w in DS.WEEKDAYS}
    base["fri"] = ["run_easy"]
    phase = phase_for(d, cfg)
    ok = DS.validate(base, base, cfg, {}, phase, d)
    assert not any("won't run" in p for p in ok)
    bad = dict(base, thu=["run_easy"])
    assert any("won't run" in p for p in DS.validate(bad, dict(base, thu=["run_easy"]), cfg, {}, phase, d))


def test_first_runs_after_a_requested_stop_are_short():
    from coach.planner import week_parts
    d = dt.date(2026, 11, 27)
    wt = {"target_km": 15, "return_mode": True}
    cfg = dict(CFG, _constraints={"no_run_until": dt.date(2026, 11, 26)})
    assert week_parts(d, cfg, wt)[2]["easy"] <= 4
    assert week_parts(d, CFG, wt)[2]["easy"] > 0


def test_strength_never_progresses_reps_and_weight_together_and_holds_when_returning():
    from coach import strength as ST
    ST.set_loads({})
    ph = phase_for(dt.date(2026, 10, 5), CFG)
    detail = {w: ST.make_strength("strength", ph, w).detail for w in range(4)}
    assert detail[0] != detail[1] != detail[2]       # something changes each week
    assert ST._load("front_squat", 1) == ST._load("front_squat", 0) and ST._wave(2) == 0   # week 3: weight only
    assert ST._load("front_squat", 2) == ST._load("front_squat", 0) + 2 and ST._wave(1) == 1  # week 2: reps only
    assert ST._load("front_squat", 3) == ST._load("front_squat", 0)       # deload


def test_withings_weigh_ins_become_body_entries():
    import os
    from coach import withings as WI
    groups = [{"grpid": 1, "date": 1795600000, "measures": [{"value": 7520, "type": 1, "unit": -2}, {"value": 629, "type": 76, "unit": -1},
                                                              {"value": 89, "type": 8, "unit": -1}, {"value": 1, "type": 999, "unit": 0}]},
              {"grpid": 2, "date": 1795603600, "measures": [{"value": 7490, "type": 1, "unit": -2}]}]     # later the same day
    rows = WI.parse(groups)
    assert len(rows) == 1 and rows[0]["weight_kg"] == 74.9 and "muscle_kg" not in rows[0]         # the day's last weigh-in
    rows = WI.parse(groups[:1])
    assert rows[0]["weight_kg"] == 75.2 and rows[0]["muscle_kg"] == 62.9 and rows[0]["fat_kg"] == 8.9
    for k in WI.ENV:
        os.environ.pop(k, None)
    assert WI.fetch(dt.date(2026, 11, 1)) == []                                  # not connected: nothing, no error
    for k, v in zip(WI.ENV, ("id", "secret", "refresh")):
        os.environ[k] = v
    calls = []

    def http(url, data=None, token=None):
        calls.append(url)
        if url == WI.TOKEN_URL:
            return {"status": 0, "body": {"access_token": "A", "refresh_token": "R2"}}
        return {"status": 0, "body": {"measuregrps": groups[:1]}}
    assert WI.fetch(dt.date(2026, 11, 1), http=http)[0]["weight_kg"] == 75.2 and calls == [WI.TOKEN_URL, WI.MEASURE_URL]
    assert WI.fetch(dt.date(2026, 11, 1), http=lambda *a, **k: {"status": 401, "error": "bad"}) == []   # an error: the scale is extra
    for k in WI.ENV:
        os.environ.pop(k, None)


def test_dashboard_insight_tabs_and_password_lock():
    import tempfile, base64, re
    from coach import dashboard as D, insights as I, lock as K
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    d = dt.date(2026, 10, 16)
    with fresh(), tempfile.TemporaryDirectory() as tmp:
        api = FakeGarmin(d)
        data = D.build_data(api, CFG, d)
        data["insights"] = I.collect(api, CFG, d, Path(tmp))
        again = I.health_history(api, Path(tmp), d, limit=200)
    assert len(again) == I.HISTORY_DAYS and data["insights"]["goals"]
    private, public = D.render_html(data), D.render_html(data, private=False)
    assert 'id="body"' in private and "HRV last night" in private
    assert 'id="body"' not in public and "HRV last night" not in public and 'id="goals"' in public
    assert "__" + "SECTIONS__" not in private
    # the coach's latest reviews show on the Goals tab, only on a private page (they talk about injuries)
    data["insights"]["coach"] = {"block": {"file_date": "2026-10-12", "assessment": "Solid block.",
                                           "priorities": ["Grow the long run"], "avoid": ["Back-to-back runs"]},
                                 "week": {"file_date": "2026-10-12", "verdict": "on_track", "summary": "Good week.",
                                          "next_week": ["Keep it easy"], "concerns": []}}
    data["insights"]["records"] = [{"label": "Best 5 km (Garmin record)", "value": "19:40", "date": "2026-05-01", "type": 3}]
    private, public = D.render_html(data), D.render_html(data, private=False)
    assert "Grow the long run" in private and "On track" in private and "Grow the long run" not in public
    assert "19:40" in private and "19:40" in public
    api.get_personal_record = lambda: [{"typeId": 3, "value": 1180.4, "activityType": "running",
                                        "actStartDateTimeLocalFormatted": "2026-05-01 09:00:00"},
                                       {"typeId": 7, "value": 21100.0, "activityType": "running"}]
    # easy share from Garmin's session labels; an impossible swim is left out; Garmin's daily predictions fill the history
    acts = [{"date": "2026-10-10", "sport": "run", "duration_min": 80, "te_label": "AEROBIC_BASE"},
            {"date": "2026-10-12", "sport": "run", "duration_min": 40, "te_label": "VO2MAX"},
            {"date": "2026-10-13", "sport": "bike", "duration_min": 90, "te_label": None}]
    assert I.easy_share(acts, d) == 67
    assert not I._real_swim({"distance_km": 11.88, "duration_min": 130.3})       # a paddleboard session saved as a swim
    assert I._real_swim({"swum_m": 1500, "duration_min": 32}) and I._real_swim({"swum_m": 3675, "duration_min": 89})
    # its type was corrected in Strava: it no longer counts as a swim (for the coach too)
    from coach import strava as SV
    g = {"date": "2026-08-11", "start": "2026-08-11T13:34:11", "sport": "swim", "type": "open_water_swimming",
         "distance_km": 11.88, "duration_min": 130.3}
    s = SV.normalize({"id": 1, "sport_type": "StandUpPaddling", "start_date_local": "2026-08-11T13:34:11Z",
                      "distance": 11883, "moving_time": 6182})
    merged = SV.merge([g], [s])[0]
    assert len(merged) == 1 and merged[0]["sport"] == "other" and merged[0]["type"] == "standuppaddling"
    run = dict(g, sport="run", type="running", distance_km=10)
    assert SV.merge([run], [dict(s, sport="run", type="run")])[0][0]["sport"] == "run"
    api.get_race_predictions = lambda s, e, t: [{"calendarDate": "2026-09-01", "timeHalfMarathon": 6240.0}, {"calendarDate": "x"}]
    assert I.prediction_history(api, d, d) == {"2026-09-01": {"hm": 6240.0}}
    # week-on-week changes: green when better, red when worse, grey when neither is better
    from coach import insights_html as IH
    assert "chg-good" in IH.chip(5700, 5760, "down", "time") and "−1:00" in IH.chip(5700, 5760, "down", "time")
    assert "chg-bad" in IH.chip(48, 46, "down", unit=" bpm") and "+2 bpm" in IH.chip(48, 46, "down", "int", " bpm")
    assert "chg-0" in IH.chip(74.6, 75.1, None, unit=" kg") and "same" in IH.chip(30, 30, "up")
    ch = {c["label"]: c for c in data["insights"]["changes"]}
    assert "Running, last 7 days" in ch and "Fitness (42-day load)" in ch
    assert all("before" in s_ for g_ in data["insights"]["goals"] for s_ in g_["signals"])
    assert "This week" in private and "HRV (7-day average)" not in public
    assert 'data-tab="gear"' not in private and 'id="trend-data"' in private and '"weight"' not in private.split('id="trend-data"')[1][:3000]
    assert I.records(api) == [{"label": "Best 5 km (Garmin record)", "value": "19:40", "date": "2026-05-01", "type": 3}]
    locked = K.lock(private, "correct horse")
    assert "HRV last night" not in locked
    raw = base64.b64decode(re.search(r'var D="([^"]+)"', locked).group(1))
    assert AESGCM(K._key("correct horse", raw[:16])).decrypt(raw[16:28], raw[28:], None).decode() == private


def test_training_history_fills_back_in_chunks_and_weighins_go_to_garmin_once():
    import tempfile
    from coach import insights as I, body as B, garmin_api as G
    d = dt.date(2026, 10, 16)
    with fresh(), tempfile.TemporaryDirectory() as tmp:
        api = FakeGarmin(d)
        old = d - dt.timedelta(days=900)
        api.acts.append(act(old.isoformat(), "running", 21.1, 100))           # a half marathon long ago
        start = d - dt.timedelta(weeks=I.ACT_WEEKS)
        recent = G.fetch_activities(api, start, d)
        days = I.training_history(api, CFG, Path(tmp), d, recent, start)
        assert old.isoformat() not in days                                    # one year back per run (2 chunks)
        for _ in range(8):
            days = I.training_history(api, CFG, Path(tmp), d, recent, start)
        assert days[old.isoformat()]["r"] == 21.1 and days[old.isoformat()]["l"] == 21.1
        h = json.loads((Path(tmp) / I.TRAINING).read_text())
        assert h["from"] <= (d - dt.timedelta(days=365 * 5)).isoformat()
        # Garmin's older race predictions, a year per call; a failing call stops without moving back
        calls = []
        def preds(s_, e_, t_):
            calls.append(s_)
            return [{"calendarDate": e_, "timeHalfMarathon": 6000.4, "time5K": 1300}]
        api.get_race_predictions = preds
        got = I.prediction_backfill(api, Path(tmp), d, {})
        assert len(calls) == I.CHUNKS_PER_RUN and got[(d - dt.timedelta(days=1)).isoformat()] == {"hm": 6000, "5k": 1300}
        def down(s_, e_, t_):
            raise RuntimeError("down")
        api.get_race_predictions = down
        before = json.loads((Path(tmp) / I.TRAINING).read_text())["pred_from"]
        I.prediction_backfill(api, Path(tmp), d, {})
        assert json.loads((Path(tmp) / I.TRAINING).read_text())["pred_from"] == before
        I.training_history(api, CFG, Path(tmp), d, recent, start)                 # rewriting the days keeps the predictions
        assert json.loads((Path(tmp) / I.TRAINING).read_text())["pred"]
        fit = I.fitness_series(days, d)
        assert fit[-1][0] == d.isoformat() and fit[-1][1] > 0
        # weigh-ins: copied once; a day Garmin already has is left alone; nothing if Garmin can't be read
        B.add(Path(tmp), [{"date": "2026-10-10", "weight_kg": 75.2, "fat_pct": 9.6, "water_kg": 46.6, "muscle_kg": 66.4},
                          {"date": "2026-10-12", "weight_kg": 74.9}])
        added = []
        api.add_body_composition = lambda ts, **k: added.append((ts, k))
        api.get_weigh_ins = lambda s_, e_: {"dailyWeightSummaries": [{"summaryDate": "2026-10-12"}] +
                                            [{"summaryDate": t[:10]} for t, _ in added]}
        assert B.to_garmin(api, Path(tmp), d) == 1 and added[0][0] == "2026-10-10T07:00:00"
        assert added[0][1]["percent_hydration"] == 62.0 and added[0][1]["muscle_mass"] == 66.4
        assert B.to_garmin(api, Path(tmp), d) == 0
        def broken(s_, e_):
            raise RuntimeError("down")
        api.get_weigh_ins = broken
        added.clear()
        assert B.to_garmin(api, Path(tmp), d) == 0 and not added


def test_triathlon_estimate_scales_each_leg_by_that_sports_form():
    from coach import insights as I
    last = {"date": "2026-06-28", "swim": "13:00", "bike": "30:34", "run": "21:40", "total": "1:11:14"}
    def swim(d, m, mins):
        return {"date": d, "sport": "swim", "swum_m": m, "duration_min": mins}
    def run(d, km, mins, te):
        return {"date": d, "sport": "run", "distance_km": km, "duration_min": mins, "aerobic_te": te, "name": "race"}
    then = [swim("2026-05-20", 1000, 22), swim("2026-06-02", 1000, 22), swim("2026-06-16", 1000, 22),
            swim("2026-06-22", 1000, 22), {"date": "2026-06-23", "sport": "bike", "duration_min": 40, "power_w": 220},
            run("2026-05-09", 10, 41.63, 4.8), run("2026-06-20", 8, 44, 2.5)]
    now = [swim("2026-11-23", 1000, 19.5), swim("2026-11-30", 1000, 19.5),
           {"date": "2026-12-18", "sport": "bike", "duration_min": 45, "avg_power": 240},
           run("2026-12-13", 8.33, 38.98, 4.6), run("2026-12-24", 6.2, 34.4, 3.0)]
    t = I.tri_estimate(last, "tri_sprint", now, then, dt.date(2026, 12, 25), {"5k": 1230}, {"5k": 1240})
    legs = {x["leg"]: x for x in t["legs"]}
    # run: the race two weeks ago as a fresh 5 km, +4 % off the bike (easy runs don't count), not Garmin's prediction
    eq_now = 38.98 * 60 * (5 / 8.33) ** I.RIEGEL
    assert legs["Run"]["est"] == round(eq_now * I.OFF_BIKE) and legs["Run"]["est"] > 1300 and "race" in legs["Run"]["basis"]
    # swim: faster training pace counts for at most 3 %, but 3+ weeks off and fewer swims make it slower than last year
    assert legs["Swim"]["est"] > 780 and "weeks since the last swim" in legs["Swim"]["basis"]
    assert legs["Bike"]["est"] < 1834 and legs["Bike"]["pace_est"].endswith("km/h")
    assert legs["Transitions"]["est"] == 360 and t["total_last"] == 4274
    assert t["total_est"] == sum(x["est"] for x in t["legs"])
    # no hard run now: Garmin's prediction is the fallback; nothing at all: last year's time, marked unknown
    easy_run = dict(run("2026-12-20", 6, 33, 2.8), name="Evening Run")
    t1 = I.tri_estimate(last, "tri_sprint", [easy_run], then, dt.date(2026, 12, 25), {"5k": 1260}, {"5k": 1200})
    assert next(x for x in t1["legs"] if x["leg"] == "Run")["est"] == round(1260 * I.OFF_BIKE)
    # a race is found by its event type or its name even without Garmin's training effect
    named = [{"date": "2026-12-13", "sport": "run", "distance_km": 8.33, "duration_min": 38.98, "name": "Zürcher Silvesterlauf 2026"}]
    flagged = [{"date": "2026-12-13", "sport": "run", "distance_km": 8.33, "duration_min": 38.98, "name": "Zurich Running", "race": True}]
    easy = [{"date": "2026-12-13", "sport": "run", "distance_km": 8, "duration_min": 45, "name": "Evening Run", "aerobic_te": 2.9}]
    assert I.best_run(named, dt.date(2026, 12, 25)) and I.best_run(flagged, dt.date(2026, 12, 25))
    assert I.best_run(easy, dt.date(2026, 12, 25)) is None
    t2 = I.tri_estimate(last, "tri_sprint", [], [], dt.date(2026, 12, 25), None, None)
    assert all(x["est"] == x["last"] for x in t2["legs"]) and not t2["legs"][0]["known"]


def test_a_late_morning_check_leaves_last_nights_plan_alone():
    """GitHub ran the morning check at noon: today's workout (maybe under way) doesn't change."""
    d = dt.date(2026, 10, 14)
    with fresh():
        evening = engine.run_day(FakeGarmin(d), CFG, d, now=dt.datetime(2026, 10, 13, 21, 5), evening=True)
        assert evening["status"] == "planned"
        noon = FakeGarmin(d)
        res = engine.run_day(noon, CFG, d, now=dt.datetime(2026, 10, 14, 12, 8), wait_for_sleep=True)
        assert res["status"] == "done" and "stays as planned" in res["report"] and not noon.uploaded and not noon.deleted
        on_time = engine.run_day(FakeGarmin(d), CFG, d, now=dt.datetime(2026, 10, 14, 10, 15), wait_for_sleep=True)
        assert on_time["status"] == "planned"
    with fresh():       # nothing was planned the evening before: plan it, however late
        assert engine.run_day(FakeGarmin(d), CFG, d, now=dt.datetime(2026, 10, 14, 12, 8), wait_for_sleep=True)["status"] == "planned"


def test_tomorrows_draft_done_today_counts_and_is_remembered():
    """The long run drafted for Sunday, run on Saturday: it's that session, remembered after the draft is gone."""
    from coach import match as M
    from coach.calendar import session_from
    sat = dt.date(2026, 12, 26)
    class Cal:
        def plan(self, day, draft=False):
            if day == sat and not draft:
                return [{"session": session_from("Long ride 75'", {"min": 75})}]
            return [{"session": session_from("Long run 9 km", {"min": 51})}] if draft and day == dt.date(2026, 12, 27) else []
    run = {"date": "2026-12-26", "sport": "run", "duration_min": 51, "distance_km": 9.01}
    moves = {}
    assert M.tag_followed([run], Cal(), [sat - dt.timedelta(days=1), sat], moves=moves) == 1
    assert run["followed"] == "Long run 9 km" and run["done_early"] and "2026-12-26|run" in moves


def test_a_session_done_early_or_late_moves_in_garmin_and_todoist():
    from coach.calendar import Calendar
    sat, sun = dt.date(2026, 10, 17), dt.date(2026, 10, 18)
    with fresh():
        todo = FakeTodoist([])
        todo.day = sat
        plan = lambda day: next(t for t in todo.plan if t.due_date == day and t.id not in todo.completed).content
        engine.run_day(FakeGarmin(sat), _with_preview(), sat, notes_api=todo, now=dt.datetime(2026, 10, 17, 8), wait_for_sleep=True)
        long_run = next(e["session"] for e in Calendar(FakeGarmin(sat), _with_preview()).plan(sun, draft=True)
                        if e["session"]["kind"] == "run_long")
        saturday = plan(sat)
        assert long_run["title"] in plan(sun)
        run = act("2026-10-17", "running", long_run["distance_km"], long_run["distance_km"] * 6)
        for hour in (15, 18):                                # moved once, and still right on the next run
            g = FakeGarmin(sat, today_acts=[run])
            res = engine.run_day(g, _with_preview(), sat, notes_api=todo, now=dt.datetime(2026, 10, 17, hour), wait_for_sleep=True)
            assert res["status"] == "done"                   # what was left for today didn't change
            cal = Calendar(FakeGarmin(sat), _with_preview())
            assert [e["session"]["title"] for e in cal.plan(sat)].count(long_run["title"]) == 1
            assert not any(e["session"]["title"] == long_run["title"] for e in cal.plan(sun, draft=True) + cal.plan(sun))
            assert plan(sat) == f"{long_run['title']} + {saturday}" and long_run["title"] not in plan(sun)
        # a day late: Saturday's ride, done on Sunday
        with_ride = [e["session"] for e in cal.plan(sat) if e["session"]["sport"] == "bike"]
        if with_ride:
            ride = act("2026-10-18", "road_biking", 30, with_ride[0]["duration_min"])
            g = FakeGarmin(sun, today_acts=[ride])
            g.acts.append(run)
            engine.run_day(g, _with_preview(), sun, notes_api=todo, now=dt.datetime(2026, 10, 18, 15), wait_for_sleep=True)
            cal = Calendar(FakeGarmin(sun), _with_preview())
            assert with_ride[0]["title"] in [e["session"]["title"] for e in cal.plan(sun)]
            assert with_ride[0]["title"] not in [e["session"]["title"] for e in cal.plan(sat)]


def test_yesterdays_extra_run_doesnt_take_todays_session_away():
    from coach import match as M
    from coach.calendar import session_from
    d = dt.date(2026, 10, 18)
    class Cal:
        def plan(self, day, draft=False):
            return [{"session": session_from("Easy run 7 km", {"min": 42}), "meta": {"at": "08:03"}}] if day == d and not draft else []
    run = {"date": "2026-10-17", "sport": "run", "duration_min": 42, "distance_km": 7.0}
    moves = {}
    M.tag_followed([run], Cal(), [d - dt.timedelta(days=1), d], moves=moves)
    assert not run.get("followed") and not moves


def test_a_session_done_on_another_day_is_shown_on_the_day_you_did_it():
    from coach import dashboard as D
    from coach.calendar import session_from
    sat, sun = dt.date(2026, 12, 26), dt.date(2026, 12, 27)
    class Cal:
        plans = {}
        def plan(self, day, draft=False):
            return self.plans.get(day, []) if not draft else []
    run = {"date": "2026-12-26", "sport": "run", "name": "Winterthur Running", "duration_min": 51, "distance_km": 9.01,
           "followed": "Long run 9 km", "moved_from": "2026-12-27", "done_early": True}
    long_run = [{"session": session_from("Long run 9 km", {"min": 51})}]
    for left_in_calendar in ({}, {sun: long_run}):                      # before and after the plan is redone
        Cal.plans = left_in_calendar
        a, b = D._day_rows(Cal(), [dict(run)], sat, 2, sat)
        assert a["planned"] == ["Long run 9 km"] and a["status"] == "ok" and a["done_status"] == ["ok"]
        assert b["planned"] == []
    late = dict(run, date="2026-12-27", moved_from="2026-12-26", done_early=False)
    Cal.plans = {sat: long_run}
    a, b = D._day_rows(Cal(), [late], sat, 2, sun)
    assert a["planned"] == [] and b["planned"] == ["Long run 9 km"] and b["status"] == "ok"


def test_an_outside_scheduler_can_start_the_scheduled_run():
    """The README's request (`inputs: {scheduled: true}`) must be an input the workflow has and uses."""
    import yaml
    text = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "coach.yml").read_text()
    assert "scheduled" in yaml.safe_load(text)[True]["workflow_dispatch"]["inputs"] and "inputs.scheduled" in text


def test_triathlon_bike_isnt_faster_after_months_of_little_riding():
    """An FTP test inside a long hilly ride counts for its 20 minutes, not for the ride's average."""
    from coach import insights as I
    ride = lambda day, mins, avg, best: {"date": day, "sport": "bike", "duration_min": mins, "avg_power": avg, "power_20min": best}
    then = [ride("2026-05-16", 209, 170, 283)] + [ride(f"2026-06-{d:02d}", 100, 150, 220) for d in range(2, 24, 3)]
    now = then + [ride("2026-10-10", 207, 180, 253), ride("2026-11-18", 60, 186, 224), ride("2026-12-25", 41, 167, 183)]
    last = {"date": "2026-06-28", "swim": "13:00", "bike": "30:34", "run": "21:40", "total": "1:11:14"}
    bike = next(x for x in I.tri_estimate(last, "tri_sprint", now, then, dt.date(2026, 12, 27), None, None, 265)["legs"]
                if x["leg"] == "Bike")
    assert 1834 + 45 < bike["est"] < 1834 + 150 and "FTP" in bike["basis"] and "h a week" in bike["basis"], bike


def test_easy_runs_only_for_a_sore_tendon():
    from coach import strength as ST
    d = dt.date(2026, 12, 29)
    races = [{"name": "Half", "date": "2027-04-11", "kind": "half", "distance_km": 21.1, "priority": "A"}]
    cfg = dict(CFG, races=races, athlete=dict(CFG.get("athlete") or {}, easy_runs_only=True))
    wt = {"target_km": 16, "longest_run_km": 9, "typical_run_km": 5.5}
    mon = dt.date(2026, 12, 28)
    week = [s for i in range(7) for s in plan_day(mon + dt.timedelta(days=i), cfg, dict(wt))[1]]
    runs = [s for s in week if s.sport == "run"]
    assert runs and {s.kind for s in runs} <= {"run_easy", "run_long"}
    assert sum(s.distance_km for s in runs) <= 17.5                         # the week isn't raised to fit longer runs
    normal = [s for i in range(7) for s in plan_day(mon + dt.timedelta(days=i), dict(CFG, races=races), dict(wt))[1]]
    assert any(s.kind == "run_quality" for s in normal)
    ST.set_loads(cfg)
    try:
        for day in (d, dt.date(2027, 2, 20)):                                # base, and the power phase
            for wk in range(12):
                text = ST.make_strength("strength", phase_for(day, cfg), wk).detail
                names = [l.split(" · ")[0] for l in text.splitlines() if l.startswith("• ")]
                assert len(names) == len(set(names)), names
                assert not re.search(r"jump|hop|bound|drop and", text.split("\n", 1)[1].lower()), text
                assert "@" not in next(l for l in text.splitlines() if "Single-leg calf raise" in l)
    finally:
        ST.set_loads({})


def test_every_strength_session_works_the_soleus():
    from coach import strength as ST
    for sore in (False, True):
        ST.set_loads(dict(CFG, athlete=dict(CFG.get("athlete") or {}, easy_runs_only=sore)))
        try:
            for day in (dt.date(2026, 12, 30), dt.date(2027, 2, 20)):
                ph = phase_for(day, dict(CFG, races=[{"name": "Half", "date": "2027-04-11", "kind": "half", "priority": "A"}]))
                for wk in range(4):
                    core, low = (ST.make_strength(k, ph, wk).detail for k in ("strength_core", "strength"))
                    assert f"@ {(20, 22, 24, 20)[wk]} kg" in next(l for l in core.splitlines() if "Seated calf raise" in l)
                    assert "Bent-knee calf raise" in low
                    assert ("Single-leg calf raise, flat floor" in low) == sore
            assert "Seated calf raise" in ST.make_strength("strength_core", ph, 0, spare_shoulders=True).detail
        finally:
            ST.set_loads({})


def test_strength_on_hold_still_changes_exercises_and_every_exercise_has_a_picture():
    from coach import strength as ST
    ST.set_loads({})
    ph = phase_for(dt.date(2026, 10, 5), CFG)
    a, b = (ST.make_strength("strength_core", ph, w, hold=True).detail for w in (1, 2))
    assert a != b and a.splitlines()[-1] == b.splitlines()[-1]               # other exercises, same easy progression
    assert all(ST.image_url(n) for n in ST.GARMIN_EXERCISE)


def test_strength_artwork_is_embedded_for_every_exercise():
    import base64
    from urllib.parse import unquote_to_bytes
    from xml.etree import ElementTree
    from coach import strength as ST

    for name in ST.GARMIN_EXERCISE.keys() | ST.HOW.keys():
        header, data = ST.image_url(name).split(",", 1)
        raw = base64.b64decode(data, validate=True) if header.endswith(";base64") else unquote_to_bytes(data)
        if header == "data:image/webp;base64":
            assert raw[:4] == b"RIFF" and raw[8:12] == b"WEBP", name
            assert len(raw) == int.from_bytes(raw[4:8], "little") + 8, name
        else:
            assert header.startswith("data:image/svg+xml;"), name
            assert ElementTree.fromstring(raw).tag == "{http://www.w3.org/2000/svg}svg", name
    assert ST.image_url("Single-leg RDL with knee drive") != ST.image_url("Single-leg RDL")
    assert ST.image_url("Unknown exercise") == ""


def test_a_dictated_note_is_read_once_and_whole():
    from types import SimpleNamespace as NS
    from coach.notes import _note
    now = dt.datetime(2026, 12, 24, 15, 0)
    t = NS(id="1", content="Hoy ya he salido a correr, como decía el plan, y yo creo que...", created_at=now, due=None, labels=[],
           description="Pala Note #3\nRecorded: 2026-12-24 14:43\n\nHoy ya he salido a correr, como decía el plan, y yo creo que bien.")
    assert _note(t, now, False)["text"] == "Hoy ya he salido a correr, como decía el plan, y yo creo que bien."
    t.content, t.description = "Scale", "75 kg"
    assert _note(t, now, False)["text"] == "Scale — 75 kg"



def test_thresholds_follow_recent_training():
    import tempfile
    from coach import thresholds as TH, paces as PC, planner as PL
    d = dt.date(2026, 12, 26)
    cfg = {"athlete": {"ftp_w": 265, "easy_pace_min_per_km": 5.3}}

    def ride(day, p20=None, p60=None, **k):
        return dict({"date": day, "sport": "bike", "duration_min": 90, "power_20min": p20, "power_60min": p60}, **k)
    acts = [ride("2026-05-16", 283, 261), ride("2026-08-23", 259, 231), ride("2026-10-10", 253, 235)]
    f = TH.ftp(acts, d, 265)
    assert 240 <= f["value"] <= 250 and f["date"] == "2026-05-16" and "lowered" in f["basis"]      # a faded spring peak
    assert TH.ftp(acts + [ride("2026-12-20", 290)], d, 265)["value"] == 276                         # a new test counts in full
    assert TH.ftp(acts + [ride("2026-12-20", 550)], d, 265)["value"] == f["value"]                   # a glitch doesn't
    indoor = [{"date": "2026-12-20", "sport": "bike", "duration_min": 30, "avg_power": 270}]        # only its average is known
    assert TH.ftp(acts + indoor, d, 265)["value"] == 256
    assert TH.ftp([ride("2026-12-20", 120)], d, 265)["value"] == 199 and TH.ftp([], d, 265) is None  # easy riding only
    race = {"date": "2026-12-13", "sport": "run", "distance_km": 8.33, "duration_min": 38.98, "name": "Zürcher Silvesterlauf"}
    swim = {"date": "2026-11-16", "sport": "swim", "distance_km": 0.9, "duration_min": 20, "moving_min": 17.1}
    with tempfile.TemporaryDirectory() as tmp:
        assert TH.apply(cfg, Path(tmp), d)["athlete"]["ftp_w"] == 265                                # nothing saved yet
        t = TH.update(cfg, Path(tmp), acts + [race, swim], d)
        assert t["swim"]["value"] == 114 and "Silvesterlauf" in t["run5k"]["basis"]
        new = TH.apply(cfg, Path(tmp), d)
        assert new["athlete"]["ftp_w"] == f["value"] and cfg["athlete"]["ftp_w"] == 265
        assert TH.update(new, Path(tmp), acts + [race, swim], d) == t                               # doesn't feed on itself
        # the race holds back an optimistic prediction, and never makes the paces faster
        fast, slow = {"5k": 1200, "10k": 2500, "hm": 5500}, {"5k": 1370, "10k": 2870, "hm": 6350}
        assert PC.estimate(new, fast)["5k"] > PC.estimate(cfg, fast)["5k"]
        assert PC.estimate(new, slow)["5k"] == PC.estimate(cfg, slow)["5k"]
        assert TH.apply(cfg, Path(tmp), d + dt.timedelta(days=60))["athlete"]["race_5k_s"] is None  # too old
        assert TH.apply({"athlete": {}}, Path(tmp), d)["athlete"].get("ftp_w") is None              # no FTP configured
        off = {"athlete": {"ftp_w": 265, "auto_thresholds": False}}
        assert TH.apply(off, Path(tmp), d) is off
        PL.set_ftp(new)
        s = PL._make_swim("swim_css", PL.phase_for(d, CFG))
        assert "1:54 /100 m" in s.detail
        PL.set_ftp({})


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
