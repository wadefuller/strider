"""The lifting log: what was actually lifted, set by set, kept across blocks.

`lifts.json` lives in the training folder next to `plan.json` and `decisions.md`. It is not part of the
plan: `coach.py strength --write` regenerates planned sessions and a new block replaces `plan.json`, and
neither may lose lifting history. The plan keeps what the program needs to adjust itself (status,
soreness, reps in reserve on the main lift); this file keeps every set.

    {"version": 1, "unit": "kg",
     "sessions": [{"date": "2027-03-24", "block": "2027-05-16 Harbour Lights 10K (example)",
                   "phase": "build", "stage": "heavy", "planned": true, "source": "chat",
                   "exercises": [{"id": "squat", "name": "Back squat", "prescribed": true,
                                  "sets": [{"reps": 5, "weight": 80, "unit": "kg", "rir": 2}, ...]}]}]}

A set has `reps` or `seconds`; `weight` is absent for bodyweight work. `per_hand` marks dumbbells
(the weight is one hand's), `added` marks load on top of bodyweight (a vest, a dumbbell on the hip),
`each_side` marks single-leg work. Every set keeps the unit it was lifted in; views convert to the
file's `unit`, which the runner chooses independently of miles or kilometers.

An exercise the program did not prescribe that day is logged with `prescribed: false`; one done in place
of a prescribed lift also carries `instead_of`. Neither counts as progress on the prescribed lift.

Estimated one-rep max uses Epley (1985): weight x (1 + reps / 30), counting reps in reserve as reps the
runner could still have done (Helms et al. 2016). It is an estimate, and it is skipped when reps plus
reps in reserve exceed ten, for bodyweight work and for load added to bodyweight.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import re

from . import strength as ST
from .plan import _check

SCHEMA_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "schema", "lifts.schema.json")

UNITS = ("kg", "lb")
KG_PER_LB = 0.45359237
EPLEY_MAX_REPS = 10          # reps + reps in reserve above this: no estimate (Epley drifts at high reps)
MAINTENANCE_PHASES = ("specific", "taper")
FLAT_PCT = 5.0               # a change under this, in percent, reads as holding steady (HEURISTIC)
STEP = {"kg": 2.5, "lb": 5.0}            # smallest load change on a bar or machine
STEP_HAND = {"kg": 2.0, "lb": 5.0}       # dumbbell steps
MAX_JUMP_PCT = 10.0          # advice never adds more than this in one step (HEURISTIC)
LABEL = {"squat": "squat", "hinge": "deadlift", "split": "split squat", "stepup": "step-up", "calf": "calf raise",
         "soleus": "bent-knee calf raise", "bridge": "hip thrust", "abductor": "hip abduction", "jump": "jump",
         "pogo": "pogo hops", "iso_split": "split-squat hold", "balance": "balance", "side_plank": "side plank",
         "dead_bug": "dead bug", "row": "row", "push": "push-up"}
MAIN_ORDER = ("squat", "hinge", "split", "stepup", "bridge", "calf", "soleus", "abductor", "row", "push",
              "jump", "pogo", "iso_split", "side_plank", "dead_bug", "balance")


def default_path(plan_path):
    return os.path.join(os.path.dirname(os.path.abspath(plan_path)), "lifts.json")


def empty(unit="kg"):
    return {"version": 1, "unit": unit, "sessions": []}


def default_unit(plan):
    """The weight unit for a new lifting log: the plan's override, else pounds with miles and kilograms with km."""
    from .units import weight_unit
    plan = plan or {}
    # a plan that names no units has always been shown in km, so its log stays in kg
    return (plan.get("athlete") or {}).get("weight_unit") or weight_unit(plan.get("units", "km"))


def choices(history):
    """exercise id -> the option the runner does for an "X or Y" exercise (see garmin_strength.OPTIONS)."""
    return dict((history or {}).get("choices") or {})


def load(path):
    if not path or not os.path.exists(path):
        return None
    with open(path) as fh:
        return json.load(fh)


def save(history, path):
    history["sessions"].sort(key=lambda s: s["date"])
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(history, fh, indent=1)
        fh.write("\n")
    os.replace(tmp, path)


def block_id(plan):
    return "%s %s" % (plan["race"]["date"], plan["race"]["name"])


# -- units ---------------------------------------------------------------------

def convert(weight, frm, to):
    if weight is None or frm == to or not frm:
        return weight
    return weight * KG_PER_LB if (frm, to) == ("lb", "kg") else weight / KG_PER_LB


def tidy(weight, unit):
    """Round for display: kg to 0.5, lb to 1."""
    if weight is None:
        return None
    v = round(weight * 2) / 2.0 if unit == "kg" else float(round(weight))
    return int(v) if v == int(v) else v


def fmt_weight(weight, unit, per_hand=False, added=False):
    if weight is None:
        return "bodyweight"
    return "%s%g %s%s" % ("+" if added else "", tidy(weight, unit), unit, " each hand" if per_hand else "")


