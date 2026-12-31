"""The lifting log: plain-language parsing, Garmin import, history across reflows and blocks, progress,
next-session advice, CSV export and the CLI."""
import copy
import csv
import io
import json
import os
import subprocess
import sys

import pytest

from strider import lifts as L, snapshot, strength as S
from strider import plan as P

HERE = os.path.dirname(os.path.abspath(__file__))
EX = os.path.join(HERE, "..", "..", "examples")
COACH = os.path.join(HERE, "..", "coach.py")
TENK = P.load(os.path.join(EX, "10k", "plan.json"))
HALF = P.load(os.path.join(EX, "half-marathon", "plan.json"))


def sess_with(plan, ex_id, stage=None):
    return next(s for s in plan["strength"]["sessions"]
                if any(x["id"] == ex_id for x in s["exercises"]) and (stage is None or s["stage"] == stage))


# -- parsing -----------------------------------------------------------------------

def test_the_runners_own_words():
    a = sess_with(TENK, "squat", "heavy")
    ex = L.parse_exercise("squat 3x6 at 135, last set had 2 left", "lb", a)
    assert ex["id"] == "squat" and ex["prescribed"] and ex["name"] == "Back squat or leg press" and ex["said"] == "Squat"
    assert ex["sets"] == [{"reps": 6, "weight": 135, "unit": "lb"}] * 2 + [{"reps": 6, "weight": 135, "unit": "lb", "rir": 2}]
    assert ex["target"] == {"sets": 4, "reps": "3-5", "rir": 2} and not ex["issues"]


@pytest.mark.parametrize("text,expect", [
    ("deadlift 100 kg x 5, 105 x 5, 110x4, rir 1",
     [{"reps": 5, "weight": 100, "unit": "kg"}, {"reps": 5, "weight": 105, "unit": "kg"},
      {"reps": 4, "weight": 110, "unit": "kg", "rir": 1}]),
    ("squat: 5,5,4 at 62.5kg", [{"reps": 5, "weight": 62.5, "unit": "kg"}] * 2 + [{"reps": 4, "weight": 62.5, "unit": "kg"}]),
    ("step-ups 2x8 with 16 kg dumbbells each leg, 3 left every set",
     [{"reps": 8, "weight": 16, "unit": "kg", "per_hand": True, "each_side": True, "rir": 3}] * 2),
    ("side plank 2 x 30 s each side", [{"seconds": 30, "each_side": True}] * 2),
    ("split squat 3x8 each side bodyweight", [{"reps": 8, "each_side": True}] * 3),
    ("single-leg hip raise +10 lb 2x10", [{"reps": 10, "weight": 10, "unit": "lb", "added": True}] * 2),
    ("goblet squat 2x10 with 24 kg, rpe 8", [{"reps": 10, "weight": 24, "unit": "kg"},
                                             {"reps": 10, "weight": 24, "unit": "kg", "rir": 2}]),
    ("squat 2x5 at 80 kg, to failure", [{"reps": 5, "weight": 80, "unit": "kg"}, {"reps": 5, "weight": 80, "unit": "kg", "rir": 0}]),
])
def test_set_shapes(text, expect):
    ex = L.parse_exercise(text, None, None)
    assert ex["sets"] == expect and not ex["issues"], ex


def test_what_it_cannot_place_becomes_a_question_not_a_guess():
    assert "no unit" in L.parse_exercise("squat 3x5 at 135", None)["issues"][0]
    assert "is that the weight" in L.parse_exercise("squat 3x5 135", "kg")["issues"][0]
    assert "no sets" in L.parse_exercise("squat felt good", "kg")["issues"][0]
    assert len(L.parse_exercise("squat 3x5 at 135", None)["issues"]) == 1


def test_extras_and_swaps_do_not_count_as_progress_on_the_prescribed_lift():
    a = sess_with(TENK, "squat", "heavy")
    extra = L.parse_exercise("pull-ups 3x6", "kg", a)
    assert extra["id"] == "other:pull-ups" and not extra["prescribed"]
    swap = L.parse_exercise("leg press 3x10 at 120 kg instead of squat", "kg", a)
    assert swap["id"] == "other:leg-press" and swap["instead_of"] == "squat" and not swap["prescribed"]
    # a program lift done on a day it was not prescribed is logged, but not as prescribed
    b = next(s for s in TENK["strength"]["sessions"] if not any(x["id"] == "squat" for x in s["exercises"]))
    assert not L.parse_exercise("squat 3x5 at 80 kg", "kg", b)["prescribed"]


