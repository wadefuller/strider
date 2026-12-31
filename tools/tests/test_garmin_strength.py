"""The full Garmin strength workout (upload_workout body): Garmin's own exercise keys, "X or Y" choices,
timed holds, target weights only where a logged set supports one, short descriptions, and the
create_strength_workout fallback. Nothing here talks to Garmin."""
import copy
import json
import os
import subprocess
import sys

import pytest

from strider import garmin_strength as G, lifts as L, strength as S
from strider import plan as P

HERE = os.path.dirname(os.path.abspath(__file__))
EX = os.path.join(HERE, "..", "..", "examples")
COACH = os.path.join(HERE, "..", "coach.py")
KEYS = json.load(open(os.path.join(HERE, "fixtures", "garmin-exercise-keys.json")))["categories"]
EXAMPLES = ("10k", "half-marathon")


def load(name):
    folder = os.path.join(EX, name)
    plan = P.load(os.path.join(folder, "plan.json"))
    return plan, L.history_for(plan, os.path.join(folder, "lifts.json"))


def flat(body):
    def walk(steps):
        for s in steps:
            yield s
            for inner in walk(s.get("workoutSteps", [])):
                yield inner
    return list(walk(body["workoutSegments"][0]["workoutSteps"]))


def kg(lb):
    """What is sent to Garmin for a weight in pounds: kilograms to the gram."""
    return round(lb * L.KG_PER_LB, 3)


def work_steps(body):
    return [s for s in flat(body) if s["type"] == "ExecutableStepDTO" and s["stepType"]["stepTypeKey"] == "interval"]


def session(plan, date):
    return next(s for s in plan["strength"]["sessions"] if s["date"] == date)


# -- the exercise table ----------------------------------------------------------------

def test_every_key_and_category_is_on_garmins_list():
    for ex_id, levels in G.OPTIONS.items():
        assert ex_id in S.EXERCISES
        assert set(levels) == set(S.EQUIPMENT), ex_id
        for options in levels.values():
            for option, words, category, key in options:
                assert category in S.GARMIN_CATEGORIES and category in KEYS, (ex_id, category)
                assert key is None or key in KEYS[category], (ex_id, key)
            if len(options) > 1:          # a choice can only be inferred from the runner's words if each option has some
                assert all(o[1] for o in options), ex_id
    assert set(G.OPTIONS) == set(S.EXERCISES)


def test_or_exercises_are_the_ones_that_ask():
    plan, _ = load("10k")
    names = set()
    for s in plan["strength"]["sessions"]:
        for x in s["exercises"]:
            if G.choice_needed(x):
                names.add(x["name"])
    assert names == {"Back squat or leg press", "Trap-bar or Romanian deadlift", "Push-up or dumbbell bench press"}


# -- the payload follows garmin_mcp's documented rules -----------------------------------

@pytest.mark.parametrize("name", EXAMPLES)
def test_payload_follows_the_documented_dto_rules(name):
    plan, history = load(name)
    for s in plan["strength"]["sessions"]:
        body, _ = G.workout(s, 1, history)
        assert body["sportType"] == G.STRENGTH and body["workoutName"].startswith("Strider W1 ")
        steps = flat(body)
        assert [x["stepOrder"] for x in steps] == list(range(1, len(steps) + 1))   # one depth-first counter
        for x in steps:
            if x["type"] == "RepeatGroupDTO":
                assert x["endCondition"] == G.ITERATIONS and x["stepType"] == G.REPEAT
                assert x["numberOfIterations"] == int(x["endConditionValue"]) >= 2
                continue
            assert x["targetType"] == G.NO_TARGET
            assert x["endCondition"] in (G.REPS, G.TIME)
            assert x["endConditionValue"] >= 1 and x["endConditionValue"] == int(x["endConditionValue"])
            if x["stepType"] == G.REST:
                assert x["endCondition"] == G.TIME and "category" not in x
                continue
            assert len(x["description"]) <= 100 and "sets x" not in x["description"]
            assert x.get("category") in S.GARMIN_CATEGORIES
            if "exerciseName" in x:
                assert x["exerciseName"] in KEYS[x["category"]]
            assert ("weightValue" in x) == ("weightUnit" in x)
            if "weightValue" in x:
                assert x["weightUnit"] == G.KG and isinstance(x["weightValue"], float) and x["weightValue"] > 0
        # every exercise is there with its set count
        groups = [x for x in body["workoutSegments"][0]["workoutSteps"]
                  if x["stepType"] != G.REST and not x.get("description", "").startswith("Right side: ")]
        assert len(groups) == len(s["exercises"])
        for g, ex in zip(groups, s["exercises"]):
            assert g.get("numberOfIterations", 1) == ex["sets"]


