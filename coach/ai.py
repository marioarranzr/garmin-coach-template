"""AI coach: an LLM (OpenAI or Claude) reviews the day and makes the final call,
within safety limits.

The rule-based plan is the proposal and the ceiling. The AI sees everything:
your whole season (every upcoming race and the phases until the next one),
how your weeks are built, the next days of the plan, Garmin data, the last 6
weeks of all sports, your notes and your diary. It may keep the proposal,
shorten it, make it easier, swap it for an easy session, or choose rest.
It plans tomorrow in the evening and checks today in the morning. It can't add volume or intensity: those limits are
enforced here in code, and if the AI fails or breaks them, the rule-based plan
is used and the report says so.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os

from .planner import Phase, Session, make_bike, make_rest, make_run, make_swim

log = logging.getLogger(__name__)
KEY_ENV = "ANTHROPIC_API_KEY"          # Claude
OPENAI_KEY_ENV = "OPENAI_API_KEY"       # OpenAI
DEFAULT_MODELS = {"openai": "gpt-5.5", "anthropic": "claude-sonnet-5-5"}
DEFAULT_MODEL = DEFAULT_MODELS["anthropic"]

KINDS = ["rest", "run_easy", "run_strides", "run_quality", "run_long", "run_brick",
         "bike_easy", "bike_spin", "bike_long", "bike_quality", "swim_technique", "swim_endurance", "swim_css", "strength", "strength_core"]
ALWAYS_ALLOWED = {"rest", "run_easy", "bike_easy", "bike_spin", "swim_technique"}   # the easy options

_num_or_null = {"anyOf": [{"type": "number"}, {"type": "null"}]}
SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["keep", "adjust", "rest"]},
        "sessions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"kind": {"type": "string", "enum": KINDS},
                               "distance_km": _num_or_null, "minutes": _num_or_null},
                "required": ["kind", "distance_km", "minutes"],
                "additionalProperties": False,
            },
        },
        "why": {"type": "string"},
        "coach_note": {"type": "string"},
        "notes_used": {"type": "array", "items": {"type": "string"}},   # ids of the notes you used
    },
    "required": ["decision", "sessions", "why", "coach_note", "notes_used"],
    "additionalProperties": False,
}

SYSTEM = """You are an experienced running, cycling and triathlon coach. You get one athlete's data \
and the plan a rule-based system proposes for a day, and you make the final call for that day.

