---
name: strength-program
description: "Optional strength program built around the goal race: a short interview (what the runner wants from it, gym or home equipment, days and minutes, lifting experience, health), a health check before anything is prescribed, then dated sessions with sets, reps, reps in reserve and rest, phased with the running block. Use for \"add strength training\", \"strength program for my race\", \"I have a gym\", \"what should I lift\", or when build-block offers it."
---

# Strength program

Optional. Running always comes first: strength never lands the day before a key session, test, long run or race, lower-body work stops ten days out, and when days or recovery conflict, strength is cut first. The heavier session (A) goes on the key-run day, after the run, so the hard day stays hard and the soreness has the most time to clear before the next one; the other session (B) is the lighter one, because it can sit two days before the next key run. If none of the runner's strength days is a key-run day, the heavier session goes on the allowed day with the most recovery before the next key session or long run, and the tool says so: offer to add the key-run day to their strength days. The program is written by code (`coach.py strength`), not improvised: your job is the interview, the health check and explaining the result.

Shared rules: `../../reference/decisions.md`, `../../reference/decision-rules.md`, `../../reference/propagation.md`, `../../reference/garmin.md`. Method and sources: `../../docs/methodology.md` ("Strength program"). Tools: `../../tools/coach.py` (`${CLAUDE_PLUGIN_ROOT}/tools/coach.py` when installed as a plugin).

## 0. Load context

Read `athlete.md`, `plan.json` and run `coach.py decisions decisions.md`. A plan must exist: if there is none, offer `build-block` first. If `plan.strength` already exists, this is a change: skip to step 4 with the stored profile and only ask what changed.

## 1. Interview: ask together, once, and only what is missing

Skip anything `athlete.md`, `plan.json` or `decisions.md` already answers, and say what you took from them.

1. **Goal for this race and what limits you:** fading late in the race, hills, finishing speed, staying healthy through the block, or nothing in particular.
2. **Equipment:** a full gym, dumbbells or bands at home, or bodyweight only. Where, and on which days.
3. **Time:** sessions a week you will actually do (1 to 3) and minutes a session.
4. **Lifting experience:** none, some (on and off, or under three months), or regular (twice a week for three months or more). Recent loads on the main lifts if regular.
5. **Health:** any current pain (where, out of 10, and getting better, the same or worse), past injuries or surgery, pregnancy or recent birth, heart or blood-pressure conditions, and any limits a clinician has given you.

Map the answers to the profile file (`strength-profile.json` in the training folder):

```json
{"equipment": "gym|home|bodyweight", "experience": "none|some|regular", "limiter": "late_fade|hills|speed|durability|general",
 "days": ["Mon", "Thu"], "sessions_per_week": 2, "minutes": 40, "goal_note": "the runner's words"}
```

Health answers go in a separate `strength-health.json` that is never committed and is deleted after the screen: `{"pain_level": 0-10, "pain_trend": "none|settling|steady|rising", "needs_clearance": ["pregnancy", "postpartum", "heart", "blood_pressure", "surgery", "clinician_restriction", "other"], "cleared": true|false, "clinician_limits": "..."}`. The plan stores only the screen's outcome. Do not record health details in `decisions.md` beyond their effect on training.

## 2. Health check before prescribing

Refresh Garmin recovery into `data/raw/` as `session-brief` does (`reference/garmin.md`), then run:

`coach.py strength plan.json --profile strength-profile.json --health strength-health.json --raw data/raw --json`

It screens first and only then builds. Report its outcome as computed:

- **hold (exit 2):** current pain at 3/10 or more that is not settling, any rising pain, or a condition that needs a clinician's clearance they do not yet have. No program. Say why in one or two plain sentences, suggest a physical therapist or sports physician (or their obstetric or cardiac clinician), and say strength can start once they are cleared. Do not diagnose, do not write rehab exercises, do not offer a "light version" instead. Do not preview what a later program would contain either: no exercise names, sets or dates. A list of "what you would do once cleared" reads as a prescription for the painful joint. Keep it to "once a clinician clears you, tell me and I will build it around their advice and your race".
- **refresh (exit 3):** recovery data is stale. Ask the runner to sync the watch and open Garmin Connect, then run it again.
- **limited:** settling low-level pain, or cleared with limits: low-soreness work only. Say so, and that the clinician's limits come first.
- **clear:** go on. If recovery is low today, the first week is technique work whatever the track; the output says so.

