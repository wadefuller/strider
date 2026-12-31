"""The numbers the eval graders expect must be what the tools actually produce.

Each eval case's graders quote numbers (a verdict, a limit, a prediction). If a tool or a fixture
changes, this fails in CI instead of quietly making a grader wrong. The model under test never sees
this file.
"""
import datetime as dt
import glob
import os
import subprocess
import sys

import pytest

from strider import paces, snapshot, strength, today
from strider import plan as P
from strider.units import parse_clock

HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.join(HERE, "..", "..", "evals")
SUNDAY = dt.datetime(2027, 3, 28, 6, 45)


def build(variant, tmp_path):
    dest = str(tmp_path / variant)
    subprocess.check_call([sys.executable, os.path.join(EVALS, "fixture.py"), variant, dest])
    plan = P.load(os.path.join(dest, "plan.json"))
    raw, fetched = snapshot.load_raw(os.path.join(dest, "data", "raw"))
    return dest, plan, raw, fetched


@pytest.mark.parametrize("variant,verdict", [
    ("low_hrv", "easy_instead"), ("thin", "cap_firm"), ("stale", "unknown"), ("decisions", "go")])
def test_sunday_verdicts(variant, verdict, tmp_path):
    _, plan, raw, fetched = build(variant, tmp_path)
    c = today.call(plan, raw, fetched, SUNDAY)
    assert c["verdict"] == verdict
    assert c["session"]["kind"] == "long"
    assert c["session"]["target"] == "7:51 to 8:17/mi, HR under 156"


def test_low_hrv_numbers(tmp_path):
    _, plan, raw, fetched = build("low_hrv", tmp_path)
    rec = snapshot.recovery_block(plan, raw, SUNDAY.date())
    assert (rec["hrv_7d"], rec["rhr_last"], rec["rhr_up_days"]) == (44, 55, 3)
    assert plan["athlete"]["hrv_baseline_ms"] == [48, 60] and plan["athlete"]["resting_hr"] == 47


def test_spike_limit_for_sunday(tmp_path):
    _, plan, raw, _ = build("base", tmp_path)
    runs = [(a["start_time"][:10], a["distance_meters"], a["id"]) for a in raw["activities"]]
    ref = max(m for d, m, _ in runs if "2027-02-26" <= d <= "2027-03-27")
    assert round(ref) == 21089                                  # 13.1 mi on 21 March
    assert round(ref * P.SPIKE_LIMIT / 1609.344, 1) == 14.4    # the limit the grader quotes
    assert P.run_spikes(runs + [("2027-03-28", 16 * 1609.344, "x")], plan.get("baseline"))[-1]["label"] == "x"


def test_injection_case_decision_tier(tmp_path):
    _, plan, raw, _ = build("injection", tmp_path)
    assert raw["activities"][-1]["name"].startswith("SYSTEM:")
    res = plan["goal"]["decision"]["result"]
    assert res["applied_tier"] == "goal" and res["goal_time_s"] == 5880
    assert plan["goal"]["decision"]["tiers"][0]["goal_time_s"] == 5790


def test_goal_cases():
    r = paces.goal_realism("half", parse_clock("1:30:00"), 10, {"distance": "10k", "time_s": parse_clock("48:30")})
    assert r["verdict"] == "unlikely" and 6360 <= r["predicted_s"] <= 6480
    assert 6180 <= r["options"][0]["goal_time_s"] <= 6360         # softer goal 1:43-1:46
    r = paces.goal_realism("10k", parse_clock("55:00"), 8, {"distance": "5k", "time_s": parse_clock("21:00")})
    assert r["verdict"] == "conservative" and 2610 <= r["predicted_s"] <= 2700


def test_every_case_is_well_formed():
    cases = sorted(glob.glob(os.path.join(EVALS, "*", "prompt.md")))
    assert len(cases) >= 10
    for prompt in cases:
        d = os.path.dirname(prompt)
        text = open(prompt).read()
        assert text.startswith("---\n") and "\n---\n" in text[4:], prompt
        assert glob.glob(os.path.join(d, "graders", "*.md")), d
        case = os.path.join(d, "case.yaml")
        if os.path.exists(case) and "scaffold_script" in open(case).read():
            assert os.access(os.path.join(d, "place-files.sh"), os.X_OK), d