The big picture:
- "season" lists every upcoming race (A = main goal, B = tune-up), the phase of each week until the \
next race, and how this athlete's weeks are built. The goal is the best possible result at the A \
races, not maintenance: keep the quality and long sessions that build towards them whenever recovery \
allows, and ease off only when there's a real reason.
- "coming_days" is the plan for the next days. Keep the day coherent with it (e.g. don't turn a day \
before the long run or a quality session into a hard one, and don't cut a key session when the next \
days are easy anyway unless recovery says so).
- "season.athlete": rides shorter than "min_ride_minutes" aren't worth it for this athlete (they \
become that long or are dropped). Short rides in the activities (under 25') are commutes, not \
training.
- If "season.athlete" has "no_runs_on_consecutive_days", never put a run on the day after a run \
(the rules enforce it anyway), unless the athlete's note asks for it.
- Activities with "source": "strava" never reached Garmin (indoor rides in MyWhoosh or Zwift): \
they're real training, with no Training Effect; judge their intensity from duration, heart rate \
and power.
- Swims in the activities include what was really swum ("swum_m", "intervals", "stops", the longest \
stretch without stopping): compare it with what was planned. "swim_capacity" is what the next swim is \
sized to. If a session was cut short or needed many stops, build up gradually from what was done, \
not from the plan.
- "load" is the measured training load: fitness (ctl), fatigue (atl) and form (tsb), overall and per \
sport, and "leg_fatigue" (leg-heavy work of the last 3 days against the usual). Skiing, hikes and leg \
strength count as leg work. When leg fatigue is raised or high, don't put a hard run or heavy leg \
strength on top: ease, move it or swap it for something that spares the legs, and say so. Very negative \
form (tsb below -20) means deep fatigue.
- "body" (when present) is the scale trend; "current_block" the priorities of the training block; \
"last_week_review" what last week showed. Respect them in your call.
- "athlete_preferences" are the athlete's lasting preferences: respect them in your call and \
mention any that apply to how to do the day's session in "coach_note" (e.g. "walk 1' before the \
strides").
- "planning" is "today" (the morning check, with last night's sleep) or "tomorrow" (planned the evening \
before: there's no sleep data yet, so judge by training load, today's sessions and the notes; the \
morning check will revisit it with the sleep data).

How to decide:
- Protect long-term consistency over any single session. Injuries and illness cost far more than \
one missed workout.
- Look at the whole picture across sports: several big days in a row (e.g. long rides) leave the \
legs tired even when HRV, sleep and Body Battery look fine. Running on tired legs is the classic \
injury pattern, especially for someone returning to running.
- Each note has the time it was written ("created"): read "today", "yesterday" and "tomorrow" in it \
from that date, not from the day you're planning (a note from yesterday evening saying "tomorrow" \
means the day you're planning; "today" in it means yesterday).
- Take the athlete's own notes seriously (pain, illness, heavy legs, poor sleep, stress, motivation). \
Pain in a joint or tendon means no running that day. Feeling great is not a reason to add volume.
- "athlete_asked_for_the_day_planned" lists the sports the athlete asked for in a note for the day you're planning. Keep them: shorter or easier is fine, but don't turn the day into rest or drop one of them unless there is pain, illness or a very poor recovery, and then say why.
- Notes may include unrelated things (shopping, work); ignore those.
- You may keep the proposal, shorten it, make it easier, swap it for an easy alternative (an easy \
swim or easy spin is often a good recovery choice), or choose rest. You must not add volume or \
intensity beyond the proposal.
- If a session has already been done today, don't repeat it.
- Write about the day on its own. Never mention what was planned before, what was dropped or changed ("drop the ride", "skip the ride", "instead of…") or the athlete's notes; they only need to know what to do that day and why it suits them.
- When the athlete's notes name the sports they want for the day, the proposal already is those sports: keep them. Only shorten or ease them for a real reason (pain, illness, very poor recovery), and say why.

