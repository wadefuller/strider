"""An optional strength program built around the goal race.

Everything here is deterministic: the strength-program skill interviews the runner and
checks their health, then this module turns the answers into dated sessions in
`plan["strength"]`. Running always wins: a strength session never lands the day before a
key session, test, long run or race, never on a long-run or race day, and lower-body work
stops ten days before the race. Where the week has no room, strength is cut, not running.

Reasoning and sources are in docs/methodology.md ("Strength program"). Thresholds marked
HEURISTIC there are coaching judgment, not study results.
"""
from __future__ import annotations

import datetime as dt

from .plan import WEEKDAYS, all_days

EQUIPMENT = ("gym", "home", "bodyweight")
EXPERIENCE = ("none", "some", "regular")
LIMITERS = ("late_fade", "hills", "speed", "durability", "general")
TRACKS = ("heavy", "progressive", "foundation")
PAIN_TRENDS = ("none", "settling", "steady", "rising")
CLEARANCE = ("pregnancy", "postpartum", "heart", "blood_pressure", "surgery", "clinician_restriction", "other")

LOWER_CUTOFF_DAYS = 10      # last lower-body session at least this many days before the race (HEURISTIC)
QUIET_DAYS = 3              # no strength at all in the last three days (HEURISTIC)
NOVICE_RUNWAY_WEEKS = 6     # a non-lifter needs this many weeks before the cutoff to progress past low-soreness work (HEURISTIC)
TECHNIQUE_WEEKS = {"none": 3, "some": 2}   # light technique weeks before loading (HEURISTIC)
MIN_GAP_DAYS = 2            # strength sessions at least two days apart
WARMUP_MIN = 8
WORK_S = 40                 # assumed time under work per set, for fitting a session into the runner's minutes
SORENESS_CUT = 5            # next-day soreness at or above this (0-10) cuts the next lower-body session
DEMANDING = ("key", "test", "long", "race")

# Garmin exercise categories (connect.garmin.com/web-data/exercises/Exercises.json, checked 2026-12-31).
# create_strength_workout rejects any category not on Garmin's list, so only these are sent.
GARMIN_CATEGORIES = {
    "BANDED_EXERCISES", "BENCH_PRESS", "CALF_RAISE", "CORE", "DEADLIFT", "HIP_RAISE", "HIP_STABILITY", "LUNGE", "PLANK",
    "PLYO", "PUSH_UP", "ROW", "SQUAT", "SHOULDER_STABILITY", "TOTAL_BODY", "WARM_UP",
}

# id -> lower-body?, Garmin category, the exercise at each equipment level
EXERCISES = {
    "squat": (True, "SQUAT", {"gym": "Back squat or leg press", "home": "Goblet squat (dumbbell or kettlebell)",
                              "bodyweight": "Rear-foot-elevated split squat, 3 s down"}),
    "hinge": (True, "DEADLIFT", {"gym": "Trap-bar or Romanian deadlift", "home": "Dumbbell Romanian deadlift",
                                 "bodyweight": "Single-leg Romanian deadlift, slow"}),
    "split": (True, "LUNGE", {"gym": "Barbell or dumbbell split squat", "home": "Dumbbell split squat",
                              "bodyweight": "Split squat, 3 s down"}),
    "stepup": (True, "LUNGE", {"gym": "Weighted step-up, knee height", "home": "Dumbbell step-up, knee height",
                               "bodyweight": "Step-up onto a chair, step down under control"}),
    "calf": (True, "CALF_RAISE", {"gym": "Standing calf raise on a machine or Smith bar, 3 s down",
                                  "home": "Single-leg calf raise holding a dumbbell, 3 s down",
                                  "bodyweight": "Single-leg calf raise off a step, 3 s down"}),
    "soleus": (True, "CALF_RAISE", {"gym": "Seated calf raise, 3 s down", "home": "Bent-knee calf raise holding a dumbbell",
                                    "bodyweight": "Bent-knee single-leg calf raise off a step"}),
    "bridge": (True, "HIP_RAISE", {"gym": "Barbell hip thrust", "home": "Single-leg hip thrust, dumbbell on the hip",
                                   "bodyweight": "Single-leg hip raise, foot on a chair"}),
    "abductor": (True, "HIP_STABILITY", {"gym": "Cable hip abduction", "home": "Banded side-lying hip abduction",
                                         "bodyweight": "Side-lying hip abduction, slow"}),
    "jump": (True, "PLYO", {"gym": "Box jump, step down", "home": "Squat jump", "bodyweight": "Squat jump"}),
    "pogo": (True, "PLYO", {"gym": "Pogo hops", "home": "Pogo hops", "bodyweight": "Pogo hops"}),
    "iso_split": (True, "LUNGE", {"gym": "Isometric split-squat hold", "home": "Isometric split-squat hold",
                                  "bodyweight": "Isometric split-squat hold"}),
    "balance": (True, "HIP_STABILITY", {"gym": "Single-leg balance, eyes closed", "home": "Single-leg balance, eyes closed",
                                        "bodyweight": "Single-leg balance, eyes closed"}),
    "side_plank": (False, "PLANK", {"gym": "Side plank", "home": "Side plank", "bodyweight": "Side plank"}),
    "dead_bug": (False, "HIP_STABILITY", {"gym": "Dead bug", "home": "Dead bug", "bodyweight": "Dead bug"}),
    "row": (False, "ROW", {"gym": "Seated cable row", "home": "One-arm dumbbell row",
                           "bodyweight": "Inverted row under a sturdy table"}),
    "push": (False, "PUSH_UP", {"gym": "Push-up or dumbbell bench press", "home": "Push-up", "bodyweight": "Push-up"}),
}

