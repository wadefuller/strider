# How Strider works

Everything comes from one file, `plan.json`. The workouts on your watch, the calendar events and the dashboard are all generated from it, so they can't disagree.

```
          Garmin Connect  <──────────────────────────────┐
                │  read (garmin_mcp)                     │ upload + schedule workouts
                ▼                                        │
   athlete.md ──┐                                        │
                ├──>  plan.json  ──┬──> workouts/*.json ─┘
   your race ───┘   (source of     ├──> calendar events, or plan.ics
   and week          truth)        └──> dashboard/data.js ──> dashboard/index.html
                         ▲
                         │  statuses, actuals, log
   data/raw/*.json ──> coach.py sync  (laps → reps → checks → verdicts)
```

## What you get, in detail

| You ask Claude | You get | Where it lives |
|---|---|---|
| "Set up my running profile" | An **athlete profile**: threshold and max heart rate (with where each came from), heart-rate zones, pace bands taken from sessions you actually ran, HRV baseline, your watch's distance error, and official PRs | `athlete.md` |
| "Build a plan for my race" | **An honest goal check first**: your goal pace against a prediction from a recent race or your threshold pace, how much a block that long can plausibly bring, and a verdict (within reach, realistic, stretch, unlikely, or slower than you need). If the goal is off, you get three options and choose. | In chat; `plan.json` (`goal.realism`) |
| | A **training plan**, week by week, for a 5K, 10K, half or marathon. Every hard session has a pace band and a heart-rate cap, and no run is more than 10% longer than your longest run of the previous 30 days. It includes a max-heart-rate test, the taper, and dated strength, shoe, caffeine and fueling rehearsals. | `plan.json` |
| | **Structured workouts on your watch**, scheduled on their dates, with pace targets adjusted for your watch's distance error | Garmin Connect |
| | **A calendar event for every run**: targets, the go/no-go rule on hard days, and that day's to-dos | Your calendar, or `plan.ics` to import |
| | **A rule that sets your race goal** from one key session, covering every possible result. The goal only changes when you say yes. | `plan.json` |
| | **A dashboard**: days to race and the block's phases; pace against goal; the next key session drawn to scale; a recovery meter with the go/no-go rule marked; HRV against your baseline, sleep and resting heart rate; per-rep pace and heart-rate charts for every key session; where your decision session lands among the goal tiers; the block week by week; and every run against the 10% ceiling. Each chart has a tooltip and a table view. | `dashboard/index.html` |
| "I ran today" | A **verdict on each run** from its laps: pace against the band, heart rate against the cap, power fade, recovery heart rate, and form late in the reps. Data-quality warnings come first. Every surface is updated in one pass. | In chat; `plan.json` log; dashboard |
| "Weekly review" | **Planned against run**, recovery trend, fitness direction, and next week's sessions adjusted and pushed to your watch | In chat, or sent to you on a schedule |
| "What's my workout today?" | A **morning brief**: go, cap firm, run by heart rate, easy instead, or move it a day, computed in code (`coach.py today`) with the numbers behind the call. Old data gives "unknown", never yesterday's answer, and a go resting on fewer than two recovery signals becomes "cap firm". Then the exact session, a check that your watch has it, weather, and one pacing cue from your recent runs | In chat, or sent on hard-session mornings |
| "It's race week" | A **race plan**: goal confirmed, elapsed time at every course marker, an effort plan, the forecast, kit and fueling (only what you rehearsed), and a timeline to the start | In chat; race-day calendar event |
| "Add a strength program" (optional) | **A strength program built around your race**: a short interview (what you want from it, gym, home or bodyweight, days and minutes, lifting experience, health), a health check that holds the program and points you to a clinician if you have pain that is getting worse or a condition that needs clearance, then dated sessions with sets, reps, reps in reserve, rest and a substitute for each equipment level. Runners who don't lift yet start light, and close to a race they get low-soreness work only. The heavier session goes after your hard run, and the other day is the lighter one. It never lands the day before a hard run or long run, lower-body work stops 10 days out, and when the week is full, strength is cut, not running. | `plan.json` (`strength`); watch, calendar and dashboard |
| "Squat 3x6 at 135, last set had 2 left" | A **lifting log**: say what you lifted in plain words (or import a watch-recorded session after checking what the watch detected) and every set is kept with its weight, reps and reps in reserve, in kg or lb, across blocks. The dashboard shows each lift's progress through the block with the phases marked, the last session, the best working set and the change since the start, comparing sessions at the same rep target. The next session names a weight. Export it all to CSV. | `lifts.json`; dashboard; `coach.py lifts --csv` |
| "Remember that..." (or any correction) | A **decisions log**: corrections, preferences, overrides and dated exceptions, in your words, read by every skill before it decides, so you never say the same thing twice | `decisions.md` |
| "How did my race go?" | A **race review** from your laps, then a **recovery check** four days later that says when hard training can resume | In chat; `athlete.md` PRs |

