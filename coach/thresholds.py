"""Your thresholds, kept up to date from your own training (no AI).

- Bike FTP: the best of 95 % of a 20-minute best and a full 60-minute best over the last 9 months. An effort counts in
  full for 6 weeks and then loses 1.5 % a month, so a spring peak doesn't set the watts in winter, and a new hard
  effort or test raises the FTP straight away.
- Run: a race or hard run of the last 6 weeks. Paces come from Garmin's race predictor, but never faster than that
  real effort says (see paces.estimate).
- Swim: your fastest average swimming pace (rests left out) in a swim of 500 m or more in the last 12 weeks.

The dashboard run works them out and saves them in data/coach_log/thresholds.json; every run reads them from there.
`athlete.ftp_w` in config.yaml is the starting value and the sanity check (the FTP stays within 75-120 % of it);
`athlete.auto_thresholds: false` turns all of this off.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path

log = logging.getLogger(__name__)
FILE = "data/coach_log/thresholds.json"
BIKE_DAYS, FRESH_DAYS, FADE_PER_MONTH = 270, 42, 0.015
RUN_DAYS, SWIM_DAYS = 42, 84
RIEGEL = 1.06


def _age(a: dict, today: dt.date) -> int:
    return (today - dt.date.fromisoformat(a["date"])).days


def ftp(acts: list[dict], today: dt.date, configured: float | None) -> dict | None:
    best = None
    for a in acts:
        age = _age(a, today)
        if a["sport"] != "bike" or not 0 <= age < BIKE_DAYS:
            continue
        mins, avg = a.get("duration_min") or 0, a.get("avg_power") or a.get("power_w")
        efforts = [(a.get("power_20min"), 0.95, "20 min"), (a.get("power_60min"), 1.0, "60 min")]
        if avg and mins >= 60:
            efforts.append((avg, 1.0, f"{mins:.0f} min"))
        elif avg and mins >= 20:
            efforts.append((avg, 0.95, f"{mins:.0f} min"))
        for watts, share, length in efforts:
            if not isinstance(watts, (int, float)) or not 60 <= watts <= 600:
                continue
            value = watts * share * (1 - FADE_PER_MONTH * max(0, age - FRESH_DAYS) / 30)
            if configured and value > 1.2 * configured:          # a power meter glitch, not a breakthrough
                continue
            if best is None or value > best["exact"]:
                best = {"exact": value, "date": a["date"], "faded": age > FRESH_DAYS,
                        "basis": f"{watts:.0f} W for {length}"}
    if not best:
        return None
    value = max(best["exact"], 0.75 * configured) if configured else best["exact"]
    return {"value": round(value), "date": best["date"],
            "basis": best["basis"] + (", lowered 1.5 % a month since then" if best["faded"] else "")}


def run_effort(acts: list[dict], today: dt.date) -> dict | None:
    from .insights import best_run, clock
    e = best_run(acts, today, days=RUN_DAYS)
    return {"value": round(e["eq5k"]), "date": e["date"],
            "basis": f"{e['name']}, {e['km']:.1f} km in {clock(e['time'])}"} if e else None


def swim_pace(acts: list[dict], today: dt.date) -> dict | None:
    best = None
    for a in acts:
        metres = a.get("swum_m") or (a.get("distance_km") or 0) * 1000
        if a["sport"] != "swim" or not a.get("moving_min") or metres < 500 or not 0 <= _age(a, today) < SWIM_DAYS:
            continue
        pace = a["moving_min"] * 60 / (metres / 100)
        if 65 <= pace <= 240 and (best is None or pace < best["value"]):
            best = {"value": round(pace), "date": a["date"], "basis": f"{metres:.0f} m swim, rests left out"}
    return best


def enabled(cfg: dict) -> bool:
    return (cfg.get("athlete") or {}).get("auto_thresholds", True) is not False


def _configured(cfg: dict) -> float | None:
    ath = cfg.get("athlete") or {}
    v = ath.get("ftp_config_w", ath.get("ftp_w"))
    return float(v) if v else None


def read(root: Path) -> dict:
    try:
        d = json.loads((Path(root) / FILE).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def update(cfg: dict, root: Path, acts: list[dict], today: dt.date) -> dict:
    """Works the thresholds out from `acts` (40 weeks) and saves them if they changed."""
    if not enabled(cfg):
        return {}
    new = {k: v for k, v in (("ftp", ftp(acts, today, _configured(cfg))), ("run5k", run_effort(acts, today)),
                             ("swim", swim_pace(acts, today))) if v}
    if new != read(root):
        p = Path(root) / FILE
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(new, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    log.info("Thresholds: %s", new)
    return new


def apply(cfg: dict, root: Path, today: dt.date | None = None) -> dict:
    """`cfg` with the saved thresholds in it (a copy). Old run and swim efforts are ignored."""
    if not enabled(cfg):
        return cfg
    today = today or dt.date.today()
    saved, ath = read(root), dict(cfg.get("athlete") or {})

    def recent(key: str, days: int):
        t = saved.get(key)
        return t["value"] if t and 0 <= _age(t, today) < days else None
    if _configured(cfg) and recent("ftp", BIKE_DAYS):            # no FTP in the config: no power targets wanted
        ath["ftp_config_w"], ath["ftp_w"] = _configured(cfg), saved["ftp"]["value"]
    ath["race_5k_s"], ath["swim_pace_s"] = recent("run5k", RUN_DAYS), recent("swim", SWIM_DAYS)
    return dict(cfg, athlete=ath)
