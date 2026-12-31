"""US customary units by default (miles, minutes per mile, pounds, feet), metric as an explicit choice.

Storage stays metric (meters, seconds per kilometer); only what a runner reads changes. The bundled
examples are both in miles, so the metric fixture here is the 10K example rebuilt with "units": "km".
"""
import copy
import datetime as dt
import json
import os
import re
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

from strider import blockgen, calendar, lifts as L, paces, snapshot  # noqa: E402
from strider import garmin_strength as G  # noqa: E402
from strider import plan as P  # noqa: E402
from strider.units import MI, climb_rate, fmt_climb, fmt_gap, fmt_pace, pace_in_units  # noqa: E402

EX = os.path.join(HERE, "..", "..", "examples")
COACH = os.path.join(HERE, "..", "coach.py")
METRIC = re.compile(r"(?<![\w.])(km|kg|kgs|kilos?|kilomet\w*|kilogram\w*|m/km|s/km)\b|/km\b|\d m\b|\d+(\.\d+)? m (?:net )?climb")


def strings(x):
    """Every string value in a JSON-like structure (keys such as pace_s_per_km are names, not display text)."""
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from strings(v)


def metric_in(texts):
    return sorted(set(t for t in texts if METRIC.search(t)))


def run(*args):
    return subprocess.run([sys.executable, COACH] + list(args), capture_output=True, text=True)


TENK = P.load(os.path.join(EX, "10k", "plan.json"))
SPEC = json.load(open(os.path.join(EX, "10k", "block-input.json")))


def metric_plan():
    spec = copy.deepcopy(SPEC)
    spec["units"] = "km"
    return blockgen.build_block(spec)[0]


# -- defaults ----------------------------------------------------------------------------

def test_new_plans_default_to_miles_and_pounds():
    spec = copy.deepcopy(SPEC)
    spec.pop("units")
    plan, _ = blockgen.build_block(spec)
    assert plan["units"] == "mi" and L.default_unit(plan) == "lb"
    assert "mi" in blockgen.describe("half") and "km" not in blockgen.describe("half")
    assert "--units" in run("goal", "--help").stdout
    r = run("goal", "--distance", "10k", "--goal", "40:45", "--weeks", "8", "--threshold", "6:34")
    assert r.returncode == 0 and "/mi" in r.stdout and "/km" not in r.stdout, r.stdout


def test_the_weight_unit_follows_the_plan_unless_overridden():
    assert L.default_unit({"units": "mi"}) == "lb"
    assert L.default_unit({"units": "km"}) == "kg"
    assert L.default_unit({}) == "kg"          # an older plan that names no units has always been metric
    assert L.default_unit({"units": "mi", "athlete": {"weight_unit": "kg"}}) == "kg"
    plan = copy.deepcopy(TENK)
    plan["athlete"]["weight_unit"] = "kg"
    assert P.schema_errors(plan) == []


def test_a_stored_unit_is_kept_and_converted_never_relabeled():
    h = L.empty("kg")
    sess = next(s for s in TENK["strength"]["sessions"] if any(x["id"] == "squat" for x in s["exercises"]))
    L.record(h, TENK, sess["date"], L.parse("squat 2x5 at 85 kg, 2 left", None, sess))
    assert L.history_for(TENK, None)["unit"] == "lb"     # no file: the plan's unit
    assert L.progress(h, TENK, "lb")["lifts"][0]["last"]["weight"] == 187     # 85 kg shown in pounds
    assert L.progress(h, TENK)["lifts"][0]["last"]["weight"] == 85             # the file's own unit


# -- the metric opt-in still works ----------------------------------------------------------

def test_metric_plan_reads_in_kilometers_and_kilograms():
    plan = metric_plan()
    assert plan["units"] == "km" and L.default_unit(plan) == "kg"
    titles = " ".join(d["title"] for w in plan["weeks"] for d in w["days"])
    assert " km" in titles and not re.search(r"\d mi\b", titles)
    assert "/km" in plan["goal"]["realism"]["summary"]
    assert "/km" in calendar.to_ics(plan) and "/mi" not in calendar.to_ics(plan)


# -- no metric in a US plan's output --------------------------------------------------------------

def test_us_example_files_have_no_metric_text():
    tenk = os.path.join(EX, "10k")
    snap = json.load(open(os.path.join(tenk, "dashboard", "snapshot.json")))
    texts = list(strings(snap)) + list(strings(TENK))
    texts += open(os.path.join(tenk, "athlete.md")).read().splitlines()
    texts += open(os.path.join(tenk, "plan.ics")).read().splitlines()
    assert metric_in(texts) == []


def test_us_plan_cli_output_has_no_metric_text(tmp_path):
    tenk = os.path.join(EX, "10k")
    for f in ("plan.json", "lifts.json"):
        (tmp_path / f).write_text(open(os.path.join(tenk, f)).read())
    plan = str(tmp_path / "plan.json")
    raw = os.path.join(tenk, "raw")
    out = []
    for args in (("today", plan, "--raw", raw, "--now", "2027-04-23T08:00:00"),
                 ("strength-show", plan, "--from", "2027-04-20", "--to", "2027-05-10"),
                 ("lifts", plan), ("validate", plan), ("calendar", plan, "--json"),
                 ("strength-workouts", plan, "-o", str(tmp_path / "w"), "--choose", "squat=back-squat",
                  "--choose", "hinge=trap-bar")):
        r = run(*args)
        assert r.returncode in (0, 3), (args, r.stdout + r.stderr)
        out += r.stdout.splitlines()
    run("lifts", plan, "--csv", str(tmp_path / "lifts.csv"))
    out += (tmp_path / "lifts.csv").read_text().splitlines()
    for f in sorted(os.listdir(tmp_path / "w")):
        out += list(strings(json.load(open(tmp_path / "w" / f))))
    assert metric_in(t for t in out if t != "kilogram") == []     # "kilogram" is Garmin's weight unit key
    assert any(" lb" in line for line in out) and any("/mi" in line for line in out)