## 3. Show the program before writing it

The tool picks the track from experience and runway:

- **heavy:** already lifts regularly. Heavy, low-rep lower-body work with jumps in base and build; fewer sets in the specific phase.
- **progressive:** does not lift yet, with six weeks or more before the last lower-body session. Light technique weeks first, then moderate loads. No sets of 3 to 6 this block.
- **foundation:** does not lift yet and the race is close, or the screen is limited. Calf raises, isometric holds, hip and core work: nothing that leaves the legs sore for a key session.

The last 9 days before the race have upper-body and core work only; the last 3 days have nothing.

Show: the track and why, a sample week alongside the running (`coach.py strength-show plan.json --from DATE --to DATE` after writing, or the `sessions` from the JSON), every exercise with sets, reps, reps in reserve and rest, its substitutes at the other equipment levels, which session is the heavier one (on the key-run day, after the run) and which is lighter (titled "lighter legs and core"), and any notes about weeks where strength was dropped or the key-run day was not available. Explain reps in reserve once: stop each set when you could still do that many more good reps; there is no max testing.

Ask for changes. Then write it: the same command with `--write`. It validates the whole plan and refuses to write if a rule is broken.

## 4. Generate the surfaces

Follow `reference/propagation.md`:

- **Garmin:** `coach.py strength-workouts plan.json -o workouts/strength`, then for each file `upload_workout` with the file's contents, and `schedule_workout` on its date. Store `garmin.workout_id` and `garmin.scheduled_id` on the session. Each file is a full Garmin workout: one repeat group per exercise with its sets, Garmin's own exercise names where its list has one, holds that end on time with each side as its own step, and a target weight on the next session of each lift that has been logged (none until it has: never invent one).
  - **"X or Y" exercises** (back squat or leg press): the command prints `ask once:` for each. Ask the runner which one they do, then re-run with `--choose squat=leg-press`. The choice is kept in `lifts.json` and used from then on, so never ask again. Until it is answered, the workout carries the category and the name in the step text, which still works on the watch.
  - **Fallback:** if `upload_workout` fails or is not in this session, `--simple` writes the arguments for `create_strength_workout` (`name` and `exercises`). That tool stores no exercise names or weights and turns a hold into one rep, so say so.
  - The basic `create_strength_workout` upload has been checked on one Forerunner 965. The full `upload_workout` form (exercise names, timed holds, weights) has not yet been checked on a watch: after the first upload, read it back with `get_workout_by_id` and tell the runner what to look for.
  - If those tools are not in this session, say so: the calendar and dashboard still carry every session.
- **Calendar:** strength sessions are part of `coach.py calendar` (a line on a run day, or their own event).
- **Dashboard:** `coach.py sync plan.json --raw data/raw --out dashboard`.

Record the runner's choices with `coach.py decide` (for example `--kind preference --what "strength on Mon and Thu, home dumbbells, 40 min"`).

## 5. After a session

`log-run` handles this ("Logging lifts"): the runner's own words become one `--lift` per exercise, every set goes into `lifts.json` next to the plan (kept across reflows and new blocks), and next-day soreness and reps in reserve on the main lift go into the plan. A watch-recorded session can be imported from `get_activity_exercise_sets`, but only after the runner confirms what the watch detected. The tool names the next load from the last one: two or more extra reps in reserve, about 5% more; harder than prescribed, the same load; at the top of the rep range, the smallest step. Soreness of 5 or more, or soreness that took something from a key session or long run, cuts the next lower-body session by a set, adds a rep in reserve and holds the load. Maintenance sessions hold the load.

Progress: `coach.py lifts plan.json` (this block; `--all` for every block), the dashboard's "Lifting progress" section, and `coach.py lifts plan.json --csv lifts.csv` to export every set.

## 6. When the running plan changes

Run `coach.py strength plan.json --profile strength-profile.json --raw data/raw --write` again. It keeps done and skipped sessions and reflows the planned ones around the new running days, dropping any that no longer fit. Then sweep (`reference/propagation.md`, step 6) and update Garmin and the calendar for the sessions that moved.
