"""The strength program: health screen, tracks, placement rules, reflow, logging and outputs."""
import copy
import datetime as dt
import itertools
import json
import os
import subprocess
import sys

import pytest

from strider import blockgen, snapshot, strength as S, sweep, today
from strider import plan as P

HERE = os.path.dirname(os.path.abspath(__file__))
EX = os.path.join(HERE, "..", "..", "examples")
COACH = os.path.join(HERE, "..", "coach.py")
HALF = P.load(os.path.join(EX, "half-marathon", "plan.json"))
START = dt.date(2027, 2, 8)           # the half-marathon block starts here; the race is 2027-04-18


def bare():
    plan = copy.deepcopy(HALF)
    plan.pop("strength", None)
    return plan


def profile(**kw):
    p = {"equipment": "gym", "experience": "regular", "limiter": "general", "days": ["Mon", "Wed", "Thu"],
         "sessions_per_week": 2, "minutes": 45}
    p.update(kw)
    return p


def program(plan, prof, health=None, today_=START, verdict="go"):
    block, notes = S.build(plan, prof, S.screen(health or {}, verdict), today_)
    S.apply(plan, block)
    return block, notes


# -- screen ---------------------------------------------------------------------

@pytest.mark.parametrize("health,status", [
    ({}, "clear"),
    ({"pain_level": 2, "pain_trend": "settling"}, "limited"),
    ({"pain_level": 3, "pain_trend": "settling"}, "limited"),
    ({"pain_level": 3, "pain_trend": "steady"}, "hold"),
    ({"pain_level": 2, "pain_trend": "rising"}, "hold"),
    ({"pain_level": 5, "pain_trend": "settling"}, "hold"),
    ({"needs_clearance": ["pregnancy"]}, "hold"),
    ({"needs_clearance": ["heart"], "cleared": True}, "limited"),
    ({"needs_clearance": ["postpartum"], "cleared": True, "clinician_limits": "no jumping"}, "limited"),
])
def test_screen(health, status):
    assert S.screen(health)["status"] == status


def test_screen_holds_before_it_looks_at_data_and_refreshes_stale_data():
    assert S.screen({"pain_level": 4, "pain_trend": "rising"}, stale=True)["status"] == "hold"
    assert S.screen({}, stale=True)["status"] == "refresh"
    assert S.screen({}, "easy_instead")["start_easy"] is True
    assert S.screen({}, "go")["start_easy"] is False


def test_hold_writes_no_program_and_keeps_logistics():
    plan = bare()
    before = [x for x in plan["logistics"] if x["kind"] == "strength"]
    block, notes = program(plan, profile(), {"pain_level": 5, "pain_trend": "rising"})
    assert block["track"] is None and block["sessions"] == [] and "physical therapist" in notes[0]
    assert [x for x in plan["logistics"] if x["kind"] == "strength"] == before
    assert P.validate(plan)[0] == []


# -- tracks ---------------------------------------------------------------------

def test_tracks_follow_experience_and_runway():
    assert program(bare(), profile(experience="regular"))[0]["track"] == "heavy"
    assert program(bare(), profile(experience="none"))[0]["track"] == "progressive"
    late = dt.date(2027, 3, 22)                   # 3.6 weeks before the 10-day cutoff
    block, notes = program(bare(), profile(experience="none"), today_=late)
    assert block["track"] == "foundation" and any("too short" in n for n in notes)
    assert program(bare(), profile(experience="regular"), {"pain_level": 1, "pain_trend": "settling"})[0]["track"] == "foundation"


def test_a_novice_starts_with_technique_and_never_lifts_heavy():
    block, _ = program(bare(), profile(experience="none"))
    stages = [s["stage"] for s in block["sessions"]]
    assert stages[0] == "technique" and "build" in stages
    first_build = min(s["date"] for s in block["sessions"] if s["stage"] == "build")
    assert (dt.date.fromisoformat(first_build) - START).days >= 21        # three technique weeks
    for s in block["sessions"]:
        assert not any(x["reps"] in ("3-5", "4-6") for x in s["exercises"])