def test_bodyweight_names_match_the_prescription():
    a = sess_with(HALF, "squat", "build")
    ex = L.parse_exercise("split squat 3x8 each side", "lb", a)
    assert ex["id"] == "squat" and ex["prescribed"] and ex["name"].startswith("Rear-foot-elevated")


def test_several_exercises_in_one_message():
    out = L.parse("squat 3x5 at 80 kg; deadlift 3x5 at 100 kg\nbox jumps 3x5", None, sess_with(TENK, "squat", "heavy"))
    assert [e["id"] for e in out] == ["squat", "hinge", "jump"]


# -- Garmin ------------------------------------------------------------------------

GARMIN = {"activityId": 123, "exerciseSets": [
    {"setType": "ACTIVE", "exercises": [{"category": "SQUAT", "name": "BARBELL_BACK_SQUAT", "probability": 97}],
     "repetitionCount": 5, "weight": 80000.0, "duration": 31.2},
    {"setType": "REST", "exercises": [], "repetitionCount": None, "weight": -1, "duration": 150},
    {"setType": "ACTIVE", "exercises": [{"category": "SQUAT", "name": "BARBELL_BACK_SQUAT", "probability": 95}],
     "repetitionCount": 5, "weight": 82500.0},
    {"setType": "ACTIVE", "exercises": [{"category": "DEADLIFT", "name": "TRAP_BAR_DEADLIFT", "probability": 41}],
     "repetitionCount": 6, "weight": 100000.0},
    {"setType": "ACTIVE", "exercises": [{"category": "PLANK", "name": "SIDE_PLANK", "probability": 90}],
     "repetitionCount": None, "weight": -1, "duration": 30.0},
    {"setType": "ACTIVE", "exercises": [{"category": "UNKNOWN", "name": None, "probability": None}],
     "repetitionCount": 12, "weight": None},
]}


def test_garmin_sets_grams_to_the_runners_unit_and_every_doubt_flagged():
    a = sess_with(TENK, "squat", "heavy")
    kg = L.from_garmin(GARMIN, a, "kg")
    assert [e["id"] for e in kg[:3]] == ["squat", "hinge", "side_plank"]
    assert kg[0]["sets"] == [{"reps": 5, "weight": 80, "unit": "kg"}, {"reps": 5, "weight": 82.5, "unit": "kg"}]
    assert kg[2]["sets"] == [{"seconds": 30}]                          # timed set, unweighted (-1)
    assert any("unsure" in i for i in kg[1]["issues"])                 # 41% confident
    assert any("did not name" in i for i in kg[3]["issues"])
    assert all(any(i.startswith("watch-detected") for i in e["issues"]) for e in kg)
    lb = L.from_garmin(json.dumps(GARMIN), a, "lb")
    assert lb[0]["sets"][0] == {"reps": 5, "weight": 176, "unit": "lb"}


# -- history -----------------------------------------------------------------------

def test_history_survives_a_reflow_and_a_new_block(tmp_path):
    plan = copy.deepcopy(TENK)
    path = str(tmp_path / "lifts.json")
    a = next(s for s in plan["strength"]["sessions"] if s["status"] == "planned" and any(x["id"] == "squat" for x in s["exercises"]))
    h = L.empty("kg")
    L.record(h, plan, a["date"], L.parse("squat 2x5 at 85 kg, 3 left", "kg", a))
    L.save(h, path)
    block, _ = S.build(plan, plan["strength"]["profile"], S.screen({}), __import__("datetime").date(2027, 4, 23))
    S.apply(plan, block)                                               # coach.py strength --write
    assert L.load(path)["sessions"][0]["exercises"][0]["sets"][-1] == {"reps": 5, "weight": 85, "unit": "kg", "rir": 3}
    nxt = copy.deepcopy(HALF)                                          # a new block replaces plan.json
    prog = L.progress(L.history_for(nxt, path), nxt, everything=True)
    assert prog["lifts"][0]["last"]["weight"] == 85
    assert L.progress(L.history_for(nxt, path), nxt)["lifts"] == []    # the block view shows this block only


