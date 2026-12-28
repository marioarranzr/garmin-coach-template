"""Strength sessions for runners and triathletes, for a small home gym.

Built like a running app's sessions: a dynamic warm-up, then blocks of 2-3
exercises done as a circuit for 2-3 rounds, with a rest after each round. Two
kinds:
  strength       lower-body strength and power (squats, single-leg work, hip
                 thrusts, calves, jumps) plus a core finisher, ~45'
  strength_core  lighter: core, upper body and shoulders for swimming, a bit of
                 single-leg work, ~30'

They follow the phase: strength in base, power (jumps, faster reps) in build,
lighter in the race-specific weeks and taper, none in race week (just core).
Loads come from `strength.loads` in config.yaml and grow 2 kg a week within each
4-week block; the bar never goes above the weight you have (`strength.max_bar_kg`).

On the watch each exercise is a step from Garmin's exercise catalogue (its name,
reps and weight on screen; the watch counts the reps); rests are timed.
"""
from __future__ import annotations

import re as _re

from .planner import Phase, Session

_loads: dict = {}
_no_impact = [False]          # sore tendon (athlete.easy_runs_only): no jumps, calf raises without weight
DEFAULT_LOADS = {"front_squat": 30, "hip_thrust": 30, "dumbbell": 10, "row": 20, "seated_calf": 20, "max_bar_kg": 48}


def set_loads(cfg: dict) -> None:
    _loads.clear()
    _loads.update(DEFAULT_LOADS | ((cfg.get("strength") or {}).get("loads") or {}))
    _no_impact[0] = bool((cfg.get("athlete") or {}).get("easy_runs_only"))
    _language[0] = str((cfg.get("strength") or {}).get("language") or "en").lower()[:2]
    if (cfg.get("strength") or {}).get("max_bar_kg"):
        _loads["max_bar_kg"] = cfg["strength"]["max_bar_kg"]


def _load(key: str, wk: int) -> float:
    """Your load for this lift, +2 kg in week 3 of the 4-week block (plates go
    on in pairs, so whole kilos are always loadable)."""
    base = float((_loads or DEFAULT_LOADS).get(key, DEFAULT_LOADS.get(key, 10)))
    if key == "dumbbell":
        return base
    if key == "seated_calf":                        # soleus: big and slow, it takes weekly steps; back to the base in week 4
        return min(round(base) + (0, 2, 4, 0)[wk % 4], float((_loads or DEFAULT_LOADS).get("max_bar_kg", 48)))
    step = 1 if wk % 4 == 2 else 0                  # +2 kg only in week 3; the other weeks stay at base
    return min(round(base) + 2 * step, float((_loads or DEFAULT_LOADS).get("max_bar_kg", 48)))


# Garmin's own exercise catalogue (category, exercise), so the watch shows the exercise
# name, counts the reps and shows the weight instead of a plain "Go" step. Checked
# against garminconnect.exercises; exercises it doesn't have show their category.
GARMIN_EXERCISE = {
    "Walking lunge": ("LUNGE", "WALKING_LUNGE"),
    "Bear crawl": ("PLANK", "BEAR_CRAWL"),
    "Leg swings": ("WARM_UP", "FORWARD_AND_BACKWARD_LEG_SWINGS"),
    "Press-up walk-out": ("WARM_UP", "WALKOUT_FROM_PUSH_UP_POSITION"),
    "Front squat": ("SQUAT", "BARBELL_FRONT_SQUAT"),
    "Step-up onto box (50 cm)": ("SQUAT", "DUMBBELL_STEP_UP"),
    "Single-leg RDL with knee drive": ("DEADLIFT", "SINGLE_LEG_ROMANIAN_DEADLIFT_WITH_DUMBBELL"),
    "Single-leg RDL": ("DEADLIFT", "SINGLE_LEG_ROMANIAN_DEADLIFT_WITH_DUMBBELL"),
    "Raised-leg hip thrust": ("HIP_RAISE", "WEIGHTED_SINGLE_LEG_HIP_RAISE"),
    "Bulgarian split squat (rear foot on box)": ("LUNGE", "DUMBBELL_BULGARIAN_SPLIT_SQUAT"),
    "Single-leg calf raise": ("CALF_RAISE", "SINGLE_LEG_STANDING_DUMBBELL_CALF_RAISE"),
    "Lateral step-up onto box": ("SQUAT", "LATERAL_DUMBBELL_STEP_UP"),
    "Box drop and stick": ("PLYO", "DEPTH_JUMP"),
    "Press-up, feet on the box": ("PUSH_UP", "DECLINE_PUSH_UP"),
    "Plank, feet on the box": ("PLANK", "ELEVATED_FEET_PLANK"),
    "Lateral walk": ("HIP_STABILITY", "LATERAL_WALKS_WITH_BAND_AT_ANKLES"),
    "Hanging leg raise": ("LEG_RAISE", "HANGING_LEG_RAISE"),
    "Side plank": ("PLANK", "SIDE_PLANK"),
    "Box jump (50 cm), step down": ("PLYO", "BOX_JUMP"),
    "Broad jump": ("PLYO", "BODY_WEIGHT_JUMP_SQUAT"),    # Garmin has no broad jump: the nearest jump keeps a name on the watch
    "Lateral bound": ("PLYO", "LATERAL_LEAP_AND_HOP"),
    "Split squat jump": ("PLYO", "DUMBBELL_SPLIT_JUMP"),
    "Pogo hop": ("PLYO", "PLYO"),
    "Pull-up": ("PULL_UP", "PULL_UP"),
    "Hurdle hops": ("PLYO", "PLYO"),
    "Bent-over barbell row": ("ROW", "BENT_OVER_ROW_WITH_BARBELL"),
    "Press-up": ("PUSH_UP", "PUSH_UP"),
    "Single-arm snatch": ("OLYMPIC_LIFT", "SINGLE_ARM_DUMBBELL_SNATCH"),
    "Prone Y raise": ("SHOULDER_STABILITY", "FLOOR_Y_RAISE"),
    "Prone T raise": ("SHOULDER_STABILITY", "FLOOR_T_RAISE"),
    "Prone W raise": ("SHOULDER_STABILITY", "INCLINE_W_RAISE"),     # no floor W in Garmin's list
    "Dead bug": ("HIP_STABILITY", "DEAD_BUG"),
    "Seated calf raise": ("CALF_RAISE", "WEIGHTED_SEATED_CALF_RAISE"),
    "Bent-knee calf raise": ("CALF_RAISE", "SINGLE_LEG_BENT_KNEE_CALF_RAISE"),
    "Single-leg calf raise, flat floor": ("CALF_RAISE", "SINGLE_LEG_STANDING_CALF_RAISE"),
    "Standing side bend": ("CORE", "WEIGHTED_SIDE_BEND"),
    "Glute bridge march": ("HIP_RAISE", "MARCHING_HIP_RAISE"),
    "Superman hold": ("HYPEREXTENSION", "SUPERMAN_FROM_FLOOR"),
    # variety: swapped in for the usual ones in rotation (see _pick)
    "Goblet squat": ("SQUAT", "GOBLET_SQUAT"),
    "Reverse lunge": ("LUNGE", "DUMBBELL_REVERSE_LUNGE"),
    "Curtsy lunge": ("LUNGE", "CURTSY_LUNGE"),
    "Romanian deadlift": ("DEADLIFT", "ROMANIAN_DEADLIFT"),
    "Hip thrust, shoulders on the box": ("HIP_RAISE", "BARBELL_HIP_THRUST_WITH_BENCH"),
    "Bicycle crunch": ("CRUNCH", "BICYCLE_CRUNCH"),
    "V-up": ("SIT_UP", "V_UP"),
    "Russian twist": ("CORE", "RUSSIAN_TWIST"),
    "Mountain climber": ("PLANK", "MOUNTAIN_CLIMBER"),
    "Chin-up": ("PULL_UP", "CHIN_UP"),
    "Single-arm dumbbell row": ("ROW", "DUMBBELL_ROW"),
    "Diamond press-up": ("PUSH_UP", "DIAMOND_PUSH_UP"),
    "Arnold press": ("SHOULDER_PRESS", "ARNOLD_PRESS"),
}