# -- plain-language parsing ------------------------------------------------------

# (pattern, exercise id), checked in order: the first that matches the exercise name wins.
ALIASES = [
    (r"step[- ]?ups?", "stepup"),
    (r"iso(metric)?\b.*(split|lunge|hold)|split[- ]squat hold", "iso_split"),
    (r"split[- ]?squat|lunges?|bulgarian|rear[- ]foot|rfess", "split"),
    (r"box jumps?|squat jumps?|jumps?", "jump"),
    (r"pogos?|hops?", "pogo"),
    (r"hip thrusts?|hip raises?|glute bridges?|bridges?", "bridge"),
    (r"seated calf|bent[- ]knee calf|soleus", "soleus"),
    (r"calf|calves", "calf"),
    (r"abduct\w*|clams?", "abductor"),
    (r"balance", "balance"),
    (r"side[- ]?planks?", "side_plank"),
    (r"dead[- ]?bugs?", "dead_bug"),
    (r"rows?", "row"),
    (r"push[- ]?ups?|press[- ]?ups?|bench( press)?", "push"),
    (r"squats?|leg press", "squat"),
    (r"deadlifts?|\brdls?\b|romanian|hinge|good mornings?", "hinge"),
]

_UNIT = r"(kg|kgs|kilos?|kilograms?|lb|lbs|pounds?)"
_NUM = r"(\d+(?:\.\d+)?)"
_STOP = {"and", "or", "the", "a", "an", "of", "on", "with", "under", "onto", "down", "control", "s", "slow",
         "each", "side", "foot", "knee", "height", "sturdy", "table", "chair", "step", "off", "3"}


def _unit(text):
    if not text:
        return None
    return "kg" if text.startswith("k") else "lb"


def _tokens(text):
    return set(w for w in re.findall(r"[a-z]+", text.lower()) if w not in _STOP and len(w) > 1)


def resolve(name, session=None):
    """(exercise id, prescribed?) for what the runner called the exercise, matched against the day's session."""
    low = name.lower().strip()
    ids = [ex for pat, ex in ALIASES if re.search(r"\b(?:%s)" % pat, low)]
    prescribed = [x for x in (session or {}).get("exercises", [])]
    for ex in ids:
        if any(x["id"] == ex for x in prescribed):
            return ex, True
    # the runner may use the prescribed name itself ("split squat" for a rear-foot-elevated split squat)
    words = _tokens(low)
    best, score = None, 0
    for x in prescribed:
        names = [x["name"]] + list((x.get("alternatives") or {}).values())
        s = max(len(words & _tokens(n)) for n in names)
        if s > score:
            best, score = x, s
    if best and score >= min(2, len(words)):
        return best["id"], True
    if ids:
        return ids[0], False
    slug = re.sub(r"[^a-z0-9]+", "-", low).strip("-") or "exercise"
    return "other:" + slug, False