The dashboard is a single HTML file. It opens from your disk with no account, no server and no network requests.

## Options

- **Calendar:** Google Calendar (or any calendar connector) is optional; without one, Strider writes `plan.ics` for you to import.
- **Sharing the dashboard:** Publishing the dashboard as a Claude artifact is optional too; the file works on its own.
- **Units:** Units are a profile setting: miles, minutes per mile, pounds and feet by default, or kilometers and kilograms if you choose metric (setup follows your Garmin unit setting). The plan stores metric values either way, so switching only changes what you read.

## The skills

Each skill is a plain Markdown file that tells Claude how to do one job. If you'd rather not install the plugin, copy the files in `skills/` into your own setup.

| Skill | When | What it does |
|---|---|---|
| [`setup`](../skills/setup/SKILL.md) | once, and after each block | Builds `athlete.md` from Garmin history; asks only what cannot be derived |
| [`build-block`](../skills/build-block/SKILL.md) | per race | Drafts, validates and shows the plan, then generates every surface |
| [`log-run`](../skills/log-run/SKILL.md) | after runs | Pulls laps, judges sessions, applies rules, updates everything, sweeps for stale values |
| [`weekly-review`](../skills/weekly-review/SKILL.md) | weekly, or scheduled | Planned against run, recovery trend, next week |
| [`session-brief`](../skills/session-brief/SKILL.md) | hard days, or scheduled | Go/no-go, exact targets, watch check, one cue |
| [`race-week`](../skills/race-week/SKILL.md) | 7 and 2 days out | Goal confirmed, pace chart at course markers, forecast, kit, timeline |
| [`race-review`](../skills/race-review/SKILL.md) | after the race, and 4 days later | Race analysis from laps, chip time, recovery check |
| [`strength-program`](../skills/strength-program/SKILL.md) | optional, any time | Interviews you, checks health first, and adds lifting that fits around the running |

Shared rules live once in [`reference/`](../reference/) and the skills point to them: [data-quality checks](../reference/data-quality.md), [decision rules](../reference/decision-rules.md), [the decisions log](../reference/decisions.md), [propagation checklist](../reference/propagation.md).

## The command line

The tools are plain Python with no third-party dependencies:

```bash
python3 tools/coach.py validate examples/10k/plan.json
python3 tools/coach.py chart examples/half-marathon/plan.json
python3 tools/coach.py sync examples/10k/plan.json --raw examples/10k/raw --out /tmp/demo --now 2027-04-23T08:00:00
python3 tools/coach.py today examples/half-marathon/plan.json --raw examples/half-marathon/raw --now 2027-03-26T08:00:00
python3 tools/coach.py goal --distance half --goal 1:30:00 --weeks 10 --recent 10k:48:30
python3 tools/coach.py decide decisions.md --kind preference --what "Long run on Saturdays" --why "family Sundays"
python3 tools/coach.py strength-show examples/10k/plan.json --from 2027-04-26 --to 2027-05-16
python3 tools/coach.py lifts examples/10k/plan.json
python3 tools/coach.py lifts examples/10k/plan.json --csv /tmp/lifts.csv
python3 tools/coach.py strength-log examples/10k/plan.json --date 2027-04-28 --lift "squat 2x5 at 185 lb, 3 left" --dry-run
python3 tools/coach.py strength-workouts examples/10k/plan.json -o /tmp/strength --from 2027-04-22
python3 tools/coach.py schedule install --folder ~/training --dry-run   # scheduled refresh: docs/auto-refresh.md
```

`coach.py today` exits 3 when the Garmin data is stale, so a scheduled job can tell "not synced" from "rest day". `coach.py strength` exits 2 when the health check holds the program and 3 when the data is stale.

## Tests

Run the tests with `uv run --with pytest --with jsonschema --with pyyaml pytest`. CI runs them on Python 3.9 and 3.13, with and without the optional packages, plus lint, a front-matter and link check, plan validation, a check that the examples regenerate byte for byte, and a personal-data check ([scripts/check_repo.py](../scripts/check_repo.py)).

What Claude says is tested too. See [evals](../evals/README.md).
