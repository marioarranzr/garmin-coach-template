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
@media (min-width:760px){.strip.four{grid-template-columns:repeat(4,1fr)}}
.trend-h{display:flex;align-items:flex-end;justify-content:space-between;gap:10px;border-bottom:1px solid var(--border);margin:24px 0 12px}
.trend-h .sh{border:0;margin:0;padding-bottom:6px}
.rng{display:flex;gap:2px;padding-bottom:6px}
.rng button{background:none;border:1px solid transparent;color:var(--muted);font:inherit;font-size:.75rem;font-weight:600;padding:3px 9px;border-radius:6px;cursor:pointer}
.rng button:hover{color:var(--fg)}
.rng button.on{color:var(--fg);background:var(--s2);border-color:var(--border)}
.chg{display:inline-block;font-size:.72rem;font-weight:600;padding:1px 7px;border-radius:99px;white-space:nowrap;font-variant-numeric:tabular-nums}
.chg-good{color:#1cc47a;background:color-mix(in srgb,#1cc47a 14%,transparent)}
.chg-bad{color:#ff7b6b;background:color-mix(in srgb,#ff7b6b 14%,transparent)}
.chg-warn{color:var(--warn);background:color-mix(in srgb,var(--warn) 14%,transparent)}
.chg-0{color:var(--muted);background:var(--s2)}
.cv p{font-size:.84rem;line-height:1.6;margin:4px 0 6px;max-width:80ch}
.tri td:nth-child(5){font-size:.74rem;max-width:280px}
@media (max-width:600px){.tri td:nth-child(5){display:none}}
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
    return ('<h2 class="sh"><span class="sh-note">compared with 7 days ago · '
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
    snapshot = _e(ins["today"])
    if private:
        from .today_view import icon

        def metric(label, symbol, color, value):
            return (f'<div class="metric"><span class="row lbl" style="--tone:var(--{color})">'
                    f'{icon(symbol)}{label}</span><b>{value}</b></div>')

        sleep = now.get("sleep_h")
        h, m = divmod(round(sleep * 60), 60) if sleep is not None else (0, 0)
        ready, hrv = now.get("readiness"), now.get("hrv")
        highlights = (
            metric("Readiness", "dial", "ok", f"{ready:g} <small>/ 100</small>" if ready is not None else "—")
            + metric("Sleep", "moon", "str", f"{h}<small>h</small> {m:02}<small>m</small>" if sleep is not None else "—")
            + metric("HRV", "pulse", "swim", f"{hrv:g} <small>ms</small>" if hrv is not None else "—"))
        recovery = ('<div class="row spread head"><h2>Morning check</h2>'
                    '<button class="more row" aria-expanded="false" aria-controls="all-health">View all'
                    f'<span class="chev">{icon("down")}</span></button></div><div class="vitals">{highlights}</div>'
                    f'<div id="all-health" class="strip" hidden>{"".join(tiles)}</div>')
    else:
        recovery = f'<div class="strip">{"".join(tiles)}</div>{locked}'
    changes = changes_html(dict(ins, changes=[c for c in ins.get("changes") or [] if private or c["label"] not in PRIVATE]))
    if changes:
        changes = f'<details class="weekly"><summary>Weekly changes</summary>{changes}</details>'
    return (f'<div class="layout">{session_html}<div class="health" data-snapshot="{snapshot}">{recovery}</div></div>'
            f'<div data-snapshot="{snapshot}">{changes}</div>')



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


def thresholds_card(ins: dict) -> str:
    """The numbers the coach trains you with, and the effort each one comes from."""
    t = ins.get("thresholds") or {}
    rows = []
    if t.get("ftp") and t.get("ftp_used"):
        rows.append(("Bike FTP", f"{t['ftp']['value']} W", t["ftp"]))
    if t.get("run5k"):
        s = t["run5k"]["value"]
        rows.append(("Run, fresh 5 km", f"{clock(s)} ({clock(s / 5)} /km)", t["run5k"]))
    if t.get("swim"):
        rows.append(("Swim threshold", f"{clock(t['swim']['value'])} /100 m", t["swim"]))
    if not rows:
        return ""
    body = "".join(f'<tr><td>{_e(n)}</td><td><strong>{_e(v)}</strong><div class="muted">{_e(x["basis"])} · {_day(x["date"])}'
                   '</div></td></tr>' for n, v, x in rows)
    return ('<h2 class="sh">Your thresholds <span class="sh-note">estimated from your training; they set the watts and '
            f'paces of your sessions</span></h2><div class="ch"><table class="sg">{body}</table></div>')


def goals_tab(ins: dict, private: bool = True) -> str:
    out = []
    for g in ins["goals"]:
        head = f'<h2 class="sh">{_e(g["name"])} <span class="sh-note">{_day(g["date"])} · <span data-race="{g["date"]}">{g["days"]}</span> days to go</span></h2>'
        tiles = []
        if g.get("predicted"):
            gap = g.get("gap_s")
            sub = ("Garmin's estimate" if gap is None else
                   f"goal {g['goal']}: {clock(abs(gap))} {'to find' if gap > 0 else 'in hand'}")
            moved = g.get("predicted_change_s")
            weekly = f'<div class="strip-sub">{chip(moved, 0, "down", "time")} this week</div>' if moved is not None else ""
            tiles.append(f'<div class="strip-item"><div class="strip-lbl">Predicted time today</div>'
                         f'<div class="strip-val">{_e(g["predicted"])}</div><div class="strip-sub">{_e(sub)}</div>{weekly}</div>')
        tri = g.get("tri") if isinstance(g.get("tri"), dict) and g["tri"].get("legs") else None
        if tri:
            moved = tri["total_est"] - tri["total_last"]
            tiles.append(f'<div class="strip-item"><div class="strip-lbl">Estimated time if the race were today</div>'
                         f'<div class="strip-val">{_e(clock(tri["total_est"]))}</div>'
                         f'<div class="strip-sub">last time {_e(clock(tri["total_last"]))} · {_day(tri["date"])}</div>'
                         f'<div class="strip-sub">{chip(tri["total_est"], tri["total_last"], "down", "time")} vs last time</div></div>')
        rows = "".join(
            f'<tr><td><span class="st st-{s["state"]}-t">{_STATE[s["state"]][0]} {_STATE[s["state"]][1]}</span></td>'
            f'<td><strong>{_e(s["label"])}: {_e(s["value"])}</strong> '
            f'{chip(s.get("num"), s.get("before"), "up", "num") if isinstance(s.get("num"), (int, float)) else ""}'
            f'<div class="muted">{_e(s["reference"])}'
            f'{"" if s["state"] in ("ok", "unknown") else ". " + _e(s["tip"])}</div></td></tr>' for s in g["signals"])
        strip = f'<div class="strip" style="padding:0 0 10px">{"".join(tiles)}</div>' if tiles else ""
        if tri:
            legs = "".join(
                f'<tr><td><strong>{_e(x["leg"])}</strong></td>'
                f'<td><strong>{_e(clock(x["est"]))}</strong><div class="muted">{_e(x["pace_est"])}'
                f'{"" if x["known"] else " · no data, last time kept"}</div></td>'
                f'<td>{_e(clock(x["last"]))}<div class="muted">{_e(x["pace_last"])}</div></td>'
                f'<td>{chip(x["est"], x["last"], "down", "time") if x["known"] and x["leg"] != "Transitions" else ""}</td>'
                f'<td class="muted">{_e(x["basis"])}</td></tr>' for x in tri["legs"])
            strip += ('<div class="ch" style="margin-bottom:10px"><table class="sg tri"><tr class="muted"><td></td><td>Today</td>'
                      f'<td>Last time</td><td></td><td>Based on</td></tr>{legs}</table></div>')
        out.append(head + strip + f'<div class="ch"><table class="sg">{rows}</table></div>')
    out.append(thresholds_card(ins))
    if private:
        out.append(coach_card(ins))
    if not any(out):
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


TREND_JS = r"""<script>
(function(){
  var D=JSON.parse(document.getElementById("trend-data").textContent);
  var BLUE="#3987e5", ORANGE="#d95926", W=420, H=150, L=40, T=8, B=18;
  var first=Object.keys(D.days).sort()[0]||D.today;
  var DAYS={"1M":31,"3M":92,"6M":183,"1Y":366,"5Y":1830,"All":Math.max(1830,Math.round((Date.parse(D.today)-Date.parse(first))/864e5)+1)}, M=["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
  var range="6M"; try{var r=localStorage.getItem("trend_range"); if(DAYS[r])range=r;}catch(e){}
  function add(s,n){var d=new Date(s+"T00:00:00Z"); d.setUTCDate(d.getUTCDate()+n); return d.toISOString().slice(0,10);}
  function monday(s){var d=new Date(s+"T00:00:00Z"); d.setUTCDate(d.getUTCDate()-(d.getUTCDay()+6)%7); return d.toISOString().slice(0,10);}
  function unit(){return range==="1M"?"day":range==="5Y"||range==="All"?"month":"week";}
  function bucket(s,u){return u==="day"?s:u==="week"?monday(s):s.slice(0,7)+"-01";}
  function label(s,u){var p=s.split("-"); return u==="month"?M[+p[1]-1]+" "+p[0].slice(2):(+p[2])+" "+M[+p[1]-1]+(range==="1Y"||range==="5Y"||range==="All"?" "+p[0].slice(2):"");}
  function clock(x){x=Math.round(x); var h=Math.floor(x/3600), m=Math.floor(x%3600/60), s=x%60, z=function(n){return (n<10?"0":"")+n;}; return h?h+":"+z(m)+":"+z(s):m+":"+z(s);}
  function esc(t){return String(t).replace(/[&<>"]/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;"}[c];});}
  function ticks(lo,hi,integer){             // 3-4 round numbers covering lo..hi
    var span=Math.max(hi-lo,integer?1:1e-6), raw=span/3, mag=Math.pow(10,Math.floor(Math.log10(raw))), st=mag;
    [1,2,2.5,5,10].some(function(f){st=f*mag; return st>=raw;});
    if(integer) st=Math.max(1,Math.round(st));
    var a=Math.floor(lo/st)*st, out=[]; for(var v=a; v<=hi+st*0.001; v+=st) out.push(+v.toFixed(6));
    if(out[out.length-1]<hi) out.push(+(out[out.length-1]+st).toFixed(6));
    return out;
  }
  function num(v,dec){return dec===undefined?(Math.abs(v)<10?(+v.toFixed(2)).toString():(+v.toFixed(1)).toString()):v.toFixed(dec);}
  function card(title,note,body){return '<div class="ch"><h3>'+esc(title)+'</h3><div class="note">'+esc(note||"")+'</div>'+body+'</div>';}
  function table(rows){return '<details><summary>Table</summary><table>'+rows.slice().reverse().map(function(r){return "<tr>"+r.map(function(c){return "<td>"+esc(c)+"</td>";}).join("")+"</tr>";}).join("")+'</table></details>';}
  function axis(tk,y,fmt){return tk.map(function(v){return '<line x1="'+L+'" x2="'+W+'" y1="'+y(v).toFixed(1)+'" y2="'+y(v).toFixed(1)+'" stroke="#18293c"/><text x="'+(L-5)+'" y="'+(y(v)+4).toFixed(1)+'" text-anchor="end">'+esc(fmt(v))+'</text>';}).join("");}

  function bars(c,from,today){
    var u=unit(), b={}, k=bucket(from,u), keys=[];
    while(k<=today){keys.push(k); b[k]=0; k=u==="day"?add(k,1):u==="week"?add(k,7):add(k.slice(0,7)+"-01",32).slice(0,7)+"-01";}
    Object.keys(D.days).forEach(function(d){
      if(d<from||d>today) return; var v=(D.days[d][c.key]||0)*(c.scale||1), kk=bucket(d,u); if(!(kk in b)) return;
      b[kk]=c.agg==="max"?Math.max(b[kk],v):b[kk]+v;
    });
    var vals=keys.map(function(x){return b[x];}), top=Math.max.apply(null,vals);
    var title=c.title+" ("+c.unit+(c.agg==="max"?", longest each "+u:" per "+u)+")";
    if(!top) return card(title,c.note,'<p class="empty-note">Nothing recorded in this period.</p>');
    var tk=ticks(0,top,c.integer), hi=tk[tk.length-1], y=function(v){return T+(1-v/hi)*(H-T-B);};
    var step=(W-L)/keys.length, svg=['<svg viewBox="0 0 '+W+' '+H+'" role="img" aria-label="'+esc(title)+'">',axis(tk,y,function(v){return num(v,c.integer?0:undefined);})];
    keys.forEach(function(x,i){
      var v=vals[i], h=(H-T-B)*v/hi, x0=L+i*step+(step>4?1:0), bw=Math.max(step-(step>4?2:0.5),0.6), r=Math.min(4,bw/2,h);
      if(h>0) svg.push('<path d="M'+x0.toFixed(1)+' '+(H-B)+' v'+(-(h-r)).toFixed(1)+' q0 '+(-r).toFixed(1)+' '+r.toFixed(1)+' '+(-r).toFixed(1)+' h'+(bw-2*r).toFixed(1)+' q'+r.toFixed(1)+' 0 '+r.toFixed(1)+' '+r.toFixed(1)+' v'+(h-r).toFixed(1)+' z" fill="'+BLUE+'"/>');
      svg.push('<rect class="tip-hit" x="'+(L+i*step).toFixed(1)+'" y="0" width="'+step.toFixed(2)+'" height="'+H+'" data-tip="'+esc((u==="week"?"Week of ":"")+label(x,u)+": "+num(v,c.integer?0:c.dec)+" "+c.unit)+'"/>');
    });
    svg.push('<text x="'+L+'" y="'+(H-3)+'">'+esc(label(keys[0],u))+'</text><text x="'+W+'" y="'+(H-3)+'" text-anchor="end">'+esc(label(keys[keys.length-1],u))+'</text></svg>');
    return card(title,c.note,svg.join("")+table(keys.map(function(x,i){return [label(x,u),num(vals[i],c.integer?0:c.dec)];})));
  }

  function lines(c,from,today){
    var series=c.series.map(function(s){
      var pts=s.pts.filter(function(p){return p[0]>=from&&p[0]<=today&&p[1]!==null&&p[1]!==undefined;});
      if(c.thin&&pts.length>140){var wk={}; pts.forEach(function(p){wk[monday(p[0])]=p;}); pts=Object.keys(wk).sort().map(function(k){return wk[k];});}
      return {name:s.name,colour:s.colour,pts:pts};
    });
    var all=[].concat.apply([],series.map(function(s){return s.pts;}));
    if(all.length<2) return card(c.title,c.note,'<p class="empty-note">Not enough data in this period.</p>');
    var vs=all.map(function(p){return p[1];}), lo=Math.min.apply(null,vs), hi=Math.max.apply(null,vs);
    if(hi-lo<1e-9){var pad=Math.max(Math.abs(hi)*0.02,1); lo-=pad; hi+=pad;}
    var tk=ticks(lo,hi,false); lo=tk[0]; hi=tk[tk.length-1];
    var t0=Date.parse(from), span=Math.max(Date.parse(today)-t0,864e5);
    var x=function(d){return L+(Date.parse(d)-t0)/span*(W-L-6);}, y=function(v){return T+(hi-v)/(hi-lo||1)*(H-T-B);};
    var fmt=c.time?clock:function(v){return num(v);}, svg=['<svg viewBox="0 0 '+W+' '+H+'" role="img" aria-label="'+esc(c.title)+'">',axis(tk,y,fmt)];
    series.forEach(function(s){
      if(!s.pts.length) return;
      svg.push('<path d="'+s.pts.map(function(p,i){return (i?"L":"M")+x(p[0]).toFixed(1)+" "+y(p[1]).toFixed(1);}).join(" ")+'" fill="none" stroke="'+s.colour+'" stroke-width="2" stroke-linejoin="round"/>');
      var l=s.pts[s.pts.length-1]; svg.push('<circle cx="'+x(l[0]).toFixed(1)+'" cy="'+y(l[1]).toFixed(1)+'" r="4" fill="'+s.colour+'" stroke="#0d1820" stroke-width="2"/>');
    });
    var dates=Object.keys(all.reduce(function(o,p){o[p[0]]=1;return o;},{})).sort(), val={};
    series.forEach(function(s){val[s.name]={}; s.pts.forEach(function(p){val[s.name][p[0]]=p[1];});});
    var xs=dates.map(x);
    dates.forEach(function(d,i){
      var a=i?(xs[i-1]+xs[i])/2:L, b2=i<dates.length-1?(xs[i]+xs[i+1])/2:W;
      var tip=label(d,"day")+" · "+series.filter(function(s){return d in val[s.name];}).map(function(s){return s.name+" "+fmt(val[s.name][d]);}).join(" · ");
      svg.push('<rect class="tip-hit" x="'+a.toFixed(1)+'" y="0" width="'+Math.max(b2-a,0.5).toFixed(2)+'" height="'+H+'" data-tip="'+esc(tip)+'"/>');
    });
    svg.push('<text x="'+L+'" y="'+(H-3)+'">'+esc(label(from,"day"))+'</text><text x="'+W+'" y="'+(H-3)+'" text-anchor="end">'+esc(label(today,"day"))+'</text></svg>');
    var legend=series.length>1?'<div class="lg">'+series.map(function(s){return '<span><i style="background:'+s.colour+'"></i>'+esc(s.name)+'</span>';}).join("")+'</div>':"";
    return card(c.title,c.note,legend+svg.join("")+table(dates.map(function(d){return [label(d,"day")].concat(series.map(function(s){return d in val[s.name]?fmt(val[s.name][d]):"–";}));})));
  }

  function eff(){var u=unit()==="month"?"month":"week", g={};
    Object.keys(D.days).forEach(function(d){var e=D.days[d].e; if(!e) return; var k=bucket(d,u); g[k]=g[k]||[0,0]; g[k][0]+=e[0]; g[k][1]+=e[1];});
    return Object.keys(g).sort().map(function(k){return [k,+(g[k][0]/g[k][1]).toFixed(3)];});}
  function vo2(){return Object.keys(D.days).sort().filter(function(d){return D.days[d].v;}).map(function(d){return [d,D.days[d].v];});}

  function draw(){
    var today=D.today, from=add(today,-DAYS[range]+1), out=[];
    out.push(lines({title:"Fitness and fatigue",note:"Training stress: 42-day (fitness) and 7-day (fatigue) averages",thin:true,series:[
      {name:"fitness",colour:BLUE,pts:D.fitness.map(function(p){return [p[0],p[1]];})},{name:"fatigue",colour:ORANGE,pts:D.fitness.map(function(p){return [p[0],p[2]];})}]},from,today));
    out.push(bars({title:"Running",key:"r",unit:"km",dec:1},from,today));
    out.push(bars({title:"Longest run",key:"l",unit:"km",agg:"max",dec:1},from,today));
    out.push(bars({title:"Cycling",key:"b",unit:"h",scale:1/60,dec:1},from,today));
    out.push(bars({title:"Swimming",key:"s",unit:"m",dec:0},from,today));
    out.push(bars({title:"Strength sessions",key:"t",unit:"sessions",integer:true},from,today));
    out.push(lines({title:"Aerobic efficiency",note:"Metres per heartbeat on easy runs, averaged per "+(unit()==="month"?"month":"week")+": up is good",series:[{name:"m/beat",colour:BLUE,pts:eff()}]},from,today));
    out.push(lines({title:"VO2 max (running)",note:"Garmin's estimate",series:[{name:"VO2 max",colour:BLUE,pts:vo2()}]},from,today));
    out.push(lines({title:"Predicted half marathon",note:"Garmin's estimate: down is faster",time:true,thin:true,series:[{name:"time",colour:BLUE,pts:D.pred}]},from,today));
    document.getElementById("trend-charts").innerHTML=out.join("");
    document.querySelectorAll(".rng button").forEach(function(b){b.classList.toggle("on",b.dataset.r===range); b.setAttribute("aria-pressed",b.dataset.r===range);});
  }
  document.querySelectorAll(".rng button").forEach(function(b){b.addEventListener("click",function(){range=b.dataset.r; try{localStorage.setItem("trend_range",range);}catch(e){} draw();});});
  draw();
})();
</script>"""


def trends_tab(ins: dict, private: bool = True) -> str:
    import json
    cutoff = ""
    data = {
        "today": ins["today"],
        "days": {d: r for d, r in (ins.get("days") or {}).items() if d >= cutoff},
        "fitness": [list(p) for p in ins["fitness"] if p[0] >= cutoff],
        "pred": [[d, v] for d, v in ins["predicted_hm"]],
    }
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    buttons = "".join(f'<button type="button" data-r="{r}">{r}</button>' for r in ("1M", "3M", "6M", "1Y", "5Y", "All"))
    rows = "".join(f'<tr><td>{_e(x["label"])}</td><td><strong>{_e(x["value"])}</strong></td>'
                   f'<td class="muted">{_day(x["date"]) if len(x.get("date") or "") == 10 else ""}</td></tr>'
                   for x in ins.get("records", []) + ins["bests"])
    return (f'<div class="trend-h"><h2 class="sh">Trends</h2><div class="rng" role="group" aria-label="Period">{buttons}</div></div>'
            f'<div class="ig" id="trend-charts"></div>'
            f'<script type="application/json" id="trend-data">{blob}</script>{TREND_JS}'
            f'<h2 class="sh">Bests <span class="sh-note">Garmin records: all time; the rest: last 9 months</span></h2>'
            f'<div class="ch"><table class="sg">{rows}</table></div>')