def parse_exercise(text, unit=None, session=None):
    """One exercise in plain language -> {"id", "name", "prescribed", "sets", "issues"[, "instead_of"]}.

    Understands, in any order: "3x6" (sets x reps), "3 x 30 s" (holds), "60 kg x 5, 62.5 x 5" (weight x reps
    per set), "reps 6, 6, 5" or "6/6/5", "at 135" / "@ 60 kg" / "with 16 kg dumbbells", "bodyweight",
    "+10 kg" (added to bodyweight), "each hand", "each side", "2 left" / "2 in reserve" / "rir 2" / "rpe 8" /
    "to failure", "last set" (reps in reserve applies to the last set only; this is also the default),
    "every set", and "X instead of Y". Numbers it cannot place go to `issues` for the coach to ask about.
    """
    raw = text.strip()
    low = raw.lower().replace("×", "x")
    issues = []
    instead = None
    m = re.search(r"\b(?:instead of|in place of|for)\s+(?:the\s+)?([a-z][a-z \-]+?)(?=[,;:]|\s+\d|$)", low)
    if m and re.search(r"instead of|in place of", m.group(0)):
        instead = resolve(m.group(1), session)[0]
        low = low[:m.start()] + low[m.end():]
    head = re.split(r"[:,]|\s(?=\d)|\s(?=[@+])|\s(?=at\s+\d)|\s(?=(?:with|holding|using)\s+\d)|\s(?=bodyweight|bw\b)", low, maxsplit=1)[0]
    name = re.sub(r"\s+", " ", head).strip(" -") or raw
    rest = low[len(head):]
    ex_id, prescribed = resolve(name, session)
    if instead:
        # "leg press instead of squat": a substitute, kept apart from every prescribed lift
        ex_id = "other:" + (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "exercise")

    per_hand = bool(re.search(r"each hand|per hand|in each hand|dumbbells|pair of|\bdbs\b", rest + " " + name))
    each_side = bool(re.search(r"each (side|leg|arm)|per (side|leg|arm)|a (side|leg)", rest))
    bodyweight = bool(re.search(r"\bbw\b|bodyweight|body weight|no weight|unweighted", rest))
    added = bool(re.search(r"\+\s*\d|vest|backpack|added", rest))

    # the load
    weight, wunit = None, None
    m = re.search(r"(?:@|\bat\b|\bwith\b|\bholding\b|\busing\b|w/|\+)\s*(?:a\s+|two\s+|the\s+)?" + _NUM + r"\s*" + _UNIT + r"?", rest)
    if m:
        weight, wunit = float(m.group(1)), _unit(m.group(2))
    # weight x reps for each set ("60 kg x 5, 62.5 x 5, 65x4"): the first number is a weight when it carries
    # a unit or a decimal, or is above 10
    sets = []
    pairs = re.findall(_NUM + r"\s*" + _UNIT + r"?\s*x\s*(\d+)(?!\s*(?:s|sec|secs|seconds)\b)", rest)
    if pairs and any(u or "." in w or float(w) > 10 for w, u, _ in pairs) and not m:
        for w, u, r in pairs:
            wunit = _unit(u) or wunit
            sets.append({"reps": int(r), "weight": float(w), "_u": _unit(u)})
    else:
        sxr = re.search(r"(\d+)\s*x\s*(\d+)\s*(s|sec|secs|seconds)?\b", rest)
        reps_list = re.search(r"reps?\s*((?:\d+\s*[,/]\s*)+\d+)|\b((?:\d+\s*/\s*)+\d+)\b"
                              r"|((?:\d+\s*,\s*)+\d+)(?=\s*(?:reps?\s*)?(?:@|at\b|with\b))", rest)
        if sxr:
            n, k = int(sxr.group(1)), int(sxr.group(2))
            sets = [{("seconds" if sxr.group(3) else "reps"): k} for _ in range(n)]
        elif reps_list:
            sets = [{"reps": int(x)} for x in re.findall(r"\d+", next(g for g in reps_list.groups() if g))]
        else:
            hold = re.search(r"(\d+)\s*(s|sec|secs|seconds)\b", rest)
            single = re.search(r"(\d+)\s*reps?\b", rest)
            if hold:
                sets = [{"seconds": int(hold.group(1))}]
            elif single:
                sets = [{"reps": int(single.group(1))}]
        for s in sets:
            if weight is not None:
                s["weight"] = weight
    if not sets:
        issues.append("no sets found: say sets x reps (3x6), each set's weight x reps, or a hold time")

    # reps in reserve
    rir = None
    m = re.search(r"rir\s*(\d+)|(\d+)\s*(?:reps?\s*)?(?:left|in reserve|in the tank|more)\b", rest)
    if m:
        rir = int(m.group(1) or m.group(2))
    m = re.search(r"rpe\s*(\d+(?:\.5)?)", rest)
    if m and rir is None:
        rir = max(0, int(round(10 - float(m.group(1)))))
    if re.search(r"to failure|failed|couldn'?t finish|nothing left", rest):
        rir = 0
    if rir is not None and sets:
        targets = sets if re.search(r"every set|all sets|each set|all of them", rest) else sets[-1:]
        for s in targets:
            s["rir"] = rir

    unit_used = wunit or unit
    for s in sets:
        u = s.pop("_u", None) or unit_used
        if "weight" in s:
            if bodyweight and not added:
                del s["weight"]
                continue
            s["weight"] = tidy(s["weight"], "kg")       # 0.5 steps keep 62.5 and drop float noise
            if not u and not any(i.startswith("no unit") for i in issues):
                issues.append("no unit for %g: say kg or lb" % s["weight"])
            s["unit"] = u or "kg"
            if per_hand:
                s["per_hand"] = True
            if added or bodyweight:
                s["added"] = True
        if each_side:
            s["each_side"] = True
    if weight is None and not sets_have_weight(sets) and not bodyweight:
        loose = re.findall(r"(?<![x\d.])(\d{2,3}(?:\.\d+)?)(?!\s*(?:x|s|sec|reps?|left|in reserve|more|/))", rest)
        if loose:
            issues.append("unplaced number%s %s: is that the weight?" % ("s" if len(loose) > 1 else "", ", ".join(loose)))
    out = {"id": ex_id, "name": _pretty(name), "prescribed": prescribed, "sets": sets, "issues": issues}
    match = next((x for x in (session or {}).get("exercises", []) if prescribed and x["id"] == ex_id), None)
    if match:
        # one series per prescribed lift: keep the program's name, and the runner's words beside it
        out["name"] = match["name"]
        out["target"] = dict((k, match[k]) for k in ("sets", "reps", "rir") if k in match)
        if _pretty(name).lower() != match["name"].lower():
            out["said"] = _pretty(name)
    if instead:
        out["instead_of"] = instead
        out["prescribed"] = False
    return out


def sets_have_weight(sets):
    return any("weight" in s for s in sets)


def _pretty(name):
    return name[:1].upper() + name[1:]


