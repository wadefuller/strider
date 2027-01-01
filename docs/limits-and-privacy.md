# Limits, privacy and safety

## Not medical advice

Strider is a training aid, not a doctor, physiotherapist or dietitian. Get medical clearance before hard training if you have any doubt about your health, and see a clinician for pain that changes how you run, chest symptoms, or illness. Heart-rate and HRV readings from a watch are estimates.

## Your data

Sign-in happens between your computer and Garmin; tokens are stored locally by garmin_mcp. Strider never asks for, copies or transmits them. The optional scheduled refresh (`coach.py refresh`, [guide](auto-refresh.md)) reuses those saved tokens on your Mac and never signs in with a password. The garminconnect library it uses rewrites the saved token file in place when it renews an access token. The refresh stops when Garmin rejects the sign-in in two separate runs (one rejection can be a passing token-renewal fault). Its optional publish step pushes only an allowlist of dashboard files, and only to a GitHub repository it has confirmed is private. Your training folder (`athlete.md`, `plan.json`, `decisions.md`, `strength-health.json`, `lifts.json`, `data/`) holds health data: do not commit it to a public repository. The `.gitignore` here excludes the usual file names as a backstop.

## The Garmin connection is unofficial

garmin_mcp uses an unofficial interface to Garmin Connect. It can break without notice, and using it is at your own risk under Garmin's terms. Strider is not affiliated with or endorsed by Garmin or Anthropic.

## What it can't do, or hasn't proven yet

- **Distances.** Road 5K, 10K, half marathon and marathon. Not ultras, trail or mountain races, triathlon, track racing under 5K, walking plans, or return-from-injury programs.
- **Field testing.** The system was developed over one real half-marathon block. The 5K, 10K and marathon templates are built from published coaching sources and have not yet been through a full block with this system. Treat them as a first draft.
- **Who it is for.** Healthy adults who already run regularly. It is not a beginner program.
- **Garmin only**, through an unofficial API (above). Running power and form metrics need a watch that records them; everything degrades to pace and heart rate without them.
- **The lap-analysis tools were rewritten for this release** from the behavior of the original private scripts, and are covered by tests against synthetic laps. Garmin workout upload follows the server's documented format but has been exercised less than the read path.
- **No TrainingPeaks sync.** TrainingPeaks grants API access only to approved commercial developers, not for personal use, so Strider keeps its own lifting log (`lifts.json`, exportable to CSV). If TrainingPeaks is connected to Garmin Connect, the watch's strength activities reach it through that sync instead.
- **Scheduled refresh without Claude** (`coach.py refresh`) has completed one run against a real Garmin account; the schedule itself and the publish step have been tested only with stand-ins. It reads Garmin through python-garminconnect directly, never writes the plan, and backs off for 12 hours after a 429. See [the guide](auto-refresh.md).
- **Strength workouts on the watch.** The basic Garmin strength upload (sets, reps, rests, exercise categories) has been checked on one Forerunner 965. The full form Strider now sends (Garmin's exercise names, timed holds, target weights) has been uploaded once and looked right on the watch. Weights are sent in kilograms, the only workout weight unit garmin_mcp and python-garminconnect define, to the gram so a target in pounds converts back exactly; which unit the watch displays has not been checked.
- **Watch-detected strength sets** (exercise names and rep counts) are often wrong. Strider imports them only after you confirm them, and never edits sets on your Garmin account.
- **Per-second form analysis** needs the optional `fitparse` package and a downloaded `.fit` file.
- Claude is doing the coaching. It follows the rules in this repository, but it can still be wrong. The checks exist because it was.