# How to do each one, in a line: the watch shows it as the step's note (it already shows
# the exercise name, reps and weight), and the Todoist plan lists them under the session.
# Kept under 100 characters, Garmin's limit for a step note.
HOW = {
    "Walking lunge": "Long step forward, back knee almost to the floor, push up and step through to the next lunge.",
    "Bear crawl": "On hands and toes, knees just off the floor, back flat; crawl forward with opposite hand and foot.",
    "Leg swings": "Hold a wall, swing one straight leg forward and back, relaxed and gradually higher.",
    "Press-up walk-out": "From standing, hands to the floor, walk them out to a press-up, one press-up, walk back, stand.",
    "Front squat": "Bar on the front of the shoulders, elbows high; sit down between your heels, chest up, drive up.",
    "Step-up onto box (50 cm)": "Whole foot on the box, push through that heel to stand tall on it; step down slowly.",
    "Single-leg RDL with knee drive": "Hinge on one leg, back flat, dumbbell to mid-shin; stand up and drive the other knee high.",
    "Single-leg RDL": "On one leg, hinge at the hips with a flat back, dumbbell to mid-shin, squeeze the glute to stand.",
    "Raised-leg hip thrust": "Shoulders on the box, one foot down, other leg up; drive hips up until flat, squeeze, lower.",
    "Bulgarian split squat (rear foot on box)": "Rear foot on the box, front foot far ahead; drop the back knee straight down, push up.",
    "Lateral step-up onto box": "Stand side-on, whole foot on the box; drive through that heel to stand tall, lower slowly.",
    "Box drop and stick": "Step off the box (don't jump), land on both feet in a soft half squat and hold 2 seconds.",
    "Press-up, feet on the box": "Feet on the box, hands under the shoulders, body straight; chest to just above the floor, push up.",
    "Plank, feet on the box": "Forearms on the floor, feet on the box, body in one line; hold, hips don't sag.",
    "Single-leg calf raise": "On one foot on a step edge, heel low; rise as high as you can, 1\" pause, lower slowly.",
    "Lateral walk": "Band around the ankles, half squat, toes forward; side steps without letting the feet touch.",
    "Hanging leg raise": "Hang from the bar, no swinging; lift knees (or straight legs) to hip height, lower slowly.",
    "Side plank": "On one forearm, elbow under the shoulder, body straight from head to feet, hips high.",
    "Box jump (50 cm), step down": "Quick dip and arm swing, jump onto the box, land softly in a half squat; step back down.",
    "Broad jump": "Bend knees, swing arms back; explode forward as far as possible, land softly in a squat.",
    "Lateral bound": "Push off one foot sideways; land softly on the other foot, absorb the landing, then bound back.",
    "Split squat jump": "Start in a lunge, explode straight up, switch feet in the air; land in opposite lunge softly.",
    "Pogo hop": "Ankles stiff, calves only; quick, springy two-footed hops on the spot — ground contact under 0.2 s.",
    "Pull-up": "Full hang, shoulders packed; pull until chin clears the bar, lower slowly to a dead hang.",
    "Hurdle hops": "Hurdle hops: two-footed hops over a low object, quick and springy off the ground.",
    "Bent-over barbell row": "Hinge to ~45°, flat back; pull the bar to your lower ribs, squeeze shoulder blades, lower slowly.",
    "Press-up": "Hands under the shoulders, body straight; chest to just above the floor, push back up.",
    "Single-arm snatch": "Dumbbell between your feet, squat down; jump it up in one move to straight arm overhead.",
    "Prone Y raise": "Face down, forehead on a towel; arms overhead in a Y, thumbs up; lift them, squeeze, lower.",
    "Prone T raise": "Face down, forehead on a towel; arms out to the sides in a T, thumbs up; lift, squeeze, lower.",
    "Prone W raise": "Face down, forehead on a towel; elbows bent, hands by your shoulders (W); lift, squeeze, lower.",
    "Dead bug": "On your back, arms up, knees at 90°; lower opposite arm and leg, lower back stays on the floor.",
    "Seated calf raise": "Sit on the box, feet flat, bar on your knees over a towel; 3\" up, 3\" down, heels to the floor.",
    "Bent-knee calf raise": "On one foot, hand on the wall, knee bent and still; heel up, 3\" down to the floor.",
    "Single-leg calf raise, flat floor": "On one foot on the floor, knee straight; rise high, 1\" pause, 3\" down to the floor.",
    "Standing side bend": "Dumbbell in one hand, stand tall; bend sideways toward it, come back up using the other side.",
    "Glute bridge march": "Hips up in a bridge; lift one knee, then the other, without letting the hips drop or twist.",
    "Superman hold": "Face down, arms forward; lift arms, chest and legs a few cm off the floor and hold.",
    "Goblet squat": "Dumbbell held at the chest, elbows in; sit down between your heels, chest up, stand.",
    "Reverse lunge": "Dumbbell in one hand; step back, back knee just above the floor, push through the front heel.",
    "Curtsy lunge": "Step one leg behind and across the other, knee down; push back to standing, hips square.",
    "Romanian deadlift": "Bar at the thighs, soft knees; push the hips back, bar down the legs, flat back, stand tall.",
    "Hip thrust, shoulders on the box": "Shoulders on the box, bar on the hips; drive the hips up until flat, squeeze, lower.",
    "Bicycle crunch": "On your back, hands by your head; elbow to the opposite knee, legs pedalling, slow.",
    "V-up": "On your back; lift straight legs and arms together to touch your toes, lower under control.",
    "Russian twist": "Sit leaning back, feet off the floor if you can; turn the shoulders side to side with the dumbbell.",
    "Mountain climber": "High plank, back flat; drive the knees to the chest one after the other, quick and light.",
    "Chin-up": "Palms facing you, full hang; pull until your chin clears the bar, lower slowly.",
    "Single-arm dumbbell row": "Hand and knee on the box, flat back; pull the dumbbell to your hip, lower slowly.",
    "Diamond press-up": "Hands together under the chest, thumbs and fingers making a diamond; chest to hands, push up.",
    "Arnold press": "Dumbbell at the chest, palms in; rotate the palms out as you press overhead, reverse down.",
}