def test_low_recovery_makes_the_first_week_technique():
    block, notes = program(bare(), profile(), verdict="easy_instead")
    assert block["sessions"][0]["stage"] == "technique"
    assert any(s["stage"] == "heavy" for s in block["sessions"])


# -- placement: running wins ----------------------------------------------------

def _rule_violations(plan):
    race = dt.date.fromisoformat(plan["race"]["date"])
    demanding = dict(((d.get("ran_on") if d.get("status") == "moved" else None) or d["date"], d["kind"])
                     for _, d in P.all_days(plan) if d["kind"] in ("key", "test", "long", "race")
                     and d.get("status") not in ("missed", "skipped"))
    out = []
    dates = []
    for s in plan["strength"]["sessions"]:
        day = dt.date.fromisoformat(s["date"])
        nxt = (day + dt.timedelta(days=1)).isoformat()
        if nxt in demanding:
            out.append("day before %s" % demanding[nxt])
        if demanding.get(s["date"]) in ("long", "race"):
            out.append("on a %s day" % demanding[s["date"]])
        if any(x["lower"] for x in s["exercises"]) and (race - day).days < S.LOWER_CUTOFF_DAYS:
            out.append("lower body inside 10 days")
        if (race - day).days <= S.QUIET_DAYS:
            out.append("inside the last 3 days")
        dates.append(day)
    out += ["too close" for a, b in zip(dates, dates[1:]) if (b - a).days < S.MIN_GAP_DAYS]
    return out


DAY_SETS = [["Mon", "Wed", "Thu"], ["Tue", "Thu", "Sat"], ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], ["Sat"]]


@pytest.mark.parametrize("equipment,experience,days,n", list(itertools.product(
    S.EQUIPMENT, S.EXPERIENCE, DAY_SETS, (1, 3))))
def test_every_combination_keeps_the_rules(equipment, experience, days, n):
    plan = bare()
    program(plan, profile(equipment=equipment, experience=experience, days=days, sessions_per_week=n))
    assert _rule_violations(plan) == []
    assert P.validate(plan)[0] == []
    for s in plan["strength"]["sessions"]:
        assert s["minutes"] <= 45 or len(s["exercises"]) == 2


def test_no_room_means_strength_is_dropped_not_running():
    plan = bare()
    runs = json.dumps(plan["weeks"])
    block, notes = program(plan, profile(days=["Sat"]))      # Saturday is always the day before the long run
    assert block["sessions"] == [] and any("running comes first" in n for n in notes)
    assert json.dumps(plan["weeks"]) == runs


def test_key_days_come_first_and_get_the_after_the_run_note():
    block, _ = program(bare(), profile(days=["Wed", "Thu"], sessions_per_week=1))
    wed = [s for s in block["sessions"] if dt.date.fromisoformat(s["date"]).weekday() == 2]
    assert wed and all("After the run" in s.get("notes", "") for s in wed)


def _lower_sets(s):
    return sum(x["sets"] for x in (s["exercises"] if isinstance(s, dict) else s) if x["lower"])


def test_heavier_session_goes_on_the_key_run_day_and_the_other_day_is_lighter():
    """Mon/Wed/Fri, key runs on Wednesdays: session A after Wednesday's run, the lighter B on Monday."""
    plan = bare()
    block, _ = program(plan, profile(experience="some", limiter="late_fade", days=["Mon", "Wed", "Fri"], minutes=40))
    by_date = dict((s["date"], s) for s in block["sessions"])
    mon, wed = by_date["2027-03-08"], by_date["2027-03-10"]           # week 5; 4 x 8 min at threshold on Wednesday
    assert wed["exercises"][0]["id"] == "squat" and "After the run" in wed["notes"] and "lighter" not in wed["title"]
    assert "lighter" in mon["title"] and not any(x["id"] in ("squat", "hinge", "split") for x in mon["exercises"])
    assert _lower_sets(mon) < _lower_sets(wed)
    keys = S._key_dates(plan)
    for s in block["sessions"]:
        if "lighter" not in s["title"] and s["stage"] != "upper_core":
            assert s["date"] in keys, s["date"]                           # every heavier session is on a key day


