# Refreshing the dashboard on a schedule, without Claude

Normally Claude fetches your Garmin data (through garmin_mcp) and rebuilds the dashboard when you talk to it. `coach.py refresh` does the fetch and rebuild on its own, so a scheduled job on your Mac can keep the dashboard current. It only reads from Garmin. Judging sessions and changing the plan stay with Claude.

This route is tested against a fake Garmin client, and has completed one first run against a real account. Try one run by hand before you schedule it.

## What it does

1. Takes a lock, so two refreshes never overlap. Claude doesn't take this lock when it saves files, so nothing depends on it.
2. Repairs anything an interrupted run left behind, before doing anything else.
3. Copies `data/raw/` and fetches into the copy through [python-garminconnect](https://github.com/cyberjunky/python-garminconnect) (MIT license), the library garmin_mcp is built on, pinned to the same version (0.3.22). It writes the same files and field names the MCP route writes, and a test checks that both routes give the same snapshot.
4. Puts back only the files this refresh wrote, one at a time, each with an atomic rename, so an interruption at any point leaves every file whole. If Claude changed one of those files while the refresh ran, the two are merged (activities by id, daily rows by date, the newer fetch winning). A file Claude added is left alone.
5. Keeps whatever was fetched before a stop. A 429, a lost connection or a rejected sign-in part way through doesn't throw away the finished files, so the next run carries on where this one stopped.
6. If one source fails (sleep, say), that source keeps its previous file and older date. If one run's splits fail, the others are still saved, and the missing ones are asked again on later runs.
   - If activities were saved in more than one file (`activities*.json`), all of them are merged into `activities.json` before the others are removed. A file that can't be read is left where it is.
7. Rebuilds `dashboard/` into a temporary folder and swaps it in. A failed fetch still rebuilds it, so the dashboard shows its data as stale rather than looking current.
8. Never writes `plan.json`. The dashboard still shows which runs match which planned days, because the snapshot works that out each time. Marking a day done in the plan unattended could record a wrong match that nobody looked at, so that stays with Claude (`log-run`).
9. Optionally publishes (off by default, see below).

### Gentle on Garmin

- **Incremental fetching:** activities from the newest one already saved, less a two-day overlap for late edits and late syncs. Daily HRV and sleep re-read only the last two days once the history is there. Resting heart rate comes as one request for the whole week (`get_rhr_daily`).
- **Nights with no data:** a past night Garmin answered with no HRV or sleep score is remembered and not asked again. The last two nights are always asked again, because watches sync late. A request that failed is never remembered as an empty night.
- **Splits only when needed:** splits and typed splits are fetched for runs that are new, or whose distance or duration changed. Such a run is remembered as owed new splits until they are saved, so a failed request, a 429, a lost connection or a crash can't leave an edited run with its old laps. A run of any age whose splits are missing or owed is asked again, at most 8 runs per refresh and 5 tries per run. After 5 tries the log mentions it, and it no longer makes the refresh partial; it is asked again only if the run changes.
- **Spaced calls:** two seconds between calls. That is a heuristic, not a documented limit.
- **No retrying on 429:** if Garmin answers 429 (too many requests), the run stops at once. It makes no Garmin calls for 12 hours. Repeated sign-ins have been reported to block accounts for more than two days, so it never retries in a loop.
- **First run:** 77 calls for six weeks with 19 runs (measured on the synthetic 10K example): 1 for activities, 38 for splits and typed splits, 28 for HRV, 7 for sleep, 1 each for resting heart rate, readiness and VO2max. At two seconds apart that takes about two and a half minutes. If it is cut short by a 429, the next run after the back-off carries on from what was saved.
- **Later runs:** a run with no new activity makes 8 calls (activities 1, HRV 2, sleep 2, resting heart rate 1, readiness 1, VO2max 1), plus two for each new run.

### Signing in

The job reuses the sign-in garmin_mcp saved (`~/.garminconnect`, or wherever `$GARMINTOKENS` points). It never asks for or uses your password, and it never prints, logs or copies your tokens. It creates the library client with no credentials at all, so a password sign-in cannot happen.

The token file is still written: python-garminconnect loads it, and when it renews an expired access token it rewrites the same file with the renewed token. That is the library keeping your saved sign-in current, in the place garmin_mcp keeps it; Strider itself doesn't write or copy token files.

- **Sign-in rejected once:** the run stops, keeps your data, and says the next scheduled run tries once more. It doesn't retry in the same run. A single rejection can be a passing fault: python-garminconnect 0.3.22 hides a failed token renewal (a server error, a 429 or a dropped connection at Garmin's token server) and sends the request with the old token, which Garmin then refuses. A 403 can also mean Garmin is blocking the client for a while. If the next run works, nothing else happens. `schedule status` shows the provisional rejection until then.
- **Sign-in rejected again in a later run:** the run stops, keeps your data, and the log starts with "ACTION NEEDED". It then makes no Garmin calls until you sign in again by hand with garmin_mcp's sign-in command (see its README). The next scheduled run notices the renewed sign-in by itself: it compares the token files' names, sizes and times, never their contents. To refresh at once, run `coach.py refresh FOLDER --signed-in`. `schedule status` shows the same instruction while it applies.
- **No network:** when the Mac wakes offline, or Garmin is down or times out, that is not a rejected sign-in. The run stops, keeps everything, and the next scheduled run simply tries again. The library reports a failed token renewal as a sign-in error even when it failed for lack of a network, so the job only believes a rejection when it can reach Garmin's server. That rule applies at sign-in and to every request during the fetch.

