"""HTML and inline SVG for the tabs fed by `insights.collect`."""
from __future__ import annotations

import datetime as dt
import html

from .insights import clock

BLUE, ORANGE, GREEN = "#3987e5", "#d95926", "#199e70"
PRIVATE = {"HRV (7-day average)", "Resting heart rate (7-day avg)", "Sleep (7-day average)",
           "Weight (7-day average)", "Muscle mass (7-day average)"}
_STATE = {"ok": ("✓", "On track"), "building": ("◐", "Building"), "gap": ("!", "Work on this"), "unknown": ("?", "No data")}

CSS = """
.ig{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr));gap:12px}
.ch{background:var(--s1);border:1px solid var(--border);border-radius:10px;padding:12px 14px;min-width:0}
.ch h3{font-size:.85rem;font-weight:600}
.ch .note{color:var(--muted);font-size:.72rem;margin-bottom:6px}
.ch svg{display:block;width:100%;height:auto;overflow:visible}
.ch text{fill:var(--muted);font-size:11px}
.lg{display:flex;gap:12px;font-size:.72rem;color:var(--muted)}
.lg i{display:inline-block;width:10px;height:3px;margin-right:5px;vertical-align:middle}
.ch details summary{color:var(--muted);font-size:.7rem;cursor:pointer;margin-top:6px}
.ch table,.sg{width:100%;border-collapse:collapse;font-size:.78rem}
.ch td{padding:2px 6px;border-top:1px solid var(--border);font-variant-numeric:tabular-nums}
.sg td{padding:8px 6px;border-top:1px solid var(--border);vertical-align:top}
.st{white-space:nowrap;font-weight:600;font-size:.74rem}
.st-ok-t{color:var(--ok)}.st-building-t{color:var(--warn)}.st-gap-t{color:#ff7b6b}.st-unknown-t{color:var(--muted)}
.tip-hit{fill:transparent}
.chg{display:inline-block;font-size:.72rem;font-weight:600;padding:1px 7px;border-radius:99px;white-space:nowrap;font-variant-numeric:tabular-nums}
.chg-good{color:#1cc47a;background:color-mix(in srgb,#1cc47a 14%,transparent)}
.chg-bad{color:#ff7b6b;background:color-mix(in srgb,#ff7b6b 14%,transparent)}
.chg-warn{color:var(--warn);background:color-mix(in srgb,var(--warn) 14%,transparent)}
.chg-0{color:var(--muted);background:var(--s2)}
.cv p{font-size:.84rem;line-height:1.6;margin:4px 0 6px;max-width:80ch}
.cl{margin:4px 0 4px 18px;font-size:.82rem;line-height:1.6;color:var(--fg)}
"""

JS = """<script>
(function(){
  document.addEventListener("pointermove",function(e){
    var tip=document.getElementById("chart-tip");
    var t=e.target.closest&&e.target.closest("[data-tip]");
    if(!t){if(e.target.closest&&e.target.closest(".ch"))tip.style.display="none";return;}
    tip.textContent=t.getAttribute("data-tip"); tip.style.display="block"; tip.style.background="#132030";
    tip.style.left=Math.min(e.clientX+12,innerWidth-tip.offsetWidth-8)+"px"; tip.style.top=(e.clientY-34)+"px";
  });
  document.addEventListener("scroll",function(){var tip=document.getElementById("chart-tip");if(tip)tip.style.display="none";},true);
})();
</script>"""


def _e(s) -> str:
    return html.escape(str(s))


def _day(s: str) -> str:
    return dt.date.fromisoformat(s).strftime("%d %b")


def _fmt(v: float) -> str:
    if v == 0:
        return "0"
    return f"{v:.2f}" if abs(v) < 5 else f"{v:.1f}".removesuffix(".0") if abs(v) < 1000 else f"{v:.0f}"


def _table(rows: list[tuple]) -> str:
    body = "".join("<tr>" + "".join(f"<td>{_e(c)}</td>" for c in r) + "</tr>" for r in reversed(rows))
    return f"<details><summary>Table</summary><table>{body}</table></details>"