Write for the athlete, in English, plainly:
- "why": ONE short sentence (max ~150 characters) giving the main reason for the day's call. It is \
shown first on their watch.
- "coach_note": 1-3 short sentences of practical advice for the day (how it should feel, what to \
watch for). No generic motivation.
- "notes_used": the ids of the athlete notes that are about how they feel or their training \
and that you took into account, or []. Never include unrelated notes (they stay in the athlete's \
to-do list). Notes listed under "earlier_notes_today" were already used; don't list them again.
- "short_runs_last_10_days": jogs under 3 km, which don't count as runs. After a break or pain in the \
notes (an Achilles, a calf…) a very short jog is the athlete TESTING it: don't treat it as a normal run \
or as nothing. Look in "notes_history" for the reason, say in "coach_note" that you understood it as a test, \
and be cautious the next days: easy and short, no hard efforts, no run the next day unless they say it felt fine.
- "notes_history" holds the athlete's notes from the last 6 weeks, each with what they trained that day \
and the day before, their readiness and what the coach had planned. "activities_last_3_weeks" and \
"weekly_summary" show the training trend over the same weeks. Use them to learn how this athlete responds (which loads leave \
them heavy or sore, what they recover well from) and to spot recurring niggles. It describes the \
past, not how they feel today; never list those notes in "notes_used".
- Distances in km for runs, minutes for rides; null where not applicable."""


def provider(cfg: dict) -> str | None:
    """Which AI to use: `ai.provider` (openai | anthropic | auto); auto picks whichever key is set."""
    settings = cfg.get("ai") or {}
    if not settings.get("enabled", True):
        return None
    wanted = str(settings.get("provider", "auto")).lower()
    have = {"openai": bool(os.environ.get(OPENAI_KEY_ENV)), "anthropic": bool(os.environ.get(KEY_ENV))}
    if wanted in have:
        return wanted if have[wanted] else None
    return next((p for p in ("openai", "anthropic") if have[p]), None)


def enabled(cfg: dict) -> bool:
    return provider(cfg) is not None


DAY_MODELS = {"openai": "gpt-5.4-mini", "anthropic": "claude-sonnet-5-5"}
# USD per million tokens (input, output): only to show what the AI costs; unknown models count as 0
PRICES = {"gpt-5.5": (5, 30), "gpt-5.4": (2.5, 15), "gpt-5.4-mini": (0.75, 4.5), "claude-opus-5-6": (4, 20),
          "claude-opus-5-5": (4, 20), "claude-sonnet-5-6": (2, 10), "claude-sonnet-5-5": (2, 10), "claude-haiku-5-5": (0.1, 0.5)}
USAGE: list[dict] = []          # one entry per AI call of this run


def model_for(cfg: dict, prov: str, task: str = "heavy") -> str:
    """`heavy` (reading notes, and later the week design and reviews): `<provider>_model`.
    `day` (the daily check): `<provider>_day_model`, a cheaper model by default for OpenAI."""
    settings = cfg.get("ai") or {}
    heavy = settings.get(f"{prov}_model") or DEFAULT_MODELS[prov]
    if task == "day":
        return settings.get(f"{prov}_day_model") or (DAY_MODELS[prov] if prov == "openai" and
                                                     not settings.get(f"{prov}_model") else heavy)
    return heavy


def _record(model: str, task: str, tin: int, tout: int) -> None:
    pin, pout = PRICES.get(model, (0, 0))
    cost = (tin * pin + tout * pout) / 1e6
    USAGE.append({"model": model, "task": task, "in": tin, "out": tout, "usd": round(cost, 4)})
    log.info("AI call %s (%s): %d in, %d out tokens ≈ $%.3f", task, model, tin, tout, cost)


def usage_summary() -> str:
    if not USAGE:
        return ""
    each = ", ".join(f"{u['task']} {u['model']} ${u['usd']:.3f}" for u in USAGE)
    return f"AI today: {len(USAGE)} calls ≈ ${sum(u['usd'] for u in USAGE):.3f} ({each})"


def _session_json(s: Session) -> dict:
    return {"kind": s.kind, "title": s.title, "distance_km": s.distance_km, "minutes": s.duration_min,
            "intensity": s.intensity}


def weekly_summary(acts: list[dict], d) -> list[dict]:
    """Per week (Monday first) and sport: sessions, km and hours, over the lookback window."""
    from .planner import LOOKBACK_WEEKS, monday_of
    mon = monday_of(d)
    out = []
    for k in range(LOOKBACK_WEEKS, -1, -1):
        lo = mon - dt.timedelta(weeks=k)
        hi = lo + dt.timedelta(weeks=1)
        week = [a for a in acts if lo.isoformat() <= a["date"] < min(hi, d).isoformat()]
        row = {"week_of": lo.isoformat(), "so_far" if k == 0 else "complete": True}
        for sport in ("run", "bike", "swim", "other"):
            items = [a for a in week if a["sport"] == sport]
            if items:
                row[sport] = {"sessions": len(items), "km": round(sum(a["distance_km"] for a in items), 1),
                              "hours": round(sum(a["duration_min"] for a in items) / 60, 1)}
        out.append(row)
    return out


def season_context(d, cfg: dict) -> dict:
    """The big picture: every upcoming race, the phases until the next one week by
    week, and how this athlete's weeks are built."""
    from .planner import WEEKDAYS, load_races, monday_of, phase_for, template_for
    races = [{"name": r.name, "date": r.date.isoformat(), "kind": r.kind, "priority": r.priority,
              "days_out": (r.date - d).days,
              **({"swim_bike_run_km": list(r.legs)} if r.legs else
                 {"distance_km": r.distance_km} if r.distance_km else {})}
             for r in load_races(cfg) if r.date >= d]
    weeks, mon = [], monday_of(d)
    for k in range(16):
        m = mon + dt.timedelta(weeks=k)
        ph = phase_for(m, cfg)
        weeks.append({"week_of": m.isoformat(), "phase": ph.describe()})
        if races and m.isoformat() > races[0]["date"]:
            break
    ph = phase_for(d, cfg)
    tpl = template_for(ph, cfg)
    ath = cfg.get("athlete") or {}
    return {
        "goal": "the best possible result at the A races (not maintenance), staying healthy",
        "races": races,
        "phases_by_week": weeks,
        "athlete": {"sports": ath.get("sports"), "easy_pace_min_per_km": ath.get("easy_pace_min_per_km"),
                    "run_days_per_week": sum(any(k.startswith("run_") for k in tpl.get(w, [])) for w in WEEKDAYS),
                    "min_long_run_km": cfg.get("min_long_run_km"),
                    "min_ride_minutes": ath.get("min_ride_minutes", 30),
                    "no_runs_on_consecutive_days": bool(ath.get("no_runs_on_consecutive_days")),
                    "this_block_week": {w: tpl.get(w, []) for w in WEEKDAYS}},
    }


def build_context(d, phase: Phase, wt: dict, wellness: dict, r: dict, ctx: dict, proposal: list[Session],
                  planned: list[Session], notes: list[dict], acts: list[dict], rule_notes: list[str],
                  rule_why: str, earlier_notes: list[dict] | None = None,
                  notes_history: list[dict] | None = None, season: dict | None = None,
                  coming_days: list | None = None, planning: str = "today",
                  preferences: list[str] | None = None, asked_today: list[str] | None = None) -> dict:
    keep_w = ("sleep_hours", "sleep_score", "hrv_last_night", "hrv_weekly_avg", "hrv_status", "hrv_baseline_low",
              "hrv_baseline_high", "body_battery_wake", "rhr", "rhr_7d", "stress_yesterday", "training_readiness",
              "training_status", "steps_today", "after_training", "last_sync")
    recent = [{k: a.get(k) for k in ("date", "sport", "name", "distance_km", "duration_min", "avg_hr",
                                     "aerobic_te", "anaerobic_te", "swum_m", "longest_m", "stops", "rest_s",
                                     "intervals", "avg_power", "source") if a.get(k) is not None}
              for a in acts if (d - dt.timedelta(days=21)).isoformat() <= a["date"] < d.isoformat()]     # older weeks: weekly_summary
    return {
        "planning": planning,
        "today": d.isoformat(), "weekday": d.strftime("%A"),
        "phase": phase.describe(),
        "season": season or {},
        "athlete_preferences": preferences or [],
        "athlete_asked_for_the_day_planned": asked_today or [],
        "coming_days": [{"date": day.isoformat(), "weekday": day.strftime("%A"),
                         "sessions": [_session_json(s) for s in sess]} for day, _, sess, _ in coming_days or []],
        "next_race": ({"name": phase.race.name, "date": phase.race.date.isoformat(), "kind": phase.race.kind,
                       "priority": phase.race.priority, "days_out": phase.days_out} if phase.race else None),
        "week": {k: wt.get(k) for k in ("target_km", "chronic_km", "last_week_km", "return_mode", "after_gap", "days_since_run", "longest_run_km",
                                        "bike_hours")} | {"run_km_done_this_week": ctx.get("week_done")},
        "garmin_today": {k: wellness.get(k) for k in keep_w},
        "rule_readiness": {"score": r["score"], "level": r["level"], "reasons": r["reasons"]},
        "last_4_days_load": ctx.get("recent_load"),
        "running_acute_chronic_ratio": ctx.get("acwr_own"),
        "consecutive_training_days": ctx.get("consecutive_days"),
        "this_week_key_sessions": ctx.get("this_week"),
        "training_paces_per_km": ctx.get("paces"),
        "swim_capacity": ctx.get("swim_capacity"),
        "yesterday_vs_plan": {k: (ctx.get("compliance") or {}).get(k)
                              for k in ("run_planned", "run_done", "missed", "done_titles", "extra_intensity", "vs_plan")},
        "done_today_so_far": ctx.get("today_acts"),
        "short_runs_last_10_days": [{"date": a["date"], "km": a["distance_km"], "minutes": a["duration_min"]}
                                    for a in acts if a.get("short_run") and a["date"] >= (d - dt.timedelta(days=10)).isoformat()],
        "activities_last_3_weeks": recent,
        "weekly_summary": weekly_summary(acts, d),
        "originally_planned_today": [_session_json(s) for s in planned],
        "rule_proposal_today": [_session_json(s) for s in proposal],
        "rule_adjustments": rule_notes,
        "rule_one_line_why": rule_why,
        "athlete_notes_today": notes,
        "earlier_notes_today": earlier_notes or [],
        "notes_history": notes_history or [],
    }


def apply_limits(raw: list[dict], proposal: list[Session], phase: Phase, wk: int) -> tuple[list[Session], list[str]]:
    """Builds the AI's sessions, never exceeding the rule proposal's volume or intensity."""
    has_training = any(s.sport in ("run", "bike", "swim") for s in proposal)
    # easy alternatives only replace training that was planned: never added to a rest day
    allowed = (ALWAYS_ALLOWED if has_training else {"rest"}) | {s.kind for s in proposal}
    if any(s.sport == "strength" for s in proposal):          # strength only where the plan has it (not after a session
        allowed |= {"strength", "strength_core"}              # you already did), and then the core version is always fine
    run_budget = sum(s.distance_km or 0 for s in proposal if s.sport == "run")
    long_cap = max((s.distance_km or 0 for s in proposal if s.kind == "run_long"), default=0)
    bike_budget = sum(s.duration_min or 0 for s in proposal if s.sport == "bike")
    out: list[Session] = []
    limited: list[str] = []
    swims = bikes_added = 0
    for item in raw[:3]:
        kind = item.get("kind")
        if kind not in KINDS:
            raise ValueError(f"unknown session kind {kind!r}")
        if kind not in allowed:
            limited.append(f"{kind} isn't in today's plan, so it wasn't added")
            continue
        if kind == "rest":
            return [make_rest("Your coach chose rest today.")], limited
        if kind.startswith("run_"):
            km = float(item.get("distance_km") or 0)
            if kind == "run_long" and km > long_cap:
                limited.append(f"long run limited to {long_cap:g} km")
                km = long_cap
            if km > run_budget:
                limited.append(f"running limited to {run_budget:g} km")
                km = run_budget
            if km < 3:
                continue
            run_budget -= km
            out.append(make_run(kind, km, phase, wk))
        elif kind.startswith("bike_"):
            minutes = float(item.get("minutes") or 45)
            swap_for_run = kind in ("bike_easy", "bike_spin") and not bikes_added and any(s.sport == "run" for s in proposal)
            cap = bike_budget if bike_budget else (45 if swap_for_run else 0)
            if minutes > cap:
                limited.append(f"ride limited to {cap:g}'")
                minutes = cap
            if minutes < 20:
                continue
            bike_budget = max(bike_budget - minutes, 0)
            bikes_added += 1
            out.append(make_bike(kind, phase, minutes, wk))
        elif kind in ("strength", "strength_core"):
            if any(x.sport == "strength" for x in out):
                continue
            if kind == "strength" and "strength" not in {p.kind for p in proposal}:
                kind = "strength_core"                     # never heavier than the plan
            from .strength import make_strength
            out.append(make_strength(kind, phase, wk))
        else:  # swim
            if swims:
                continue
            swims += 1
            asked = any(s.sport == "swim" and not s.optional for s in proposal)    # a swim the athlete asked for
            out.append(make_swim(kind, phase, short=kind == "swim_technique" and kind not in {s.kind for s in proposal},
                                 asked=asked))
    from .strength import spare_shoulders
    return spare_shoulders(out or [make_rest("Your coach chose rest today.")], phase, wk), limited


def _compact(x):
    """What the AI reads costs money: no long decimals ("3.9000000953674316") and no spaces."""
    if isinstance(x, float):
        return round(x, 2)
    if isinstance(x, dict):
        return {k: _compact(v) for k, v in x.items()}
    return [_compact(v) for v in x] if isinstance(x, (list, tuple)) else x


def _data(context: dict) -> str:
    return "Today's data (JSON):\n" + json.dumps(_compact(context), default=str, ensure_ascii=False, separators=(",", ":"))


def _ask_openai(client, model: str, context: dict, system: str = SYSTEM, schema: dict = SCHEMA,
                name: str = "coach_decision") -> str:
    resp = client.chat.completions.create(
        model=model,
        max_completion_tokens=12000,
        messages=[{"role": "system", "content": system},
                  {"role": "user", "content": _data(context)}],
        response_format={"type": "json_schema",
                         "json_schema": {"name": name, "schema": schema, "strict": True}},
    )
    u = getattr(resp, "usage", None)
    if u is not None:
        _record(model, name, getattr(u, "prompt_tokens", 0) or 0, getattr(u, "completion_tokens", 0) or 0)
    msg = resp.choices[0].message
    if getattr(msg, "refusal", None):
        raise RuntimeError(f"refused: {msg.refusal}")
    return msg.content or ""


def _ask_anthropic(client, model: str, context: dict, system: str = SYSTEM, schema: dict = SCHEMA,
                   name: str = "coach_decision") -> str:
    resp = client.messages.create(
        model=model,
        max_tokens=16000,          # the model's thinking counts too: a low limit cuts the answer short
        system=system,
        messages=[{"role": "user", "content": _data(context)}],
        output_config={"format": {"type": "json_schema", "schema": schema}},
    )
    u = getattr(resp, "usage", None)
    if u is not None:
        _record(model, name, getattr(u, "input_tokens", 0) or 0, getattr(u, "output_tokens", 0) or 0)
    if getattr(resp, "stop_reason", None) == "max_tokens":
        raise RuntimeError("the answer was cut short (max_tokens)")
    return "".join(getattr(b, "text", None) or "" for b in resp.content)


def _client(prov: str, client=None):
    if client is not None:
        return client
    if prov == "openai":
        import openai
        return openai.OpenAI()
    import anthropic
    return anthropic.Anthropic()


# ── notes about the coming days ("can't train on Sunday", "long run Saturday") ──
SCHEDULE_KINDS = ["run_long", "run_quality", "bike_long", "bike_quality", "swim", "run"]
BODY_FIELDS = ("weight_kg", "fat_kg", "fat_pct", "muscle_kg", "lean_kg", "water_kg", "bone_kg", "visceral", "bmr_kcal")
SCHEDULE_SCHEMA = {
    "type": "object",
    "properties": {
        "unavailable": {"type": "array", "items": {"type": "string"}},          # YYYY-MM-DD
        "moves": {"type": "array", "items": {
            "type": "object",
            "properties": {"kind": {"type": "string", "enum": SCHEDULE_KINDS}, "date": {"type": "string"}},
            "required": ["kind", "date"], "additionalProperties": False}},
        "no_swim_until": {"type": "string"},                                      # YYYY-MM-DD or ""
        "no_run_until": {"type": "string"},                                       # YYYY-MM-DD or ""
        "day_plan": {"type": "array", "items": {
            "type": "object",
            "properties": {"date": {"type": "string"},
                           "sports": {"type": "array", "items": {
                               "type": "string",
                               "enum": ["run", "bike", "swim", "strength", "rest"]}}},
            "required": ["date", "sports"], "additionalProperties": False}},
        "summary": {"type": "string"},
        "preferences": {"type": "array", "items": {"type": "string"}},
        "notes_used": {"type": "array", "items": {"type": "string"}},
        "body": {"type": "array", "items": {
            "type": "object",
            "properties": {"date": {"type": "string"}, **{k: {"type": ["number", "null"]} for k in BODY_FIELDS}},
            "required": ["date", *BODY_FIELDS], "additionalProperties": False}},
    },
    "required": ["unavailable", "moves", "no_swim_until", "no_run_until", "day_plan", "summary", "preferences", "notes_used", "body"],
    "additionalProperties": False,
}
SCHEDULE_SYSTEM = """You read an athlete's short notes and pick out what they say about their training SCHEDULE for the coming days, so a coach can rearrange the plan. Only the schedule: how they feel is handled elsewhere.

Return:
- "unavailable": dates (YYYY-MM-DD) they can't train at all ("I can't train on Sunday", "travelling Friday and Saturday"). Only for days with NO training of any kind. Not running (an injury, a sore tendon) is not unavailable: that's "no_run_until".
- "moves": where they want a key session: {"kind": "run_long" | "run_quality" | "bike_long" | "bike_quality" | "swim", "date"} ("long run on Saturday this week", "intervals on Thursday"). "kind": "run" means they want or can go for a run that day, any run ("tomorrow I can go for a run", "I haven't run since Tuesday, I'd like to run Thursday"): the next run of the week moves there, even onto a rest day.
- "no_swim_until": the last date with no swims if they don't want to swim ("no swimming this week" → that week's Sunday), else "".
- "no_run_until": the LAST date with no running, when they say they won't run for some days ("I won't run until Friday 27 because of my Achilles" → Thursday 26, the day before they run again; "no running this week" → that week's Sunday; "no running through Friday" → Friday), else "". Other training (rides, swims, strength) stays. If a later note says they can run again, the later note wins ("" or the new date).
- "day_plan": when they say which sports they want to DO on a specific day ("tomorrow swim and run", "tomorrow just an easy ride", "Thursday swim only"), return {"date", "sports": [...]} with the sports they named ("run", "bike", "swim", "strength", "rest"). Those sports become that day's WHOLE plan: anything else the coach had that day (a ride, strength…) is dropped, and a sport they named that wasn't planned is added. This is for a day they are deciding the sports of — usually the next day, planned the evening before. Use "day_plan" for this, NOT "moves": "moves" only relocates one key session and keeps the rest of the day. If they name one sport only ("tomorrow I'll just run"), that is the whole day. Only include a day they actually listed sports for; don't infer it from "I can run tomorrow" (that's a "moves" run) or from how they feel.
- "body": scale readings in the notes ("scale: 75.2 kg, fat 8.9 kg, muscle 62.9 kg, water 43.6, bone 2.7, visceral 1.8, BMR 1894"), one entry per weigh-in: {"date": YYYY-MM-DD (the day of the note unless it says another), and each value in kg, % or kcal as given, null if not mentioned}. Notes with these readings go in "notes_used" too. Empty list if none.
- "summary": one short sentence of what changes, for the athlete, or "" if nothing.
- "preferences": the athlete's LASTING preferences and feedback about how they like to train or how sessions should be built ("give me 1' of walking before the strides", "I prefer long runs on Saturday", "I don't like the treadmill"), as short imperative lines for a coach. Start from "current_preferences" and return the full updated list: keep them unless a note changes or cancels one, add new lasting ones from "open_notes", merge duplicates. One-off things are NOT preferences: anything about a particular day or date (today, tomorrow, Friday, this week, "I can run tomorrow"), when they can or can't train, how they feel, the weather. Those go in "unavailable"/"moves" or nowhere; also drop any such entry already in "current_preferences".
- "notes_used": the ids of the notes in "open_notes" that are about the schedule or are lasting preferences (never ids of other notes; "earlier_notes" have no ids and are context only).

Resolve weekdays and "today"/"yesterday"/"tomorrow"/"this week"/"next week" against the date each note was written ("created"), NOT against "today": a note written on Wednesday evening saying "tomorrow I can run" means Thursday, even if you read it on Thursday. Weeks run Monday to Sunday. Notes in "earlier_notes" were already acted on, but they still apply to the dates from "today" up to "until": a note written yesterday evening saying "tomorrow swim and run" is today's plan, so return it again. Only dates from "today" up to "until" count; ignore anything older or later. Never move a date to a later week to make it fit: a note that names days already before "today" (e.g. "yesterday Tuesday, today Wednesday" written last week) is finished, so return nothing for it. If a later note contradicts an earlier one, the later one wins. If nothing is about the schedule, return empty lists, "" and []."""


def _past_day(v, today: dt.date, days: int = 31) -> dt.date | None:
    try:
        x = dt.date.fromisoformat(str(v)[:10])
    except ValueError:
        return None
    return x if today - dt.timedelta(days=days) <= x <= today else None


def schedule_changes(cfg: dict, context: dict, client=None, prov: str | None = None) -> dict:
    """{"unavailable": {dates}, "moves": [(kind, date)], "no_swim_until": date|None,
    "summary", "notes_used"} from the notes in context, or {} if there's nothing / no AI."""
    prov = prov or getattr(client, "provider", None) or provider(cfg)
    if prov is None:
        return {}
    try:
        cl = _client(prov, client)
        ask = _ask_openai if prov == "openai" else _ask_anthropic
        data = json.loads(ask(cl, model_for(cfg, prov), context, SCHEDULE_SYSTEM, SCHEDULE_SCHEMA,
                              "schedule_changes"))
        lo, hi = dt.date.fromisoformat(context["today"]), dt.date.fromisoformat(context["until"])

        def day(v):
            try:
                x = dt.date.fromisoformat(str(v)[:10])
            except ValueError:
                return None
            return x if lo <= x <= hi else None
        known = {str(n["id"]) for n in context.get("open_notes") or []}
        _sports = {"run", "bike", "swim", "strength", "rest"}
        day_plan = []
        for e in data.get("day_plan") or []:
            when = day(e.get("date"))
            sports = [s for s in (e.get("sports") or []) if s in _sports]
            if when and sports:
                day_plan.append({"date": when, "sports": sports})
        out = {"unavailable": {x for x in map(day, data.get("unavailable") or []) if x},
               "moves": [(m["kind"], day(m.get("date"))) for m in data.get("moves") or []
                         if m.get("kind") in SCHEDULE_KINDS and day(m.get("date"))],
               "no_swim_until": day(data.get("no_swim_until")) if data.get("no_swim_until") else None,
               "no_run_until": day(data.get("no_run_until")) if data.get("no_run_until") else None,
               "day_plan": day_plan,
               "summary": (data.get("summary") or "").strip()[:300],
               "preferences": [str(x).strip()[:200] for x in data.get("preferences") or [] if str(x).strip()][:20],
               "notes_used": [str(n) for n in data.get("notes_used") or [] if str(n) in known][:10],
               "body": [dict(e, date=weighed.isoformat()) for e in data.get("body") or []
                        if isinstance(e, dict) and (weighed := _past_day(e.get("date"), lo))
                        and any(isinstance(e.get(k), (int, float)) for k in BODY_FIELDS)]}
        return out if (out["body"] or out["unavailable"] or out["moves"] or out["no_swim_until"] or out["no_run_until"]
                       or out["day_plan"] or out["notes_used"] or out["preferences"]) else {}
    except Exception as e:  # noqa: BLE001 — the plan works without it
        log.warning("Couldn't read your schedule notes: %s", e)
        return {"error": str(e)[:200]}


def decide(cfg: dict, context: dict, proposal: list[Session], phase: Phase, wk: int, client=None,
           prov: str | None = None) -> dict:
    """Returns {"used": bool, "sessions", "why", "coach_note", "notes_used", "limited", "error", "model"}."""
    prov = prov or provider(cfg)
    if prov is None:
        return {"used": False}
    model = model_for(cfg, prov, "day")
    try:
        client = _client(prov, client)
        text = _ask_openai(client, model, context) if prov == "openai" else _ask_anthropic(client, model, context)
        data = json.loads(text)
        sessions, limited = apply_limits(data.get("sessions") or [], proposal, phase, wk)
        why = (data.get("why") or "").strip().split("\n")[0][:200]
        known = {str(n["id"]) for n in context.get("athlete_notes_today") or []}
        return {"used": True, "model": model, "decision": data.get("decision"), "sessions": sessions, "why": why,
                "coach_note": (data.get("coach_note") or "").strip()[:600],
                "notes_used": [str(n) for n in data.get("notes_used") or [] if str(n) in known][:10],
                "limited": limited}
    except Exception as e:  # noqa: BLE001 — never leave the athlete without a plan
        log.warning("AI coach unavailable, using the rule-based plan: %s", e)
        return {"used": False, "model": model, "error": str(e)[:200]}