def test_holds_end_on_time_with_each_side_as_its_own_step():
    plan, history = load("half-marathon")
    s = next(s for s in plan["strength"]["sessions"] if any(x["id"] == "side_plank" for x in s["exercises"]))
    hold = next(x for x in s["exercises"] if x["id"] == "side_plank")
    body, _ = G.workout(s, None, history)
    planks = [x for x in work_steps(body) if x.get("exerciseName") == "SIDE_PLANK"]
    secs = int(hold["reps"].split()[0])
    assert [p["endCondition"] for p in planks] == [G.TIME, G.TIME]
    assert [p["endConditionValue"] for p in planks] == [secs, secs]
    assert planks[0]["description"].startswith("Left side: ") and planks[1]["description"].startswith("Right side: ")
    assert "%d s hold" % secs in planks[0]["description"] and "each side" not in planks[0]["description"]


def test_descriptions_are_short_and_name_only_what_garmin_cannot():
    plan, history = load("10k")
    s = session(plan, "2027-04-28")
    body, _ = G.workout(s, None, history)
    squat, hinge, jump = work_steps(body)[:3]
    assert jump["exerciseName"] == "BOX_JUMP" and jump["description"] == "5 reps"   # Garmin has a key: no name
    assert squat["description"].startswith("Back squat or leg press: ")            # not chosen yet: name kept
    assert "exerciseName" not in squat and squat["category"] == "SQUAT"


# -- choices ---------------------------------------------------------------------------

def test_an_or_exercise_uses_the_runners_choice_or_their_own_words_or_asks():
    plan, history = load("10k")
    s = session(plan, "2027-04-28")
    _, asks = G.workout(s, None, history)
    assert [a["id"] for a in asks] == ["squat", "hinge"]
    assert asks[0]["options"] == ["back-squat", "leg-press"]

    chosen = dict(history, choices={"squat": "leg-press", "hinge": "trap-bar"})
    body, asks = G.workout(s, None, chosen, G.next_weights([s], chosen)[s["date"]])
    names = [x.get("exerciseName") for x in work_steps(body)]
    assert asks == [] and names[:2] == ["LEG_PRESS", "TRAP_BAR_DEADLIFT"]
    assert work_steps(body)[0]["description"] == "3-5 reps, 4 in reserve, 185 lb"

    said = copy.deepcopy(history)
    last = next(e for e in said["sessions"][-1]["exercises"] if e["id"] == "squat")
    last["said"] = "back squats"
    assert G.pick(s["exercises"][0], said)[1:] == ("BARBELL_BACK_SQUAT", "back-squat", "said")
    last["said"] = "squats"                                               # names neither option: still ask
    assert G.pick(s["exercises"][0], said)[3] == "ask"


# -- target weights --------------------------------------------------------------------

def test_target_weight_goes_on_the_next_session_of_each_lift_only():
    plan, history = load("10k")
    upcoming = [s for s in plan["strength"]["sessions"] if s["status"] == "planned" and s["date"] >= "2027-04-22"]
    weights = G.next_weights(upcoming, history)
    first, later = upcoming[0], upcoming[1]
    assert weights[first["date"]]["squat"]["weight"] == 185 and weights[first["date"]]["stepup"]["per_hand"]
    assert "squat" not in weights[later["date"]]
    body, _ = G.workout(first, None, history, weights[first["date"]])
    w = [x.get("weightValue") for x in work_steps(body)]
    assert w[:4] == [kg(185), kg(235), None, kg(35)]                  # squat, deadlift, box jump (none), step-up per hand
    body, _ = G.workout(later, None, history, weights[later["date"]])
    assert not any("weightValue" in x for x in work_steps(body))