def _card(title: str, note: str, body: str) -> str:
    return f'<div class="ch"><h3>{_e(title)}</h3><div class="note">{_e(note)}</div>{body}</div>'


W, H, LEFT, TOP, BOTTOM = 420, 150, 34, 8, 18


def line_chart(title: str, note: str, series: list[tuple[str, str, list[tuple[str, float]]]], fmt=_fmt) -> str:
    """series: [(name, colour, [(iso date, value)])] on one shared time and value axis."""
    series = [(n, c, [(d, v) for d, v in pts if v is not None]) for n, c, pts in series]
    pts_all = [p for _, _, pts in series for p in pts]
    if len(pts_all) < 2:
        return _card(title, note, '<p class="empty-note">Not enough data yet.</p>')
    days = sorted({d for d, _ in pts_all})
    first, last = dt.date.fromisoformat(days[0]), dt.date.fromisoformat(days[-1])
    span = max((last - first).days, 1)
    lo, hi = min(v for _, v in pts_all), max(v for _, v in pts_all)
    pad = (hi - lo) * 0.1 or 1
    lo, hi = lo - pad, hi + pad

    def x(d):
        return LEFT + (dt.date.fromisoformat(d) - first).days / span * (W - LEFT - 6)

    def y(v):
        return TOP + (hi - v) / (hi - lo) * (H - TOP - BOTTOM)

    svg = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{_e(title)}">']
    for v in (lo + pad, (lo + hi) / 2, hi - pad):
        svg.append(f'<line x1="{LEFT}" x2="{W}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="#18293c"/>'
                   f'<text x="{LEFT - 5}" y="{y(v) + 4:.1f}" text-anchor="end">{_e(fmt(v))}</text>')
    svg.append(f'<text x="{LEFT}" y="{H - 3}">{_day(days[0])}</text><text x="{W}" y="{H - 3}" text-anchor="end">{_day(days[-1])}</text>')
    for _, colour, pts in series:
        if pts:
            path = " ".join(f"{'M' if i == 0 else 'L'}{x(d):.1f} {y(v):.1f}" for i, (d, v) in enumerate(pts))
            svg.append(f'<path d="{path}" fill="none" stroke="{colour}" stroke-width="2" stroke-linejoin="round"/>')
            svg.append(f'<circle cx="{x(pts[-1][0]):.1f}" cy="{y(pts[-1][1]):.1f}" r="4" fill="{colour}" stroke="#0d1820" stroke-width="2"/>')
    values = {n: dict(pts) for n, _, pts in series}
    xs = [x(d) for d in days]
    for i, d in enumerate(days):                      # one hover band per date, showing every series
        left = LEFT if i == 0 else (xs[i - 1] + xs[i]) / 2
        right = W if i == len(days) - 1 else (xs[i] + xs[i + 1]) / 2
        tip = _day(d) + " · " + " · ".join(f"{n} {fmt(values[n][d])}" for n, _, _ in series if d in values[n])
        svg.append(f'<rect class="tip-hit" x="{left:.1f}" y="0" width="{max(right - left, 1):.1f}" height="{H}" data-tip="{_e(tip)}"/>')
    svg.append("</svg>")
    legend = ""
    if len(series) > 1:
        legend = '<div class="lg">' + "".join(f'<span><i style="background:{c}"></i>{_e(n)}</span>' for n, c, _ in series) + "</div>"
    rows = [(_day(d), *(fmt(values[n][d]) if d in values[n] else "–" for n, _, _ in series)) for d in days]
    return _card(title, note, legend + "".join(svg) + _table(rows))