@pytest.mark.parametrize("stage", ["heavy", "technique", "build", "foundation"])
@pytest.mark.parametrize("equipment", S.EQUIPMENT)
def test_session_b_is_the_lighter_one(stage, equipment):
    prof = profile(equipment=equipment, minutes=90)
    a, b = S.build_session(stage, "A", prof), S.build_session(stage, "B", prof)
    assert _lower_sets(b) <= _lower_sets(a)
    assert not any(x["id"] == "split" or x["reps"] in ("3-5", "4-6") for x in b)
    main_a = next(x for x in a if x["lower"] and "rir" in x)
    main_b = next(x for x in b if x["lower"] and "rir" in x)
    assert main_b["rir"] >= main_a["rir"]


def test_one_session_a_week_stays_on_the_key_run_day():
    block, notes = program(bare(), profile(days=["Mon", "Wed"], sessions_per_week=1))
    keys = S._key_dates(bare())
    for s in block["sessions"]:
        if s["stage"] != "upper_core":
            assert s["date"] in keys and "lighter" not in s["title"]
    assert not any("key run is not on one of your strength days" in n for n in notes)


def test_when_the_key_day_is_not_available_the_heavier_session_gets_the_most_recovery():
    plan = bare()
    block, notes = program(plan, profile(days=["Mon", "Thu"]))         # key runs are on Wednesdays
    demanding = S._demanding_dates(plan)
    by_week = {}
    for s in block["sessions"]:
        by_week.setdefault(dt.date.fromisoformat(s["date"]).isocalendar()[1], []).append(s)
    for sessions in by_week.values():
        heavy = [s for s in sessions if "lighter" not in s["title"] and s["stage"] != "upper_core"]
        for s in heavy:
            day = dt.date.fromisoformat(s["date"])
            others = [dt.date.fromisoformat(x["date"]) for x in sessions if x is not s]
            assert all(S._days_to_next_hard(day, demanding) >= S._days_to_next_hard(o, demanding) for o in others)
    assert any("key run is not on one of your strength days" in n for n in notes)
    assert _rule_violations(plan) == []


def test_minutes_trim_the_session():
    short = program(bare(), profile(minutes=20))[0]["sessions"][0]
    long_ = program(bare(), profile(minutes=60))[0]["sessions"][0]
    assert len(short["exercises"]) < len(long_["exercises"]) and short["minutes"] <= 20 + 15


def test_bodyweight_heavy_sets_become_harder_single_leg_sets():
    block, _ = program(bare(), profile(equipment="bodyweight"))
    heavy = next(s for s in block["sessions"] if s["stage"] == "heavy" and "lighter" not in s["title"])
    main = heavy["exercises"][0]
    assert main["reps"] == "6-10" and main["rir"] == 1 and main.get("each_side")
    assert "gym" in main["alternatives"] and "home" in main["alternatives"]


# -- validation and reflow -----------------------------------------------------

def test_validation_catches_a_hand_edit():
    plan = bare()
    program(plan, profile())
    sess = next(s for s in plan["strength"]["sessions"] if s["status"] == "planned" and s["stage"] == "heavy")
    sess["date"] = "2027-04-10"                                 # a Saturday, before the long run, 8 days out
    errors = P.validate(plan)[0]
    assert any("day before a long run" in e for e in errors) and any("lower-body work 8 days" in e for e in errors)


def test_a_running_change_reflows_the_program():
    plan = bare()
    program(plan, profile(days=["Mon", "Thu"]))
    S.log_session(plan, plan["strength"]["sessions"][0]["date"], "done", soreness=2, rir=2)
    # move a key session onto the day after a planned strength Thursday's neighbour: Friday 2027-03-05
    thursday = next(s["date"] for s in plan["strength"]["sessions"] if s["date"] > "2027-03-01" and
                    dt.date.fromisoformat(s["date"]).weekday() == 3)
    friday = (dt.date.fromisoformat(thursday) + dt.timedelta(days=1)).isoformat()
    day = next(d for _, d in P.all_days(plan) if d["date"] == friday)
    day["kind"] = "key"
    assert any("day before a key session" in e for e in S.problems(plan))
    block, _ = S.build(plan, plan["strength"]["profile"], S.screen({}), dt.date(2027, 2, 20))
    S.apply(plan, block)
    assert S.problems(plan) == []
    assert thursday not in [s["date"] for s in block["sessions"]]
    assert block["sessions"][0]["status"] == "done"                 # history is kept