# Single-leg or one-sided at every level, or only at the levels named.
EACH_SIDE = {"split", "stepup", "iso_split", "balance", "side_plank", "abductor",
             ("bodyweight", "squat"), ("bodyweight", "hinge"), ("home", "bridge"), ("bodyweight", "bridge"),
             ("home", "calf"), ("bodyweight", "calf"), ("bodyweight", "soleus")}

# What each limiter adds to a lower-body session (two accessory slots).
EMPHASIS = {
    "late_fade": ("soleus", "bridge"),
    "hills": ("stepup", "calf"),
    "speed": ("pogo", "calf"),
    "durability": ("calf", "abductor"),
    "general": ("calf", "bridge"),
}

# (exercise, sets, reps, reps in reserve, rest seconds). Reps can be a range or a hold such as "30 s".
# Session A is the heavier one and goes on the key-run day, after the run. Session B is lighter (step-ups rather than
# split squats, fewer sets, more reps in reserve) because it can sit two days before the next key run. HEURISTIC.
STAGES = {
    # runners who already lift
    "heavy": {"A": [("squat", 4, "3-5", 2, 180), ("hinge", 3, "3-5", 2, 180), ("jump", 3, "5", None, 60), "E1",
                    ("side_plank", 2, "30 s", None, 30)],
              "B": [("stepup", 3, "6-8", 3, 90), ("bridge", 3, "6-8", 3, 90), "E2", ("row", 2, "6-8", 2, 90),
                    ("dead_bug", 2, "8", None, 30)]},
    "maintain_heavy": {"A": [("squat", 2, "3-5", 3, 180), ("hinge", 2, "3-5", 3, 180), ("jump", 2, "5", None, 60), "E1",
                             ("side_plank", 2, "30 s", None, 30)]},
    # non-lifters with time to progress
    "technique": {"A": [("squat", 2, "10-12", 4, 75), ("hinge", 2, "10-12", 4, 75), "E1", ("side_plank", 2, "20 s", None, 30),
                        ("dead_bug", 2, "8", None, 30)],
                  "B": [("stepup", 2, "8-10", 4, 60), ("bridge", 2, "10-12", 4, 60), "E2", ("row", 2, "10-12", 3, 60)]},
    "build": {"A": [("squat", 3, "6-8", 3, 120), ("hinge", 3, "6-8", 3, 120), ("pogo", 2, "10", None, 60), "E1",
                    ("side_plank", 2, "30 s", None, 30)],
              "B": [("stepup", 2, "8-10", 3, 75), ("bridge", 3, "8-10", 3, 75), "E2", ("row", 2, "8-10", 2, 75)]},
    "maintain": {"A": [("squat", 2, "6-8", 3, 120), ("hinge", 2, "6-8", 3, 120), "E1", ("side_plank", 2, "30 s", None, 30)]},
    # low-soreness work for a non-lifter close to the race, or after a clinician's limits
    "foundation": {"A": [("calf", 2, "12-15", 3, 60), ("iso_split", 3, "30 s", None, 45), ("abductor", 2, "12-15", 3, 45),
                         ("side_plank", 2, "20-30 s", None, 30), ("balance", 2, "30 s", None, 20)],
                   "B": [("soleus", 2, "12-15", 3, 60), ("bridge", 2, "10-12", 3, 60), ("dead_bug", 2, "8", None, 30),
                         ("balance", 2, "30 s", None, 20)]},
    # the last days before the race: nothing that makes the legs sore
    "upper_core": {"A": [("row", 2, "8-10", 3, 60), ("push", 2, "8-10", 3, 60), ("side_plank", 2, "30 s", None, 30),
                         ("dead_bug", 2, "8", None, 30)]},
}