def test_older_free_text_loads_are_still_read():
    plan = copy.deepcopy(TENK)
    s = next(x for x in plan["strength"]["sessions"] if x["status"] == "done" and any(e["id"] == "squat" for e in x["exercises"]))
    s["log"]["loads"] = {"squat": "60 kg x 5"}
    h = L.history_for(plan, None)
    ex = h["sessions"][0]["exercises"][0]
    assert ex["id"] == "squat" and ex["prescribed"] and ex["sets"] == [{"reps": 5, "weight": 60, "unit": "kg"}]
    assert h["sessions"][0]["source"] == "plan"


def _weights(history):
    return [st["weight"] for x in history["sessions"] for e in x["exercises"] for st in e["sets"] if st.get("weight") is not None]


def test_examples_are_valid_and_believable():
    for name in ("10k", "half-marathon"):
        h = L.load(os.path.join(EX, name, "lifts.json"))
        assert not L.problems(h), name
    tenk = L.load(os.path.join(EX, "10k", "lifts.json"))
    assert tenk["unit"] == "lb" and all(w % 5 == 0 for w in _weights(tenk))     # loads a US gym can make
    assert L.load(os.path.join(EX, "half-marathon", "lifts.json"))["unit"] == "lb"
    squat = L.progress(tenk, TENK)["lifts"][0]
    weights = [p["weight"] for p in squat["points"]]
    assert weights == sorted(weights) and weights[-1] > weights[0]   # it went up, and never jumped back


def test_units_convert_for_display():
    h = L.empty("lb")
    L.record(h, TENK, "2027-04-07", L.parse("squat 1x5 at 100 kg", None, sess_with(TENK, "squat", "heavy")))
    assert L.progress(h, TENK)["lifts"][0]["last"]["weight"] == 220
    assert L.convert(225, "lb", "kg") == pytest.approx(102.06, abs=.01)


# -- progress ----------------------------------------------------------------------

def _hist(entries, plan=TENK):
    h = L.empty("kg")
    for date, text in entries:
        s = S.for_date(plan, date)
        L.record(h, plan, date, L.parse(text, "kg", s))
    return h


def test_progress_compares_like_with_like_and_labels_maintenance():
    prog = L.progress(L.load(os.path.join(EX, "half-marathon", "lifts.json")), HALF)
    squat = prog["lifts"][0]
    assert squat["kind"] == "reps" and squat["rep_target"] == "6-8"
    assert squat["start"]["target"] == "6-8" and "10-12" in squat["targets_note"]     # technique weeks kept apart
    assert squat["trend"] == "maintenance" and "planned maintenance" in squat["trend_text"]
    bridge = next(x for x in prog["lifts"] if x["id"] == "bridge")
    assert bridge["kind"] == "weight" and bridge["last"]["added"] and "e1rm" in bridge["last"] and bridge["last"]["e1rm"] is None


def test_the_estimate_is_labelled_and_skipped_for_high_reps():
    assert L.e1rm(100, 5, 2) == pytest.approx(100 * (1 + 7 / 30.0))
    assert L.e1rm(100, 1) == 100
    assert L.e1rm(60, 10, 2) is None and L.e1rm(None, 5) is None and L.e1rm(20, 5, added=True) is None
    prog = L.progress(L.load(os.path.join(EX, "10k", "lifts.json")), TENK)
    assert "Epley" in prog["estimate_note"] and "estimate" in prog["estimate_note"]
    assert "estimated 1RM" in prog["lifts"][0]["e1rm_change"]
    assert "an estimate" in L.progress_text(prog)


def test_extras_stay_out_of_the_main_lifts():
    prog = L.progress(L.load(os.path.join(EX, "10k", "lifts.json")), TENK)
    assert all(x["id"] in S.EXERCISES for x in prog["lifts"])
    assert {x["name"] for x in prog["other"]} == {"Leg press", "Pull-ups"}
    swap = next(x for x in prog["other"] if x["name"] == "Leg press")
    assert swap["instead_of"] == "stepup" and swap["instead_of_label"] == "step-up"


# -- advice ------------------------------------------------------------------------

def _item(plan, date, ex_id):
    s = S.for_date(plan, date)
    return s, next(x for x in s["exercises"] if x["id"] == ex_id)


