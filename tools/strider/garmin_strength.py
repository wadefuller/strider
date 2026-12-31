"""Strength sessions as full Garmin Connect workouts, for garmin_mcp's upload_workout.

What this adds over the simpler create_strength_workout arguments (strength.garmin_workout, kept as the
fallback):

- Garmin's own exercise keys. Garmin keeps a step's exerciseName only when it is one of the keys in its
  published list (https://connect.garmin.com/web-data/exercises/Exercises.json, checked 2026-12-31) and
  stores an empty string for anything else. An exercise with no fitting key is sent with its category only,
  and its name goes in the step description instead.
- "X or Y" exercises (back squat or leg press) send the one the runner does. That choice is asked once and
  kept in lifts.json under "choices"; until then the category alone is sent and the name stays in the
  description.
- Holds end on time, not reps. One-sided holds are a left step then a right step inside each set.
- A target weight, from the last logged working set and lifts.suggest, on the next session of each lift
  only. Later sessions get theirs once the one before is logged. No history means no weight: nothing is
  guessed.
- Short step descriptions: the rep range, reps in reserve, "each side" and the target, nothing repeated.

Weights: garmin_mcp documents weightValue with weightUnit kilogram (unitId 8, factor 1000) and no other
unit, so weights are sent in kilograms and the description states the target in the runner's own unit.
Whether the watch shows a weight per dumbbell or in total, and whether it converts kilograms back to pounds
for a runner set to pounds, has not been checked on a device.
"""

import re

from . import lifts as LI
from . import strength as S