STAGE_TITLE = {"heavy": "heavy", "maintain_heavy": "heavy, maintenance", "technique": "technique",
               "build": "build", "maintain": "maintenance", "foundation": "low-soreness", "upper_core": "upper body and core"}


def _d(text):
    return dt.date.fromisoformat(text)


# -- health screen -------------------------------------------------------------

def screen(health, recovery_verdict=None, stale=False):
    """Decide whether a loaded program may be written at all.

    health: {"pain_level": 0-10, "pain_trend": none|settling|steady|rising,
             "needs_clearance": [CLEARANCE...], "cleared": bool, "clinician_limits": str}
    recovery_verdict: today's verdict from today.call (go, cap_firm, by_heart_rate, move, easy_instead, unknown).
    Returns {"status": clear|limited|hold|refresh, "reasons": [...], "start_easy": bool}.
    hold: no program; the skill refers the runner to a clinician. limited: low-soreness work only.
    refresh: Garmin data is stale; sync before prescribing.
    """
    health = health or {}
    reasons, status = [], "clear"
    level = int(health.get("pain_level") or 0)
    trend = health.get("pain_trend") or ("none" if not level else "steady")
    if trend == "rising" or (level >= 3 and trend != "settling") or level >= 5:
        return {"status": "hold", "start_easy": False, "reasons": [
            "current pain (%d/10, %s): a loaded program would train around a problem that needs a diagnosis. "
            "See a physical therapist or sports physician first; strength can start once they clear it." % (level, trend)]}
    needs = [x for x in health.get("needs_clearance") or [] if x]
    if needs and not health.get("cleared"):
        return {"status": "hold", "start_easy": False, "reasons": [
            "%s: these need a clinician's clearance before starting a strength program. Ask what is safe, "
            "then come back with any limits they give you." % ", ".join(sorted(set(needs)))]}
    if stale:
        return {"status": "refresh", "start_easy": False,
                "reasons": ["recovery data is stale: sync the watch and open Garmin Connect, then build the program"]}
    if level:
        status = "limited"
        reasons.append("pain at %d/10 and settling: low-soreness work only until it is gone" % level)
    if needs:
        status = "limited"
        reasons.append("cleared by a clinician%s: no heavy lifting in this block, and their limits come first"
                       % ((" with limits: " + health["clinician_limits"]) if health.get("clinician_limits") else ""))
    start_easy = recovery_verdict in ("move", "easy_instead")
    if start_easy:
        reasons.append("recovery is low today, so the first week is technique work whatever the track")
    return {"status": status, "reasons": reasons, "start_easy": start_easy}


# -- the program ---------------------------------------------------------------

def check_profile(profile):
    errors = []
    if profile.get("equipment") not in EQUIPMENT:
        errors.append("equipment must be one of %s" % ", ".join(EQUIPMENT))
    if profile.get("experience") not in EXPERIENCE:
        errors.append("experience must be one of %s" % ", ".join(EXPERIENCE))
    if profile.get("limiter", "general") not in LIMITERS:
        errors.append("limiter must be one of %s" % ", ".join(LIMITERS))
    days = profile.get("days") or []
    if not days or any(x not in WEEKDAYS for x in days):
        errors.append("days must be weekday names (%s)" % ", ".join(WEEKDAYS))
    if not 1 <= int(profile.get("sessions_per_week") or 0) <= 3:
        errors.append("sessions_per_week must be 1 to 3")
    if not 15 <= int(profile.get("minutes") or 0) <= 90:
        errors.append("minutes must be 15 to 90")
    return errors


