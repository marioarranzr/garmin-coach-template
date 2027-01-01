# Design Brief — Garmin Coach Dashboard

## Direction

Open on Today. Show the next workout, duration or distance, and any other
sessions before the weekly overview. Keep the update time visible on phones.
Use the inline Alpine illustration with a dark overlay behind the type.
The illustration, sport icons, styles and interactions in `coach/ui/` are
embedded once per HTML export.

The day picker sits beside the session at 940px and above. On smaller screens
it becomes a seven-day strip above the workout so it stays put as days change.
At each screen width, the tile aligns sport, title, targets and details
using the tallest version of each row that week. Required sessions share the
tile. Optional sessions, notes and expanded instructions appear below it.
Extra activities appear beneath the day's planned icons with a plus sign.
The plan shows a green check for each completed session, an orange half-circle
for a partial match and an orange dash for a past required session with no match.
Pending workouts stay neutral. Selecting another day hides the
morning metrics. At midnight the picker returns to the current date. A stale
snapshot keeps its warning until the page is refreshed.

Week holds race, phase, pace and volume context. Detailed metrics and weekly
changes expand on demand.

## Colour tokens

```css
/* backgrounds — three layers */
--bg:     #0d1218   /* page background */
--s1:     #171d24   /* card surface */
--s2:     #222c36   /* elevated / hover surface */
--border: #2b343e   /* dividers and card borders */

/* text */
--fg:     #f6f7f5   /* primary text */
--muted:  #a6b0b8   /* secondary labels, metadata */
--dim:    #8e9aa6   /* disabled, empty states */

/* interactive */
--accent: #ff9162   /* tabs, links, today highlight */

/* sport colours (used consistently everywhere) */
--run:    #81dfba   /* running — green */
--bike:   #ff9162   /* cycling — amber */
--swim:   #81ceff   /* swimming — sky blue */
--str:    #bfabff   /* strength — violet */

/* status */
--warn:   #f0a030   /* race countdown, warnings */
--ok:     #81dfba   /* done, success (same as --run) */
```

## Typography

System font stack: `-apple-system, "SF Pro Text", "Segoe UI", system-ui, sans-serif`

| Role | Size | Weight | Other |
|------|------|--------|-------|
| Workout | 32–50px | 670 | balanced line breaks |
| Section heading | .71rem | 600 | uppercase, `letter-spacing: .08em` |
| Stat big number | 1.65rem | 700 | `letter-spacing: -.03em`, tabular-nums |
| Card label | .67rem | 600 | uppercase, `letter-spacing: .07em` |
| Body / card text | .82rem | 400 | `line-height: 1.55` |
| Meta / dates | .72–.75rem | 400 | `color: var(--muted)`, tabular-nums |
| Pre / descriptions | .72rem | 400 | `font-family: inherit` |

`font-variant-numeric: tabular-nums` on all numeric columns and stat numbers.

## Component inventory

### Stat card
- Thin border on `--s1` background, `--r-m` radius.
- Label (uppercase `--muted`) → big number → subtitle.
- Minimal: no shadow, no gradient.

### Progress bar
- Track: `--s2`, 5px height, pill radius.
- Fill: sport colour, animated width transition.
- Labels above: left (done) / right (target), `--muted`.

### Day card (Upcoming / Decisions)
- Same `--s1` + `--border` base.
- `border-color: --accent` for today.
- `opacity: .7` for past days.
- `<details>` expando for workout description.

### History chart
- Inline SVG, `viewBox="0 0 800 120"`.
- Bars filled `--run` at 45% opacity; current week at 85%.
- Current week outlined with `--accent` stroke box.
- Labels: week start date (`--muted`, 9px).

### Sport dot
- 7px circle, inline, `margin-right: 6px`.
- Colour matches the sport token.

### Filter pills (Training tab)
- Pill shape, `--s1` / `--border` default.
- Active state: `--s2` background + sport border + sport text colour.

### Tab bar
- Horizontal scroll on narrow screens (hidden scrollbar).
- Active tab uses the accent colour with a tinted background.
- Inactive: `--muted` text, no background.

## Spacing

- Page gutter: `max(16px, safe-area-inset)` on both sides.
- Section heading margin-top: 24px.
- Card gap: 10px.
- Inner card padding: 12–15px.

## Layout

- Max-width: 1120px, centred.
- Stat grid: `repeat(auto-fill, minmax(175px, 1fr))` — 4 cards across on desktop.
- Week grid: `repeat(auto-fill, minmax(194px, 1fr))` — 4–5 cards across.
- Decision list: single column.
- Activity table: scrollable on narrow screens.

## Single-theme

Local and published dashboards share the same dark theme.
