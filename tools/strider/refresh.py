"""The unattended refresh: fetch from Garmin, rebuild the dashboard, optionally publish. No Claude involved.

Safety rules:
- One refresh at a time (a lock file in the training folder; a second refresh exits quietly). Claude does
  not take this lock when it saves files to data/raw, so nothing here relies on it.
- Crash-safe. Before anything else a run repairs what an interrupted run left behind. Live data is never
  moved out of the way: the fetch works on a copy, and at the end only the files this refresh wrote are put
  back, one at a time, each with an atomic rename. A file someone else changed during the fetch is merged
  (activities by id, daily rows by date, the newer fetch winning), never overwritten blind, and a file
  someone else added is left alone.
- Work is kept. Whatever the fetch saved before a 429, a lost connection or a rejected sign-in is kept, so
  the next run carries on instead of starting over.
- After a 429, no call to Garmin until the back-off has passed. No network is not a rejected sign-in: the
  next run just tries again.
- A first rejected sign-in is provisional. python-garminconnect 0.3.22 swallows a failed token renewal (a
  5xx, 429 or network error from the token server) and sends the request with the old token, whose 401
  then reads as a rejection even though Garmin is reachable; a 403 can also be Garmin blocking the client
  for a while. So the first rejection stops that run (no retry in it) and the next scheduled run tries once
  more. Only a rejection in that later run too stops syncing, until the saved sign-in changes (the runner
  signed in again) or the runner says so with --signed-in.
- Honest results. Exit 0 only when everything was fetched; 6 when some sources or runs were missing; 1 when
  nothing was, and then last_success does not move.
- The plan is never written. Matching runs to planned days, judging them and changing the plan stay with
  Claude (log-run). The dashboard still shows which runs match which days, because the snapshot works
  that out on the fly; marking a day done in plan.json unattended could record a wrong match nobody saw,
  so this job does not do it.
"""

import datetime as dt
import hashlib
import json
import os
import shutil

from . import garmin_fetch as GF
from . import lifts, snapshot
from . import plan as P

LOCK = ".strider-refresh.lock"
STATE = os.path.join("data", "refresh-state.json")
TMP = ".strider-tmp"
EXIT = {"ok": 0, "failed": 1, "sign_in": 2, "rate": 3, "busy": 4, "partial": 6}
MERGE_KEYS = {"activities.json": ("activities", "id"), "hrv_trend.json": ("trend", "date"),
              "sleep.json": ("nights", "date"), "rhr.json": ("days", "date")}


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
    with open(path + TMP, "w") as fh:
        json.dump(state, fh, indent=1)
    os.replace(path + TMP, path)


PROVISIONAL = ("Garmin rejected the saved sign-in. That can be a passing failure to renew the token, so the "
               "next scheduled run tries once more; if Garmin rejects it again, syncing stops until you sign in "
               "again by hand.")


def describe_state(folder):
    """One or two lines for `schedule status`: what the last refresh found, and anything the runner must do."""
    s = load_state(folder)
    if not s:
        return "no refresh has run in %s yet" % folder
    lines = ["last attempt %s; last complete fetch %s%s" % (
        s.get("last_attempt", "never"), s.get("last_success", "never"),
        "; last partial fetch %s" % s["last_partial"] if s.get("last_partial", "") > s.get("last_success", "") else "")]
    if s.get("sign_in_expired"):
        lines.append(GF.SIGN_IN_HELP)
    elif s.get("sign_in_doubt"):
        lines.append("at %s: %s" % (s["sign_in_doubt"].get("at", "?"), PROVISIONAL))
    if s.get("backoff_until"):
        lines.append("backing off after a 429: no Garmin calls until %s" % s["backoff_until"])
    return "\n".join(lines)


# -- crash safety --------------------------------------------------------------------------------

def _step(hook, what):
    if hook:
        hook(what)


def recover(live):
    """Repair what an interrupted refresh left at `live` (data/raw or dashboard), before anything else.

    The dashboard is swapped whole (live -> live.old, live.new -> live), and an older version swapped
    data/raw the same way. If a run stopped between the two renames, live is missing and live.old is the last
    good copy: put it back. Leftover live.new (a scratch copy) and stray temporary files are removed.
    Returns what it did, for the log."""
    did = []
    old, new = live + ".old", live + ".new"
    if not os.path.exists(live) and os.path.exists(old):
        os.rename(old, live)
        did.append("restored %s from the copy an interrupted run left" % os.path.basename(live))
    if os.path.exists(old):
        shutil.rmtree(old)
    if os.path.exists(new):
        shutil.rmtree(new)
    if os.path.isdir(live):
        for root, _, files in os.walk(live):
            for name in files:
                if name.endswith(TMP):
                    os.remove(os.path.join(root, name))
    return did