# The same cues in Spanish, short enough to fit the watch without scrolling (about 45
# characters). Used when `strength.language: es` in config.yaml.
HOW_ES = {
    "Walking lunge": "Paso largo, rodilla casi al suelo, alterna",
    "Bear crawl": "Manos y pies, rodillas arriba, espalda plana",
    "Leg swings": "Una pierna recta adelante y atrás, suave",
    "Press-up walk-out": "Manos al suelo, camina a flexión, vuelve",
    "Front squat": "Barra al pecho, codos altos, baja recto",
    "Lateral step-up onto box": "De lado al cajón, sube, baja lento",
    "Box drop and stick": "Baja del cajón, cae suave y aguanta 2 s",
    "Press-up, feet on the box": "Pies en el cajón, cuerpo recto, flexión",
    "Plank, feet on the box": "Antebrazos al suelo, pies en el cajón, recto",
    "Step-up onto box (50 cm)": "Pie entero en el cajón, sube, baja lento",
    "Single-leg RDL with knee drive": "Bisagra a una pierna, sube y rodilla arriba",
    "Single-leg RDL": "Bisagra a una pierna, espalda plana, sube",
    "Raised-leg hip thrust": "Hombros en el cajón, sube cadera, aprieta",
    "Bulgarian split squat (rear foot on box)": "Pie atrás en el cajón, baja recto, sube",
    "Single-leg calf raise": "Un pie en el borde, sube alto, baja lento",
    "Lateral walk": "Goma en los tobillos, pasos laterales",
    "Hanging leg raise": "Colgado, sin balanceo, rodillas a la cadera",
    "Side plank": "Antebrazo bajo el hombro, cuerpo recto",
    "Box jump (50 cm), step down": "Salta al cajón, aterriza suave, baja andando",
    "Broad jump": "Salto largo, aterriza suave en sentadilla",
    "Lateral bound": "Salta de lado de un pie al otro, amortigua",
    "Split squat jump": "Zancada, salta y cambia de pierna en el aire",
    "Pogo hop": "Saltitos rápidos solo con tobillos",
    "Pull-up": "Cuelga, sube la barbilla sobre la barra",
    "Hurdle hops": "Saltos a pies juntos sobre un obstáculo bajo",
    "Bent-over barbell row": "Torso a 45°, tira de la barra a las costillas",
    "Press-up": "Cuerpo recto, pecho casi al suelo, empuja",
    "Single-arm snatch": "Mancuerna del suelo a brazo estirado arriba",
    "Prone Y raise": "Boca abajo, brazos en Y, sube y aprieta",
    "Prone T raise": "Boca abajo, brazos en T, sube y aprieta",
    "Prone W raise": "Boca abajo, codos doblados (W), sube y aprieta",
    "Dead bug": "Boca arriba, baja brazo y pierna contrarios",
    "Seated calf raise": "Sentado, barra en rodillas, 3\" sube, 3\" baja",
    "Bent-knee calf raise": "Un pie, rodilla doblada, sube talón, baja en 3\"",
    "Single-leg calf raise, flat floor": "Un pie en el suelo, sube alto, baja en 3\"",
    "Standing side bend": "Mancuerna en una mano, inclínate de lado",
    "Glute bridge march": "Puente de glúteo, sube una rodilla y la otra",
    "Superman hold": "Boca abajo, sube brazos y piernas y aguanta",
    "Goblet squat": "Mancuerna al pecho, baja recto, sube",
    "Reverse lunge": "Paso atrás, rodilla casi al suelo, sube",
    "Curtsy lunge": "Pierna detrás y cruzada, rodilla abajo, sube",
    "Romanian deadlift": "Barra en muslos, cadera atrás, espalda plana",
    "Hip thrust, shoulders on the box": "Hombros en el cajón, barra en la cadera, sube",
    "Bicycle crunch": "Codo a la rodilla contraria, piernas pedaleando",
    "V-up": "Sube piernas y brazos a la vez, toca los pies",
    "Russian twist": "Sentado inclinado, gira hombros de lado a lado",
    "Mountain climber": "Plancha alta, rodillas al pecho, rápido y ligero",
    "Chin-up": "Palmas hacia ti, sube la barbilla sobre la barra",
    "Single-arm dumbbell row": "Mano y rodilla en el cajón, tira a la cadera",
    "Diamond press-up": "Manos juntas en diamante, flexión cerrada",
    "Arnold press": "Mancuerna al pecho, gira las palmas al subir",
}
# Warm-up moves are timed steps (30" each) that still carry the Garmin exercise, so the watch
# shows which move to do (a step without one shows just "Go").
WARMUP_MOVES = {"Walking lunge", "Bear crawl", "Leg swings", "Press-up walk-out"}
_language = ["en"]

