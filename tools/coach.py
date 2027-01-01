#!/usr/bin/env python3
"""Strider command line. Python 3.9+, standard library only.

  coach.py validate PLAN
  coach.py block INPUT.json -o plan.json
  coach.py threshold --raw DIR --lthr N [--factor F]
  coach.py workouts PLAN -o DIR [--from DATE] [--to DATE]
  coach.py calendar PLAN -o plan.ics | --json
  coach.py analyze PLAN --date DATE --splits FILE [--typed FILE]
  coach.py sync PLAN --raw DIR --out DIR [--now ISO] [--write-plan]
  coach.py form --records FILE [--splits FILE]
  coach.py chart PLAN [--goal H:MM:SS]
  coach.py review PLAN --splits FILE [--chip H:MM:SS]
  coach.py recovery-check PLAN --raw DIR [--now ISO]
  coach.py today PLAN --raw DIR [--now ISO | --date DATE] [--json] [--decisions FILE]       exit 3 when there is no fresh data
  coach.py goal --distance D --goal H:MM:SS --weeks N [--recent D:H:MM:SS] [--threshold M:SS] [--units km|mi]
  coach.py decisions FILE [--on DATE] [--json]
  coach.py decide FILE --kind K --what TEXT --why TEXT [--applies standing|once|until:DATE] [--source runner|data|coach] [--date DATE] [--replaces DATE]
  coach.py sweep --old VALUE ... | --before OLD.json --after NEW.json  PATH ...
  coach.py strength PLAN [--profile FILE] [--health FILE] [--raw DIR] [--now ISO] [--write] [--json]   exit 2 on hold, 3 when data is stale
  coach.py strength-log PLAN --date DATE [--status done|skipped] [--lift TEXT ...] [--garmin FILE [--confirmed]] [--dry-run]
                    [--soreness N] [--rir N] [--hurt-key] [--note TEXT] [--lifts FILE] [--unit kg|lb]
  coach.py strength-show PLAN [--from DATE] [--to DATE] [--lifts FILE]
  coach.py lifts PLAN [--lifts FILE] [--all] [--from DATE] [--to DATE] [--unit kg|lb] [--csv OUT] [--json]
  coach.py strength-workouts PLAN -o DIR [--from DATE] [--to DATE] [--lifts FILE] [--choose ID=OPTION ...] [--unit kg|lb]
                    [--simple]   upload_workout bodies (exercise keys, timed holds, next target weights); --simple: create_strength_workout arguments
  coach.py refresh FOLDER [--now ISO] [--signed-in] [--publish] [--token-dir DIR]   fetch from Garmin without Claude, rebuild the dashboard
                    exit 0 all fetched, 6 partly, 1 nothing (or offline), 2 sign-in rejected, 3 rate limited, 4 busy, 5 not published
                    (needs python-garminconnect: uv run --no-project --with garminconnect==0.3.22 python3 tools/coach.py refresh ...)
  coach.py publish FOLDER [--remote NAME] [--what dashboard|folder]   commit allowlisted files and push to a private GitHub repo
  coach.py schedule install|status|uninstall [--folder FOLDER] [--times 06:30,12:30,19:30] [--token-dir DIR] [--dry-run]   macOS launchd job for refresh
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from strider import blockgen, calendar, decisions, fitform, garmin_fetch, garmin_strength, judge, laps, lifts, paces, race, snapshot, strength, sweep, today, workout  # noqa: E402
from strider import plan as P  # noqa: E402
from strider.units import fmt_clock, fmt_pace, parse_clock  # noqa: E402

DASHBOARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dashboard", "index.html")


def _json(obj):
    print(json.dumps(obj, indent=2))


def _laps(path):
    body = P.load(path)
    if isinstance(body, dict) and "result" in body:
        body = body["result"]
    return body["laps"] if isinstance(body, dict) else body


def _now(text):
    return dt.datetime.fromisoformat(text) if text else dt.datetime.now()


def cmd_validate(a):
    errors, warnings = P.validate(P.load(a.plan))
    for w in warnings:
        print("warning: " + w)
    for e in errors:
        print("ERROR: " + e)
    print("%s: %d errors, %d warnings" % (a.plan, len(errors), len(warnings)))
    return 1 if errors else 0


def cmd_block(a):
    plan, notes = blockgen.build_block(P.load(a.input))
    errors, warnings = P.validate(plan)
    P.save(plan, a.out)
    for n in notes:
        print("note: " + n)
    for w in warnings:
        print("warning: " + w)
    for e in errors:
        print("ERROR: " + e)
    print("wrote %s: %d weeks, goal %s (provisional)" % (a.out, len(plan["weeks"]), fmt_clock(plan["goal"]["time_s"], True)))
    return 1 if errors else 0


def cmd_threshold(a):
    reps = []
    data, _ = snapshot.load_raw(a.raw)
    dates = dict((str(x["id"]), str(x.get("start_time", ""))[:10]) for x in data["activities"])
    for aid, lap_list in data["splits"].items():
        s = laps.summarize(lap_list, a.factor)
        for r in (s or {}).get("reps", []):
            if r["hr_reliable"]:
                reps.append({"pace_s_per_km": r["pace_s_per_km"], "hr": r["hr"], "duration_s": r["duration_s"],
                             "date": dates.get(aid, "")})
    found = paces.derive_threshold(reps, a.lthr)
    if not found:
        print("Fewer than two reps of 5+ minutes at %d-%d bpm. Estimate from a race instead, and say it is an estimate."
              % (a.lthr - 10, a.lthr))
        return 1
    found["pace_km"] = fmt_pace(found["pace_s_per_km"], "km")
    found["pace_mi"] = fmt_pace(found["pace_s_per_km"], "mi")
    _json(found)
    return 0


def cmd_workouts(a):
    plan = P.load(a.plan)
    os.makedirs(a.out, exist_ok=True)
    n = 0
    for week, day in P.all_days(plan):
        if not day.get("steps") or day["kind"] not in P.RUN_KINDS or day["status"] != "planned":
            continue
        if (a.start and day["date"] < a.start) or (a.end and day["date"] > a.end):
            continue
        with open(os.path.join(a.out, day["date"] + ".json"), "w") as fh:
            json.dump(workout.to_garmin(day, plan, week["n"]), fh, indent=2)
        n += 1
    print("wrote %d workouts to %s (one file per date; pass each to upload_workout, then schedule_workout)" % (n, a.out))
    return 0


def cmd_calendar(a):
    plan = P.load(a.plan)
    if a.json:
        _json(calendar.events(plan))
    else:
        with open(a.out, "w", newline="") as fh:
            fh.write(calendar.to_ics(plan))
        print("wrote %s" % a.out)
    return 0


def cmd_analyze(a):
    plan = P.load(a.plan)
    day = P.find_day(plan, a.date)
    if not day:
        print("no planned day on %s" % a.date)
        return 1
    lap_list = _laps(a.splits)
    typed = P.load(a.typed) if a.typed else None
    terrain = day.get("terrain") or "rolling"
    factor = 1.0 if terrain == "track" else plan["athlete"]["watch_distance_factor"]
    out = {"date": a.date, "title": day["title"]}
    if day["kind"] in ("key", "test"):
        s = laps.summarize(lap_list, factor, terrain, plan.get("units", "km"))
        if not s:
            print("no usable work laps")
            return 1
        out.update({"summary": s, "judgement": judge.judge_key(s, day, plan)})
        form = laps.form_by_rep(typed, s)
        if form:
            out["form"] = {"reps": form, "drift": laps.form_drift(form)}
        if day.get("decision") and plan["goal"].get("decision"):
            out["decision"] = judge.evaluate_decision(plan["goal"]["decision"], s, plan.get("units", "km"))
    else:
        out["judgement"] = judge.judge_long(lap_list, day, plan, factor, typed)
    _json(out)
    return 0


def cmd_sync(a):
    plan = P.load(a.plan)
    errors, _ = P.validate(plan)
    if errors:
        print("plan does not validate; run `coach.py validate` first")
        return 1
    raw, fetched = snapshot.load_raw(a.raw)
    snap = snapshot.build(plan, raw, fetched, _now(a.now), lifts.history_for(plan, a.lifts or lifts.default_path(a.plan)))
    if a.write_plan:
        changed = snapshot.apply_to_plan(plan, snap)
        if changed:
            P.save(plan, a.plan)
        print("plan days updated: %s" % (", ".join(changed) or "none"))
    snapshot.write(plan, snap, a.out, DASHBOARD)
    print("wrote %s/snapshot.json, data.js and index.html" % a.out)
    if snap["stale"]:
        print("STALE: the newest Garmin data is more than %d hours old. Refresh before drawing conclusions."
              % P.rule(plan, "max_snapshot_age_h"))
    if snap["over_prescription_streak"]:
        print("sessions in a row run faster than prescribed: %d" % snap["over_prescription_streak"])
    return 0


def cmd_form(a):
    records = fitform.load_records(a.records)
    windows = None
    if a.splits:
        lap_list = _laps(a.splits)
        s = laps.summarize(lap_list)
        windows = fitform.windows_from_laps(lap_list, s, records) if s else None
    _json(fitform.analyze(records, windows))
    return 0


def cmd_chart(a):
    plan = P.load(a.plan)
    chart = race.pace_chart(plan, parse_clock(a.goal) if a.goal else None)
    print("Goal %s: %s by the course markers (watch will show about %s)" % (
        fmt_clock(chart["goal_time_s"], True), chart["pace"], chart["watch_pace"]))
    for r in chart["rows"]:
        print("  %-9s %s" % (r["marker"], r["elapsed"]))
    return 0


def cmd_review(a):
    plan = P.load(a.plan)
    _json(race.review(plan, _laps(a.splits), parse_clock(a.chip) if a.chip else None))
    return 0


def cmd_recovery(a):
    plan = P.load(a.plan)
    raw, _ = snapshot.load_raw(a.raw)
    now = _now(a.now)
    rec = snapshot.recovery_block(plan, raw, now.date())
    rec.update(snapshot.recovery_verdict(rec, plan, now))
    _json(race.recovery_check(plan, rec, now.date()))
    return 0


def cmd_today(a):
    plan = P.load(a.plan)
    raw, fetched = snapshot.load_raw(a.raw)
    now = _now(a.now) if a.now or not a.date else dt.datetime.fromisoformat(a.date + "T07:00:00")
    c = today.call(plan, raw, fetched, now)
    path = a.decisions or os.path.join(os.path.dirname(os.path.abspath(a.plan)), "decisions.md")
    if os.path.exists(path):
        with open(path) as fh:
            c["decisions"] = [dict((k, e[k]) for k in ("date", "kind", "what", "applies"))
                              for e in decisions.active(decisions.parse(fh.read()), c["date"])]
    if a.json:
        _json(c)
    else:
        print(today.text(c))
    return 3 if c["stale"] else 0


def cmd_goal(a):
    recent = None
    if a.recent:
        dist, _, clock = a.recent.partition(":")
        recent = {"distance": dist, "time_s": parse_clock(clock)}
    thr = None
    if a.threshold:
        thr = parse_clock(a.threshold) * (1000 / 1609.344 if a.units == "mi" else 1)
    r = paces.goal_realism(a.distance, parse_clock(a.goal), a.weeks, recent, thr, a.units)
    if a.json:
        _json(r)
        return 0
    print("%s: %s" % (r["verdict"].upper().replace("_", " "), r["summary"]))
    for i, opt in enumerate(r["options"], 1):
        print("  %d. %s" % (i, opt["text"]))
    return 0


def cmd_decisions(a):
    if not os.path.exists(a.file):
        print("no decisions file at %s yet" % a.file)
        return 0
    with open(a.file) as fh:
        entries = decisions.parse(fh.read())
    on = a.on or dt.date.today().isoformat()
    live = decisions.active(entries, on)
    bad = decisions.problems(entries)
    if a.json:
        _json({"on": on, "active": live, "problems": bad})
    else:
        for e in live:
            print("%s  %-10s %s  [%s; %s]" % (e["date"], e["kind"], e["what"], e["applies"], e["source"]))
        for b in bad:
            print("PROBLEM: " + b)
        print("%d active of %d entries on %s" % (len(live), len(entries), on))
    return 1 if bad else 0


def cmd_decide(a):
    applies = a.applies.replace("until:", "until ")
    text = decisions.add(a.file, date=a.date or dt.date.today().isoformat(), kind=a.kind, what=a.what,
                         why=a.why, applies=applies, source=a.source, replaces=a.replaces)
    print(text.strip())
    return 0


def cmd_sweep(a):
    old = list(a.old or [])
    if a.before and a.after:
        old += sweep.stale_values(P.load(a.before), P.load(a.after))
    if not old:
        print("nothing to look for: pass --old or --before/--after")
        return 1
    hits = sweep.sweep(a.paths, old)
    for path, line, value, text in hits:
        print("%s:%d: [%s] %s" % (path, line, value, text))
    print("looked for %s: %d stale hits" % (", ".join(old), len(hits)))
    return 1 if hits else 0


def cmd_strength(a):
    """Screen, then write the program into the plan. Rebuilding keeps done and skipped sessions and
    reflows the planned ones around the current running plan."""
    plan = P.load(a.plan)
    old = plan.get("strength") or {}
    if not a.profile and not old.get("profile"):
        print("no profile: pass --profile (the interview answers)")
        return 1
    profile = P.load(a.profile) if a.profile else old["profile"]
    health = P.load(a.health) if a.health else {}
    now = _now(a.now)
    verdict, stale = None, False
    if a.raw:
        raw, fetched = snapshot.load_raw(a.raw)
        c = today.call(plan, raw, fetched, now)
        verdict, stale = c["verdict"], c["stale"]
    result = strength.screen(health, verdict, stale)
    if not a.health and old.get("screen", {}).get("status") in ("limited", "hold") and result["status"] == "clear":
        # no new health answers: a reflow keeps the last screen's limits
        result = dict(old["screen"])
        result.pop("checked", None)
    block, notes = strength.build(plan, profile, result, now.date())
    strength.apply(plan, block)
    errors, _ = P.validate(plan)
    if a.write and not errors:
        P.save(plan, a.plan)
    if a.json:
        _json({"screen": result, "track": block.get("track"), "notes": notes, "errors": errors,
               "sessions": block["sessions"], "written": bool(a.write and not errors)})
    else:
        print("screen: %s%s" % (result["status"], "".join("\n  " + r for r in result["reasons"])))
        if block.get("track"):
            print("track: %s, %d sessions" % (block["track"], sum(1 for s in block["sessions"] if s["status"] == "planned")))
        for n in notes:
            if n not in result["reasons"]:
                print("note: " + n)
        for s in [x for x in block["sessions"] if x["status"] == "planned"][:3]:
            print(strength.text(s))
        for e in errors:
            print("ERROR: " + e)
        print("written to %s" % a.plan if a.write and not errors else "not written (pass --write)")
    if errors:
        return 1
    return {"hold": 2, "refresh": 3}.get(result["status"], 0)


def cmd_strength_log(a):
    """Record a strength session: its status in the plan, and what was lifted, set by set, in lifts.json."""
    plan = P.load(a.plan)
    path = a.lifts or lifts.default_path(a.plan)
    stored = lifts.load(path)
    history = stored or lifts.empty(a.unit or lifts.default_unit(plan))
    if a.unit:
        history["unit"] = a.unit
    # with no lifts.json yet and no --unit, a weight without a unit is a question, not a guess
    unit = history["unit"] if (stored or a.unit) else None
    sess = strength.for_date(plan, a.date)
    exercises, source = [], "chat"
    if a.garmin:
        exercises, source = lifts.from_garmin(P.load(a.garmin), sess, history["unit"]), "garmin"
    # --load squat="60 kg x 5" is the older form; read it as plain words
    exercises += lifts.parse((a.lift or []) + ["%s %s" % tuple(x.split("=", 1)) for x in a.load or []], unit, sess)
    if exercises:
        print("%s, as understood (%s):" % (a.date, "planned session" if sess else "no session planned that day"))
        print(lifts.entry_text(exercises, history["unit"]))
    issues = [i for e in exercises for i in e.get("issues", []) if not i.startswith("watch-detected")]
    if a.dry_run:
        print("not saved (dry run)")
        return 0
    if issues:
        print("not saved: resolve the checks above first")
        return 1
    if a.garmin and not a.confirmed:
        print("not saved: the watch's exercise and rep detection is unreliable. Show this to the runner, fix what is "
              "wrong, then save with --confirmed (or log it with --lift)")
        return 1
    changes = []
    if sess and (a.status or exercises):
        entry_rir = None
        if exercises:
            probe = {"exercises": [dict(e, prescribed=e.get("prescribed")) for e in exercises]}
            entry_rir = lifts.main_rir(probe, sess)
        rir = a.rir if a.rir is not None else entry_rir
        changes = strength.log_session(plan, a.date, a.status or "done", a.soreness, rir, None, a.hurt_key, a.note)
        errors, _ = P.validate(plan)
        if errors:
            for e in errors:
                print("ERROR: " + e)
            return 1
        P.save(plan, a.plan)
        print("%s: %s" % (a.date, a.status or "done"))
    elif not exercises:
        print("no strength session on %s and nothing to log" % a.date)
        return 1
    if exercises:
        garmin_id = None
        if a.garmin:
            body = P.load(a.garmin)
            garmin_id = body.get("activityId") if isinstance(body, dict) else None
        lifts.record(history, plan, a.date, exercises, source, garmin_id, a.note)
        errors = lifts.problems(history)
        if errors:
            for e in errors:
                print("ERROR: " + e)
            return 1
        lifts.save(history, path)
        print("lifts saved to %s" % path)
    for c in changes:
        print("  " + c)
    nxt = next((s for s in (plan.get("strength") or {}).get("sessions", [])
                if s["date"] > a.date and s.get("status") == "planned"), None)
    if nxt and exercises:
        tg = lifts.targets(history, nxt)
        for x in nxt["exercises"]:
            if x["id"] in tg:
                print("  next time (%s) %s: %s. %s" % (nxt["date"], x["name"], tg[x["id"]]["text"], tg[x["id"]]["why"]))
    return 0


def _strength_between(plan, start, end):
    return [s for s in (plan.get("strength") or {}).get("sessions", [])
            if (not start or s["date"] >= start) and (not end or s["date"] <= end)]


def cmd_strength_show(a):
    plan = P.load(a.plan)
    block = plan.get("strength")
    if not block:
        print("no strength program in this plan")
        return 0
    history = lifts.history_for(plan, a.lifts or lifts.default_path(a.plan))
    print("track: %s; screen: %s" % (block.get("track"), block["screen"]["status"]))
    for s in _strength_between(plan, a.start, a.end):
        print(("[%s] " % s["status"] if s["status"] != "planned" else "") + strength.text(s))
        if s["status"] == "planned":
            tg = lifts.targets(history, s)
            for x in s["exercises"]:
                if x["id"] in tg:
                    print("    %s: %s (%s)" % (x["name"], tg[x["id"]]["text"], tg[x["id"]]["why"]))
        else:
            done = next((h for h in history["sessions"] if h["date"] == s["date"]), None)
            if done:
                print("    lifted: " + lifts.entry_text(done["exercises"], history["unit"]).replace("\n", "\n    "))
    return 0


def cmd_lifts(a):
    """Lifting progress for this block (or everything), a week's summary, or a CSV export."""
    plan = P.load(a.plan)
    path = a.lifts or lifts.default_path(a.plan)
    history = lifts.history_for(plan, path)
    if a.unit:
        stored = lifts.load(path)
        if stored is not None:
            stored["unit"] = a.unit
            lifts.save(stored, path)
        history["unit"] = a.unit
    if a.csv:
        with open(a.csv, "w", newline="") as fh:
            fh.write(lifts.to_csv(history))
        print("wrote %d sets to %s" % (sum(len(e["sets"]) for s in history["sessions"] for e in s["exercises"]), a.csv))
        return 0
    if a.start or a.end:
        print(lifts.week_text(history, a.start or "0000", a.end or "9999"))
        return 0
    prog = lifts.progress(history, plan, everything=a.all)
    if a.json:
        _json(prog)
    else:
        print(lifts.progress_text(prog))
    return 0