def parse(texts, unit=None, session=None):
    """Several exercises: a list of strings, or one string with exercises separated by ';' or new lines."""
    if isinstance(texts, str):
        texts = [texts]
    chunks = [c for t in texts for c in re.split(r"[;\n]+", t) if c.strip()]
    return [parse_exercise(c, unit, session) for c in chunks]


# -- Garmin exercise sets ----------------------------------------------------------

def from_garmin(body, session=None, unit="kg", min_probability=80):
    """Garmin's exerciseSets (get_activity_exercise_sets, passed through unchanged by garmin_mcp) -> exercises.

    Garmin sends weight in grams, -1 or null for unweighted; repetitionCount is null for timed sets; REST
    sets sit between active ones. The watch guesses the exercise and the rep count, so every exercise
    carries the watch's guess and any doubt in `issues`; the coach confirms with the runner before saving.
    """
    if isinstance(body, str):
        body = json.loads(body)
    rows = body.get("exerciseSets") if isinstance(body, dict) else body
    groups = []
    for s in rows or []:
        if s.get("setType") != "ACTIVE":
            continue
        ex = (s.get("exercises") or [{}])[0] or {}
        key = (ex.get("category") or "UNKNOWN", ex.get("name") or ex.get("category") or "UNKNOWN")
        if not groups or groups[-1]["key"] != key:
            groups.append({"key": key, "sets": [], "doubt": []})
        g = groups[-1]
        grams = s.get("weight")
        st = {}
        if s.get("repetitionCount") is not None:
            st["reps"] = int(s["repetitionCount"])
        elif s.get("duration"):
            st["seconds"] = int(round(float(s["duration"])))
        if grams is not None and grams > 0:
            st["weight"] = tidy(convert(grams / 1000.0, "kg", unit), unit)
            st["unit"] = unit
        g["sets"].append(st)
        prob = ex.get("probability")
        if prob is not None and prob < min_probability:
            g["doubt"].append(int(prob))
    out = []
    by_cat = {}
    for x in (session or {}).get("exercises", []):
        by_cat.setdefault(x.get("garmin_category"), []).append(x)
    for g in groups:
        cat, gname = g["key"]
        readable = gname.replace("_", " ").lower()
        issues = []
        if cat == "UNKNOWN":
            issues.append("the watch did not name this exercise")
        if g["doubt"]:
            issues.append("the watch was unsure what this was (%d%% confident)" % min(g["doubt"]))
        if any("reps" not in s and "seconds" not in s for s in g["sets"]):
            issues.append("a set has no rep count")
        matches = by_cat.get(cat, [])
        if len(matches) == 1:
            ex_id, prescribed = matches[0]["id"], True
        else:
            ex_id, prescribed = resolve(readable, session)
            if len(matches) > 1:
                issues.append("more than one prescribed exercise is %s: which was it?" % cat.lower())
        out.append({"id": ex_id, "name": _pretty(readable), "prescribed": prescribed, "sets": g["sets"],
                    "issues": issues + ["watch-detected: confirm the exercise, reps and weight"],
                    "garmin": {"category": cat, "name": gname}})
    return out


# -- recording -----------------------------------------------------------------

def _week_of(plan, date):
    for w in plan.get("weeks", []):
        if w["start"] <= date <= (dt.date.fromisoformat(w["start"]) + dt.timedelta(days=6)).isoformat():
            return w
    return None


def record(history, plan, date, exercises, source="chat", activity_id=None, note=None):
    """Add or replace one day's lifts. Exercises logged again on the same day replace their earlier entry."""
    sess = ST.for_date(plan, date) if plan else None
    week = _week_of(plan, date) if plan else None
    entry = next((s for s in history["sessions"] if s["date"] == date), None)
    if entry is None:
        entry = {"date": date, "exercises": []}
        history["sessions"].append(entry)
    if plan:
        entry["block"] = block_id(plan)
    if week:
        entry["phase"] = week["phase"]
    if sess:
        entry["stage"] = sess.get("stage")
        entry["planned"] = True
        if "lighter" in sess.get("title", ""):
            entry["variant"] = "B"
    else:
        entry["planned"] = False
    entry["source"] = source
    if activity_id:
        entry["garmin_activity_id"] = activity_id
    if note:
        entry["note"] = note
    for ex in exercises:
        clean = dict((k, v) for k, v in ex.items() if k not in ("issues", "garmin") or (k == "garmin" and v))
        if not sess:
            clean["prescribed"] = False
        entry["exercises"] = [e for e in entry["exercises"] if e["id"] != clean["id"]] + [clean]
    history["sessions"].sort(key=lambda s: s["date"])
    return entry


def main_rir(entry, sess):
    """Reps in reserve on the last set of the session's main lift, for the plan's progression rule."""
    main = next((x for x in (sess or {}).get("exercises", []) if x.get("lower") and "rir" in x), None)
    if not main:
        return None
    ex = next((e for e in entry["exercises"] if e["id"] == main["id"] and e.get("prescribed")), None)
    if not ex or not ex["sets"]:
        return None
    return ex["sets"][-1].get("rir")