# -- logging and progression ---------------------------------------------------

def test_soreness_cuts_the_next_lower_body_session():
    plan = bare()
    program(plan, profile())
    a, b = plan["strength"]["sessions"][:2]
    sets_before = [x["sets"] for x in b["exercises"]]
    changes = S.log_session(plan, a["date"], "done", soreness=6)
    assert changes and [x["sets"] for x in b["exercises"]] == [max(1, n - 1) for n in sets_before]
    assert all(x["rir"] == y for x, y in zip([x for x in b["exercises"] if "rir" in x],
                                             [3 for _ in b["exercises"]]))
    assert b["cut"] == 1 and "soreness" in b["notes"]
    assert P.validate(plan)[0] == []


def test_soreness_that_touched_a_key_session_cuts_even_when_mild():
    plan = bare()
    program(plan, profile())
    a, b = plan["strength"]["sessions"][:2]
    assert S.log_session(plan, a["date"], "done", soreness=3, hurt_key=True)
    assert b["cut"] == 1


def test_an_easy_main_lift_adds_load_and_a_hard_one_holds_it():
    for rir, word in ((4, "add about 5%"), (1, "hold the load")):
        plan = bare()
        program(plan, profile())
        sessions = plan["strength"]["sessions"]
        a = next(s for s in sessions if s["exercises"][0]["id"] == "squat")         # a heavier A session
        nxt_a = next(s for s in sessions if s["date"] > a["date"] and s["exercises"][0]["id"] == "squat")
        between = [s for s in sessions if a["date"] < s["date"] < nxt_a["date"]]
        changes = S.log_session(plan, a["date"], "done", soreness=1, rir=rir)
        assert word in changes[0] and changes[0].startswith(nxt_a["date"])
        assert "squat" in nxt_a["notes"].lower() and not any("Last time" in s.get("notes", "") for s in between)


def test_two_skips_in_a_row_ask_about_the_schedule():
    plan = bare()
    program(plan, profile())
    a, b = plan["strength"]["sessions"][:2]
    S.log_session(plan, a["date"], "skipped")
    assert any("two sessions skipped" in c for c in S.log_session(plan, b["date"], "skipped"))


def test_log_rejects_unknown_dates_and_statuses():
    plan = bare()
    program(plan, profile())
    with pytest.raises(ValueError):
        S.log_session(plan, "2027-01-01", "done")
    with pytest.raises(ValueError):
        S.log_session(plan, plan["strength"]["sessions"][0]["date"], "maybe")


# -- outputs --------------------------------------------------------------------

def test_garmin_payload_uses_only_garmin_categories_and_integer_reps():
    for path in ("half-marathon", "10k"):
        plan = P.load(os.path.join(EX, path, "plan.json"))
        for s in plan["strength"]["sessions"]:
            w = S.garmin_workout(s, 1)
            assert w["name"].startswith("Strider W1 ") and len(w["name"]) <= 120
            for ex in w["exercises"]:
                assert isinstance(ex["reps"], int) and ex["reps"] >= 1 and ex["sets"] >= 1
                assert ex.get("category", "SQUAT") in S.GARMIN_CATEGORIES
                assert set(ex) <= {"name", "sets", "reps", "rest_seconds", "category"}


def test_today_shows_the_strength_session_and_cuts_it_on_a_low_day():
    plan = P.load(os.path.join(EX, "half-marathon", "plan.json"))
    raw, fetched = snapshot.load_raw(os.path.join(EX, "half-marathon", "raw"))
    sess = next(s for s in plan["strength"]["sessions"] if s["status"] == "planned")
    when = dt.datetime.fromisoformat(sess["date"] + "T07:00:00")
    for k in fetched:
        fetched[k] = (when - dt.timedelta(hours=1)).isoformat()
    c = today.call(plan, raw, fetched, when)
    assert c["strength"]["title"] == sess["title"] and c["strength"]["lines"]
    assert "Strength:" in today.text(c)
    for k in fetched:
        fetched[k] = (when - dt.timedelta(hours=60)).isoformat()      # stale: verdict unknown
    assert "skip it" in today.call(plan, raw, fetched, when)["strength"]["action"]