def test_advice_names_a_number_and_keeps_the_rules():
    s, item = _item(TENK, "2027-04-07", "squat")      # heavy, 3-5 reps, 2 in reserve
    easy = _hist([("2027-03-24", "squat 4x5 at 80 kg, 4 left")])
    tip = L.suggest(easy, item, before=s["date"], stage=s["stage"])
    assert tip["weight"] == 85 and "5%" in tip["why"]                 # two extra in reserve: about 5% more
    hard = _hist([("2027-03-24", "squat 4x5 at 80 kg, 1 left")])
    assert L.suggest(hard, item, before=s["date"], stage=s["stage"])["weight"] == 80      # harder than prescribed: hold
    on = _hist([("2027-03-24", "squat 4x5 at 80 kg, 2 left")])
    assert L.suggest(on, item, before=s["date"], stage=s["stage"])["weight"] == 82.5      # top of range: smallest step
    assert L.suggest(easy, item, cut=True, before=s["date"])["weight"] == 80             # soreness wins
    assert L.suggest(easy, item, before=s["date"], stage="maintain_heavy")["weight"] == 80  # maintenance holds
    assert L.suggest(L.empty(), item) is None


def test_advice_across_a_rep_range_change_uses_the_estimate():
    item = {"id": "squat", "reps": "3-5", "rir": 2}
    h = L.empty("kg")
    h["sessions"].append({"date": "2027-03-01", "exercises": [{"id": "squat", "name": "Back squat", "prescribed": True,
                          "target": {"reps": "6-8", "rir": 3}, "sets": [{"reps": 8, "weight": 70, "unit": "kg", "rir": 2}]}]})
    tip = L.suggest(h, item)
    assert tip["weight"] == 75 and "Epley" in tip["why"]             # 70 x (1 + 10/30) / (1 + 6/30) = 77.8, capped at +10%
    h["sessions"][0]["exercises"][0]["sets"][0].update(reps=12, rir=2)   # 14 > 10: no estimate, start at the last weight
    assert L.suggest(h, item)["weight"] == 70


def test_bodyweight_advice_is_in_reps_and_never_jumps_more_than_ten_percent():
    item = {"id": "squat", "reps": "6-8", "rir": 3}
    h = L.empty("lb")
    h["sessions"].append({"date": "2027-03-01", "exercises": [{"id": "squat", "name": "Split squat", "prescribed": True,
                          "target": {"reps": "6-8", "rir": 3}, "sets": [{"reps": 6, "each_side": True}]}]})
    assert L.suggest(h, item)["text"] == "7 reps"
    h["sessions"][0]["exercises"][0]["sets"][0]["reps"] = 8
    assert "slower lowering" in L.suggest(h, item)["text"]
    heavy = L.empty("kg")
    heavy["sessions"].append({"date": "2027-03-01", "exercises": [{"id": "squat", "name": "Back squat", "prescribed": True,
                              "target": {"reps": "3-5", "rir": 2}, "sets": [{"reps": 5, "weight": 200, "unit": "kg", "rir": 6}]}]})
    assert L.suggest(heavy, {"id": "squat", "reps": "3-5", "rir": 2})["weight"] == 210


def test_per_hand_dumbbells_step_by_two_kilos():
    h = L.empty("kg")
    h["sessions"].append({"date": "2027-03-01", "exercises": [{"id": "stepup", "name": "Step-up", "prescribed": True,
                          "target": {"reps": "8-12", "rir": 2}, "sets": [{"reps": 12, "weight": 14, "unit": "kg", "per_hand": True, "rir": 2}]}]})
    assert L.suggest(h, {"id": "stepup", "reps": "8-12", "rir": 2})["text"] == "16 kg each hand"


# -- outputs -----------------------------------------------------------------------

def test_csv_has_every_set():
    h = L.load(os.path.join(EX, "10k", "lifts.json"))
    rows = list(csv.DictReader(io.StringIO(L.to_csv(h))))
    assert len(rows) == sum(len(e["sets"]) for s in h["sessions"] for e in s["exercises"])
    assert set(L.CSV_FIELDS) == set(rows[0])
    assert any(r["exercise_id"] == "other:leg-press" and r["instead_of"] == "stepup" for r in rows)


def test_week_text_for_the_weekly_review():
    h = L.load(os.path.join(EX, "10k", "lifts.json"))
    txt = L.week_text(h, "2027-04-05", "2027-04-11")
    assert "2027-04-05" in txt and "2027-04-07" in txt and "not counted as progress" in txt
    assert "no lifts logged" in L.week_text(h, "2026-01-01", "2026-01-07")