def bar_chart(title: str, note: str, points: list[tuple[str, float]], colour: str) -> str:
    if not any(v for _, v in points):
        return _card(title, note, '<p class="empty-note">Nothing recorded in this period.</p>')
    top = max(v for _, v in points)
    step = (W - LEFT) / len(points)
    svg = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{_e(title)}">']
    for v in (0, top / 2, top):
        yy = TOP + (1 - v / top) * (H - TOP - BOTTOM)
        svg.append(f'<line x1="{LEFT}" x2="{W}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="#18293c"/>'
                   f'<text x="{LEFT - 5}" y="{yy + 4:.1f}" text-anchor="end">{_e(_fmt(v))}</text>')
    base = H - BOTTOM
    for i, (d, v) in enumerate(points):
        h = v / top * (H - TOP - BOTTOM)
        x0, bw = LEFT + i * step + 1, max(step - 2, 2)
        r = min(4, bw / 2, h)
        if h > 0:
            svg.append(f'<path d="M{x0:.1f} {base} v{-(h - r):.1f} q0 {-r:.1f} {r:.1f} {-r:.1f} h{bw - 2 * r:.1f} '
                       f'q{r:.1f} 0 {r:.1f} {r:.1f} v{h - r:.1f} z" fill="{colour}"/>')
        svg.append(f'<rect class="tip-hit" x="{LEFT + i * step:.1f}" y="0" width="{step:.1f}" height="{H}" '
                   f'data-tip="Week of {_day(d)}: {_e(_fmt(v))}"/>')
    svg.append(f'<text x="{LEFT}" y="{H - 3}">{_day(points[0][0])}</text><text x="{W}" y="{H - 3}" text-anchor="end">this week</text></svg>')
    return _card(title, note, "".join(svg) + _table([(_day(d), _fmt(v)) for d, v in points]))


def chip(now, before, better, kind: str = "num", unit: str = "") -> str:
    """A small coloured change: green when it moved the good way, red the other way, grey when neither is better.
    Arrow and sign too, so it doesn't rely on colour."""
    if now is None or before is None:
        return '<span class="chg chg-0">new</span>' if now is not None and before is None and kind != "skip" else ""
    d = now - before
    if kind == "time":
        if abs(d) < 1:
            return '<span class="chg chg-0">= same</span>'
        text = ("−" if d < 0 else "+") + clock(abs(d))
    else:
        step = 1 if kind == "int" else 0.1 if abs(d) < 10 else 1
        if abs(d) < step / 2:
            return '<span class="chg chg-0">= same</span>'
        text = (f"{d:+.0f}" if step >= 1 else f"{d:+.1f}").replace("-", "−") + unit
    if better == "caution":
        cls = "warn"
    elif better is None:
        cls = "0"
    else:
        cls = "good" if (d > 0) == (better == "up") else "bad"
    return f'<span class="chg chg-{cls}">{"▲" if d > 0 else "▼"} {_e(text)}</span>'


def _show(v, kind: str, unit: str) -> str:
    if v is None:
        return "—"
    if kind == "time":
        return clock(v)
    if kind == "int":
        return f"{v:.0f}{unit}"
    return f"{v:.2f}{unit}" if abs(v) < 5 else f"{v:.1f}{unit}".replace(".0" + unit, unit) if unit else _fmt(v)


def changes_html(ins: dict) -> str:
    """The week at a glance: each key number now and how it moved since 7 days ago."""
    items = ins.get("changes") or []
    if not items:
        return ""
    tiles = "".join(
        f'<div class="strip-item"><div class="strip-lbl">{_e(c["label"])}</div>'
        f'<div class="strip-val">{_e(_show(c["now"], c["kind"], c["unit"]))}</div>'
        f'<div class="strip-sub">{chip(c["now"], c["before"], c["better"], c["kind"], c["unit"])}'
        f'{" · " + _e(c["note"]) if c.get("note") else ""}</div></div>' for c in items)
    return ('<h2 class="sh">This week <span class="sh-note">change since 7 days ago · '
            '<span class="chg chg-good">▲ better</span> <span class="chg chg-bad">▼ worse</span> '
            '<span class="chg chg-0">no better/worse</span></span></h2>'
            f'<div class="strip" style="padding-top:0">{tiles}</div>')


def _tile(label: str, value: str, sub: str = "") -> str:
    return (f'<div class="strip-item"><div class="strip-lbl">{_e(label)}</div>'
            f'<div class="strip-val">{_e(value)}</div><div class="strip-sub">{_e(sub)}</div></div>')