def cmd_strength_workouts(a):
    plan = P.load(a.plan)
    os.makedirs(a.out, exist_ok=True)
    weeks = dict((day["date"], w["n"]) for w in plan["weeks"] for day in [{"date": (dt.date.fromisoformat(w["start"]) + dt.timedelta(days=k)).isoformat()} for k in range(7)])
    path = a.lifts or lifts.default_path(a.plan)
    saved = lifts.load(path)
    if a.choose:
        saved = saved or lifts.empty(a.unit or lifts.default_unit(plan))
        picks = saved.setdefault("choices", {})
        for item in a.choose:
            ex_id, _, option = item.partition("=")
            known = set(o[0] for lvl in garmin_strength.OPTIONS.get(ex_id, {}).values() for o in lvl)
            if option not in known:
                print("unknown choice %s: options for %s are %s" % (item, ex_id, ", ".join(sorted(known)) or "none"))
                return 1
            picks[ex_id] = option
        lifts.save(saved, path)
        print("remembered %s in %s" % (", ".join(a.choose), path))
    history = lifts.history_for(plan, path)
    unit = a.unit or (saved or {}).get("unit")
    sessions = [s for s in _strength_between(plan, a.start, a.end) if s["status"] == "planned"]
    upcoming = [s for s in sessions if s["date"] >= (a.start or dt.date.today().isoformat())]
    weights = garmin_strength.next_weights(upcoming, history, unit)
    asks = {}
    for s in sessions:
        out = os.path.join(a.out, "strength-%s.json" % s["date"])
        if a.simple:
            body = strength.garmin_workout(s, weeks.get(s["date"]))
        else:
            body, need = garmin_strength.workout(s, weeks.get(s["date"]), history, weights.get(s["date"]))
            for q in need:
                asks[q["id"]] = q
        with open(out, "w") as fh:
            json.dump(body, fh, indent=2)
            fh.write("\n")
    tool = "create_strength_workout arguments" if a.simple else "upload_workout bodies"
    print("wrote %d strength workouts to %s (%s)" % (len(sessions), a.out, tool))
    if not a.simple:
        carried = sum(len(w) for w in weights.values())
        print("target weights: %d, on the next session of each logged lift; none without a logged session" % carried)
    for q in asks.values():
        print("ask once: %s, which one? (%s) then re-run with --choose %s=<option>; it is remembered in lifts.json"
              % (q["name"], " / ".join(q["options"]), q["id"]))
    return 0