def from_plan_loads(plan, unit=None):
    """Older plans stored one free-text string per exercise in log.loads ("60 kg x 5"). Read them as sets."""
    out = []
    for s in (plan.get("strength") or {}).get("sessions", []):
        loads = (s.get("log") or {}).get("loads") or {}
        if not loads:
            continue
        exercises = []
        for ex_id, txt in loads.items():
            parsed = parse_exercise("%s %s" % (ex_id, txt), unit, s)
            parsed["id"] = ex_id if ex_id in ST.EXERCISES else parsed["id"]
            parsed["prescribed"] = any(x["id"] == ex_id for x in s["exercises"])
            parsed["name"] = next((x["name"] for x in s["exercises"] if x["id"] == ex_id), parsed["name"])
            parsed["text"] = txt
            parsed.pop("issues", None)
            exercises.append(parsed)
        out.append({"date": s["date"], "block": block_id(plan), "phase": s.get("phase"), "stage": s.get("stage"),
                    "planned": True, "source": "plan", "exercises": exercises})
    return out


def history_for(plan, path=None, unit=None):
    """The lifting history: lifts.json, plus any older free-text loads in the plan it does not already have.

    A lifts.json keeps the unit it names. Without one, the unit is the plan's (default_unit). Older free-text
    loads with no unit of their own were written when kilograms were the default, so they are read as kg
    (each set records its unit, so they are converted, never relabeled)."""
    history = load(path) or empty(unit or default_unit(plan))
    have = set(s["date"] for s in history["sessions"])
    for s in from_plan_loads(plan, history.get("unit")) if plan else []:
        if s["date"] not in have:
            history["sessions"].append(s)
    history["sessions"].sort(key=lambda s: s["date"])
    return history


def problems(history):
    """Schema errors, then the checks a schema cannot express."""
    with open(SCHEMA_PATH) as fh:
        schema = json.load(fh)
    errors = []
    _check(history, schema, schema, "lifts", errors)
    if history.get("unit") not in UNITS:
        errors.append("unit must be kg or lb")
    for s in history.get("sessions", []):
        try:
            dt.date.fromisoformat(s["date"])
        except (KeyError, ValueError):
            errors.append("session without a valid date: %r" % s.get("date"))
            continue
        for e in s.get("exercises", []):
            for i, st in enumerate(e.get("sets", []), 1):
                where = "%s %s set %d" % (s["date"], e.get("id"), i)
                if "reps" not in st and "seconds" not in st:
                    errors.append(where + ": needs reps or seconds")
                if "weight" in st and (st.get("unit") not in UNITS or st["weight"] < 0):
                    errors.append(where + ": weight needs a unit (kg or lb) and cannot be negative")
                if "rir" in st and not 0 <= st["rir"] <= 10:
                    errors.append(where + ": reps in reserve must be 0 to 10")
    return errors


# -- progress --------------------------------------------------------------------

def e1rm(weight, reps, rir=None, added=False):
    """Epley estimate, counting reps in reserve. None when it would not be meaningful."""
    if weight is None or not reps or added:
        return None
    total = reps + (rir or 0)
    if total > EPLEY_MAX_REPS:
        return None
    return weight if total == 1 else weight * (1 + total / 30.0)


def _top(ex, unit):
    """The best working set of one exercise on one day: heaviest, then most reps."""
    best = None
    for s in ex.get("sets", []):
        w = convert(s.get("weight"), s.get("unit"), unit) if "weight" in s else None
        key = (w if w is not None else -1, s.get("reps") or 0, s.get("seconds") or 0)
        if best is None or key > best[0]:
            best = (key, s, w)
    if not best:
        return None
    _, s, w = best
    rir = s.get("rir")
    if rir is None:
        rir = next((x.get("rir") for x in reversed(ex["sets"]) if x.get("rir") is not None), None)
    return {"weight": tidy(w, unit), "reps": s.get("reps"), "seconds": s.get("seconds"), "rir": rir,
            "per_hand": bool(s.get("per_hand")), "added": bool(s.get("added")), "each_side": bool(s.get("each_side")),
            "sets": len(ex["sets"]), "e1rm": tidy(e1rm(w, s.get("reps"), rir, s.get("added")), unit)}


def set_text(p, unit):
    if p["weight"] is None:
        n = ("%d s" % p["seconds"]) if p.get("seconds") else ("%d reps" % (p["reps"] or 0))
        return "%s%s" % (n, " each side" if p.get("each_side") else "")
    reps = ("%d s" % p["seconds"]) if p.get("seconds") else str(p["reps"])
    return "%s x %s" % (fmt_weight(p["weight"], unit, p.get("per_hand"), p.get("added")), reps)