## Run it by hand first

You need [uv](https://docs.astral.sh/uv/), which you already have if garmin_mcp runs through `uvx`:

```bash
uv run --no-project --with garminconnect==0.3.22 python3 tools/coach.py refresh ~/training
```

The log lines say how many calls were made, what was updated, how many runs were new, and whether anything kept its old data. A line starting with PARTIAL or FAILED says what was missed. Exit codes: 0 everything fetched, 6 partly fetched (some sources or runs kept old data; a run given up on after 5 tries, or no recovery time yet before the watch syncs, is only a log note), 1 nothing fetched (old data kept, no network, or a first rejected sign-in that the next run tries once more; the last-success time doesn't move), 2 sign-in rejected in two separate runs (action needed), 3 rate limited (backing off), 4 another run in progress, 5 not published.

## Schedule it (macOS)

```bash
python3 tools/coach.py schedule install --folder ~/training --times 06:30,12:30,19:30
python3 tools/coach.py schedule status
python3 tools/coach.py schedule uninstall
```

Add `--dry-run` to `install` to print the job file without installing it.

- **The job file:** `install` writes `~/Library/LaunchAgents/com.github.strider.refresh.plist` and loads it with `launchctl bootstrap`.
- **Catching up after sleep:** the job uses `StartCalendarInterval`. Apple's `launchd.plist(5)` manual (run `man launchd.plist`) says that, unlike cron, launchd starts such a job the next time the computer wakes. If several times pass while the Mac is asleep, they become one run on wake. `StartInterval` is avoided because the same manual says a firing during sleep is simply missed.
- **At log-in:** the job also runs once when it is loaded.
- **Logs:** output goes to `data/refresh.log` in the training folder.
- **Tools the job needs:** launchd starts jobs with a bare `PATH` that doesn't include Homebrew's `/opt/homebrew/bin`, where `uv` and `gh` usually are. `install` looks up `uv`, `git` and `gh` and writes their folders into the job's `PATH`, and says if one is missing. `status` checks them again, and shows the last refresh's result and anything you need to do.
- **A custom token folder:** if `$GARMINTOKENS` is set when you install (or you pass `--token-dir`), the job gets the same folder path. Only the path is written into the job file; a `GARMINTOKENS` that holds the tokens themselves is refused.

## See it from anywhere: a private repo and a site with a sign-in

Your training folder is health data. Keep the repository private, and put the site behind a sign-in.

### Why not GitHub Pages

GitHub's documentation says Pages sites "are publicly available on the internet, even if the repository for the site is private" ([Creating a GitHub Pages site](https://docs.github.com/en/pages/getting-started-with-github-pages/creating-a-github-pages-site)). Private publishing needs GitHub Enterprise Cloud ([Changing the visibility of your GitHub Pages site](https://docs.github.com/en/enterprise-cloud@latest/pages/getting-started-with-github-pages/changing-the-visibility-of-your-github-pages-site)). Don't use it for this.

### The publish step

The training folder is the git repository, with a GitHub remote you create as **private**. Then either run this by hand:

```bash
python3 tools/coach.py publish ~/training
```

or have every refresh publish, with `strider-refresh.json` in the training folder:

```json
{"publish": {"enabled": true, "remote": "origin", "what": "dashboard"}}
```

Before pushing, it checks several things:

- **Every place git would push to:** it asks git for the URLs `git push` would actually use, after `pushurl`, `pushInsteadOf` and any extra push URLs. Each must be a GitHub repository that GitHub, through the `gh` command, confirms is private. If any is public, internal, not on GitHub, or can't be confirmed, it refuses. It checks the URLs again just before pushing and refuses if they changed.
- **The history it would send:** a push sends commits, not only today's files. If any commit that would be sent ever added, changed or removed a forbidden file (say a `strength-health.json` committed by mistake and deleted later), it refuses and names the commit. It never rewrites your history; removing the file from history is up to you (for example with `git filter-repo`), or publish from a new repository.
- **Pushes that failed are retried:** it remembers, inside `.git`, the last commit pushed to each URL. If a push failed, the next run pushes the waiting commit, with the same checks, instead of saying nothing changed.
- **Allowlisted files only:**
  - `"what": "dashboard"` (the default) publishes `dashboard/index.html`, `data.js` and `snapshot.json`. Note that `data.js` contains the plan.
  - `"what": "folder"` adds `plan.json`, `decisions.md`, `lifts.json` and `athlete.md`.
  - It never stages `data/` (raw Garmin data), `strength-health.json` or anything that looks like a token or credential.
- **Nothing else in git:** it refuses if one of those files is already tracked, or if anything else is staged.

### A site with a sign-in: Cloudflare Pages and Access

These are Cloudflare's documents, read 2026-12-31. The setup itself has not been tried for this guide.

1. **Deploying:**
   - Cloudflare Pages can build from a GitHub repository ([GitHub integration](https://developers.cloudflare.com/pages/configuration/git-integration/github-integration/)). That page does not say whether private repositories work. It says you choose which repositories the Cloudflare app can access, which suggests they do.
   - Pages can also take prebuilt files directly with Direct Upload ([Direct Upload](https://developers.cloudflare.com/pages/get-started/direct-upload/)). The same page recommends Workers Static Assets for new static sites, and a Direct Upload project cannot switch to Git later.
2. **Protecting the `pages.dev` address:** Access protects the `<project>.pages.dev` address, not only preview deployments. The Preview deployments page says its Access toggle protects only previews ([Preview deployments](https://developers.cloudflare.com/pages/configuration/preview-deployments/)). The Known issues page explains how to extend it ([Enable Access on your `*.pages.dev` domain](https://developers.cloudflare.com/pages/platform/known-issues/)):
   - turn on the project's access policy;
   - in Zero Trust, open the project's Access application and remove the `*` from its subdomain;
   - check that both the `pages.dev` and preview policies exist.
3. **A custom domain:** needs its own self-hosted Access application, otherwise the sign-in page shows but doesn't work (same Known issues page).
4. **Cost:** Cloudflare's Zero Trust plans page lists a free plan with a 50-user limit that includes Access policies ([Zero Trust plans](https://www.cloudflare.com/plans/zero-trust-services/)).

Access applications deny by default ([Self-hosted public application](https://developers.cloudflare.com/cloudflare-one/applications/configure-apps/self-hosted-public-app/)). Add a policy that allows only your own email address, and check from a private browser window that the site asks you to sign in.

## An alternative, untested: fetching in GitHub Actions

You could run `coach.py refresh` in a scheduled GitHub Actions workflow instead of on your Mac. Strider does not ship this, and it has not been tried. The risks:

- **Your tokens leave your machine:** the Garmin tokens would have to be stored as a repository secret. Anyone who can change the workflow can read them.
- **Shared servers:** runs come from shared cloud addresses, which Garmin may block or rate-limit more readily than a home connection.
- **Re-signing in:** if the sign-in expires, you would have to sign in again on your Mac and update the secret by hand.
