"""The unattended refresh: fetch from Garmin, rebuild the dashboard, optionally publish. No Claude involved.

Safety rules:
- One run at a time (a lock file in the training folder; a second run exits quietly).
- After a 429, no call to Garmin until the back-off has passed. After an expired sign-in, no call until the
  runner signs in again by hand.
- The fetch works on a copy of data/raw and is swapped in only when it finished. If it fails, the last
  good data stays and the dashboard is still rebuilt from it, so its age shows as stale.
- The plan is never written. Matching runs to planned days, judging them and changing the plan stay with
  Claude (log-run). The dashboard still shows which runs match which days, because the snapshot works
  that out on the fly; marking a day done in plan.json unattended could record a wrong match nobody saw,
  so this job does not do it.
"""

import datetime as dt
import json
import os
import shutil

from . import garmin_fetch as GF
from . import lifts, snapshot
from . import plan as P

LOCK = ".strider-refresh.lock"
STATE = os.path.join("data", "refresh-state.json")


class Busy(Exception):
    pass


class Lock:
    """An exclusive, non-blocking lock on a file in the training folder (released when the process ends)."""

    def __init__(self, folder):
        self.path = os.path.join(folder, LOCK)
        self.fh = None

    def __enter__(self):
        import fcntl
        self.fh = open(self.path, "a+")
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.fh.close()
            raise Busy("another refresh is running in this folder")
        return self

    def __exit__(self, *exc):
        import fcntl
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def load_state(folder):
    path = os.path.join(folder, STATE)
    if not os.path.exists(path):
        return {}
    with open(path) as fh:
        return json.load(fh)


def save_state(folder, state):
    path = os.path.join(folder, STATE)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as fh:
        json.dump(state, fh, indent=1)
    os.replace(path + ".tmp", path)


def _swap(new, live):
    """Put the finished folder `new` where `live` is, keeping `live` until the move succeeded."""
    old = live + ".old"
    if os.path.exists(old):
        shutil.rmtree(old)
    if os.path.exists(live):
        os.rename(live, old)
    os.rename(new, live)
    if os.path.exists(old):
        shutil.rmtree(old)


def build_dashboard(folder, now, dashboard_src):
    """Rebuild <folder>/dashboard from data/raw into a temporary folder, then swap it in. Never writes the plan."""
    plan_path = os.path.join(folder, "plan.json")
    plan = P.load(plan_path)
    raw, fetched = snapshot.load_raw(os.path.join(folder, "data", "raw"))
    snap = snapshot.build(plan, raw, fetched, now, lifts.history_for(plan, lifts.default_path(plan_path)))
    live = os.path.join(folder, "dashboard")
    tmp = live + ".new"
    if os.path.exists(tmp):
        shutil.rmtree(tmp)
    snapshot.write(plan, snap, tmp, dashboard_src)
    _swap(tmp, live)
    return snap


def run(folder, client_factory, now, dashboard_src, pause=GF.PAUSE_S, sleep=None, log=print):
    """One refresh. Exit code: 0 fetched, 1 fetch failed (old data kept), 2 sign-in expired, 3 rate limited, 4 busy."""
    try:
        with Lock(folder):
            return _run(folder, client_factory, now, dashboard_src, pause, sleep, log)
    except Busy as e:
        log("skipped: %s" % e)
        return 4


def _run(folder, client_factory, now, dashboard_src, pause, sleep, log):
    state = load_state(folder)
    stamp = now.isoformat(timespec="seconds")
    code, note = 0, None
    until = state.get("backoff_until")
    if until and until > stamp:
        code, note = 3, "Garmin asked us to slow down (429); no calls until %s" % until
    elif state.get("sign_in_expired"):
        code, note = 2, GF.SIGN_IN_HELP + " (Then delete data/refresh-state.json, or run refresh with --signed-in.)"
    else:
        raw = os.path.join(folder, "data", "raw")
        work = raw + ".new"
        if os.path.exists(work):
            shutil.rmtree(work)
        if os.path.exists(raw):
            shutil.copytree(raw, work)
        else:
            os.makedirs(work)
        try:
            client = client_factory()
            kw = {"pause": pause}
            if sleep:
                kw["sleep"] = sleep
            report = GF.fetch(client, work, now.date(), stamp, **kw)
            _swap(work, raw)
            state.update({"last_success": stamp, "last_calls": report["calls"]})
            state.pop("backoff_until", None)
            log("fetched: %d calls; updated %s; new or changed runs: %d" % (
                report["calls"], ", ".join(report["updated"]) or "nothing", len(report["new_runs"])))
            for name, why in sorted(report["kept_old"].items()):
                log("kept the previous %s (%s)" % (name, why))
        except GF.RateLimited as e:
            shutil.rmtree(work, ignore_errors=True)
            state["backoff_until"] = (now + dt.timedelta(hours=GF.BACKOFF_HOURS)).isoformat(timespec="seconds")
            code, note = 3, "%s; stopped, kept the last good data, and will not call Garmin before %s" % (e, state["backoff_until"])
        except GF.SignInExpired:
            shutil.rmtree(work, ignore_errors=True)
            state["sign_in_expired"] = stamp
            code, note = 2, GF.SIGN_IN_HELP
        except Exception as e:
            shutil.rmtree(work, ignore_errors=True)
            code, note = 1, "fetch failed (%s); kept the last good data" % type(e).__name__
        state["last_attempt"] = stamp
        save_state(folder, state)
    if note:
        log(note)
    snap = build_dashboard(folder, now, dashboard_src)
    log("dashboard rebuilt%s" % (": STALE, the newest Garmin data is old" if snap.get("stale") else ""))
    return code