def _swap(new, live, hook=None):
    """Put the finished folder `new` where `live` is. Used for the dashboard, which is rebuilt whole and has
    no other writer; an interruption at any step is repaired by recover()."""
    old = live + ".old"
    if os.path.exists(old):
        shutil.rmtree(old)
    if os.path.exists(live):
        _step(hook, "dashboard: rename live to old")
        os.rename(live, old)
    _step(hook, "dashboard: rename new to live")
    os.rename(new, live)
    if os.path.exists(old):
        _step(hook, "dashboard: remove old")
        shutil.rmtree(old)


def _digest(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def snapshot_digests(root):
    """relative path -> content hash of every file under root: what the fetch started from."""
    out = {}
    if os.path.isdir(root):
        for base, _, files in os.walk(root):
            for name in files:
                full = os.path.join(base, name)
                out[os.path.relpath(full, root)] = _digest(full)
    return out


def _load(path):
    with open(path) as fh:
        return json.load(fh)


def merge(rel, ours, theirs):
    """Both sides changed the same file. Lists of activities or daily rows are joined (by id or date), each
    row taken from the newer fetch; any other file is taken whole from the newer fetch. A tie keeps theirs."""
    ours_at, theirs_at = ours.get("fetched_at") or "", theirs.get("fetched_at") or ""
    newer, older = (ours, theirs) if ours_at > theirs_at else (theirs, ours)
    keys = MERGE_KEYS.get(rel)
    if not keys or not isinstance(newer.get("result"), dict) or not isinstance(older.get("result"), dict):
        return newer
    field, key = keys
    rows = dict((r.get(key), r) for r in older["result"].get(field) or [] if isinstance(r, dict))
    rows.update((r.get(key), r) for r in newer["result"].get(field) or [] if isinstance(r, dict))
    sort = "start_time" if field == "activities" else "date"
    joined = sorted(rows.values(), key=lambda r: str(r.get(sort) or ""))
    result = dict(newer["result"])
    result[field] = joined
    if "count" in result:
        result["count"] = len(joined)
    return {"fetched_at": max(ours_at, theirs_at), "result": result}


def commit(work, live, written, removed, base, hook=None):
    """Put the files this refresh wrote into live data, one atomic rename each. Returns the merged files."""
    merged = []
    for rel in sorted(set(written)):
        src, dst = os.path.join(work, rel), os.path.join(live, rel)
        body = _load(src)
        if os.path.exists(dst) and _digest(dst) != base.get(rel):       # someone else changed it meanwhile
            try:
                body = merge(rel, body, _load(dst))
                merged.append(rel)
            except ValueError:
                pass                                                     # theirs is unreadable: ours is whole
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + TMP
        with open(tmp, "w") as fh:
            json.dump(body, fh, indent=1)
            fh.write("\n")
        _step(hook, "raw: replace " + rel)
        os.replace(tmp, dst)
    for rel in removed:
        dst = os.path.join(live, rel)
        if os.path.exists(dst) and _digest(dst) == base.get(rel):       # only if nobody changed it since
            _step(hook, "raw: remove " + rel)
            os.remove(dst)
    return merged


def build_dashboard(folder, now, dashboard_src, hook=None):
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
    _swap(tmp, live, hook)
    return snap


# -- the run -----------------------------------------------------------------------------------

def run(folder, client_factory, now, dashboard_src, pause=GF.PAUSE_S, sleep=None, log=print, tokens=None, hook=None):
    """One refresh. Exit code: 0 everything fetched, 6 partly, 1 nothing (old data kept, or no network),
    2 sign-in rejected, 3 rate limited, 4 busy. `tokens` returns the saved sign-in's fingerprint
    (garmin_fetch.token_fingerprint), used to notice that the runner signed in again. `hook` is for tests:
    it is called before every step that changes live files, and may raise to simulate a crash."""
    try:
        with Lock(folder):
            return _run(folder, client_factory, now, dashboard_src, pause, sleep, log, tokens, hook)
    except Busy as e:
        log("skipped: %s" % e)
        return EXIT["busy"]


def _signed_in_again(state, tokens):
    """The saved sign-in changed since it was rejected (names, sizes and times of the token files only)."""
    expired = state.get("sign_in_expired")
    if not expired or tokens is None:
        return False
    now = tokens()
    was = expired.get("tokens") if isinstance(expired, dict) else None
    return now is not None and now != was


def _run(folder, client_factory, now, dashboard_src, pause, sleep, log, tokens, hook):
    raw = os.path.join(folder, "data", "raw")
    for live in (raw, os.path.join(folder, "dashboard")):
        for line in recover(live):
            log(line)
    state = load_state(folder)
    stamp = now.isoformat(timespec="seconds")
    until = state.get("backoff_until")
    if state.get("sign_in_expired") and _signed_in_again(state, tokens):
        log("the saved Garmin sign-in has changed since it was rejected; trying again")
        state.pop("sign_in_expired", None)
    if until and until > stamp:
        code, note = EXIT["rate"], "Garmin asked us to slow down (429); no calls until %s" % until
    elif state.get("sign_in_expired"):
        code, note = EXIT["sign_in"], GF.SIGN_IN_HELP
    else:
        code, note = _fetch(raw, client_factory, now, stamp, state, pause, sleep, log, tokens, hook,
                            persist=lambda: save_state(folder, state))
        state["last_attempt"] = stamp
        save_state(folder, state)
    if note:
        log(note)
    snap = build_dashboard(folder, now, dashboard_src, hook)
    log("dashboard rebuilt%s" % (": STALE, the newest Garmin data is old" if snap.get("stale") else ""))
    return code


def _fetch(raw, client_factory, now, stamp, state, pause, sleep, log, tokens, hook, persist=None):
    work = raw + ".new"
    if os.path.exists(work):
        shutil.rmtree(work)
    if os.path.exists(raw):
        shutil.copytree(raw, work)
    else:
        os.makedirs(work)
    base = snapshot_digests(raw)
    memory = state.setdefault("memory", {})
    report, stop = None, None
    try:
        client = client_factory()
        kw = {"pause": pause, "memory": memory}
        if sleep:
            kw["sleep"] = sleep
        report = GF.fetch(client, work, now.date(), stamp, **kw)
    except (GF.RateLimited, GF.SignInExpired, GF.Offline) as e:
        stop, report = e, getattr(e, "report", None)
    except Exception as e:
        stop = e
    saved = []
    if report and (report["written"] or report["removed"]):
        if persist:
            persist()       # needs_splits first, so a crash while committing can't lose an edited run's laps
        os.makedirs(raw, exist_ok=True)
        for rel in commit(work, raw, report["written"], report["removed"], base, hook):
            log("merged %s with changes saved while the refresh ran" % rel)
        saved = report["written"]
        done = set(report.get("splits_fetched") or [])
        memory["needs_splits"] = [i for i in memory.get("needs_splits", []) if i not in done]
    for line in (report or {}).get("notes") or []:
        log(line)
    shutil.rmtree(work, ignore_errors=True)
    calls = report["calls"] if report else 0
    state["last_calls"] = calls
    kept = " and the %d file(s) fetched before it" % len(saved) if saved else ""

    if isinstance(stop, GF.RateLimited):
        state["backoff_until"] = (now + dt.timedelta(hours=GF.BACKOFF_HOURS)).isoformat(timespec="seconds")
        return EXIT["rate"], "%s; stopped, kept the last good data%s, and will not call Garmin before %s" % (
            stop, kept, state["backoff_until"])
    if isinstance(stop, GF.SignInExpired):
        fp = tokens() if tokens else None
        if state.get("sign_in_doubt"):          # rejected in an earlier run too: now it's for good
            state.pop("sign_in_doubt", None)
            state["sign_in_expired"] = {"at": stamp, "tokens": fp}
            return EXIT["sign_in"], GF.SIGN_IN_HELP
        state["sign_in_doubt"] = {"at": stamp, "tokens": fp}
        return EXIT["failed"], "%s Kept the last good data%s." % (PROVISIONAL, kept)
    if isinstance(stop, GF.Offline):
        return EXIT["failed"], "%s; kept the last good data%s" % (stop, kept)
    if stop is not None:
        return EXIT["failed"], "fetch failed (%s); kept the last good data" % type(stop).__name__
    state.pop("backoff_until", None)
    state.pop("sign_in_expired", None)
    state.pop("sign_in_doubt", None)        # the sign-in worked: an earlier rejection was a passing one
    if not report["updated"]:
        return EXIT["failed"], "FAILED: every source failed (%s); kept the last good data" % ", ".join(
            "%s: %s" % kv for kv in sorted(report["kept_old"].items()))
    problems = ["%s: kept the previous file (%s)" % kv for kv in sorted(report["kept_old"].items())]
    problems += ["%s: %s" % kv for kv in sorted(report["partial"].items())]
    log("fetched: %d calls; updated %s; new or changed runs: %d" % (
        calls, ", ".join(report["updated"]), len(report["new_runs"])))
    if problems:
        state["last_partial"] = stamp
        return EXIT["partial"], "PARTIAL: " + "; ".join(problems)
    state["last_success"] = stamp
    return EXIT["ok"], None