# Wording of the written description when `strength.language: es`. Exercise names and
# workout titles stay in English (the names identify the exercise; the coach reads titles).
TIP_ES = {
    "Heavier, fewer reps, explosive up and controlled down; jumps fast off the ground.":
        "Más peso y menos repeticiones: sube explosivo, baja controlado; saltos rápidos, con poco contacto con el suelo.",
    "Smooth reps with 2-3 left in the tank; the last rep should still look good.":
        "Repeticiones fluidas, con 2-3 en reserva; la última debe salir con buena técnica.",
    "Controlled reps; shoulders down and back on the rows and Y-T-W (good for swimming).":
        "Repeticiones controladas; hombros atrás y abajo en el remo y en Y-T-W (bueno para nadar).",
}
_PHRASES_ES = (
    ("each leg, left then right", "cada pierna, primero izquierda y luego derecha"),
    ("each side, left then right", "cada lado, primero izquierdo y luego derecho"),
    ("each hand, left then right", "cada mano, primero izquierda y luego derecha"),
    ("alternating hands (switch at the floor)", "alternando manos (cambia en el suelo)"),
    ("one side, then", "un lado, luego"), (" the other", " el otro"),
    ("alternating sides", "alternando lados"), ("alternating legs", "alternando piernas"),
    (" one way, ", " a un lado, "), (" back", " de vuelta"), (" steps:", " pasos:"), (" reps", " repeticiones"),
)


def es_line(line: str) -> str:
    """One written exercise line ("Front squat · 8 reps @ 30 kg") in Spanish."""
    name, _, rest = line.partition(" · ")
    for en, es in _PHRASES_ES:
        rest = rest.replace(en, es)
    return f"{name} · {rest}" if rest else name


def _short(line: str) -> str:
    """"Single-arm snatch · 20 reps, alternating hands (switch at the floor) @ 10 kg" → "Single-arm snatch 20 alt. @ 10 kg"."""
    import re
    name, _, rest = line.partition(" · ")
    rest = re.sub(r"\d+ (?:reps|steps): (\d+) one (?:side|way),(?: then)? \d+ (?:the other|back)", r"\1+\1", rest)
    rest = re.sub(r"(\d+) reps, alternating \w+(?: \([^)]*\))?", r"\1 alt.", rest)
    rest = re.sub(r"(\d+) reps", r"\1", rest)
    rest = re.sub(r"each (?:leg|side|hand), left then right", "each side", rest)
    return f"{name} {rest}".strip()


def how(name: str) -> str:
    return (HOW_ES if _language[0] == "es" else HOW).get(name, "")


# one side at a time: what changes sides ("left leg", then "right leg")
SIDE = {"Side plank": "side", "Standing side bend": "hand"}
# both sides, alternating within one set: what the total counts
ALTERNATE = {"Single-arm snatch": "{n} reps, alternating hands (switch at the floor)",
             "Dead bug": "{n} reps, alternating sides", "Bicycle crunch": "{n} reps, alternating sides", "Glute bridge march": "{n} reps, alternating legs",
             "Lateral walk": "{n} steps: {r} one way, {r} back"}
# one leg/hand at a time, in ONE step of 2× the reps (the athlete does one side, then the other, pressing
# the button once); timed exercises (side plank, leg swings) stay as left and right steps
_ONE_THEN_OTHER = "{n} reps: {r} one side, then {r} the other"
for _n in ("Reverse lunge", "Curtsy lunge", "Single-arm dumbbell row", "Single-leg calf raise", "Single-leg calf raise, flat floor", "Bent-knee calf raise", "Single-leg RDL", "Single-leg RDL with knee drive", "Bulgarian split squat (rear foot on box)",
           "Step-up onto box (50 cm)", "Lateral step-up onto box", "Raised-leg hip thrust", "Split squat jump", "Lateral bound", "Standing side bend"):
    ALTERNATE[_n] = _ONE_THEN_OTHER


def ex(name: str, reps: int | None = None, secs: int | None = None, kg: float | None = None,
       each_side: bool = False) -> list[dict]:
    """The exercise's steps on the watch. `each_side`: `reps`/`secs` per side, as two
    steps (left, then right), or as one set alternating sides (ALTERNATE: 2× the reps)."""
    load = f" @ {kg:g} kg" if kg else ""
    warm = name in WARMUP_MOVES and secs and not reps
    base = {"type": "interval", "zone": None, "exercise": GARMIN_EXERCISE.get(name), "kg": kg,
            "how": (f"{kg:g} kg · " if kg else "") + how(name)}      # the load first: the watch shows it with the step
    end = {"end": "time", "value": secs} if secs else {"end": "reps", "value": reps}
    what = f"{reps} reps" if reps else f"{secs}\""
    if each_side and name in ALTERNATE:
        n = reps * 2
        line = f"{name} · {ALTERNATE[name].format(n=n, r=reps)}{load}"
        if ALTERNATE[name] == _ONE_THEN_OTHER:         # the watch counts 2× the reps: say how they split
            base = base | {"how": f"{reps}+{reps} · " + base["how"]}
        return [base | {"end": "reps", "value": n, "note": line, "line": line}]
    if each_side:
        part = SIDE.get(name, "leg")
        line = f"{name} · {what} each {part}, left then right{load}"
        es = warm and _language[0] == "es"
        return [base | end | {"note": (f"{name} {secs}\" · {'izquierda' if lr == 'left' else 'derecha'}"
                                       if es else f"{name} · {what} · {lr} {part}{load}"), "line": line}
                for lr in ("left", "right")]
    line = f"{name} · {what}{load}"
    note = f"{name} {secs}\"" if warm and _language[0] == "es" else line
    return [base | end | {"note": note, "line": line}]


def _rest(secs: int) -> dict:
    return {"type": "rest", "end": "time", "value": secs, "zone": None}


def _block(rounds: int, exercises: list[list[dict]], rest_s: int) -> dict:
    return {"type": "repeat", "iterations": rounds, "steps": [x for e in exercises for x in e] + [_rest(rest_s)]}


def _warmup(spare_shoulders: bool = False) -> list[dict]:   # built per session: the notes follow the language
    moves = (ex("Walking lunge", secs=30), ex("Leg swings", secs=15, each_side=True)) if spare_shoulders else (
        ex("Walking lunge", secs=30), ex("Bear crawl", secs=30), ex("Leg swings", secs=15, each_side=True),
        ex("Press-up walk-out", secs=30))
    return [x for e in moves for x in e]