def progress(history, plan=None, unit=None, everything=False):
    """Per lift: one point per session, with the best working set, plus a summary that compares like with like."""
    unit = unit or history.get("unit") or "kg"
    block = block_id(plan) if plan and not everything else None
    series = {}
    for s in history.get("sessions", []):
        if block and s.get("block") not in (block, None):
            continue
        for ex in s.get("exercises", []):
            top = _top(ex, unit)
            if not top:
                continue
            key = (ex["id"], ex.get("name") or ex["id"], bool(ex.get("prescribed")), ex.get("instead_of"))
            point = dict(top, date=s["date"], phase=s.get("phase"), target=(ex.get("target") or {}).get("reps"))
            series.setdefault(key, []).append(point)
    lifts, other = [], []
    for (ex_id, name, prescribed, instead), pts in series.items():
        pts.sort(key=lambda p: p["date"])
        item = summarize(ex_id, name, pts, unit)
        if prescribed:
            lifts.append(item)
        else:
            item["instead_of"] = instead
            if instead:
                item["instead_of_label"] = LABEL.get(instead, instead)
            other.append(item)
    order = dict((k, i) for i, k in enumerate(MAIN_ORDER))
    lifts.sort(key=lambda x: (order.get(x["id"], 99), x["name"]))
    other.sort(key=lambda x: x["name"])
    return {"unit": unit, "block": block, "lifts": lifts, "other": other,
            "estimate_note": "Estimated one-rep max: Epley, weight x (1 + (reps + reps in reserve) / 30). "
                             "An estimate, not a test; left out above %d reps, for bodyweight work and for load "
                             "added to bodyweight." % EPLEY_MAX_REPS}


def summarize(ex_id, name, pts, unit):
    """Last session, best working set and change since the start. Rep targets change between phases (and between
    the heavier and lighter session), so best and change compare sessions lifted against the same rep target as
    the last one; the estimate bridges rep targets where it is valid."""
    kind = "weight" if any(p["weight"] is not None for p in pts) else ("seconds" if any(p.get("seconds") for p in pts) else "reps")
    usable = [p for p in pts if p["weight"] is not None] if kind == "weight" else pts

    def val(p):
        return p["weight"] if kind == "weight" else (p.get("seconds") or 0) if kind == "seconds" else (p["reps"] or 0)

    last = usable[-1]
    alike = [p for p in usable if p.get("target") == last.get("target")]
    first = alike[0]
    best = max(alike, key=lambda p: (val(p), p.get("reps") or 0))
    out = {"id": ex_id, "name": name, "kind": kind, "points": pts, "start": first, "last": last, "best": best,
           "sessions": len(pts), "rep_target": last.get("target")}
    targets_seen = []
    for p in usable:
        if p.get("target") and p["target"] not in targets_seen:
            targets_seen.append(p["target"])
    if len(targets_seen) > 1:
        out["targets_note"] = "rep targets this block: %s; best and change compare sessions at %s" % (
            ", ".join(targets_seen), last.get("target"))
    estimated = [p for p in usable if p.get("e1rm")]
    if len(estimated) >= 2 and estimated[0]["e1rm"] != estimated[-1]["e1rm"] or (
            len(estimated) >= 2 and len(targets_seen) > 1):
        out["e1rm_change"] = "estimated 1RM %g to %g %s" % (estimated[0]["e1rm"], estimated[-1]["e1rm"], unit)
    if len(alike) < 2:
        out["change"] = "first session at %s: %s" % (last.get("target") or "this target", set_text(last, unit)) \
            if len(usable) > 1 else "first session logged: %s" % set_text(last, unit)
        out["trend"] = "new"
        return out
    d = val(last) - val(first)
    pct = 100.0 * d / val(first) if val(first) else 0.0
    unit_word = unit if kind == "weight" else "s" if kind == "seconds" else "reps"
    out["change"] = "%s to %s (%s%g %s)" % (set_text(first, unit), set_text(last, unit), "+" if d >= 0 else "-",
                                           abs(tidy(d, unit) if kind == "weight" else d), unit_word)
    recent = alike[-2:]
    flat = abs(100.0 * (val(recent[-1]) - val(recent[0])) / (val(recent[0]) or 1)) < FLAT_PCT
    if all(p.get("phase") in MAINTENANCE_PHASES for p in recent) and flat:
        out["trend"] = "maintenance"
        out["trend_text"] = "holding steady in the %s phase: planned maintenance, not a stall" % recent[-1]["phase"]
    elif abs(pct) < FLAT_PCT:
        out["trend"] = "flat"
    else:
        out["trend"] = "up" if d > 0 else "down"
    return out


# -- advice for the next session ---------------------------------------------------

def _range(reps):
    nums = [int(x) for x in re.findall(r"\d+", reps or "")]
    return (nums[0], nums[-1]) if nums else (None, None)


def _round(weight, step, how):
    k = weight / step
    k = int(k + 0.999999) if how == "up" else int(k + 1e-9) if how == "down" else int(round(k))
    return k * step


MAINTENANCE_STAGES = ("maintain", "maintain_heavy")