def test_no_history_means_no_weight_and_nothing_guessed():
    plan, _ = load("10k")
    upcoming = [s for s in plan["strength"]["sessions"] if s["status"] == "planned"]
    weights = G.next_weights(upcoming, None)
    assert all(v == {} for v in weights.values())
    for s in upcoming:
        body, _ = G.workout(s, None, None, weights[s["date"]])
        assert not any("weightValue" in x for x in work_steps(body))


def test_pounds_are_sent_as_kilograms_and_described_in_pounds():
    plan, _ = load("10k")
    s = session(plan, "2027-04-28")
    history = L.empty("lb")
    L.record(history, plan, "2027-04-21", L.parse(["squat 2x5 at 185 lb, 2 left"], "lb", session(plan, "2027-04-21")))
    weights = G.next_weights([s], history, "lb")[s["date"]]
    body, _ = G.workout(s, None, history, weights)
    squat = work_steps(body)[0]
    assert squat["weightUnit"] == G.KG
    assert squat["weightValue"] == pytest.approx(L.convert(weights["squat"]["weight"], "lb", "kg"), abs=0.01)
    assert squat["description"].endswith(" lb")


# -- the fallback -------------------------------------------------------------------------

def test_fallback_labels_do_not_repeat_what_create_strength_workout_adds():
    plan, _ = load("half-marathon")
    for s in plan["strength"]["sessions"]:
        for ex, x in zip(S.garmin_workout(s)["exercises"], s["exercises"]):
            assert "sets" not in ex["name"] and ex["name"].startswith(x["name"])
            if x["reps"].endswith("s"):
                assert ex["reps"] == 1 and x["reps"] in ex["name"]


# -- the CLI --------------------------------------------------------------------------------

def run(*args):
    return subprocess.run([sys.executable, COACH] + list(args), capture_output=True, text=True)


def test_cli_writes_upload_bodies_remembers_a_choice_and_keeps_the_fallback(tmp_path):
    for f in ("plan.json", "lifts.json"):
        (tmp_path / f).write_text(open(os.path.join(EX, "10k", f)).read())
    plan = str(tmp_path / "plan.json")
    r = run("strength-workouts", plan, "-o", str(tmp_path / "w"), "--from", "2027-04-22")
    assert r.returncode == 0 and "ask once: Back squat or leg press" in r.stdout, r.stdout + r.stderr
    assert run("strength-workouts", plan, "-o", str(tmp_path / "w"), "--choose", "squat=sideways").returncode == 1
    r = run("strength-workouts", plan, "-o", str(tmp_path / "w"), "--from", "2027-04-22", "--choose", "squat=leg-press")
    assert r.returncode == 0 and "Back squat or leg press" not in r.stdout
    assert json.loads((tmp_path / "lifts.json").read_text())["choices"] == {"squat": "leg-press"}
    assert L.problems(json.loads((tmp_path / "lifts.json").read_text())) == []
    body = json.loads((tmp_path / "w" / "strength-2027-04-28.json").read_text())
    assert work_steps(body)[0]["exerciseName"] == "LEG_PRESS" and work_steps(body)[0]["weightValue"] == kg(185)
    r = run("strength-workouts", plan, "-o", str(tmp_path / "s"), "--simple")
    simple = json.loads((tmp_path / "s" / "strength-2027-04-28.json").read_text())
    assert r.returncode == 0 and set(simple) == {"name", "exercises"}


def test_cli_creates_a_choice_file_in_the_plans_weight_unit(tmp_path):
    (tmp_path / "plan.json").write_text(open(os.path.join(EX, "10k", "plan.json")).read())
    plan = str(tmp_path / "plan.json")
    assert run("strength-workouts", plan, "-o", str(tmp_path / "w"), "--choose", "squat=leg-press").returncode == 0
    want = "lb" if json.load(open(plan)).get("units") == "mi" else "kg"
    assert json.loads((tmp_path / "lifts.json").read_text()) == {"version": 1, "unit": want, "sessions": [], "choices": {"squat": "leg-press"}}
    (tmp_path / "lifts.json").unlink()
    assert run("strength-workouts", plan, "-o", str(tmp_path / "w"), "--choose", "squat=leg-press", "--unit", "kg").returncode == 0
    assert json.loads((tmp_path / "lifts.json").read_text())["unit"] == "kg"     # an explicit choice wins