def _refresh_config(folder):
    path = os.path.join(folder, "strider-refresh.json")
    if not os.path.exists(path):
        return {}
    with open(path) as fh:
        return json.load(fh)


def cmd_refresh(a):
    from strider import publish as PUB, refresh as R
    folder = os.path.abspath(a.folder)
    if not os.path.exists(os.path.join(folder, "plan.json")):
        print("no plan.json in %s" % folder)
        return 1
    if a.signed_in:
        state = R.load_state(folder)
        state.pop("sign_in_expired", None)
        state.pop("sign_in_doubt", None)
        R.save_state(folder, state)
    stamp = lambda text: print("%s %s" % (dt.datetime.now().isoformat(timespec="seconds"), text))
    code = R.run(folder, lambda: garmin_fetch.connect(a.token_dir), _now(a.now), DASHBOARD, log=stamp,
                 tokens=lambda: garmin_fetch.token_fingerprint(a.token_dir))
    pub = _refresh_config(folder).get("publish") or {}
    if code != 4 and (a.publish or pub.get("enabled")):
        try:
            stamp(PUB.publish(folder, pub.get("remote", "origin"), pub.get("what", "dashboard")))
        except PUB.Refused as e:
            stamp("not published: %s" % e)
            return code or 5
    return code


def cmd_publish(a):
    from strider import publish as PUB
    try:
        print(PUB.publish(os.path.abspath(a.folder), a.remote, a.what))
    except PUB.Refused as e:
        print("not published: %s" % e)
        return 5
    return 0