def test_snapshot_carries_progress_and_next_targets():
    raw, fetched = snapshot.load_raw(os.path.join(EX, "10k", "raw"))
    shipped = P.load(os.path.join(EX, "10k", "dashboard", "snapshot.json"))
    lifts = shipped["lifts"]
    assert lifts["unit"] == "lb" and lifts["next_date"] == "2027-04-28"
    assert lifts["next_targets"]["squat"]["text"] == "185 lb"         # cut after soreness: hold
    plan = copy.deepcopy(TENK)
    plan.pop("strength")
    snap = snapshot.build(plan, raw, fetched, __import__("datetime").datetime(2027, 4, 23, 8), L.load(os.path.join(EX, "10k", "lifts.json")))
    assert "lifts" not in snap                                         # no program, no lifting section


def test_cli_logs_dry_runs_and_refuses_unconfirmed_garmin(tmp_path):
    plan_path = tmp_path / "plan.json"
    P.save(copy.deepcopy(TENK), str(plan_path))

    def run(*args):
        return subprocess.run([sys.executable, COACH] + list(args), capture_output=True, text=True)
    r = run("strength-log", str(plan_path), "--date", "2027-04-28", "--lift", "squat 2x5 at 135, 3 left", "--dry-run")
    assert r.returncode == 0 and "no unit" in r.stdout and "dry run" in r.stdout
    assert not (tmp_path / "lifts.json").exists()
    r = run("strength-log", str(plan_path), "--date", "2027-04-28", "--lift", "squat 2x5 at 135, 3 left")
    assert r.returncode == 1 and "not saved" in r.stdout                # a question, not a guess
    r = run("strength-log", str(plan_path), "--date", "2027-04-28", "--unit", "lb", "--soreness", "2",
            "--lift", "squat 2x5 at 135, 3 left", "--lift", "trap bar deadlift 2x5 at 225 lb, 3 left")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "next time (2027-05-05)" in r.stdout and "lb" in r.stdout
    plan = P.load(str(plan_path))
    assert S.for_date(plan, "2027-04-28")["log"] == {"soreness": 2, "rir": 3}     # main-lift reps in reserve from the sets
    assert L.load(str(tmp_path / "lifts.json"))["unit"] == "lb"
    (tmp_path / "g.json").write_text(json.dumps(GARMIN))
    r = run("strength-log", str(plan_path), "--date", "2027-05-05", "--garmin", str(tmp_path / "g.json"))
    assert r.returncode == 1 and "unreliable" in r.stdout or "check:" in r.stdout
    assert not any(s["date"] == "2027-05-05" for s in L.load(str(tmp_path / "lifts.json"))["sessions"])
    r = run("lifts", str(plan_path), "--csv", str(tmp_path / "out.csv"))
    assert r.returncode == 0 and (tmp_path / "out.csv").read_text().count("\n") == 5
    r = run("lifts", str(plan_path))
    assert "Back squat or leg press" in r.stdout and "135 lb x 5" in r.stdout
    r = run("strength-show", str(plan_path), "--from", "2027-05-05", "--to", "2027-05-05")
    assert "135 lb" in r.stdout
    r = run("strength-log", str(plan_path), "--date", "2027-04-29", "--lift", "bench 3x8 at 95 lb")
    assert r.returncode == 0 and "not in the program today" in r.stdout
    assert S.for_date(P.load(str(plan_path)), "2027-04-29") is None    # an extra day does not touch the plan


@pytest.mark.parametrize("name", ["10k", "half-marathon"])
def test_lifts_schema_agrees_with_jsonschema(name):
    jsonschema = pytest.importorskip("jsonschema")
    with open(L.SCHEMA_PATH) as fh:
        schema = json.load(fh)
    jsonschema.Draft202012Validator.check_schema(schema)
    h = L.load(os.path.join(EX, name, "lifts.json"))
    assert list(jsonschema.Draft202012Validator(schema).iter_errors(h)) == []
    bad = copy.deepcopy(h)
    bad["sessions"][0]["exercises"][0]["sets"][0]["weight"] = -5
    assert L.problems(bad) and list(jsonschema.Draft202012Validator(schema).iter_errors(bad))