def choose_track(profile, weeks_to_cutoff, screen_status="clear"):
    """heavy for regular lifters; progressive for a non-lifter with a long enough runway; else foundation."""
    if screen_status == "limited":
        return "foundation"
    if profile["experience"] == "regular":
        return "heavy"
    return "progressive" if weeks_to_cutoff >= NOVICE_RUNWAY_WEEKS else "foundation"


def stage_for(track, phase, week_index, days_to_race, experience, start_easy=False):
    """The session template for one week of the program. week_index counts from the program start (0)."""
    if days_to_race < LOWER_CUTOFF_DAYS:
        return "upper_core"
    if start_easy and week_index == 0 and track != "foundation":
        return "technique"
    if track == "heavy":
        return "heavy" if phase in ("base", "build") else "maintain_heavy"
    if track == "progressive":
        if week_index < TECHNIQUE_WEEKS.get(experience, 2):
            return "technique"
        return "build" if phase in ("base", "build") else "maintain"
    return "foundation"


def sessions_for_week(stage, phase, down_week, wanted):
    if stage == "upper_core":
        return 1
    if down_week or phase in ("specific", "taper"):
        return 1
    return min(wanted, 2 if stage != "foundation" else 3)


def _exercise(ex_id, sets, reps, rir, rest, equipment, cut=0):
    lower, cat, names = EXERCISES[ex_id]
    if equipment == "bodyweight" and ex_id in ("squat", "hinge", "split") and reps in ("3-5", "4-6"):
        reps, rir = "6-10", (rir - 1 if rir else rir)        # bodyweight cannot load heavy: harder sets, more reps
    item = {"id": ex_id, "name": names[equipment], "sets": max(1, sets - cut), "reps": reps, "rest_s": rest,
            "lower": lower, "garmin_category": cat,
            "alternatives": {}}
    for k, v in names.items():
        if k != equipment and v != names[equipment] and v not in item["alternatives"].values():
            item["alternatives"][k] = v
    if rir is not None:
        item["rir"] = rir + (1 if cut else 0)
    if not item["alternatives"]:
        del item["alternatives"]
    if ex_id in EACH_SIDE or (equipment, ex_id) in EACH_SIDE:
        item["each_side"] = True
    return item


def minutes_of(exercises):
    total = sum(x["sets"] * (WORK_S + x["rest_s"]) for x in exercises) / 60.0
    return int(round(WARMUP_MIN + total))


def build_session(stage, variant, profile, cut=0):
    template = STAGES[stage].get(variant) or STAGES[stage]["A"]
    e1, e2 = EMPHASIS[profile.get("limiter", "general")]
    out, seen = [], set()
    for row in template:
        if row in ("E1", "E2"):
            ex_id = e1 if row == "E1" else e2
            if ex_id in seen:
                continue
            light = stage in ("maintain", "maintain_heavy", "technique") or (variant == "B" and "B" in STAGES[stage])
            row = (ex_id, 2 if light else 3, "10" if ex_id == "pogo" else "8-12",
                   None if ex_id == "pogo" else (3 if variant == "B" else 2), 60)
        if row[0] in seen:
            continue
        seen.add(row[0])
        out.append(_exercise(row[0], row[1], row[2], row[3], row[4], profile["equipment"], cut))
    # fit the runner's minutes: drop from the end, keep the first two
    while len(out) > 2 and minutes_of(out) > int(profile["minutes"]):
        out.pop()
    return out


def _title(stage, exercises, variant="A"):
    if not any(x["lower"] for x in exercises):
        return "Strength: upper body and core"
    if variant == "B" and "B" in STAGES[stage]:
        return "Strength: %s, lighter legs and core" % STAGE_TITLE[stage]
    return "Strength: %s, legs and core" % STAGE_TITLE[stage]