# Same exercises every week (they're the ones that work), but the 4-week block waves: reps climb two
# weeks, week 4 is a lighter deload (fewer sets, fewer reps), and the tempo cue changes each week.
_WAVE = (0, 1, 0, -2)   # reps: base, +1, base, deload (weight goes up in week 3, never reps and weight together)
_TEMPO = ("Smooth reps with 2-3 left in the tank; the last rep should still look good.",
          "Same exercises, one more rep: lower for 3 seconds, drive up fast.",
          "Heaviest week: +2 kg on the bar, same reps; pause 1 second at the bottom of every squat, step-up and split squat.",
          "Deload week: lighter and crisp, fewer sets; finish feeling fresh.")
_TEMPO_ES = ("Repeticiones fluidas dejando 2-3 en reserva; la última debe seguir viéndose bien.",
             "Mismos ejercicios, una repetición más: baja en 3 segundos y sube rápido.",
             "Semana más pesada: +2 kg en la barra, mismas repeticiones; pausa de 1 segundo abajo en cada sentadilla, subida al cajón y zancada.",
             "Semana de descarga: más ligero y ágil, menos series; termina fresco.")
TIP_ES.update(dict(zip(_TEMPO, _TEMPO_ES)))


_CORE_TEMPO = ("Controlled reps; shoulders down and back on the rows and Y-T-W (good for swimming).",
               "One more rep each set: slow on the way down, shoulders down and back on the rows and Y-T-W.",
               "Heaviest week: +2 kg on the rows, same reps; hold 1 second at the top of every row and pull-up.",
               "Deload week: lighter and crisp, fewer sets; shoulders fresh for swimming.")
TIP_ES.update({
    _CORE_TEMPO[0]: "Repeticiones controladas; hombros abajo y atrás en los remos y en la Y-T-W (bueno para nadar).",
    _CORE_TEMPO[1]: "Una repetición más por serie: baja lento, hombros abajo y atrás en los remos y en la Y-T-W.",
    _CORE_TEMPO[2]: "Semana más pesada: +2 kg en los remos, mismas repeticiones; mantén 1 segundo arriba en cada remo y dominada.",
    _CORE_TEMPO[3]: "Semana de descarga: más ligero y ágil, menos series; hombros frescos para nadar."})


def _wave(wk: int) -> int:
    return _WAVE[wk % 4]


def _rounds(rounds: int, wk: int) -> int:
    return max(2, rounds - 1) if wk % 4 == 3 else rounds


def _pick(wk: int, options: list, shift: int = 0):
    """One of the interchangeable exercises for this week: they rotate week by week (each slot
    with its own offset, so the sessions don't all change together)."""
    return options[(wk + shift) % len(options)]


_NO_JUMP_TIP = "Heavier, fewer reps, controlled down; standing calf raises slow and without weight, stop if the tendon hurts."
TIP_ES[_NO_JUMP_TIP] = "Más peso y menos repeticiones, baja controlado; gemelos lentos y sin peso, para si duele el tendón."


def _calf(reps: int, db: float) -> list[dict]:
    """Straight knee (gastrocnemius). With a sore tendon: no weight, and the heel never goes below the floor."""
    return (ex("Single-leg calf raise, flat floor", reps, each_side=True) if _no_impact[0]
            else ex("Single-leg calf raise", reps, kg=db, each_side=True))


def _jump(step: list[dict], instead: list[dict]) -> list[dict]:
    return instead if _no_impact[0] else step


