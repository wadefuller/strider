# Refreshing the dashboard on a schedule, without Claude

Normally Claude fetches your Garmin data (through garmin_mcp) and rebuilds the dashboard when you talk to it. `coach.py refresh` does the fetch and rebuild on its own, so a scheduled job on your Mac can keep the dashboard current. It only reads from Garmin. Judging sessions and changing the plan stay with Claude.

This route has been tested only against a fake Garmin client serving synthetic responses. Try one run by hand before you schedule it.

## What it does

1. Takes a lock, so two runs never overlap.
2. Copies `data/raw/` and fetches into the copy through [python-garminconnect](https://github.com/cyberjunky/python-garminconnect) (MIT license), the library garmin_mcp is built on, pinned to the same version (0.3.22). It writes the same files and field names the MCP route writes, and a test checks that both routes give the same snapshot.
3. Swaps the copy in only if the fetch finished. If one source fails (sleep, say), that source keeps its previous file and older date. If the whole fetch fails, all the old data stays.
4. Rebuilds `dashboard/` into a temporary folder and swaps it in. A failed fetch still rebuilds it, so the dashboard shows its data as stale rather than looking current.
5. Never writes `plan.json`. The dashboard still shows which runs match which planned days, because the snapshot works that out each time. Marking a day done in the plan unattended could record a wrong match that nobody looked at, so that stays with Claude (`log-run`).
6. Optionally publishes (off by default, see below).

### Gentle on Garmin

- **Incremental fetching:** activities from the newest one already saved, less a two-day overlap for late edits and late syncs. Daily HRV, sleep and resting heart rate re-read only the last two days once the history is there.
- **Splits only when needed:** splits and typed splits are fetched only for runs that are new, or whose distance or duration changed.
- **Spaced calls:** two seconds between calls. That is a heuristic, not a documented limit.
- **No retrying on 429:** if Garmin answers 429 (too many requests), the run stops at once. It makes no Garmin calls for 12 hours. Repeated sign-ins have been reported to block accounts for more than two days, so it never retries in a loop.
- **First run:** for six weeks with 19 runs, 83 calls: activities, splits and typed splits for each run, 28 days of HRV, and 7 each of sleep and resting heart rate. At two seconds apart that takes about three minutes. A later run with no new activity makes 9 calls, plus two for each new run.

### Signing in

The job reuses the sign-in garmin_mcp saved (`~/.garminconnect`, or wherever `$GARMINTOKENS` points). It never asks for, reads, prints or stores your password or tokens. It creates the library client with no credentials at all, so a password sign-in cannot happen.

If the saved sign-in has expired, the run stops, keeps your data, and says so in the log. It then makes no Garmin calls until you sign in again by hand with garmin_mcp's sign-in command (see its README). After that, run `coach.py refresh FOLDER --signed-in` once.

## Run it by hand first

You need [uv](https://docs.astral.sh/uv/), which you already have if garmin_mcp runs through `uvx`:

```bash
uv run --no-project --with garminconnect==0.3.22 python3 tools/coach.py refresh ~/training
```

The log lines say how many calls were made, what was updated, how many runs were new, and whether anything kept its old data. Exit codes: 0 fetched, 1 fetch failed (old data kept), 2 sign-in expired, 3 rate limited (backing off), 4 another run in progress, 5 not published.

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

- **Private repository:** it confirms with GitHub, through the `gh` command, that the repository is private. If it is public, internal, not on GitHub, or its visibility can't be confirmed, it refuses.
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