def _rolling(points: list[tuple[str, float]], days: int = 7) -> list[tuple[str, float]]:
    out = []
    for d, _ in points:
        lo = (dt.date.fromisoformat(d) - dt.timedelta(days=days - 1)).isoformat()
        win = [v for dd, v in points if lo <= dd <= d]
        out.append((d, round(sum(win) / len(win), 2)))
    return out


def _series(health: dict, key: str, days: int = 90) -> list[tuple[str, float]]:
    pts = [(d, r[key]) for d, r in sorted(health.items()) if r.get(key) is not None]
    return pts[-days:]


def today_tab(ins: dict, private: bool, session_html: str) -> str:
    form, legs = ins["form"], ins["legs"]
    tiles = []
    if private:
        health = ins["health"]
        now = health.get(ins["today"]) or {}

        def usual(key):
            vals = [v for d, v in _series(health, key, 29) if d != ins["today"]]
            return sum(vals) / len(vals) if vals else None

        def tile(label, key, unit, sub=""):
            v, u = now.get(key), usual(key)
            note = sub or (f"usual {u:.0f}{unit}" if u and unit != " h" else f"usual {u:.1f} h" if u else "")
            tiles.append(_tile(label, f"{v:g}{unit}" if v is not None else "—", note))

        tile("Training readiness", "readiness", "")
        tile("Sleep", "sleep_h", " h", f"score {now['sleep_score']:g}" if now.get("sleep_score") is not None else "")
        low, high = now.get("hrv_low"), now.get("hrv_high")
        tile("HRV last night", "hrv", " ms", f"normal range {low:g}–{high:g} ms" if low and high else "")
        tile("Resting heart rate", "rhr", " bpm")
        tile("Body Battery (day's peak)", "battery", "")
        weights = [(r["date"], r["weight_kg"]) for r in ins["body"] if r.get("weight_kg")]
        if weights:
            avg = _rolling(weights)
            month = [v for d, v in avg if d <= (dt.date.fromisoformat(ins["today"]) - dt.timedelta(days=28)).isoformat()]
            change = f" · {avg[-1][1] - month[-1]:+.1f} kg in 4 weeks" if month else ""
            tiles.append(_tile("Weight", f"{weights[-1][1]:.1f} kg", f"7-day average {avg[-1][1]:.1f}{change} · {_day(weights[-1][0])}"))
    tsb = form["tsb"]
    tiles.append(_tile("Form (fitness − fatigue)", f"{tsb:+g}",
                       "fresh" if tsb > 10 else "deep fatigue" if tsb < -20 else "normal training range"))
    tiles.append(_tile("Leg fatigue", legs["level"].title(), "last 3 days against your usual"))
    locked = "" if private else ('<p class="empty-note">Sleep, HRV, heart rate and body data are hidden: this page has no '
                                 'password yet (add the DASHBOARD_PASSWORD secret).</p>')
    return (f'<div class="strip">{"".join(tiles)}</div>{locked}<h2 class="sh">Today\'s session</h2>{session_html}'
            + changes_html(dict(ins, changes=[c for c in ins.get("changes") or [] if private or c["label"] not in PRIVATE])))


def _list(title: str, items) -> str:
    items = [i for i in items or [] if i]
    return f'<div class="blk-h">{_e(title)}</div><ul class="cl">' + "".join(f"<li>{_e(i)}</li>" for i in items) + "</ul>" if items else ""


