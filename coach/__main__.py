"""Usage:
    python -m coach setup                 # guided setup: writes config.yaml
    python -m coach login                 # first time: saves your Garmin session tokens
    python -m coach run                   # today's workout → Garmin calendar
    python -m coach run --dry-run         # same, but uploads nothing
    python -m coach run --tomorrow        # plan tomorrow, as the evening run does
    python -m coach run --scheduled       # what GitHub runs: morning check or evening plan, by the time
    python -m coach run --date 2026-10-14
    python -m coach week                  # preview of the next 7 days
    python -m coach design                # the AI coach's design for this week (preview, saves nothing)
    python -m coach export-tokens         # prepares the encrypted tokens for GitHub
    python -m coach strava                # optional: connect Strava (rides that never reach Garmin)
    python -m coach withings              # optional: connect your Withings scale (weight, body composition)
    python -m coach dashboard              # local web page: training status, this week, why
    python -m coach export-dashboard       # generate dashboard HTML to --output dir (used by CI to publish)
    python -m coach update                # brings in the latest template code, keeps your settings
"""
from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import sys
from pathlib import Path

import yaml

from . import garmin_api as G
from .engine import ROOT, evening_plan, run_day, scheduled, week_target
from .planner import history_start, learn_long_day, plan_day, phase_for