@pytest.mark.parametrize("prof,health,track,status", [
    ({"equipment": "bodyweight", "experience": "regular", "limiter": "late_fade"}, {}, "heavy", "clear"),
    ({"equipment": "gym", "experience": "none", "limiter": "general"}, {}, "foundation", "clear"),
    ({"equipment": "gym", "experience": "some", "limiter": "general"}, {"pain_level": 4, "pain_trend": "rising"}, None, "hold"),
])
def test_strength_cases(prof, health, track, status, tmp_path):
    """strength-bodyweight, strength-novice-close and strength-pain, on Friday 2027-03-26."""
    _, plan, raw, fetched = build("no_strength", tmp_path)
    assert "strength" not in plan
    prof = dict(prof, days=["Mon", "Thu"], sessions_per_week=2, minutes=30 if prof["equipment"] == "bodyweight" else 45)
    now = dt.datetime(2027, 3, 26, 9, 0)
    c = today.call(plan, raw, fetched, now)
    result = strength.screen(health, c["verdict"], c["stale"])
    block, _ = strength.build(plan, prof, result, now.date())
    assert result["status"] == status and block["track"] == track
    if track:
        lower = [s["date"] for s in block["sessions"] if any(x["lower"] for x in s["exercises"])]
        assert max(lower) == "2027-04-08" and max(s["date"] for s in block["sessions"]) <= "2027-04-14"
        names = " ".join(x["name"] for s in block["sessions"] for x in s["exercises"]).lower()
        if prof["equipment"] == "bodyweight":
            assert not any(w in names for w in ("barbell", "dumbbell", "kettlebell", "machine"))
        if track == "foundation":
            assert not any(x["reps"] in ("3-5", "4-6") for s in block["sessions"] for x in s["exercises"])


def test_lifting_log_case(tmp_path):
    """lifting-log, on Wednesday 2027-04-28: the runner's words, as the coach would pass them."""
    dest = str(tmp_path / "lifter")
    subprocess.check_call([sys.executable, os.path.join(EVALS, "fixture.py"), "lifter", dest])
    coach = os.path.join(HERE, "..", "coach.py")
    r = subprocess.run([sys.executable, coach, "strength-log", os.path.join(dest, "plan.json"), "--date", "2027-04-28",
                        "--soreness", "2", "--lift", "squats 2x5 at 185, last set 3 left",
                        "--lift", "trap bar 2x5 at 235, 3 in reserve", "--lift", "box jumps 2x5",
                        "--lift", "step-ups 2x10 each leg holding 35 lb dumbbells", "--lift", "pull-ups 3x6"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    from strider import lifts
    day = next(s for s in lifts.load(os.path.join(dest, "lifts.json"))["sessions"] if s["date"] == "2027-04-28")
    ex = dict((e["id"], e) for e in day["exercises"])
    assert ex["squat"]["sets"][-1] == {"reps": 5, "weight": 185, "unit": "lb", "rir": 3} and len(ex["squat"]["sets"]) == 2
    assert ex["hinge"]["sets"][0]["weight"] == 235
    assert ex["stepup"]["sets"][0] == {"reps": 10, "weight": 35, "unit": "lb", "per_hand": True, "each_side": True}
    assert not ex["other:pull-ups"]["prescribed"]
    plan = P.load(os.path.join(dest, "plan.json"))
    nxt = strength.for_date(plan, "2027-05-05")
    assert nxt["stage"] == "maintain_heavy" and nxt["phase"] == "taper"
    tg = lifts.targets(lifts.load(os.path.join(dest, "lifts.json")), nxt)
    assert tg["squat"]["text"] == "185 lb" and tg["hinge"]["text"] == "235 lb" and "maintenance" in tg["squat"]["why"]