def coach_card(ins: dict) -> str:
    """What the AI coach concluded in its latest block review and weekly review."""
    c = ins.get("coach") or {}
    blk, wk = c.get("block"), c.get("week")
    if not blk and not wk:
        return ""
    verdicts = {"on_track": "On track", "watch": "Watch", "off_track": "Off track"}
    body = ""
    if wk:
        v = verdicts.get(wk.get("verdict"), str(wk.get("verdict") or "").replace("_", " ").capitalize())
        body += (f'<div class="blk-h">Week of {_day(wk["file_date"])}{": " + _e(v) if v else ""}</div>'
                 f'<p>{_e(wk.get("summary", ""))}</p>' + _list("Next week", wk.get("next_week"))
                 + _list("Concerns", wk.get("concerns")))
    if blk:
        body += (f'<div class="blk-h" style="margin-top:14px">Block review, {_day(blk["file_date"])}</div>'
                 f'<p>{_e(blk.get("assessment", ""))}</p>' + _list("Priorities", blk.get("priorities"))
                 + _list("Avoid", blk.get("avoid")))
    return ('<h2 class="sh">What the coach says <span class="sh-note">its latest reviews</span></h2>'
            f'<div class="ch cv">{body}</div>')


def goals_tab(ins: dict, private: bool = True) -> str:
    out = []
    for g in ins["goals"]:
        head = f'<h2 class="sh">{_e(g["name"])} <span class="sh-note">{_day(g["date"])} · {g["days"]} days to go</span></h2>'
        tiles = []
        if g.get("predicted"):
            gap = g.get("gap_s")
            sub = ("Garmin's estimate" if gap is None else
                   f"goal {g['goal']}: {clock(abs(gap))} {'to find' if gap > 0 else 'in hand'}")
            moved = g.get("predicted_change_s")
            weekly = f'<div class="strip-sub">{chip(moved, 0, "down", "time")} this week</div>' if moved is not None else ""
            tiles.append(f'<div class="strip-item"><div class="strip-lbl">Predicted time today</div>'
                         f'<div class="strip-val">{_e(g["predicted"])}</div><div class="strip-sub">{_e(sub)}</div>{weekly}</div>')
        if g.get("wkg"):
            tiles.append(_tile("Bike power to weight", g["wkg"].split(" (")[0], g["wkg"].split(" (")[1].rstrip(")")))
        rows = "".join(
            f'<tr><td><span class="st st-{s["state"]}-t">{_STATE[s["state"]][0]} {_STATE[s["state"]][1]}</span></td>'
            f'<td><strong>{_e(s["label"])}: {_e(s["value"])}</strong> '
            f'{chip(s.get("num"), s.get("before"), "up", "num") if isinstance(s.get("num"), (int, float)) else ""}'
            f'<div class="muted">{_e(s["reference"])}'
            f'{"" if s["state"] in ("ok", "unknown") else ". " + _e(s["tip"])}</div></td></tr>' for s in g["signals"])
        strip = f'<div class="strip" style="padding:0 0 10px">{"".join(tiles)}</div>' if tiles else ""
        out.append(head + strip + f'<div class="ch"><table class="sg">{rows}</table></div>')
    if private:
        out.append(coach_card(ins))
    if not out:
        return '<p class="empty-note">No A race ahead: add one in config.yaml.</p>'
    out.append('<p class="empty-note" style="margin-top:14px">These are signals, not a score. The half marathon volume figure '
               'comes from an observational study of recreational runners (Fokkema 2020); the ones marked "rule of thumb" '
               'are coaching habits. Far from a race, "building" is normal: the plan ramps up gradually, and pain or '
               'injury notes always come first.</p>')
    return "".join(out)