def suggest(history, item, unit=None, cut=False, before=None, stage=None):
    """What to lift next time on one prescribed exercise, from its last logged session.

    Returns {"text": "62.5 kg", "why": "..."} or None when there is nothing logged to go on. The
    soreness rule wins: a session cut after soreness holds the load, and a maintenance session (specific
    and taper phases) keeps the load with fewer sets rather than adding to it.
    """
    unit = unit or history.get("unit") or "kg"
    found = []
    for s in sorted(history.get("sessions", []), key=lambda s: s["date"], reverse=True):
        if before and s["date"] >= before:
            continue
        ex = next((e for e in s.get("exercises", []) if e["id"] == item["id"] and e.get("prescribed")), None)
        if ex and ex.get("sets"):
            other = any(x.get("unit") not in (None, unit) for x in ex["sets"] if x.get("weight") is not None)
            found.append((s, _top(ex, unit), ex.get("target") or {}, other))
    if not found:
        return None
    # like with like: the last time this lift was done against the same rep target, else the last time at all
    last = next((f for f in found if f[2].get("reps") == item.get("reps")), found[0])
    s, p, then, converted = last
    lo, hi = _range(item.get("reps"))
    # judge the last session against what it asked for (a cut session asked for more in reserve)
    target = then.get("rir", item.get("rir"))
    same_scheme = not then.get("reps") or _range(then["reps"]) == (lo, hi)
    when = s["date"]
    if p["weight"] is None and "rir" not in item:
        # jumps, hops, holds and core work: the prescription is the target, done crisply, not harder each time
        reps = item.get("reps", "")
        return {"text": reps if reps.endswith("s") else reps + " reps", "why": "last time %s on %s; as prescribed" % (set_text(p, unit), when)}
    if p["weight"] is None:
        if item.get("reps", "").endswith("s") or p.get("seconds"):
            return {"text": item["reps"], "why": "last time %s on %s" % (set_text(p, unit), when)}
        aim = min(hi or p["reps"], (p["reps"] or 0) + 1) if not cut else p["reps"]
        why = "last time %s on %s" % (set_text(p, unit), when)
        if p["reps"] and hi and p["reps"] >= hi and not cut:
            return {"text": "%d reps, slower lowering" % hi, "why": why + "; top of the range, so make each rep harder"}
        return {"text": "%d reps" % aim, "why": why}
    w, q, r = p["weight"], p.get("rir"), p.get("reps") or 0
    step = (STEP_HAND if p.get("per_hand") else STEP)[unit]
    was = "last time %s with %s in reserve on %s" % (set_text(p, unit), "?" if q is None else q, when)
    if cut:
        new, why = w, was + "; this session was cut after soreness, so hold the load"
    elif stage in MAINTENANCE_STAGES and same_scheme:
        new, why = w, was + "; maintenance phase: same load, fewer sets, so the legs stay fresh for running"
    elif same_scheme and (lo is None or lo <= r <= hi or (then.get("reps") and r < lo)):
        if q is None:
            new, why = w, was + "; no reps in reserve logged, so repeat it and note how many were left"
        elif target is not None and q >= target + 2:
            new, why = max(w + step, _round(w * 1.05, step, "nearest")), was + " (target %d): add about 5%%" % target
        elif target is not None and q < target:
            new, why = w, was + " (target %d): harder than prescribed, so hold the load" % target
        elif hi and r >= hi:
            new, why = w + step, was + "%s: top of the rep range, so add the smallest step" % (
                " (target %d)" % target if target is not None else "")
        else:
            new, why = w, was + ": same load, aim for one more rep"
    else:
        est = e1rm(w, r, q, p.get("added"))
        aim = item.get("rir", target)
        if est and aim is not None:
            new = _round(est / (1 + ((lo + hi) / 2.0 + aim) / 30.0), step, "down")
            why = was + "; the rep range changed to %s, so this is estimated from that set (Epley)" % item["reps"]
        else:
            new, why = w, was + "; the rep range changed to %s: start there and adjust to leave %s in reserve" % (
                item["reps"], target if target is not None else "the prescribed reps")
    if new > w:      # never more than about 10% at once, but always allow the smallest step
        new = min(new, max(w + step, _round(w * (1 + MAX_JUMP_PCT / 100.0), step, "down")))
    # a load the gym can make. A weight logged in the other unit lands off the grid (85 kg is 187 lb), so a
    # hold rounds down to the step and an increase goes to at least the next step up.
    if converted:
        new = max(_round(new, step, "nearest"), _round(w, step, "down") + step) if new > w else _round(new, step, "down")
    new = max(new, 0)
    return {"text": fmt_weight(new, unit, p.get("per_hand"), p.get("added")), "weight": tidy(new, unit), "unit": unit,
            "per_hand": bool(p.get("per_hand")), "added": bool(p.get("added")), "why": why}


def targets(history, sess, unit=None):
    """exercise id -> suggestion, for every prescribed exercise with something logged."""
    out = {}
    if not history:
        return out
    for x in sess.get("exercises", []):
        t = suggest(history, x, unit, cut=bool(sess.get("cut")), before=sess["date"], stage=sess.get("stage"))
        if t:
            out[x["id"]] = t
    return out