def load_cfg(path: str | None) -> dict:
    p = Path(path) if path else ROOT / "config.yaml"
    return yaml.safe_load(p.read_text(encoding="utf-8"))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="coach")
    ap.add_argument("cmd", choices=["setup", "login", "run", "week", "semana", "export-tokens", "update", "strava", "dashboard", "export-dashboard", "design", "withings"])
    ap.add_argument("--date", help="YYYY-MM-DD (default: today)")
    ap.add_argument("--dry-run", action="store_true", help="don't upload anything to Garmin")
    ap.add_argument("--wait-for-sleep", action="store_true",
                    help="morning check: skip if today was checked, wait until last night's sleep reaches Garmin")
    ap.add_argument("--scheduled", action="store_true",
                    help="scheduled runs: the morning check or, after the evening plan time, tomorrow's plan")
    ap.add_argument("--tomorrow", action="store_true", help="plan tomorrow (like the evening run)")
    ap.add_argument("--force", action="store_true",
                    help="manual runs: plan again even if today was already checked and nothing is new")
    ap.add_argument("--auto", action="store_true",
                    help="manual runs: tomorrow after the evening plan time, otherwise today")
    ap.add_argument("--port", type=int, default=8765, help="dashboard: port for the local web server")
    ap.add_argument("--output", default="output", help="export-dashboard: directory to write index.html")
    ap.add_argument("--no-browser", action="store_true", help="dashboard: don't open your browser")
    ap.add_argument("--config")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "semana":  # old alias
        a.cmd = "week"

    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING,
                        format="%(levelname)s %(message)s")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    if a.cmd == "strava":
        from .strava import setup as strava_setup
        raise SystemExit(strava_setup())
    if a.cmd == "withings":
        from .withings import setup as withings_setup
        raise SystemExit(withings_setup())
    if a.cmd == "dashboard":
        from .dashboard import serve as dashboard_serve
        dashboard_serve(ROOT, port=a.port, open_browser=not a.no_browser)
        return
    if a.cmd == "update":
        from .update import run as update
        raise SystemExit(update(ROOT))
    if a.cmd == "setup":
        from .setup_wizard import run as setup
        setup(ROOT)
        return
    cfg_file = Path(a.config) if a.config else ROOT / "config.yaml"
    if not cfg_file.exists():
        raise SystemExit("No config.yaml yet: run 'python -m coach setup' first.")
    cfg = load_cfg(a.config)
    tokens = cfg.get("garmin", {}).get("tokenstore", "~/.garminconnect")
    d = dt.date.fromisoformat(a.date) if a.date else dt.datetime.now().date()

    if a.cmd == "login":
        api = G.connect(tokens, interactive=True)
        print(f"✅ Logged in as {api.get_full_name()}. Tokens saved in {tokens}.")
        return

    if a.cmd == "export-tokens":
        key = G.export_tokens(tokens)
        print("✅ Tokens encrypted in data/garmin_tokens.enc (commit it to the repository).\n")
        print("Create the GitHub secret GARMIN_TOKENS_KEY with this value (keep it private):\n")
        print(key)
        return

    api = G.connect(tokens)
    try:
        if a.cmd == "run":
            upload = cfg.get("garmin", {}).get("upload", True) and not a.dry_run
            now = dt.datetime.now()
            if a.scheduled and not a.date:
                res = scheduled(api, cfg, now, upload=upload)
            elif a.tomorrow or (a.auto and not a.date and now.time() >= evening_plan(cfg)):
                res = run_day(api, cfg, d + dt.timedelta(days=1), upload=upload, now=now, evening=True)
            else:
                res = run_day(api, cfg, d, upload=upload, wait_for_sleep=a.wait_for_sleep,
                              keep_if_unchanged=a.auto and not a.date and not a.force)
            print(res["report"])
            summary = os.environ.get("GITHUB_STEP_SUMMARY")
            if summary:
                with open(summary, "a", encoding="utf-8") as f:
                    f.write(res["report"])
            return
    finally:
        G.save_cloud_tokens(api)

    if a.cmd == "week":
        acts = G.fetch_activities(api, history_start(d), d - dt.timedelta(days=1))
        from . import strava as S
        acts = S.merge(acts, S.fetch(history_start(d), d - dt.timedelta(days=1)))[0]
        learned = {s: day for s in ("run", "bike") if (day := learn_long_day(acts, d, s))}
        cfg = dict(cfg, _learned_days=learned)
        wt = week_target(acts, d, cfg)
        from .planner import set_venues
        set_venues(cfg)
        from . import paces as P
        P.set_current(P.estimate(cfg, G.fetch_race_predictions(api), wt.get("chronic_km")))
        print(f"Phase: {phase_for(d, cfg).describe()}")
        print(f"Running target this week: {wt['target_km']} km "
              f"(4-week average: {wt['chronic_km']} km)")
        print(f"Paces: {P.summary()}\n")
        if wt.get("return_mode"):
            print("Return-to-running mode: easy runs only, volume grows ~20 %/week.\n")
        from . import week as W
        from .planner import week_parts
        phase, today = plan_day(d, cfg, wt)
        _, tpl, dist, bdist = week_parts(d, cfg, wt)
        led = W.ledger(acts, d, tpl, dist, bdist, quality_ok=not (wt.get("return_mode") or wt.get("after_gap")) and phase.name != "transition")
        today, notes, _ = W.apply(today, led, phase, dist)
        days = [(d, phase, today, notes)] + W.drafts(d, cfg, acts, today, 6)
        for day, _, sess, notes in days:
            print(f"{day:%a %d/%m}: " + " + ".join(s.title for s in sess) + (f"  ({notes[0]})" if notes else ""))
        print("\n(Each morning the day is adjusted to your recovery, and the rest of the week to what you did.)")

    if a.cmd == "design":
        from . import ai as _ai, design as DS
        from .notes import recent_notes
        from .planner import WEEKDAYS, template_for
        acts = G.fetch_activities(api, history_start(d), d - dt.timedelta(days=1))
        from . import strava as S
        acts = S.merge(acts, S.fetch(history_start(d), d - dt.timedelta(days=1)))[0]
        cfg = dict(cfg, _learned_days={s: day for s in ("run", "bike") if (day := learn_long_day(acts, d, s))})
        wt = week_target(acts, d, cfg)
        cfg = dict(cfg, ai=dict(cfg.get("ai") or {}, week_design=True))
        # the same notes the daily run reads, so the preview knows what you told the coach
        notes, sched = [], {}
        try:
            from .notes import diary, read_preferences
            now = dt.datetime.now()
            open_n = [n for n in recent_notes(cfg, now) if not n["done"]]
            earlier = [{"created": e["date"], "text": e["text"]} for e in diary(cfg, d - dt.timedelta(days=7), d, now)]
            earlier += [{"created": n["created"][:10], "text": n["text"]} for n in recent_notes(cfg, now) if n["done"]]
            if open_n or earlier:
                sched = _ai.schedule_changes(cfg, {
                    "today": d.isoformat(), "weekday": d.strftime("%A"), "until": (d + dt.timedelta(days=13)).isoformat(),
                    "open_notes": [{"id": n["id"], "created": n["created"], "text": n["text"]} for n in open_n],
                    "earlier_notes": earlier, "current_preferences": read_preferences(cfg)[1]})
            notes = [n["text"] for n in open_n]
            if sched and "error" not in sched:
                cfg = dict(cfg, _constraints=sched, _today=d)
        except Exception as e:  # noqa: BLE001
            print(f"(couldn't read your notes: {e})")
        res = DS.design_week(cfg, d, wt, acts, notes, [], sched if "error" not in (sched or {}) else {})
        base = template_for(phase_for(d, cfg), cfg)
        out = [f"# Week design for the week of {DS.monday_of(d):%a %d/%m}", ""]
        if res.get("used"):
            out += [f"**Intent:** {res['intent']}", f"**Changed from the usual week:** {res['changes']}"]
            out += [f"**Watch:** {x}" for x in res["risks"]]
            out += ["", "| Day | Designed | Usual |", "|---|---|---|"]
            out += [f"| {w} | {' + '.join(res['days'][w])} | {' + '.join(base[w])} |" for w in WEEKDAYS]
        else:
            out += ["Not used: " + ("; ".join(res.get("problems") or []) or str(res.get("error") or "AI off"))]
        out += ["", _ai.usage_summary()]
        text = "\n".join(out)
        print(text)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as f:
                f.write(text + "\n")
        return

    if a.cmd == "export-dashboard":
        from .dashboard import build_data, render_html
        from .insights import collect
        from .lock import lock
        password = os.environ.get("DASHBOARD_PASSWORD", "").strip()
        out_dir = Path(a.output)
        out_dir.mkdir(parents=True, exist_ok=True)
        data = build_data(api, cfg)
        for r in data.get("this_week") or []:       # in the run's log: what the Week tab shows
            print(f"Week tab · {r['weekday'][:3]} [{r['status'] or '-'}] {' + '.join(r['planned']) or 'Rest'} | done: {'; '.join(r['done']) or '-'}")
        for w in data.get("strength") or []:        # in the run's log: what the Strength tab shows
            if not w["is_past"]:
                print(f"Strength tab · {w['weekday']} · {w['title']}: " + ", ".join(
                    i["name"] + ("" if i["img"] else " (no picture)") for b in w["blocks"] for i in b["items"]))
        try:
            data["insights"] = collect(api, cfg, dt.date.fromisoformat(data["today"]), Path(__file__).resolve().parent.parent)
        except Exception as e:  # noqa: BLE001 — the plan pages must still be published
            logging.warning("Couldn't build the new tabs: %s", e)
        page = render_html(data, private=bool(password))
        # hosts limit deploys: skip it when nothing on the page changed
        import hashlib
        same_page = render_html(dict(data, generated_at=""), private=bool(password))
        digest = hashlib.sha256(same_page.encode("utf-8")).hexdigest()
        stamp = Path(__file__).resolve().parent.parent / "data/coach_log/page.sha256"
        unchanged = stamp.exists() and stamp.read_text().strip() == digest
        (out_dir / "page.sha256").write_text(digest + "\n")      # the workflow keeps it once the page is published
        if unchanged:
            (out_dir / "UNCHANGED").write_text("")
            print("Nothing new on the page since the last publish.")
        if password:
            page = lock(page, password)
        else:
            print("No DASHBOARD_PASSWORD secret: the page is public, so sleep, HRV and body data are left out.")
        (out_dir / "index.html").write_text(page, encoding="utf-8")
        print(f"Dashboard exported → {out_dir / 'index.html'}")


if __name__ == "__main__":
    main()