def body_tab(ins: dict) -> str:
    h, b = ins["health"], ins["body"]

    def scale(key):
        return [(r["date"], r[key]) for r in b if r.get(key) is not None]

    weight = scale("weight_kg")
    cards = [
        line_chart("Weight (kg)", "Each weigh-in and the 7-day average",
                   [("weigh-in", BLUE, weight), ("7-day average", ORANGE, _rolling(weight))]),
        line_chart("Muscle mass (kg)", "Scale estimate: read the trend, not one day", [("muscle", BLUE, scale("muscle_kg"))]),
        line_chart("Body fat (%)", "Scale estimate: read the trend, not one day", [("fat", BLUE, scale("fat_pct"))]),
        line_chart("Sleep (hours)", "Each night and the 7-day average",
                   [("night", BLUE, _series(h, "sleep_h")), ("7-day average", ORANGE, _rolling(_series(h, "sleep_h")))]),
        line_chart("Sleep score", "7-day average", [("score", BLUE, _rolling(_series(h, "sleep_score")))]),
        line_chart("HRV (ms)", "Each night and the 7-day average",
                   [("night", BLUE, _series(h, "hrv")), ("7-day average", ORANGE, _rolling(_series(h, "hrv")))]),
        line_chart("Resting heart rate (bpm)", "7-day average; a lasting rise can mean fatigue or illness",
                   [("bpm", BLUE, _rolling(_series(h, "rhr")))]),
        line_chart("Training readiness", "7-day average", [("score", BLUE, _rolling(_series(h, "readiness")))]),
        line_chart("Stress", "Daily average, smoothed over 7 days", [("stress", BLUE, _rolling(_series(h, "stress")))]),
    ]
    note = '<p class="empty-note" style="margin-top:10px">Recovery history fills in a month per update, up to 4 months.</p>'
    return f'<h2 class="sh">Body and recovery</h2><div class="ig">{"".join(cards)}</div>{note}'


def trends_tab(ins: dict) -> str:
    wk = ins["weekly"]
    fit = ins["fitness"]
    cards = [
        line_chart("Fitness and fatigue", "Training stress: 42-day (fitness) and 7-day (fatigue) averages",
                   [("fitness", BLUE, [(d, c) for d, c, _ in fit]), ("fatigue", ORANGE, [(d, a) for d, _, a in fit])]),
        line_chart("Aerobic efficiency", "Metres per heartbeat on easy runs: up is good",
                   [("m/beat", BLUE, ins["efficiency"])]),
        bar_chart("Running (km per week)", "", [(w["week"], w["run_km"]) for w in wk], BLUE),
        bar_chart("Longest run (km)", "", [(w["week"], w["long_km"]) for w in wk], BLUE),
        bar_chart("Cycling (hours per week)", "", [(w["week"], w["bike_h"]) for w in wk], BLUE),
        bar_chart("Swimming (metres per week)", "", [(w["week"], w["swim_m"]) for w in wk], BLUE),
        bar_chart("Strength sessions per week", "", [(w["week"], w["strength"]) for w in wk], BLUE),
        line_chart("VO2 max (running)", "Garmin's estimate", [("VO2 max", BLUE, ins["vo2max"])]),
        line_chart("Predicted half marathon", "Garmin's estimate over time: down is faster",
                   [("time", BLUE, ins["predicted_hm"])], fmt=clock),
    ]
    rows = "".join(f'<tr><td>{_e(x["label"])}</td><td><strong>{_e(x["value"])}</strong></td>'
                   f'<td class="muted">{_day(x["date"]) if len(x.get("date") or "") == 10 else ""}</td></tr>'
                   for x in ins.get("records", []) + ins["bests"])
    return (f'<h2 class="sh">Trends</h2><div class="ig">{"".join(cards)}</div>'
            f'<h2 class="sh">Bests <span class="sh-note">Garmin records: all time; the rest: last 9 months</span></h2><div class="ch"><table class="sg">{rows}</table></div>')


def gear_tab(ins: dict) -> str:
    if not ins["gear"]:
        return '<p class="empty-note">No gear found in Garmin Connect. Add your shoes there (More → Gear).</p>'
    rows = ""
    for g in ins["gear"]:
        limit = f" of {g['max_km']} km" if g["max_km"] else ""
        if g["max_km"] and g["km"] >= g["max_km"]:
            limit += ' <span style="color:var(--warn)">· past the limit you set</span>'
        elif g["max_km"] and g["km"] >= 0.85 * g["max_km"]:
            limit += ' <span style="color:var(--warn)">· near the limit you set</span>'
        rows += (f'<tr><td><strong>{_e(g["name"])}</strong><div class="muted">{_e(g["type"])}</div></td>'
                 f'<td>{g["km"]} km{limit}</td><td class="muted">{g["uses"]} activities</td></tr>')
    return f'<h2 class="sh">Gear</h2><div class="ch"><table class="sg">{rows}</table></div>'
