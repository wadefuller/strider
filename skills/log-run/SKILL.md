---
name: log-run
description: "After a run (or several), pull Garmin laps, judge each session against the plan, apply the plan's rules, and update Garmin, the calendar, the dashboard and the plan log in one pass. Use for \"I ran today\", \"log my run\", \"update the plan\", \"refresh the dashboard\". Also use whenever the runner asks to change, lengthen, move or swap a planned session, or corrects a reading or asks you to remember something (\"that 189 was a strap glitch\", \"remember that...\")."
---

# Log a run

One pass that leaves every surface consistent. Shared rules: `../../reference/decisions.md`, `../../reference/data-quality.md`, `../../reference/decision-rules.md`, `../../reference/propagation.md`, `../../reference/garmin.md`. Tools: `../../tools/coach.py`.

## 0. Load context

Read `athlete.md` and `plan.json`. Run `coach.py decisions decisions.md` and apply every active entry (`reference/decisions.md`). The last entry in `plan.log` tells you the date to pull from. If a file is missing, say so and stop; do not recreate a plan from memory. If Garmin cannot be reached, follow the failure protocol in `reference/garmin.md`. Never update a surface from a guess.

## Requests that are not a run to log

- **A correction or "remember that":** record it with `coach.py decide decisions.md --kind correction --what "..." --why "..." --source runner` (`reference/decisions.md`), tell the runner it is saved for next time, and do not change any value it says was wrong. Logging runs is not needed for this.
- **A strength session or lifts** (when `plan.strength` exists): see "Logging lifts" below.
- **"Change, lengthen, move or swap a session":** copy `plan.json` to `plan.before.json`, make the edit, and run `coach.py validate plan.json` before saying yes. If the plan has a strength program, reflow it after any running change with `coach.py strength plan.json --raw data/raw --write`. An error is a no: undo the edit, quote the number, and offer the largest change that validates. For a longer run the limit is 10% over the longest run of the previous 30 days (Frandsen et al. 2025, `reference/decision-rules.md`); work out that distance and offer it. If it validates, follow `reference/propagation.md`.

## Logging lifts

The runner says what they lifted in their own words ("squat 3x6 at 135, last set had 2 left; RDL 3x8 at 95"). Record every set in `lifts.json` next to the plan, which outlives reflows and blocks:

1. **Turn it into one `--lift` per exercise**, keeping their words: sets x reps (`3x6`), each set's weight x reps (`135 lb x 5, 145 x 5`), a hold (`2 x 30 s`), `at 135 lb`, `bodyweight`, `+10 lb` (on top of bodyweight), `with 16 kg dumbbells` (each hand), `each side`, `2 left` / `rir 2` / `rpe 8` (reps in reserve, last set unless they say every set), and `X instead of Y` for a swap.
2. **Dry run first:** `coach.py strength-log plan.json --date DATE --lift "squat 3x6 at 135 lb, last set 2 left" --lift "..." --dry-run`. The first time, pass `--unit kg|lb` with the unit the runner lifts in (it is independent of miles or kilometers, and stays in `lifts.json`). Read the "as understood" lines back to them as a short table.
3. **Ask, don't guess.** Every `check:` line is a question for the runner: a weight with no unit, a number the parser could not place, sets missing. Never fill one in yourself. An exercise the program did not prescribe that day is logged as an extra, and a swap ("leg press instead of squat") is kept apart: say plainly that neither counts as progress on the prescribed lift.
4. **Save** with the same command without `--dry-run`, plus `--soreness N` (next-day soreness 0 to 10; ask if they did not say) and `--hurt-key` if soreness took something from a key session or long run. Reps in reserve on the main lift are taken from the sets.
5. **Say what changed and name the number:** the tool prints the next session's target for each lift (for example "next time Back squat: 140 lb"), with the reason. Soreness of 5 or more cuts the next lower-body session and holds the load; maintenance sessions in the specific and taper phases hold the load with fewer sets. Never add load because the runner felt good on a day soreness was high.
6. **Watch-recorded sessions:** `get_activity_exercise_sets` (read only; never call `set_activity_exercise_sets` on the runner's account). Save the result to a file and run `coach.py strength-log plan.json --date DATE --garmin sets.json --dry-run`. Weights arrive in grams and are converted; the watch's exercise and rep detection is often wrong, so show every exercise to the runner and fix what they correct (log the corrected version with `--lift`). Save a watch import only after they confirm it, with `--confirmed`.
7. A skipped session: `coach.py strength-log plan.json --date DATE --status skipped`.
8. **Keep the watch's next session current.** If the next strength session is already on Garmin, its target weights came from the session before this one. Re-run `coach.py strength-workouts plan.json -o workouts/strength --from <next date> --to <next date>` and offer to replace it on Garmin with the new file (`update_workout` with its `garmin.workout_id`, or upload the new one, schedule it, and unschedule the old entry). This writes to the runner's account, so ask first.

## 1. Pull everything since the last log entry

- `get_activities_by_date` from the day after the last logged run through today.
- `get_activity_splits` for **every** run. For key sessions and any single-lap run, `get_activity_typed_splits` too.
- `get_recovery_time_remaining`, `get_training_readiness`, `get_hrv_trend`, `get_sleep_summary_range`, `get_vo2max_trend`, recent `get_rhr_day`.
- Save each result under `data/raw/` (`reference/garmin.md`).

## 2. Sync and read the result

Run `coach.py sync plan.json --raw data/raw --out dashboard --write-plan`, then read `dashboard/snapshot.json`.

- Runs are matched to planned days **by type within the match window** (two days by default), not by date alone. Check `days[*].status` for `moved` and `missed`, and `extras` for runs that match nothing. Record moves explicitly.
- If a match looks wrong (a substitute session, a group run in place of the prescribed workout), correct the plan by hand and sync again.

## 3. Judge each session

If the runner corrects a reading or explains why a session went off-plan in a way that should hold next time, add it with `coach.py decide` and say you have.

For each run logged, in this order:

1. **Data-quality flags first** (`flags`, `notices`). State each one and what it rules out.
2. **Key sessions:** per rep: pace, heart rate, power, fade, jog heart rate; and the form row where the watch recorded it. Then say plainly:
   - pace against the band: inside, faster, or slower;
   - heart rate against the cap, rep by rep;
   - shape: fast opener, uneven reps, power fade, jog heart rate climbing;
   - `over_prescription_streak`: **say the number** whenever it is above zero ("that is the second session in a row run faster than prescribed");
   - form: if `form.drift.drift` is true, form broke down by the last rep at the same pace. For decision sessions and the block's longest reps, run the per-second check (`reference/garmin.md`).
3. **Long and easy runs:** heart rate against the cap, and whether a prescribed finish segment was actually run. If the flag is `structure_unknown`, say you cannot tell from laps.
4. **Distance spike:** if a run carries `distance_spike`, say so with the numbers, and check the next planned long run is no longer than this run. Shorten it if it is.
5. Never describe a session from its whole-run average.

## 4. Decide plan changes

Apply the standing rules in `reference/decision-rules.md`; do not improvise.

- Recovery go/no-go for the next key session, from `recovery.verdict`.
- Missed easy run, moved long run, form drift, faster-than-prescribed streak.
- If the decision session was run, the `decision` block gives the tier. Report it, give the conservative reading, and **ask before changing the goal**. A goal change is never written without the runner's yes.

## 5. Propagate

Work through `reference/propagation.md` in order: plan, Garmin calendar, calendar events, dashboard, plan log, consistency sweep. Confirm each write.

## 6. Report back

Short, in this order. Do not recap the steps.

- A table: planned against run.
- The one or two things that matter (a fitness signal, a control signal).
- What changed and where (Garmin, calendar, dashboard, log), and anything that could not be updated.
- The next key session: date, exact targets, recovery status.
