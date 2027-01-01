# Garmin: tools, saved data, and what to do when it fails

Strider reads and writes Garmin Connect through [Taxuspt/garmin_mcp](https://github.com/Taxuspt/garmin_mcp) (MIT license), an MCP server built on the unofficial `python-garminconnect` library. It is a dependency you install yourself; nothing from it is copied here. Because the API is unofficial, any of this can break when Garmin changes something.

## Tools this project calls

Read-only (safe to pre-allow, see the README):

| Tool | Used for |
|---|---|
| `get_activities_by_date` | Runs since the last log entry; history at setup |
| `get_activity_splits` | Laps for every run. The basis of every judgement |
| `get_activity_typed_splits` | Structure of single-lap runs; per-rep form (ground contact, stride, vertical ratio) |
| `get_activity` | Race-day summary for the race review |
| `get_activity_weather` | Conditions on a run or race, for the review |
| `get_activity_fit_messages` | Per-second records for short runs |
| `get_hrv_trend`, `get_hrv_data` | HRV against the personal baseline |
| `get_sleep_summary_range` | 7-night sleep |
| `get_rhr_day` | Resting heart rate, for the HRV rule |
| `get_training_readiness` | Morning readiness |
| `get_recovery_time_remaining` | The go/no-go clock |
| `get_vo2max_trend` | Fitness direction |
| `get_lactate_threshold` | Threshold **heart rate** only. Its speed is not used |
| `get_user_profile`, `get_unit_system` | Units and basics at setup |
| `get_scheduled_workouts`, `get_workout_by_id` | Check what the watch has |

Write (each asks for approval unless you allow it):

| Tool | Used for |
|---|---|
| `upload_workout` | Create a workout from `coach.py workouts` or `coach.py strength-workouts` output |
| `update_workout` | Replace the next strength session after a lift is logged, so its target weights are current |
| `create_strength_workout` | Fallback for strength sessions (`coach.py strength-workouts --simple`): no exercise names, weights or timed holds |
| `schedule_workout` | Put it on a date |
| `unschedule_workout` | Remove a calendar entry (takes `scheduled_workout_id`) |
| `download_activity_file` | Save a `.fit` file for per-second form analysis |

Not used: Garmin's race predictor, training status and load ratio, body battery, stress, nutrition, weight, gear, challenges, or any delete tool.

## Strength workouts

`coach.py strength-workouts` writes one `upload_workout` body per planned session (`tools/strider/garmin_strength.py`):

- `sportType` 5 (`strength_training`); one `RepeatGroupDTO` per exercise with more than one set (`endCondition` iterations, id 7), holding the work step and a timed rest (`stepTypeId` 5).
- Work steps end on reps (`conditionTypeId` 10, the top of the rep range) or, for holds, on time (id 2). A one-sided hold is a left step and a right step inside each set.
- `category` always, from Garmin's list. `exerciseName` only when Garmin's published list ([Exercises.json](https://connect.garmin.com/web-data/exercises/Exercises.json), checked 2026-12-31) has a key that fits: Garmin keeps an unknown name as an empty string. The keys Strider sends are frozen in `tools/tests/fixtures/garmin-exercise-keys.json`, and a test keeps the table inside it.
- `weightValue` with `weightUnit` `{"unitId": 8, "unitKey": "kilogram", "factor": 1000.0}`. It is the only workout weight unit in garmin_mcp's documentation and in python-garminconnect 0.3.22 (`workout.py` defines only `WEIGHT_UNIT_KILOGRAM`; its `"lbs"` is for body weigh-ins, not workouts), so no pound unit is sent on a guess. Pounds are converted to kilograms to the gram, so 185 lb goes as 83.915 kg and converts back to 185.0, and the step text states the target in the runner's unit. Weight goes only on the next session of each logged lift.

What has been checked: one `create_strength_workout` upload, read back with `get_workout_by_id` and looked at on a Forerunner 965. Garmin kept the repeat groups, set counts, reps, timed rests and categories; it stored `exerciseName` as empty, had no weight, and turned a 30 s hold into 1 rep. That is why the full form above exists. The full form has since been uploaded once and looked right on the watch (names, weights, rests, timed holds). Which unit the watch showed the weights in, and whether a dumbbell weight reads per hand or in total, was not recorded.

## Without Claude: `coach.py refresh`

`tools/strider/garmin_fetch.py` writes the same `data/raw/` files from python-garminconnect 0.3.22 directly (the library garmin_mcp pins), for a scheduled refresh. It calls `get_activities_by_date`, `get_activity_splits`, `get_activity_typed_splits`, `get_hrv_data`, `get_sleep_data`, `get_rhr_daily` (one request for the week), `get_training_readiness` and `get_max_metrics_range`, all read only. The recovery clock comes from the latest training-readiness snapshot, as garmin_mcp's tool does first; there is no fallback estimate from recent activities. The raw shapes it maps from were taken from the library's source and garmin_mcp's mapping. One live run in January 2027 matched garmin_mcp's own answers for activities, HRV, sleep, resting heart rate and readiness. Guide: `docs/auto-refresh.md`.

## Saving results so the tools can read them

The Python tools never talk to Garmin. A skill saves each tool result as JSON under `data/raw/` and `coach.py sync` reads them:

```
data/raw/
  activities.json            get_activities_by_date
  splits/<activity_id>.json  get_activity_splits
  typed_splits/<activity_id>.json   get_activity_typed_splits (key sessions, single-lap runs)
  hrv_trend.json             get_hrv_trend (28 days)
  readiness.json             get_training_readiness (today)
  recovery_time.json         get_recovery_time_remaining (today)
  sleep.json                 get_sleep_summary_range (7 nights)
  vo2max_trend.json          get_vo2max_trend (12 weeks)
  rhr.json                   {"days": [{"date": "YYYY-MM-DD", "resting_hr_bpm": 48}]} built from get_rhr_day
```

Write each file as `{"fetched_at": "<ISO time>", "result": <the tool result, unchanged>}`. To keep files small you may drop lap fields other than: `start_time_gmt`, `distance_meters`, `duration_seconds`, `avg_hr_bpm`, `max_hr_bpm`, `avg_power_watts`, `avg_cadence`, `intensity_type`, `elevation_gain_meters`, `elevation_loss_meters`. Do not change values. Do not write a file for a call that failed.

Field shapes for activities, splits, typed splits, readiness, recovery time and FIT records were checked against a live server in November 2026. The shapes for HRV trend, sleep range and VO2max trend follow how the original dashboard read them and may need adjusting if the server changes; `snapshot.py` is the one place that reads them.

## Per-second data (form late in a rep)

`download_activity_file(activity_id, format="fit", output_dir="data/fit")`, then
`coach.py form --records data/fit/<file>.fit --splits data/raw/splits/<id>.json` (needs `pip install fitparse`).
For a run under about ten minutes, `get_activity_fit_messages(activity_id, message_types=["record"], include_records=true)` saved as JSON works without the extra package. Use this for decision sessions, the longest reps of the block, and any session where a rep felt like it fell apart but the pace did not show it.

## When Garmin cannot be reached

The connection is the weakest link. The server runs on the runner's computer: it stops when the computer sleeps, tokens expire about every six months, and a tool call can sit waiting on an approval prompt nobody sees.

If the Garmin tools are not in this session at all and the runner says the files in `data/raw/` are what they have, work from those files: say so in the first line, and let `coach.py today` and `coach.py sync` judge their age (stale data gives `unknown`, never a verdict). Otherwise:

1. Retry the failed call once.
2. If it fails again, stop. Do not continue from memory, from the last snapshot, or from a guess.
3. Tell the runner what to do: wake the computer and open the Claude desktop app; check the Garmin server is listed and connected; if it reports a login error, re-run `garmin-mcp-auth` in a terminal.
4. Offer the fallback: a screenshot of the activity's laps page in Garmin Connect, or the lap times typed in. Mark anything logged this way as `"source": "screenshot"` in the plan log, and judge only what the screenshot shows (usually pace and heart rate, not power or form).
5. For a session brief, give the brief from the plan and state plainly that recovery and the watch were not checked.
6. When unattended, send one short message saying the data could not be refreshed and why. Write nothing.

Three habits prevent most of this: pre-allow the read-only tools so nothing waits on a prompt; run a daily sync (a scheduled task that pulls the files above and runs `coach.py sync`) so the dashboard is never more than a day old; keep the computer awake at the time scheduled tasks run.