def test_judging_and_validation_text_follows_the_plans_units():
    assert fmt_gap(10, "mi") == "16 s per mile" and fmt_gap(10, "km") == "10 s per km"
    assert fmt_climb(30, "mi") == "98 ft" and fmt_climb(30, "km") == "30 m"
    assert fmt_climb(-12, "mi", signed=True) == "-39 ft"
    assert climb_rate(20, "mi") == (106, "ft/mi") and climb_rate(20, "km") == (20, "m/km")
    plan = copy.deepcopy(TENK)
    week = plan["weeks"][0]
    week["planned_m"] = week["planned_m"] * 2
    _, warnings = P.validate(plan)
    assert any("mi but planned_m says" in w for w in warnings) and not metric_in(warnings)
    r = paces.goal_realism("10k", 2445, 8, threshold_pace=245, units="mi")
    assert "/mi" in r["summary"] and not metric_in([r["summary"]])
    assert "/km" in paces.goal_realism("10k", 2445, 8, threshold_pace=245, units="km")["summary"]


def test_dashboard_converts_pace_gaps_and_climb():
    html = open(os.path.join(HERE, "..", "..", "dashboard", "index.html")).read()
    assert 'pace_s_per_km + " s/km' not in html and 'gain_m_per_km + " m/km"' not in html
    assert 'Climb per km' not in html and 'Math.round(r.climb_m) + " m"' not in html
    assert "function gap(" in html and "function climb(" in html and "ft/mi" in html


# -- conversions ---------------------------------------------------------------------------------

@pytest.mark.parametrize("lb", [45, 95, 135, 185, 225, 315, 405])
def test_pounds_round_trip_through_kilograms(lb):
    assert L.convert(L.convert(lb, "lb", "kg"), "kg", "lb") == pytest.approx(lb, abs=1e-9)
    assert round(round(lb * L.KG_PER_LB, 3) / L.KG_PER_LB, 1) == lb     # what Garmin gets reads back exactly


def test_pace_round_trips():
    for s_per_km in (180, 245, 300, 372.8):
        per_mi = pace_in_units(s_per_km, "mi")
        assert per_mi == pytest.approx(s_per_km * MI / 1000)
        assert per_mi * 1000 / MI == pytest.approx(s_per_km)
    assert fmt_pace(245, "mi") == "6:34/mi" and fmt_pace(245, "km") == "4:05/km"


def test_suggestions_from_a_kilogram_log_land_on_five_pound_steps():
    sess = [s for s in TENK["strength"]["sessions"] if any(x["id"] == "squat" for x in s["exercises"])]
    first, nxt = sess[0], sess[1]
    h = L.empty("kg")
    L.record(h, TENK, first["date"], L.parse("squat 2x5 at 85 kg, 4 left", None, first))   # 187.4 lb
    item = next(x for x in nxt["exercises"] if x["id"] == "squat")
    up = L.suggest(h, item, "lb", before=nxt["date"], stage="heavy")
    assert up["weight"] % 5 == 0 and up["weight"] > 187
    hold = L.suggest(h, item, "lb", cut=True, before=nxt["date"])
    assert hold["weight"] == 185                      # holding never goes over what was lifted
    assert L.suggest(h, item, "kg", cut=True, before=nxt["date"])["weight"] == 85    # a kg log is untouched


def test_garmin_gets_kilograms_to_the_gram_so_pounds_read_back_exactly():
    plan = TENK
    s = next(x for x in plan["strength"]["sessions"] if x["date"] == "2027-04-28")
    history = L.load(os.path.join(EX, "10k", "lifts.json"))
    weights = G.next_weights([s], dict(history, choices={"squat": "back-squat", "hinge": "trap-bar"}))[s["date"]]
    body, _ = G.workout(s, None, dict(history, choices={"squat": "back-squat", "hinge": "trap-bar"}), weights)
    steps = [x for x in G_steps(body) if x.get("weightValue") is not None]
    assert steps and all(x["weightUnit"]["unitKey"] == "kilogram" for x in steps)
    assert all(round(x["weightValue"] / L.KG_PER_LB, 2) % 5 == 0 for x in steps)
    assert all(x["description"].endswith("lb") or "lb each hand" in x["description"] for x in steps)


def G_steps(body):
    out = []

    def walk(steps):
        for x in steps:
            if x.get("workoutSteps"):
                walk(x["workoutSteps"])
            else:
                out.append(x)
    for seg in body["workoutSegments"]:
        walk(seg["workoutSteps"])
    return out


def test_snapshot_for_a_metric_plan_still_says_km():
    plan = metric_plan()
    raw, fetched = snapshot.load_raw(os.path.join(EX, "10k", "raw"))
    snap = snapshot.build(plan, raw, fetched, dt.datetime(2027, 4, 23, 8), L.load(os.path.join(EX, "10k", "lifts.json")))
    assert any(METRIC.search(t) for t in strings(snap))
