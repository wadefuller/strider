# Changelog

## 0.6.0 (unreleased)

Scheduled refresh without Claude: `coach.py refresh`, `publish` and `schedule`. Guide: [docs/auto-refresh.md](docs/auto-refresh.md). Tested only against a fake Garmin client.

Fixes from review, before release:

- **Offline is not an expired sign-in.** No network, a timeout, a DNS failure or a server error stops the run, and the next run tries again. A rejection counts only when Garmin's server can be reached, because the library reports a failed token renewal as a sign-in error.
- **Signing in again is noticed.** After a rejected sign-in, the next run resumes by itself once the saved token files change. It compares names, sizes and times, never contents. The message starts with "ACTION NEEDED", and `schedule status` shows it too.
- **Splits are kept per run.** One run's failed splits no longer discard the activity list or the other runs. A run of any age with missing splits is asked again, at most 8 runs per refresh and 5 tries per run.
- **Honest exit codes.** 0 only when everything was fetched, 6 when partly fetched, and 1 when nothing was. The last-success time moves only on a complete fetch.
- **Nothing saved by Claude is lost.** The refresh puts back only the files it wrote, each with an atomic rename. It merges a file changed by someone else during the run, and leaves files it didn't write alone.
- **Crash-safe.** A run first repairs what an interrupted one left, including restoring `raw.old` from an interrupted older-style swap. Tests interrupt the commit at every step.
- **Work is kept after a 429 or a lost connection.** A first run cut short resumes after the back-off instead of starting over.
- **429 and 401 come from the exception type or HTTP status.** A number in an activity ID no longer triggers a 12-hour back-off.
- **Fewer calls.** Past nights with no HRV or sleep data are remembered, never after an error, and the last two nights are always asked again. Resting heart rate is one range request. Measured on the synthetic example: 77 calls on a first run, 8 on a quiet one.
- **Publish checks where git really pushes.** That covers `pushurl`, `pushInsteadOf` and several push URLs; each must be a confirmed-private GitHub repository. It also checks every commit that would be sent, so a forbidden file in the history is refused, never rewritten. A failed push is retried on the next run.
- **The launchd job finds `uv`, `git` and `gh`**, whose folders are written into its `PATH` at install. It passes a custom `GARMINTOKENS` as a path only. `status` reports a missing tool.
- **Docs** now say that the garminconnect library rewrites the saved token file when it renews a token.

## 0.5.0

US customary units by default (miles, minutes per mile, pounds, feet); metric is an explicit choice.

## 0.4.0

Lifting log with progress through the block; full Garmin strength workouts.

## 0.3.0

Optional strength program.