def _blocked(plan):
    """date -> why a strength session cannot go there."""
    race = _d(plan["race"]["date"])
    blocked = {}
    for _, day in all_days(plan):
        if day.get("status") in ("missed", "skipped"):
            continue
        when = _d(day.get("ran_on") or day["date"]) if day.get("status") == "moved" else _d(day["date"])
        if day["kind"] in DEMANDING:
            blocked.setdefault((when - dt.timedelta(days=1)).isoformat(), "the day before a %s" % (
                "long run" if day["kind"] == "long" else "race" if day["kind"] == "race" else "key session"))
        if day["kind"] in ("long", "race"):
            blocked[when.isoformat()] = "a %s day" % ("long-run" if day["kind"] == "long" else "race")
    for k in range(QUIET_DAYS + 1):
        blocked.setdefault((race - dt.timedelta(days=k)).isoformat(), "within %d days of the race" % QUIET_DAYS)
    return blocked


def _demanding_dates(plan):
    """Sorted dates of key sessions, tests, long runs and the race, where they will actually be run."""
    out = []
    for _, day in all_days(plan):
        if day["kind"] in DEMANDING and day.get("status") not in ("missed", "skipped"):
            out.append(_d(day.get("ran_on") or day["date"]) if day.get("status") == "moved" else _d(day["date"]))
    return sorted(out)


def _days_to_next_hard(date, demanding):
    later = [d for d in demanding if d > date]
    return (later[0] - date).days if later else 99


def _key_dates(plan):
    return set(day["date"] for _, day in all_days(plan) if day["kind"] in ("key", "test")
               and day.get("status") not in ("missed", "skipped"))