KG = {"unitId": 8, "unitKey": "kilogram", "factor": 1000.0}
NO_TARGET = {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
REPS = {"conditionTypeId": 10, "conditionTypeKey": "reps"}
TIME = {"conditionTypeId": 2, "conditionTypeKey": "time"}
ITERATIONS = {"conditionTypeId": 7, "conditionTypeKey": "iterations"}
INTERVAL = {"stepTypeId": 3, "stepTypeKey": "interval"}
REST = {"stepTypeId": 5, "stepTypeKey": "rest"}
REPEAT = {"stepTypeId": 6, "stepTypeKey": "repeat"}
STRENGTH = {"sportTypeId": 5, "sportTypeKey": "strength_training"}

# id -> equipment level -> [(option, the runner's words for it, Garmin category, Garmin exercise key or None)]
# One option means nothing to ask. A key of None means Garmin's list has nothing that fits: category only.
OPTIONS = {
    "squat": {"gym": [("back-squat", r"back squat|barbell|\bbar\b", "SQUAT", "BARBELL_BACK_SQUAT"),
                      ("leg-press", r"leg press|sled", "SQUAT", "LEG_PRESS")],
              "home": [("goblet", None, "SQUAT", "GOBLET_SQUAT")],
              "bodyweight": [("rear-foot-elevated", None, "LUNGE", None)]},
    "hinge": {"gym": [("trap-bar", r"trap|hex", "DEADLIFT", "TRAP_BAR_DEADLIFT"),
                      ("romanian", r"romanian|\brdls?\b", "DEADLIFT", "ROMANIAN_DEADLIFT")],
              "home": [("dumbbell-romanian", None, "DEADLIFT", "ROMANIAN_DEADLIFT")],
              "bodyweight": [("single-leg", None, "DEADLIFT", None)]},
    "split": {"gym": [("barbell", r"barbell|\bbar\b", "LUNGE", "BARBELL_SPLIT_SQUAT"),
                      ("dumbbell", r"dumbbells?|\bdbs?\b", "SQUAT", "DUMBBELL_SPLIT_SQUAT")],
              "home": [("dumbbell", None, "SQUAT", "DUMBBELL_SPLIT_SQUAT")],
              "bodyweight": [("bodyweight", None, "LUNGE", None)]},
    "stepup": {"gym": [("weighted", None, "SQUAT", "WEIGHTED_STEP_UP")],
               "home": [("dumbbell", None, "SQUAT", "DUMBBELL_STEP_UP")],
               "bodyweight": [("bodyweight", None, "SQUAT", "STEP_UP")]},
    "calf": {"gym": [("standing", None, "CALF_RAISE", "STANDING_CALF_RAISE")],
             "home": [("single-leg-dumbbell", None, "CALF_RAISE", "SINGLE_LEG_STANDING_DUMBBELL_CALF_RAISE")],
             "bodyweight": [("single-leg", None, "CALF_RAISE", "SINGLE_LEG_STANDING_CALF_RAISE")]},
    "soleus": {"gym": [("seated", None, "CALF_RAISE", "SEATED_CALF_RAISE")],
               "home": [("bent-knee-dumbbell", None, "CALF_RAISE", None)],
               "bodyweight": [("bent-knee-single-leg", None, "CALF_RAISE", "SINGLE_LEG_BENT_KNEE_CALF_RAISE")]},
    "bridge": {"gym": [("hip-thrust", None, "HIP_RAISE", "BARBELL_HIP_THRUST_WITH_BENCH")],
               "home": [("single-leg-weighted", None, "HIP_RAISE", "WEIGHTED_SINGLE_LEG_HIP_RAISE")],
               "bodyweight": [("single-leg-foot-up", None, "HIP_RAISE", "SINGLE_LEG_HIP_RAISE_WITH_FOOT_ON_BENCH")]},
    "abductor": {"gym": [("cable", None, "HIP_STABILITY", "STANDING_CABLE_HIP_ABDUCTION")],
                 "home": [("banded", None, "HIP_STABILITY", "BAND_SIDE_LYING_LEG_RAISE")],
                 "bodyweight": [("side-lying", None, "HIP_STABILITY", "SIDE_LYING_LEG_RAISE")]},
    "jump": {"gym": [("box", None, "PLYO", "BOX_JUMP")],
             "home": [("squat-jump", None, "PLYO", "JUMP_SQUAT")],
             "bodyweight": [("squat-jump", None, "PLYO", "JUMP_SQUAT")]},
    "pogo": {lvl: [("pogo", None, "PLYO", None)] for lvl in S.EQUIPMENT},
    "iso_split": {lvl: [("hold", None, "LUNGE", None)] for lvl in S.EQUIPMENT},
    "balance": {lvl: [("eyes-closed", None, "HIP_STABILITY", None)] for lvl in S.EQUIPMENT},
    "side_plank": {lvl: [("side-plank", None, "PLANK", "SIDE_PLANK")] for lvl in S.EQUIPMENT},
    "dead_bug": {lvl: [("dead-bug", None, "HIP_STABILITY", "DEAD_BUG")] for lvl in S.EQUIPMENT},
    "row": {"gym": [("seated-cable", None, "ROW", "SEATED_CABLE_ROW")],
            "home": [("one-arm-dumbbell", None, "ROW", "ONE_ARM_BENT_OVER_ROW")],
            "bodyweight": [("inverted", None, "ROW", "INVERTED_ROW")]},
    "push": {"gym": [("push-up", r"push[- ]?ups?|press[- ]?ups?", "PUSH_UP", "PUSH_UP"),
                     ("dumbbell-bench", r"bench", "BENCH_PRESS", "DUMBBELL_BENCH_PRESS")],
             "home": [("push-up", None, "PUSH_UP", "PUSH_UP")],
             "bodyweight": [("push-up", None, "PUSH_UP", "PUSH_UP")]},
}


def level_of(x):
    """Which equipment level a prescribed exercise is at, from its name."""
    names = S.EXERCISES.get(x["id"], (None, None, {}))[2]
    return next((lvl for lvl, name in names.items() if name == x["name"]), None)


def choice_needed(x):
    """[(option, label)] when this exercise says "X or Y" and the runner has to pick; else []."""
    opts = OPTIONS.get(x["id"], {}).get(level_of(x) or "", [])
    return [(o[0], o[0].replace("-", " ")) for o in opts] if len(opts) > 1 else []


def _from_history(history, ex_id, opts):
    """The option the runner's own words named the last time they logged this lift, if exactly one fits."""
    for s in sorted((history or {}).get("sessions", []), key=lambda s: s["date"], reverse=True):
        for e in s.get("exercises", []):
            if e["id"] == ex_id and e.get("said"):
                hits = [o for o in opts if o[1] and re.search(o[1], e["said"], re.I)]
                if len(hits) == 1:
                    return hits[0]
    return None


def pick(x, history=None):
    """(category, key or None, option or None, how): how is "only", "chosen", "said" or "ask"."""
    opts = OPTIONS.get(x["id"], {}).get(level_of(x) or "")
    if not opts:
        cat = x.get("garmin_category")
        return (cat if cat in S.GARMIN_CATEGORIES else None), None, None, "only"
    if len(opts) == 1:
        return opts[0][2], opts[0][3], opts[0][0], "only"
    chosen = LI.choices(history).get(x["id"])
    hit = next((o for o in opts if o[0] == chosen), None)
    if hit:
        return hit[2], hit[3], hit[0], "chosen"
    hit = _from_history(history, x["id"], opts)
    if hit:
        return hit[2], hit[3], hit[0], "said"
    cats = set(o[2] for o in opts)
    return (cats.pop() if len(cats) == 1 else x.get("garmin_category")), None, None, "ask"


def _hold_seconds(x):
    m = re.match(r"^\s*(\d+)\s*s\s*$", x.get("reps", ""))
    return int(m.group(1)) if m else None


def _top_reps(x):
    nums = [int(n) for n in re.findall(r"\d+", x.get("reps", ""))]
    return max(1, nums[-1]) if nums else 1


def describe_step(x, key, target=None):
    """Short: rep range, reps in reserve, each side, target. The name only when Garmin has no key for it."""
    secs = _hold_seconds(x)
    parts = ["%d s hold" % secs if secs else "%s reps" % x["reps"]]
    if "rir" in x:
        parts.append("%d in reserve" % x["rir"])
    if x.get("each_side") and not secs:
        parts.append("each side")
    if target and target.get("weight") is not None:
        parts.append(target["text"])
    text = ", ".join(parts)
    if not key:
        text = "%s: %s" % (x["name"], text)
    return text[:100]


def _exec(order, desc, cond, value, category, key, weight_kg=None):
    step = {"type": "ExecutableStepDTO", "stepOrder": order, "stepType": dict(INTERVAL), "description": desc,
            "endCondition": dict(cond), "endConditionValue": float(value), "targetType": dict(NO_TARGET)}
    if category:
        step["category"] = category
    if key:
        step["exerciseName"] = key
    if weight_kg is not None:
        step["weightValue"] = float(round(weight_kg, 3))     # to the gram, so 135 lb reads back as 135.0
        step["weightUnit"] = dict(KG)
    return step


def _rest(order, seconds):
    return {"type": "ExecutableStepDTO", "stepOrder": order, "stepType": dict(REST),
            "description": "Rest %s" % ("%d s" % seconds if seconds < 120 else "%g min" % (seconds / 60.0)),
            "endCondition": dict(TIME), "endConditionValue": float(seconds), "targetType": dict(NO_TARGET)}


def workout(sess, week_n=None, history=None, weights=None):
    """The upload_workout body for one strength session.

    weights: exercise id -> a lifts.suggest result, for the exercises that should carry a target weight.
    Returns (body, asks), where asks lists the "X or Y" exercises still to ask the runner about.
    """
    weights = weights or {}
    name = "Strider%s %s %s" % ((" W%d" % week_n) if week_n else "", sess["date"], sess["title"].replace("Strength: ", ""))
    steps, asks, order = [], [], 1
    for x in sess["exercises"]:
        category, key, _, how = pick(x, history)
        if how == "ask":
            asks.append({"id": x["id"], "name": x["name"], "options": [o for o, _ in choice_needed(x)]})
        target = weights.get(x["id"])
        kg = None
        if target and target.get("weight") is not None:
            kg = LI.convert(target["weight"], target.get("unit") or "kg", "kg")
        desc = describe_step(x, key, target)
        secs = _hold_seconds(x)
        sets = max(1, int(x["sets"]))
        group = sets > 1
        first = order + 1 if group else order
        if secs and x.get("each_side"):
            work = [_exec(first, "Left side: " + desc, TIME, secs, category, key, kg),
                    _exec(first + 1, "Right side: " + desc, TIME, secs, category, key, kg)]
        elif secs:
            work = [_exec(first, desc, TIME, secs, category, key, kg)]
        else:
            work = [_exec(first, desc, REPS, _top_reps(x), category, key, kg)]
        inner = work + ([_rest(first + len(work), int(x["rest_s"]))] if x.get("rest_s") else [])
        if group:
            steps.append({"type": "RepeatGroupDTO", "stepOrder": order, "stepType": dict(REPEAT),
                          "numberOfIterations": sets, "smartRepeat": False, "endCondition": dict(ITERATIONS),
                          "endConditionValue": float(sets), "workoutSteps": inner})
        else:
            steps.extend(inner)
        order = first + len(inner)
    note = ("About %d min. " % sess["minutes"]) + (sess.get("notes") or "")
    body = {"workoutName": name[:120], "description": note.strip()[:500], "sportType": dict(STRENGTH),
            "workoutSegments": [{"segmentOrder": 1, "sportType": dict(STRENGTH), "workoutSteps": steps}]}
    return body, asks


def next_weights(sessions, history, unit=None):
    """date -> {exercise id -> suggestion}: a target only on the next planned session of each lift."""
    out, seen = {}, set()
    for s in sorted(sessions, key=lambda s: s["date"]):
        if s.get("status") != "planned":
            continue
        tg = LI.targets(history, s, unit) if history else {}
        out[s["date"]] = dict((i, t) for i, t in tg.items() if i not in seen and t.get("weight") is not None)
        seen.update(x["id"] for x in s["exercises"])
    return out