# -- output --------------------------------------------------------------------

def entry_text(exercises, unit=None):
    lines = []
    for e in exercises:
        sets = []
        for s in e["sets"]:
            n = ("%d s" % s["seconds"]) if "seconds" in s else ("%d" % s.get("reps", 0))
            w = fmt_weight(convert(s.get("weight"), s.get("unit"), unit or s.get("unit")), unit or s.get("unit"),
                           s.get("per_hand"), s.get("added")) if "weight" in s else "bodyweight"
            sets.append("%s x %s%s%s" % (w, n, " each side" if s.get("each_side") else "",
                                          (", %d in reserve" % s["rir"]) if "rir" in s else ""))
        tag = "" if e.get("prescribed") else (" (instead of the %s, not counted as progress on it)" % LABEL.get(e["instead_of"], e["instead_of"])
                                              if e.get("instead_of") else " (not in the program today)")
        lines.append("%s [%s]%s: %s" % (e["name"], e["id"], tag, "; ".join(sets) or "no sets"))
        for i in e.get("issues", []):
            lines.append("    check: " + i)
    return "\n".join(lines)


def progress_text(prog):
    lines = ["Lifting progress (%s)%s" % (prog["unit"], (", " + prog["block"]) if prog.get("block") else "")]
    if not prog["lifts"] and not prog["other"]:
        lines.append("  nothing logged yet")
    for x in prog["lifts"]:
        lines.append("  %s: %d session%s. Last %s (%s); best %s; %s." % (
            x["name"], x["sessions"], "" if x["sessions"] == 1 else "s", set_text(x["last"], prog["unit"]),
            x["last"]["date"], set_text(x["best"], prog["unit"]), x["change"]))
        if x.get("e1rm_change"):
            lines.append("    %s (an estimate)" % x["e1rm_change"])
        if x.get("targets_note"):
            lines.append("    " + x["targets_note"])
        if x.get("trend_text"):
            lines.append("    " + x["trend_text"])
    for x in prog["other"]:
        lines.append("  %s (not in the program%s): last %s on %s" % (
            x["name"], ", instead of the " + x["instead_of_label"] if x.get("instead_of") else "", set_text(x["last"], prog["unit"]),
            x["last"]["date"]))
    if any(x.get("e1rm_change") for x in prog["lifts"]):
        lines.append("  " + prog["estimate_note"])
    return "\n".join(lines)


def week_text(history, start, end, unit=None):
    """For the weekly review: what was lifted between two dates."""
    unit = unit or history.get("unit") or "kg"
    lines = []
    for s in history.get("sessions", []):
        if start <= s["date"] <= end:
            lines.append("%s%s" % (s["date"], "" if s.get("planned") else " (extra session)"))
            for e in s["exercises"]:
                p = _top(e, unit)
                if p:
                    lines.append("  %s: %d set%s, best %s%s" % (e["name"], p["sets"], "" if p["sets"] == 1 else "s",
                                                             set_text(p, unit),
                                                             "" if e.get("prescribed") else " (not counted as progress)"))
    return "\n".join(lines) or "no lifts logged %s to %s" % (start, end)


CSV_FIELDS = ("date", "block", "phase", "stage", "exercise_id", "exercise", "prescribed", "instead_of", "set",
              "reps", "seconds", "weight", "unit", "per_hand", "added_to_bodyweight", "each_side", "rir", "source", "note")


def to_csv(history):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CSV_FIELDS)
    for s in sorted(history.get("sessions", []), key=lambda s: s["date"]):
        for e in s.get("exercises", []):
            for i, st in enumerate(e.get("sets", []), 1):
                w.writerow([s["date"], s.get("block", ""), s.get("phase", ""), s.get("stage", ""), e["id"],
                            e.get("name", ""), "yes" if e.get("prescribed") else "no", e.get("instead_of", ""), i,
                            st.get("reps", ""), st.get("seconds", ""), st.get("weight", ""), st.get("unit", ""),
                            "yes" if st.get("per_hand") else "", "yes" if st.get("added") else "",
                            "yes" if st.get("each_side") else "", st.get("rir", ""), s.get("source", ""),
                            e.get("note", "") or s.get("note", "")])
    return buf.getvalue()


def snapshot_block(history, plan, today):
    """For the dashboard: this block's progress and the next session's targets."""
    prog = progress(history, plan)
    nxt = next((s for s in (plan.get("strength") or {}).get("sessions", [])
                if s["date"] >= today.isoformat() and s.get("status") == "planned"), None)
    prog["next_targets"] = targets(history, nxt) if nxt else {}
    prog["next_date"] = nxt["date"] if nxt else None
    prog["phases"] = [{"n": w["n"], "phase": w["phase"], "start": w["start"]} for w in plan.get("weeks", [])]
    prog["logged_sessions"] = sum(1 for s in history.get("sessions", []) if s.get("block") in (prog["block"], None))
    return prog