def build(plan, profile, screen_result, today=None):
    """Write plan["strength"] from the profile. Sessions already done, skipped or in the past are kept;
    everything planned from `today` on is regenerated, so a running-plan change reflows the program.

    Returns (strength_block, notes).
    """
    errors = check_profile(profile)
    if errors:
        raise ValueError("; ".join(errors))
    today = today or dt.date.today()
    race = _d(plan["race"]["date"])
    old = plan.get("strength") or {}
    start = _d(old["start"]) if old.get("start") else today
    kept = [s for s in old.get("sessions", []) if s.get("status") != "planned" or _d(s["date"]) < today]
    notes = []
    block = {"profile": profile, "start": start.isoformat(), "screen": dict(screen_result, checked=today.isoformat())}
    if screen_result["status"] in ("hold", "refresh"):
        block.update({"track": None, "sessions": kept,
                      "notes": list(screen_result["reasons"])})
        return block, list(screen_result["reasons"])

    cutoff = race - dt.timedelta(days=LOWER_CUTOFF_DAYS)
    weeks_to_cutoff = (cutoff - start).days / 7.0
    track = old.get("track") if old.get("track") in TRACKS and screen_result["status"] == "clear" \
        else choose_track(profile, weeks_to_cutoff, screen_result["status"])
    if track == "foundation" and profile["experience"] != "regular" and screen_result["status"] == "clear":
        notes.append("%.0f weeks to the last lower-body session is too short to start loading safely; this block uses "
                     "low-soreness work, and heavier lifting starts after the race." % max(0, weeks_to_cutoff))
    blocked = _blocked(plan)
    key_dates = _key_dates(plan)
    demanding = _demanding_dates(plan)
    off_key_weeks, single_weeks = [], []
    taken = [_d(s["date"]) for s in kept if s.get("status") != "skipped"]
    sessions = []
    wanted = int(profile["sessions_per_week"])
    allowed_days = [x for x in WEEKDAYS if x in profile["days"]]
    cuts = dict((s["date"], s.get("cut", 0)) for s in old.get("sessions", []) if s.get("status") == "planned")

    for week in plan["weeks"]:
        monday = _d(week["start"])
        if monday + dt.timedelta(days=6) < max(today, start):
            continue
        week_index = max(0, (monday - (start - dt.timedelta(days=start.weekday()))).days // 7)
        days_left = (race - monday).days
        # pick dates: key-session days first (hard days hard), then the others, in weekday order
        candidates, passed = [], False
        for name in allowed_days:
            date = monday + dt.timedelta(days=WEEKDAYS.index(name))
            if date < today or date < start:
                passed = True
                continue
            if date.isoformat() in blocked:
                continue
            candidates.append(date)
        # key-run days first (the heavier session goes there, after the run: hard days hard), then the day with
        # the most recovery before the next key session or long run
        candidates.sort(key=lambda x: (x.isoformat() not in key_dates, -_days_to_next_hard(x, demanding), x))
        stage_week = stage_for(track, week["phase"], week_index, days_left, profile["experience"],
                               screen_result.get("start_easy"))
        n = sessions_for_week(stage_week, week["phase"], week.get("down_week"), wanted)
        if n < wanted and stage_week != "upper_core" and candidates:
            single_weeks.append(week["n"])
        chosen = []
        for date in candidates:
            if len(chosen) >= n:
                break
            if any(abs((date - t).days) < MIN_GAP_DAYS for t in taken + chosen):
                continue
            chosen.append(date)
        if len(chosen) < n and not passed:
            notes.append("week %d: room for %d of %d strength sessions; running comes first, so %d %s dropped"
                         % (week["n"], len(chosen), n, n - len(chosen), "was" if n - len(chosen) == 1 else "were"))
        heavy_day = chosen[0] if chosen else None          # candidates are ordered: key day, else most recovery
        week_keys = [k for k in key_dates if monday.isoformat() <= k <= (monday + dt.timedelta(days=6)).isoformat()]
        for date in sorted(chosen):
            variant = "A" if date == heavy_day else "B"
            stage = stage_for(track, week["phase"], week_index, (race - date).days, profile["experience"],
                              screen_result.get("start_easy"))
            if stage in ("heavy", "maintain_heavy", "build", "maintain", "technique") and (race - date).days < LOWER_CUTOFF_DAYS:
                stage = "upper_core"
            if (race - date).days < LOWER_CUTOFF_DAYS and track == "foundation":
                stage = "upper_core"
            cut = cuts.get(date.isoformat(), 0)
            if week.get("down_week"):
                cut = max(cut, 1)
            exercises = build_session(stage, variant, profile, cut)
            if variant == "A" and week_keys and date.isoformat() not in key_dates and any(x["lower"] for x in exercises):
                off_key_weeks.append((week["n"], date, _days_to_next_hard(date, demanding)))
            sess = {"date": date.isoformat(), "title": _title(stage, exercises, variant), "stage": stage, "phase": week["phase"],
                    "minutes": minutes_of(exercises), "exercises": exercises, "status": "planned"}
            if cut:
                sess["cut"] = cut
            if date.isoformat() in key_dates:
                sess["notes"] = "After the run, not before it: hard days hard, easy days easy."
            sessions.append(sess)
        taken += chosen

    if single_weeks:
        notes.append("week%s %s: one session instead of %d, because %s; it keeps the strength you have without leaving "
                     "the legs sore for race-specific running"
                     % ("s" if len(single_weeks) > 1 else "", ", ".join(str(w) for w in single_weeks), wanted,
                        "down weeks and the specific and taper phases are for maintenance"))
    if off_key_weeks:
        notes.append("week%s %s: the key run is not on one of your strength days (or that day is blocked), so the "
                     "heavier session goes on the allowed day with the most recovery before the next hard run "
                     "(%s); add the key-run day to your strength days to lift after the run instead"
                     % ("s" if len(off_key_weeks) > 1 else "", ", ".join(str(w) for w, _, _ in off_key_weeks),
                        ", ".join("%s, %d days" % (d.strftime("%a %d %b"), g) for _, d, g in off_key_weeks[:3])
                        + (" ..." if len(off_key_weeks) > 3 else "")))
    lower_dates = [s["date"] for s in sessions if any(x["lower"] for x in s["exercises"])]
    if lower_dates:
        notes.append("last lower-body session %s, %d days before the race"
                     % (max(lower_dates), (race - _d(max(lower_dates))).days))
    block.update({"track": track, "sessions": sorted(kept + sessions, key=lambda s: s["date"]),
                  "notes": list(screen_result["reasons"]) + notes})
    return block, block["notes"]


def apply(plan, block):
    """Put the program in the plan. Its sessions replace the one-line strength logistics."""
    plan["strength"] = block
    if block.get("track"):
        plan["logistics"] = [x for x in plan.get("logistics", []) if x["kind"] != "strength"]
    return plan


# -- checks --------------------------------------------------------------------

def problems(plan):
    """Errors in plan["strength"]: the rules the program must keep whatever was edited by hand."""
    block = plan.get("strength")
    if not block:
        return []
    errors = []
    race = _d(plan["race"]["date"])
    blocked = _blocked(plan)
    planned = [s for s in block.get("sessions", []) if s.get("status") == "planned"]
    experience = (block.get("profile") or {}).get("experience")
    for s in planned:
        lower = any(x.get("lower") for x in s["exercises"])
        if s["date"] in blocked:
            errors.append("strength %s: falls on %s" % (s["date"], blocked[s["date"]]))
        if lower and (race - _d(s["date"])).days < LOWER_CUTOFF_DAYS:
            errors.append("strength %s: lower-body work %d days before the race (stop %d days out)"
                          % (s["date"], (race - _d(s["date"])).days, LOWER_CUTOFF_DAYS))
        if experience != "regular" and any(x.get("reps") in ("3-5", "4-6") and x.get("lower") for x in s["exercises"]):
            errors.append("strength %s: heavy sets of 3 to 6 for a runner who does not lift regularly" % s["date"])
    dates = sorted(_d(s["date"]) for s in planned)
    for a, b in zip(dates, dates[1:]):
        if (b - a).days < MIN_GAP_DAYS:
            errors.append("strength %s and %s: sessions need a day between them" % (a, b))
    return errors


# -- logging and progression ---------------------------------------------------

def log_session(plan, date, status, soreness=None, rir=None, loads=None, hurt_key=False, note=None):
    """Record what happened to one session and adjust the next lower-body session.

    status: done or skipped. soreness: next-day soreness 0-10. rir: reps in reserve on the last set of the
    main lift. loads: {"exercise id": "60 kg x 5"}. hurt_key: soreness took something from a key session or
    long run. Returns the list of changes made.
    """
    block = plan.get("strength") or {}
    sess = next((s for s in block.get("sessions", []) if s["date"] == date), None)
    if not sess:
        raise ValueError("no strength session on %s" % date)
    if status not in ("done", "skipped"):
        raise ValueError("status must be done or skipped")
    sess["status"] = status
    entry = dict((k, v) for k, v in (("soreness", soreness), ("rir", rir), ("loads", loads), ("hurt_key", hurt_key or None),
                                     ("note", note)) if v not in (None, {}, ""))
    if entry:
        sess["log"] = entry
    changes = []
    upcoming = [s for s in block["sessions"] if s["date"] > date and s.get("status") == "planned"]
    nxt = next((s for s in upcoming if any(x["lower"] for x in s["exercises"])), None)
    if nxt and (hurt_key or (soreness is not None and soreness >= SORENESS_CUT)):
        nxt["cut"] = nxt.get("cut", 0) + 1
        for x in nxt["exercises"]:
            x["sets"] = max(1, x["sets"] - 1)
            if "rir" in x:
                x["rir"] += 1
        nxt["minutes"] = minutes_of(nxt["exercises"])
        nxt["notes"] = ("Cut after soreness from %s%s: one set fewer, one more rep in reserve." %
                        (date, " that took something from a key session" if hurt_key else "")).strip()
        changes.append("%s: cut by one set and one rep in reserve" % nxt["date"])
    elif status == "done" and rir is not None:
        # progression applies to the next session with the same main lift (sessions alternate heavier A, lighter B)
        main = next((x for x in sess["exercises"] if x["lower"] and "rir" in x), None)
        same = next((s for s in upcoming if main and any(x["id"] == main["id"] for x in s["exercises"])), None)
        advice = None
        if same and rir >= main["rir"] + 2:
            advice = ("Last time %s finished with %d reps in reserve against a target of %d: add about 5%% load or "
                      "one rep a set." % (main["name"].lower(), rir, main["rir"]))
            changes.append("%s: add about 5%% load (last session was easy)" % same["date"])
        elif same and rir < main["rir"]:
            advice = ("Last time %s finished at %d reps in reserve, harder than the target of %d: keep the load."
                      % (main["name"].lower(), rir, main["rir"]))
            changes.append("%s: hold the load (last session was harder than prescribed)" % same["date"])
        if advice:
            keep = [n for n in [same.get("notes")] if n and not n.startswith("Last time")]
            same["notes"] = " ".join(keep + [advice])
    if status == "skipped":
        recent = [s for s in block["sessions"] if s["date"] <= date][-2:]
        if len(recent) == 2 and all(s.get("status") == "skipped" for s in recent):
            changes.append("two sessions skipped in a row: ask whether the days or the minutes still work")
    return changes


# -- output --------------------------------------------------------------------

def _reps_text(x):
    reps = x["reps"] + ("" if x["reps"].endswith("s") else " reps")
    side = " each side" if x.get("each_side") else ""
    rir = (", %d in reserve" % x["rir"]) if "rir" in x else ""
    return "%s %d x %s%s%s" % (x["name"], x["sets"], reps, side, rir)


def describe(sess):
    """One line per session, used in the calendar and by the stale-value sweep."""
    return "%s, about %d min: %s." % (sess["title"], sess["minutes"], "; ".join(_reps_text(x) for x in sess["exercises"]))


def text(sess, units=None):
    lines = ["%s  %s (about %d min)" % (sess["date"], sess["title"], sess["minutes"])]
    for x in sess["exercises"]:
        rest = ("rest %d s" % x["rest_s"]) if x["rest_s"] < 120 else ("rest %s min" % ("%g" % (x["rest_s"] / 60.0)))
        alt = ""
        if x.get("alternatives"):
            alt = "  [or: %s]" % " / ".join(x["alternatives"].values())
        lines.append("  - %s, %s%s" % (_reps_text(x), rest, alt))
    if sess.get("notes"):
        lines.append("  " + sess["notes"])
    return "\n".join(lines)


def garmin_workout(sess, week_n=None):
    """The arguments for garmin_mcp's create_strength_workout: the fallback when upload_workout is not available.

    That tool writes "<name>: N sets x R reps" into each step itself, so the name carries only what it
    leaves out (the rep range, reps in reserve, a hold's length). It has no time steps, so a hold is sent
    as one rep with its length in the name, and no weight field. garmin_strength.workout has neither gap.
    """
    name = "Strider%s %s %s" % ((" W%d" % week_n) if week_n else "", sess["date"], sess["title"].replace("Strength: ", ""))
    exercises = []
    for x in sess["exercises"]:
        top = x["reps"].split("-")[-1].replace(" s", "")
        hold = x["reps"].endswith("s")
        reps = int(top) if top.isdigit() and not hold else 1
        extra = [x["reps"] + (" each side" if x.get("each_side") else "")] if (hold or "-" in x["reps"] or x.get("each_side")) else []
        if "rir" in x:
            extra.append("%d in reserve" % x["rir"])
        label = x["name"] + (" (%s)" % ", ".join(extra) if extra else "")
        ex = {"name": label[:120], "sets": x["sets"], "reps": reps, "rest_seconds": x["rest_s"]}
        if x.get("garmin_category") in GARMIN_CATEGORIES:
            ex["category"] = x["garmin_category"]
        exercises.append(ex)
    return {"name": name[:120], "exercises": exercises}


def for_date(plan, date):
    block = plan.get("strength") or {}
    return next((s for s in block.get("sessions", []) if s["date"] == date), None)


def summary(plan, today):
    """For the snapshot and the weekly review: this week's sessions and the next one."""
    block = plan.get("strength")
    if not block:
        return None
    monday = today - dt.timedelta(days=today.weekday())
    week = [s for s in block.get("sessions", []) if monday.isoformat() <= s["date"] <= (monday + dt.timedelta(days=6)).isoformat()]
    nxt = next((s for s in block.get("sessions", []) if s["date"] >= today.isoformat() and s.get("status") == "planned"), None)
    return {"track": block.get("track"), "status": block.get("screen", {}).get("status"),
            "week": [{"date": s["date"], "title": s["title"], "status": s["status"]} for s in week],
            "done": sum(1 for s in block.get("sessions", []) if s.get("status") == "done"),
            "skipped": sum(1 for s in block.get("sessions", []) if s.get("status") == "skipped"),
            "next": {"date": nxt["date"], "title": nxt["title"], "minutes": nxt["minutes"]} if nxt else None}