def _strength_blocks(phase: Phase, wk: int, prog: int | None = None) -> tuple[str, list[dict], str]:
    """`wk` picks the exercises, `prog` the reps and weights (the same week unless the progression is on hold)."""
    prog = wk if prog is None else prog
    db = _load("dumbbell", prog)
    squat, thrust = _load("front_squat", prog), _load("hip_thrust", prog)
    power = phase.name in ("build", "specific", "peak")
    rounds = 2 if phase.name in ("specific", "peak", "taper", "transition") else 3
    if power:
        u = _wave(prog)
        rounds = _rounds(rounds, prog)
        # power phase: heavier, fewer reps, plyometrics and jumps
        blocks = [
            _block(rounds, [ex("Front squat", 5, kg=squat + 2), _jump(ex("Box jump (50 cm), step down", 5 + u // 2), ex("Step-up onto box (50 cm)", 8, kg=db, each_side=True)),
                            _jump(ex("Broad jump", 5 + u // 2), ex("Glute bridge march", 10, each_side=True))], 120),
            _block(rounds, [ex("Single-leg RDL", 6, kg=db, each_side=True),
                            _jump(ex("Split squat jump", 6, kg=2 * db, each_side=True),
                                  ex("Hip thrust, shoulders on the box", 8, kg=thrust + 10)),
                            ex("Bent-knee calf raise", 12, each_side=True)], 90),     # split squat jump: a dumbbell in each hand
            _block(rounds, [ex("Bulgarian split squat (rear foot on box)", 6, kg=db, each_side=True),
                            _jump(ex("Lateral bound", 6, each_side=True), ex("Lateral step-up onto box", 8, kg=db, each_side=True)),
                            _calf(12, db)], 75),
            _block(2, [_jump(ex("Pogo hop", 20 + 3 * u), ex("Dead bug", 10, each_side=True)), ex("Hanging leg raise", 10 + u),
                       ex("Side plank", secs=40 + 5 * u, each_side=True)], 45),
        ]
        return "Strength · power", blocks, (_NO_JUMP_TIP if _no_impact[0] else
                                            "Heavier, fewer reps, explosive up and controlled down; jumps fast off the ground.")
    u = _wave(prog)
    rounds = _rounds(rounds, prog)
    squat_ex = _pick(wk, [ex("Front squat", 8 + u, kg=squat), ex("Goblet squat", 12 + u, kg=db),
                          ex("Front squat", 8 + u, kg=squat)], 0)
    up_ex = _pick(wk, [ex("Step-up onto box (50 cm)", 8 + u, kg=db, each_side=True),
                       ex("Reverse lunge", 8 + u, kg=db, each_side=True),
                       ex("Step-up onto box (50 cm)", 8 + u, kg=db, each_side=True)], 1)
    hinge_ex = _pick(wk, [ex("Single-leg RDL with knee drive", 10 + u, kg=db, each_side=True),
                          ex("Romanian deadlift", 10 + u, kg=squat),
                          ex("Single-leg RDL with knee drive", 10 + u, kg=db, each_side=True)], 2)
    thrust_ex = _pick(wk, [ex("Raised-leg hip thrust", 8 + u, kg=thrust, each_side=True),
                           ex("Hip thrust, shoulders on the box", 10 + u, kg=thrust + 10),
                           ex("Raised-leg hip thrust", 8 + u, kg=thrust, each_side=True)], 1)
    split_ex = _pick(wk, [ex("Bulgarian split squat (rear foot on box)", 8 + u, kg=db, each_side=True),
                          ex("Curtsy lunge", 8 + u, kg=db, each_side=True),
                          ex("Bulgarian split squat (rear foot on box)", 8 + u, kg=db, each_side=True)], 0)
    blocks = [
        _block(rounds, [squat_ex, up_ex,
                        _jump(ex("Pogo hop", 15 + 3 * u) if wk % 2 == 0 else ex("Box drop and stick", 6 + u),
                              ex("Glute bridge march", 10 + u, each_side=True))], 90),
        # the soleus (bent knee) carries most of the load in easy running: every strength session has some
        _block(rounds, [hinge_ex, thrust_ex, ex("Bent-knee calf raise", 12 + u, each_side=True)], 75),
        _block(rounds, [split_ex,
                        _calf(12 + u, db),
                        ex("Lateral walk", 10 + u, each_side=True) if wk % 2 == 0
                        else ex("Lateral step-up onto box", 8 + u, kg=db, each_side=True)], 60),
        _block(2, [_pick(wk, [ex("Hanging leg raise", 10 + u), ex("Bicycle crunch", 14 + 2 * u, each_side=True),
                              ex("V-up", 10 + u)], 2),
                   ex("Side plank", secs=40 + 5 * u, each_side=True)], 45),
    ]
    return "Strength · lower body", blocks, _TEMPO[prog % 4]


SWIM_DAY_TIP = "Swim day: no shoulders or upper body today, only core and legs, light."
TIP_ES[SWIM_DAY_TIP] = "Día de natación: hoy sin hombros ni tren superior, solo core y piernas, suave."


def _core_blocks(phase: Phase, wk: int, spare_shoulders: bool = False, prog: int | None = None) -> tuple[str, list[dict], str]:
    prog = wk if prog is None else prog
    db, row, soleus = _load("dumbbell", prog), _load("row", prog), _load("seated_calf", prog)
    rounds = _rounds(2 if phase.name in ("taper", "race_week", "transition") else 3, prog)
    u = _wave(prog)
    if spare_shoulders:                      # swim day: nothing that loads the shoulders
        blocks = [
            _block(rounds, [ex("Dead bug", 10, each_side=True), ex("Glute bridge march", 10, each_side=True),
                            ex("Seated calf raise", 12, kg=soleus)], 45),
            _block(2, [ex("Lateral walk", 10, each_side=True), _calf(12, db)], 45),
        ]
        return "Strength & core", blocks, SWIM_DAY_TIP
    pull = _pick(wk, [ex("Pull-up", 5 + u), ex("Chin-up", 5 + u), ex("Pull-up", 5 + u)], 0)
    rowx = _pick(wk, [ex("Bent-over barbell row", 10 + u, kg=row),
                      ex("Single-arm dumbbell row", 10 + u, kg=db, each_side=True)], 1)
    press = _pick(wk, [ex("Press-up", 10 + 2 * u), ex("Press-up, feet on the box", 10 + 2 * u),
                       ex("Diamond press-up", 8 + 2 * u)], 0)
    carry = _pick(wk, [ex("Single-arm snatch", 10 + u, kg=db, each_side=True), ex("Arnold press", 10 + u, kg=db),
                       ex("Single-arm snatch", 10 + u, kg=db, each_side=True)], 2)
    mid = _pick(wk, [ex("Standing side bend", 10 + u, kg=db, each_side=True), ex("Russian twist", 16 + 2 * u, kg=db)], 0)
    tail = _pick(wk, [ex("Superman hold", secs=30 + 5 * u), ex("Plank, feet on the box", secs=30 + 5 * u),
                      ex("Mountain climber", secs=30 + 5 * u)], 1)
    blocks = [
        _block(rounds, [pull, rowx, press, carry], 60),
        # Y, T and W one after the other (swimming shoulders), then dead bugs
        _block(rounds, [ex("Prone Y raise", 8 + u), ex("Prone T raise", 8 + u), ex("Prone W raise", 8 + u),
                        ex("Dead bug", 10 + u, each_side=True)], 45),
        _block(rounds, [ex("Seated calf raise", 12 + u, kg=soleus), mid,
                        ex("Glute bridge march", 10 + u, each_side=True)], 45),
        _block(2, [ex("Side plank", secs=40 + 5 * u, each_side=True), tail], 30),
    ]
    return "Strength & core", blocks, _CORE_TEMPO[prog % 4]


def _minutes(steps: list[dict]) -> int:
    def secs(st):
        if st["type"] == "repeat":
            return st["iterations"] * sum(secs(x) for x in st["steps"])
        return st["value"] if st["end"] == "time" else 15 + 3 * st["value"]   # ~3" a rep, plus setting up
    return round(sum(secs(st) for st in steps) / 60)


def spare_shoulders(sessions: list[Session], phase: Phase, wk: int = 0, swam: bool = False,
                    notes: list[str] | None = None) -> list[Session]:
    """On a swim day (a swim planned, or one already done today) the upper-body strength
    session becomes core and legs only: your shoulders are spent after the pool."""
    # an optional swim doesn't count until you've actually swum (then `swam` is set)
    if not (swam or any(s.sport == "swim" and "(optional)" not in s.title for s in sessions)):
        return sessions
    out = []
    for s in sessions:
        if s.sport == "strength" and s.kind == "strength_core" and SWIM_DAY_TIP not in (s.detail or "") \
                and "no shoulders" not in (s.detail or "") and "sin hombros" not in (s.detail or ""):
            out.append(make_strength("strength_core", phase, wk, spare_shoulders=True))
            if notes is not None:
                notes.append("Swim day: the strength session leaves out shoulders and upper body.")
        else:
            out.append(s)
    return out


def make_strength(kind: str, phase: Phase, wk: int = 0, spare_shoulders: bool = False, hold: bool = False) -> Session:
    """`strength` or `strength_core`. Race week and the days around a race: core only.
    `hold`: this week's exercises, without the block's rise in reps and weight.
    `spare_shoulders`: core and legs only (swim day)."""
    if kind == "strength" and phase.name in ("race_week", "taper", "transition"):
        kind = "strength_core"
    prog = 0 if hold else wk
    title, blocks, tip = (_strength_blocks(phase, wk, prog) if kind == "strength"
                          else _core_blocks(phase, wk, spare_shoulders, prog))
    steps = [{"type": "repeat", "iterations": 2, "steps": _warmup(spare_shoulders and kind == "strength_core")}] + blocks
    m = _minutes(steps)

    es = _language[0] == "es"
    spare = spare_shoulders and kind == "strength_core"
    moves = "walking lunge, leg swings" if spare else "walking lunge, bear crawl, leg swings, press-up walk-out"
    # The written session is always English (only what the watch says per exercise follows `strength.language`).
    # `detail`: line by line (Todoist, notification); `brief`: compact, for the Garmin description, which
    # keeps only ~1000 characters for everything.
    lines = [f"Warm-up, 2 rounds of 30\" each: {moves}"]
    for b in blocks:
        rest_s = next((x["value"] for x in b["steps"] if x["type"] == "rest"), 0)
        lines.append(f"{b['iterations']} rounds ({rest_s}\" rest after each):")
        lines += [f"• {x}" for x in dict.fromkeys(x["line"] for x in b["steps"] if x["type"] == "interval")]
    detail = "\n".join(lines + [tip])
    brief = "\n".join([f"Warm-up 2×30\": {moves}"] + [
        f"{b['iterations']}× ({next((x['value'] for x in b['steps'] if x['type'] == 'rest'), 0)}\" rest): " + " · ".join(
            _short(x) for x in dict.fromkeys(x["line"] for x in b["steps"] if x["type"] == "interval"))
        for b in blocks] + [tip])
    names = dict.fromkeys(x["line"].split(" · ")[0] for b in [steps[0]] + blocks for x in b["steps"]
                          if x["type"] == "interval")
    head = "Cómo hacerlo:\n" if _language[0] == "es" else "How to:\n"
    how_text = head + "\n".join(f"• {n}: {how(n).split(': ', 1)[-1]}"
                                for n in names if how(n))
    return Session(kind, "strength", f"{title} {m}'", "moderate" if kind == "strength" else "easy",
                   None, m, detail, steps, how=how_text, brief=brief)


# A picture per exercise for the dashboard: the free-exercise-db collection (public domain),
# loaded from GitHub. Exercises with no good match have no picture.
_IMG = "https://raw.githubusercontent.com/yuhonas/free-exercise-db/main/exercises/{}/0.jpg"
IMAGE = {
    "Walking lunge": "Bodyweight_Walking_Lunge", "Press-up walk-out": "Inchworm",
    "Front squat": "Front_Squat_Clean_Grip", "Step-up onto box (50 cm)": "Dumbbell_Step_Ups",
    "Raised-leg hip thrust": "Single_Leg_Glute_Bridge", "Bulgarian split squat (rear foot on box)": "Split_Squats",
    "Single-leg calf raise": "Calf_Raise_On_A_Dumbbell", "Hanging leg raise": "Hanging_Leg_Raise",
    "Side plank": "Side_Bridge", "Box jump (50 cm), step down": "Front_Box_Jump", "Lateral bound": "Lateral_Bound",
    "Split squat jump": "Split_Jump", "Pogo hop": "Rope_Jumping", "Pull-up": "Pullups", "Hurdle hops": "Hurdle_Hops",
    "Bent-over barbell row": "Bent_Over_Barbell_Row", "Press-up": "Pushups", "Dead bug": "Dead_Bug",
    "Single-arm snatch": "One-Arm_Kettlebell_Snatch", "Standing side bend": "Dumbbell_Side_Bend",
    "Glute bridge march": "Butt_Lift_Bridge", "Superman hold": "Superman",
    "Goblet squat": "Goblet_Squat", "Romanian deadlift": "Romanian_Deadlift",
    "Hip thrust, shoulders on the box": "Barbell_Hip_Thrust", "Russian twist": "Russian_Twist",
    "Mountain climber": "Mountain_Climbers", "Chin-up": "Chin-Up", "Arnold press": "Arnold_Dumbbell_Press",
    "Single-arm dumbbell row": "One-Arm_Dumbbell_Row", "Reverse lunge": "Dumbbell_Lunges",
    "Bicycle crunch": "Air_Bike", "V-up": "Jackknife_Sit-Up", "Diamond press-up": "Push-Ups_-_Close_Triceps_Position",
    "Press-up, feet on the box": "Decline_Push-Up", "Curtsy lunge": "Crossover_Reverse_Lunge",
    "Box drop and stick": "Depth_Jump_Leap", "Seated calf raise": "Barbell_Seated_Calf_Raise",
    "Lateral step-up onto box": "Step-up_with_Knee_Raise",
}


# Backup collection (hasaneyldrm/exercises-dataset, thumbnails): used when the first one has
# no picture for an exercise, or the browser can't load it.
_IMG2 = "https://raw.githubusercontent.com/hasaneyldrm/exercises-dataset/main/{}"
IMAGE2 = {
    "Bent-knee calf raise": "images/1387-0jp9Rlz.jpg", "Single-leg calf raise, flat floor": "images/1387-0jp9Rlz.jpg",
    "Plank, feet on the box": "images/2135-VBAWRPG.jpg",
    "Walking lunge": "images/1460-IZVHb27.jpg",
    "Bear crawl": "images/3360-0Yz8WdV.jpg",
    "Press-up walk-out": "images/1471-ZgsNQ6d.jpg",
    "Front squat": "images/0042-zG0zs85.jpg",
    "Step-up onto box (50 cm)": "images/0431-aXtJhlg.jpg",
    "Single-leg RDL with knee drive": "images/1757-gKozT8X.jpg",
    "Single-leg RDL": "images/1757-gKozT8X.jpg",
    "Raised-leg hip thrust": "images/3645-rmEukuS.jpg",
    "Single-leg calf raise": "images/0727-fKZgDEO.jpg",
    "Lateral walk": "images/0628-O95afRA.jpg",
    "Hanging leg raise": "images/0472-I3tsCnC.jpg",
    "Side plank": "images/3544-5VXmnV5.jpg",
    "Lateral bound": "images/3361-zfNHMN9.jpg",
    "Pogo hop": "images/2612-e1e76I2.jpg",
    "Pull-up": "images/0652-lBDjFxJ.jpg",
    "Bent-over barbell row": "images/0027-eZyBC3j.jpg",
    "Press-up": "images/0662-I4hDWkc.jpg",
    "Dead bug": "images/0276-iny3m5y.jpg",
    "Single-arm snatch": "images/3888-6pTkI99.jpg",
    "Seated calf raise": "images/1379-r29jP7S.jpg",
    "Standing side bend": "images/0407-IpONWYv.jpg",
    "Glute bridge march": "images/3561-GibBPPg.jpg",
    "Bulgarian split squat (rear foot on box)": "images/0410-qx4fgX7.jpg"
}


def image_urls(name: str) -> list[str]:
    """Pictures of the exercise, best first: the page tries them in turn."""
    urls = [_IMG.format(IMAGE[name])] if name in IMAGE else []
    if name in IMAGE2:
        urls.append(_IMG2.format(IMAGE2[name]))
    if not urls and name in PICTO:
        urls.append(PICTO[name])
    return urls


def image_url(name: str) -> str:
    return (image_urls(name) or [""])[0]


# Drawn pictograms for the few exercises no picture collection has (a figure in dark strokes
# on white), as data URIs the page shows when there's no photo.
def _svg(body: str) -> str:
    from urllib.parse import quote
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 150"><rect width="200" height="150" fill="#fff"/>'
           '<g fill="none" stroke="#1f2937" stroke-width="5" stroke-linecap="round" stroke-linejoin="round">'
           + body + '</g></svg>')
    return "data:image/svg+xml;utf8," + quote(svg)


_ARROW = 'stroke="#2563eb" stroke-width="3"'
_ghost = 'stroke="#9ca3af"'


def _prone(arms: str, letter: str) -> str:
    return _svg('<circle cx="100" cy="42" r="10" fill="#1f2937"/><path d="M100 54V112M96 112L92 140M104 112L108 140"/>'
                f'<path {_ARROW} d="{arms}"/>'
                f'<text x="100" y="146" font-size="14" fill="#2563eb" stroke="none" text-anchor="middle" font-family="sans-serif">{letter}</text>')


PICTO = {
    "Leg swings": _svg('<path d="M150 20V135"/><circle cx="100" cy="38" r="10" fill="#1f2937"/><path d="M100 50V95M100 62L148 62M100 95V138"/>'
                       f'<path d="M100 95L138 126" /><path {_ghost} d="M100 95L64 126"/>'
                       f'<path {_ARROW} d="M126 138Q100 150 76 138M80 130L76 138L86 141"/>'),
    "Broad jump": _svg('<circle cx="120" cy="40" r="10" fill="#1f2937"/><path d="M112 52L92 88M112 58L142 44M112 58L84 66M92 88L62 100L40 92M92 88L72 112L56 108"/>'
                       f'<path {_ghost} d="M20 135H180"/><path {_ARROW} d="M70 28Q120 10 168 28M158 20L168 28L158 34"/>'),
    "Prone Y raise": _prone("M100 64L62 28M100 64L138 28", "Y"),
    "Prone T raise": _prone("M100 64L52 64M100 64L148 64", "T"),
    "Prone W raise": _prone("M100 64L76 92L58 62M100 64L124 92L142 62", "W"),
}


_PREFIX = _re.compile(r"^(?:(\d+)\+(\d+) · )?(?:[\d.]+ kg · )?")     # what a step's description starts with: "6+6 · 10 kg · "


def name_from_step(step: dict) -> str:
    """The exercise's name for a step of a workout read back from Garmin: its cue
    (either language) or Garmin's exercise name; warm-up steps carry it in their note."""
    desc = _PREFIX.sub("", str(step.get("description") or ""))
    for table in (HOW_ES, HOW):
        for n, cue in table.items():
            if cue and cue[:100] == desc:
                return n
    key = step.get("exerciseName")
    if key:
        for n, (_, k) in GARMIN_EXERCISE.items():
            if k == key:
                return n
    return desc.split(' ·')[0].rsplit(' ', 1)[0].strip() if desc else ""


def read_workout(w: dict) -> list[dict]:
    """A strength workout from Garmin as blocks for the dashboard:
    [{rounds, rest_s, items: [{name, what, kg, cue, img}]}]. Left/right steps become one item."""
    def items(steps: list[dict]) -> list[dict]:
        out: list[dict] = []
        for s in steps:
            if s.get("type") != "ExecutableStepDTO" or (s.get("stepType") or {}).get("stepTypeKey") == "rest":
                continue
            name = name_from_step(s)
            cond = (s.get("endCondition") or {}).get("conditionTypeKey")
            v = int(s.get("endConditionValue") or 0)
            what = f'{v}"' if cond == "time" else f"{v} reps" if cond == "reps" else ""
            kg = round(float(s.get("weightValue") or 0) / 1000, 1)
            split = _PREFIX.match(str(s.get("description") or ""))
            cue = _PREFIX.sub("", str(s.get("description") or ""))
            if split and split.group(1):
                what = f"{split.group(1)} + {split.group(2)} reps"
            cue = "" if cue.startswith(name) else cue
            if out and out[-1]["name"] == name and out[-1]["what"] == what and not out[-1]["both"]:
                out[-1]["both"] = True
                continue
            out.append({"name": name, "what": what, "kg": kg or None, "cue": cue, "img": image_url(name), "alt": (image_urls(name)[1:] or [""])[0], "both": False})
        return out

    blocks, loose = [], []
    for s in (w.get("workoutSegments") or [{}])[0].get("workoutSteps") or []:
        if s.get("type") == "RepeatGroupDTO":
            inner = s.get("workoutSteps") or []
            rest = next((int(x.get("endConditionValue") or 0) for x in inner
                         if (x.get("stepType") or {}).get("stepTypeKey") == "rest"), 0)
            blocks.append({"rounds": int(s.get("numberOfIterations") or 1), "rest_s": rest, "items": items(inner)})
        else:
            loose.append(s)
    if loose:
        blocks.insert(0, {"rounds": 1, "rest_s": 0, "items": items(loose), "warmup": True})
    return blocks