def test_plan_without_a_program_is_unchanged():
    spec = P.load(os.path.join(EX, "half-marathon", "block-input.json"))
    spec.pop("strength_program")
    plan, _ = blockgen.build_block(spec)
    assert "strength" not in plan and any(x["kind"] == "strength" for x in plan["logistics"])
    raw, fetched = snapshot.load_raw(os.path.join(EX, "half-marathon", "raw"))
    snap = snapshot.build(plan, raw, fetched, dt.datetime(2027, 3, 26, 8))
    assert "strength" not in snap


def test_block_input_program_replaces_the_strength_logistics():
    spec = P.load(os.path.join(EX, "10k", "block-input.json"))
    plan, notes = blockgen.build_block(spec)
    assert plan["strength"]["track"] == "heavy" and not any(x["kind"] == "strength" for x in plan["logistics"])
    assert any(n.startswith("strength: last lower-body session") for n in notes)


def test_sweep_finds_an_old_prescription():
    before = P.load(os.path.join(EX, "half-marathon", "plan.json"))
    after = copy.deepcopy(before)
    nxt = [s for s in after["strength"]["sessions"] if s["status"] == "planned" and s["stage"] != "upper_core"][-1]
    old_line = S.describe(nxt)
    S.log_session(after, max(s["date"] for s in after["strength"]["sessions"] if s["date"] < nxt["date"]), "done", soreness=7)
    assert S.describe(nxt) != old_line and old_line in sweep.stale_values(before, after)
    hits = sweep.sweep([os.path.join(EX, "half-marathon", "plan.ics")], [old_line])
    assert hits                                         # the calendar still carries the old prescription until regenerated


def test_cli_screens_writes_and_logs(tmp_path):
    plan_path = tmp_path / "plan.json"
    P.save(bare(), str(plan_path))
    (tmp_path / "p.json").write_text(json.dumps(profile(equipment="home", experience="some")))
    (tmp_path / "hold.json").write_text(json.dumps({"pain_level": 4, "pain_trend": "rising"}))

    def run(*args):
        return subprocess.run([sys.executable, COACH] + list(args), capture_output=True, text=True)
    r = run("strength", str(plan_path), "--profile", str(tmp_path / "p.json"), "--health", str(tmp_path / "hold.json"),
            "--now", "2027-02-08T07:00", "--write")
    assert r.returncode == 2 and "hold" in r.stdout
    # a hold sticks until new health answers say otherwise
    assert run("strength", str(plan_path), "--profile", str(tmp_path / "p.json"), "--now", "2027-02-08T07:00").returncode == 2
    (tmp_path / "ok.json").write_text("{}")
    r = run("strength", str(plan_path), "--profile", str(tmp_path / "p.json"), "--health", str(tmp_path / "ok.json"),
            "--now", "2027-02-08T07:00", "--write")
    assert r.returncode == 0 and "track: progressive" in r.stdout, r.stdout + r.stderr
    first = P.load(str(plan_path))["strength"]["sessions"][0]["date"]
    r = run("strength-log", str(plan_path), "--date", first, "--status", "done", "--soreness", "6", "--rir", "4",
            "--load", "squat=16 kg x 12")
    assert r.returncode == 0 and "cut" in r.stdout
    logged = P.load(str(plan_path))["strength"]["sessions"][0]["log"]
    assert logged == {"soreness": 6, "rir": 4}
    # the older --load form now lands in lifts.json, set by set, next to the plan
    kept = json.loads((tmp_path / "lifts.json").read_text())
    squat = next(e for e in kept["sessions"][0]["exercises"] if e["id"] == "squat")
    assert squat["sets"] == [{"reps": 12, "weight": 16, "unit": "kg"}]
    out = tmp_path / "w"
    assert run("strength-workouts", str(plan_path), "-o", str(out)).returncode == 0
    assert len(os.listdir(out)) == sum(1 for s in P.load(str(plan_path))["strength"]["sessions"] if s["status"] == "planned")
    # a reflow without --profile uses the stored one
    assert run("strength", str(plan_path), "--now", "2027-02-20T07:00", "--write").returncode == 0