def cmd_schedule(a):
    from strider import schedule as SCH
    if a.action == "status":
        print(SCH.status())
        return 0
    if a.action == "uninstall":
        print(SCH.uninstall())
        return 0
    if not a.folder or not os.path.exists(os.path.join(a.folder, "plan.json")):
        print("--folder must be the training folder (the one with plan.json)")
        return 1
    target, text, notes = SCH.install(a.folder, os.path.abspath(__file__), a.times.split(","), dry_run=a.dry_run,
                                      tokens=a.token_dir or os.environ.get("GARMINTOKENS"))
    for note in notes:
        print("note: " + note)
    if text:
        print("would write %s:\n%s" % (target, text))
    else:
        print("installed %s; it runs at %s and at the next wake if the Mac was asleep" % (target, a.times))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="coach.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, plan=True):
        p = sub.add_parser(name)
        p.set_defaults(fn=fn)
        if plan:
            p.add_argument("plan")
        return p

    add("validate", cmd_validate)
    p = add("block", cmd_block, plan=False); p.add_argument("input"); p.add_argument("-o", "--out", required=True)
    p = add("threshold", cmd_threshold, plan=False)
    p.add_argument("--raw", required=True); p.add_argument("--lthr", type=int, required=True); p.add_argument("--factor", type=float, default=1.0)
    p = add("workouts", cmd_workouts); p.add_argument("-o", "--out", required=True)
    p.add_argument("--from", dest="start"); p.add_argument("--to", dest="end")
    p = add("calendar", cmd_calendar); p.add_argument("-o", "--out", default="plan.ics"); p.add_argument("--json", action="store_true")
    p = add("analyze", cmd_analyze); p.add_argument("--date", required=True); p.add_argument("--splits", required=True); p.add_argument("--typed")
    p = add("sync", cmd_sync); p.add_argument("--raw", required=True); p.add_argument("--out", required=True); p.add_argument("--lifts")
    p.add_argument("--now"); p.add_argument("--write-plan", action="store_true")
    p = add("form", cmd_form, plan=False); p.add_argument("--records", required=True); p.add_argument("--splits")
    p = add("chart", cmd_chart); p.add_argument("--goal")
    p = add("review", cmd_review); p.add_argument("--splits", required=True); p.add_argument("--chip")
    p = add("recovery-check", cmd_recovery); p.add_argument("--raw", required=True); p.add_argument("--now")
    p = add("today", cmd_today); p.add_argument("--raw", required=True); p.add_argument("--now")
    p.add_argument("--date", help="YYYY-MM-DD, read as 07:00 that day (--now wins)"); p.add_argument("--json", action="store_true")
    p.add_argument("--decisions", help="decisions.md (default: next to the plan)")
    p = add("goal", cmd_goal, plan=False)
    p.add_argument("--distance", required=True, choices=sorted(paces.DISTANCES)); p.add_argument("--goal", required=True)
    p.add_argument("--weeks", type=int, required=True); p.add_argument("--recent", help="distance:time, e.g. 10k:45:00")
    p.add_argument("--threshold", help="threshold pace per --units, e.g. 4:30"); p.add_argument("--units", default="mi", choices=("km", "mi"))
    p.add_argument("--json", action="store_true")
    p = add("decisions", cmd_decisions, plan=False); p.add_argument("file"); p.add_argument("--on"); p.add_argument("--json", action="store_true")
    p = add("decide", cmd_decide, plan=False); p.add_argument("file")
    p.add_argument("--kind", required=True, choices=decisions.KINDS); p.add_argument("--what", required=True); p.add_argument("--why", required=True)
    p.add_argument("--applies", default="standing"); p.add_argument("--source", default="runner", choices=decisions.SOURCES); p.add_argument("--date"); p.add_argument("--replaces")
    p = add("sweep", cmd_sweep, plan=False)
    p.add_argument("--old", action="append"); p.add_argument("--before"); p.add_argument("--after"); p.add_argument("paths", nargs="+")
    p = add("strength", cmd_strength); p.add_argument("--profile", help="interview answers (default: the profile stored in the plan)"); p.add_argument("--health")
    p.add_argument("--raw"); p.add_argument("--now"); p.add_argument("--write", action="store_true"); p.add_argument("--json", action="store_true")
    p = add("strength-log", cmd_strength_log); p.add_argument("--date", required=True); p.add_argument("--status", choices=("done", "skipped"))
    p.add_argument("--soreness", type=int); p.add_argument("--rir", type=int)
    p.add_argument("--lift", action="append", help='one exercise in plain words, e.g. "squat 3x6 at 135 lb, last set 2 left"')
    p.add_argument("--garmin", help="get_activity_exercise_sets output saved to a file"); p.add_argument("--confirmed", action="store_true")
    p.add_argument("--load", action="append", help="older form: exercise id=what was lifted, e.g. squat=60 kg x 5")
    p.add_argument("--dry-run", action="store_true"); p.add_argument("--lifts", help="lifts.json (default: next to the plan)")
    p.add_argument("--unit", choices=lifts.UNITS); p.add_argument("--hurt-key", action="store_true"); p.add_argument("--note")
    p = add("strength-show", cmd_strength_show); p.add_argument("--from", dest="start"); p.add_argument("--to", dest="end"); p.add_argument("--lifts")
    p = add("lifts", cmd_lifts); p.add_argument("--lifts"); p.add_argument("--all", action="store_true")
    p.add_argument("--from", dest="start"); p.add_argument("--to", dest="end"); p.add_argument("--unit", choices=lifts.UNITS)
    p.add_argument("--csv"); p.add_argument("--json", action="store_true")
    p = add("strength-workouts", cmd_strength_workouts); p.add_argument("-o", "--out", required=True)
    p.add_argument("--from", dest="start"); p.add_argument("--to", dest="end"); p.add_argument("--lifts")
    p.add_argument("--choose", action="append", default=[]); p.add_argument("--unit", choices=["kg", "lb"])
    p.add_argument("--simple", action="store_true")
    p = add("refresh", cmd_refresh, plan=False); p.add_argument("folder"); p.add_argument("--now"); p.add_argument("--signed-in", action="store_true")
    p.add_argument("--publish", action="store_true"); p.add_argument("--token-dir")
    p = add("publish", cmd_publish, plan=False); p.add_argument("folder"); p.add_argument("--remote", default="origin")
    p.add_argument("--what", choices=["dashboard", "folder"], default="dashboard")
    p = add("schedule", cmd_schedule, plan=False); p.add_argument("action", choices=["install", "status", "uninstall"])
    p.add_argument("--folder"); p.add_argument("--times", default="06:30,12:30,19:30"); p.add_argument("--dry-run", action="store_true")
    p.add_argument("--token-dir", help="the Garmin token folder, if not ~/.garminconnect (default: $GARMINTOKENS)")
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
