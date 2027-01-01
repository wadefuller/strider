"""Fetch Garmin data without Claude, into the same data/raw/ layout the MCP route writes.

The MCP route: Claude calls garmin_mcp's tools and saves each result under data/raw/ (reference/garmin.md).
This route: a scheduled job calls python-garminconnect (the library garmin_mcp is built on) directly and
writes the same files with the same field names, so `coach.py sync` cannot tell them apart. The mapping
below was written against garminconnect 0.3.22's raw responses and the shapes Strider already reads; the
test suite checks that both routes give the same snapshot.

Rules this module keeps:
- Read only. It calls only get_* methods.
- Saved sign-in only. It never asks for, prints or logs a password or token, and never signs in with a
  password. The library itself loads the saved token file and, when it refreshes an expired access token,
  writes the renewed token back to that same file; Strider never copies it anywhere. If the saved sign-in
  is rejected it stops with SignInExpired; signing in again is a step the runner does by hand.
- Only a real rejection counts as an expired sign-in. No network, a timeout, a DNS failure or a server
  error is Offline: the run stops, and the next scheduled run simply tries again.
- Gentle. Incremental by date with a small overlap for late edits, splits only for new or changed runs
  (and a few retries for any that failed), nights already known to have no data are not asked again, a
  pause between calls, and on HTTP 429 it stops at once (RateLimited) instead of retrying.

The client is any object with the garminconnect methods used here, so the tests pass a fake one.
"""

import datetime as dt
import json
import os
import re
import socket
import time

LIBRARY = "garminconnect==0.3.22"     # the version garmin_mcp 0.1.0 pins
HRV_DAYS, SLEEP_DAYS, RHR_DAYS, VO2_DAYS = 28, 7, 7, 90
FIRST_RUN_DAYS = 42                    # activity history on the first run
OVERLAP_DAYS = 2                       # re-read the last two days for late edits and late syncs
PAUSE_S = 2.0                          # between calls (HEURISTIC: gentle, not a documented limit)
BACKOFF_HOURS = 12                     # after a 429, no call at all for this long (HEURISTIC)
SPLIT_RUNS_PER_REFRESH = 8             # older runs whose missing splits are retried in one refresh (2 calls each)
SPLIT_ATTEMPTS = 5                     # give up on a run's splits after this many failed refreshes
HOST = ("connectapi.garmin.com", 443)  # reachability check before calling a rejection an expired sign-in
LAP_FIELDS = {"lapIndex": "lap_number", "startTimeGMT": "start_time_gmt", "distance": "distance_meters",
              "duration": "duration_seconds", "averageHR": "avg_hr_bpm", "maxHR": "max_hr_bpm",
              "averageRunCadence": "avg_cadence", "averagePower": "avg_power_watts",
              "intensityType": "intensity_type", "elevationGain": "elevation_gain_meters",
              "elevationLoss": "elevation_loss_meters"}
ACTIVITY_FIELDS = {"activityId": "id", "activityName": "name", "startTimeLocal": "start_time", "distance": "distance_meters",
                   "duration": "duration_seconds", "averageHR": "avg_hr_bpm", "maxHR": "max_hr_bpm",
                   "elevationGain": "elevation_gain_meters", "elevationLoss": "elevation_loss_meters"}


class SignInExpired(Exception):
    pass


class RateLimited(Exception):
    pass


class Offline(Exception):
    """Garmin could not be reached (no network, timeout, DNS, a server error at sign-in). Try again next run."""


SIGN_IN_HELP = ("ACTION NEEDED: the saved Garmin sign-in was rejected or is missing. Sign in again by hand with "
                "garmin_mcp's sign-in command (see its README; the tokens go to ~/.garminconnect, or $GARMINTOKENS). "
                "The next scheduled refresh notices the renewed sign-in and carries on by itself; to refresh at "
                "once, run: coach.py refresh FOLDER --signed-in. The scheduled job never signs in with a password.")

# The library's own message form ("API Error 503 - ...", "HTTP 429 ..."), at the start of the message only,
# so a number elsewhere in the text (an activity id, a URL) is never read as a status.
_STATUS_TEXT = re.compile(r"^\s*(?:API Error|HTTP(?: Error)?|Error)\s*:?\s*(\d{3})\b")
_NETWORK = (ConnectionError, TimeoutError, socket.timeout, socket.gaierror)
_NETWORK_NAMES = ("ConnectionError", "ConnectTimeout", "ReadTimeout", "Timeout", "NewConnectionError",
                  "MaxRetryError", "NameResolutionError", "ProtocolError", "SSLError")


def status_of(exc):
    """The HTTP status of an exception: its status_code or response.status_code, else the leading
    "API Error NNN" / "HTTP NNN" form the library uses. None when there is none."""
    for holder in (exc, getattr(exc, "response", None)):
        code = getattr(holder, "status_code", None)
        if isinstance(code, int):
            return code
    m = _STATUS_TEXT.match(str(exc))
    return int(m.group(1)) if m else None


def _network(exc):
    seen = 0
    while exc is not None and seen < 8:
        if isinstance(exc, _NETWORK) or type(exc).__name__ in _NETWORK_NAMES:
            return True
        exc, seen = exc.__cause__ or exc.__context__, seen + 1
    return False


def classify(exc):
    """'rate', 'auth', 'offline' or None (some other failure of one request).

    By exception type first (python-garminconnect's GarminConnectTooManyRequestsError and
    GarminConnectAuthenticationError, network errors anywhere in the cause chain), then the HTTP status.
    Message text is used only in the library's leading "API Error NNN" form."""
    name = type(exc).__name__
    if name == "GarminConnectTooManyRequestsError":
        return "rate"
    if name == "GarminConnectAuthenticationError":
        return "auth"
    code = status_of(exc)
    if code == 429:
        return "rate"
    if code == 401:
        return "auth"
    if code is None and _network(exc):
        return "offline"
    return None


def reachable(host=HOST, timeout=5):
    """Can Garmin's API host be reached at all? Only a TCP connection: nothing is sent."""
    try:
        socket.create_connection(host, timeout=timeout).close()
        return True
    except OSError:
        return False


def token_fingerprint(token_dir=None):
    """Names, sizes and modification times of the saved token files: enough to notice that the runner signed
    in again, without reading what is in them. None when there is no saved sign-in."""
    path = token_path(token_dir)
    if not os.path.exists(path):
        return None
    files = [path] if os.path.isfile(path) else [os.path.join(path, n) for n in sorted(os.listdir(path))]
    return ["%s:%d:%d" % (os.path.basename(f), os.stat(f).st_size, int(os.stat(f).st_mtime))
            for f in files if os.path.isfile(f)]


def token_path(token_dir=None):
    return os.path.expanduser(token_dir or os.environ.get("GARMINTOKENS") or "~/.garminconnect")


def connect(token_dir=None, library=None, is_reachable=None):
    """A signed-in garminconnect client from the saved tokens only. Import here so the rest stays stdlib.

    SignInExpired only when the sign-in is missing or Garmin rejected it while reachable. The library reports
    a failed token refresh as an authentication error even when the refresh failed for lack of a network, so
    a rejection is only believed if Garmin's host can be reached; otherwise it is Offline."""
    path = token_path(token_dir)
    if not os.path.exists(path):
        raise SignInExpired(SIGN_IN_HELP)
    if library is None:
        try:
            import garminconnect as library
        except ImportError:
            raise SystemExit("python-garminconnect is not installed. Run through uv: "
                             "uv run --no-project --with %s python3 tools/coach.py ..." % LIBRARY)
    client = library.Garmin(email=None, password=None, retry_attempts=1)   # no credentials: no password sign-in
    try:
        client.login(tokenstore=path)
    except Exception as e:
        kind = classify(e)
        if kind == "rate":
            raise RateLimited("Garmin answered 429 (too many requests) at sign-in")
        if kind == "auth" and (is_reachable or reachable)():
            raise SignInExpired(SIGN_IN_HELP)
        raise Offline("could not sign in to Garmin (%s); will try again on the next run" % type(e).__name__)
    return client


# -- mapping: garminconnect's raw responses -> the files Strider reads ---------------------------

def map_activity(a):
    out = dict((new, a.get(old)) for old, new in ACTIVITY_FIELDS.items())
    out["type"] = (a.get("activityType") or {}).get("typeKey")
    out["event_type"] = (a.get("eventType") or {}).get("typeKey")
    return dict((k, v) for k, v in out.items() if v is not None)


def map_splits(body):
    laps = []
    for lap in (body or {}).get("lapDTOs") or []:
        laps.append(dict((new, lap.get(old)) for old, new in LAP_FIELDS.items() if lap.get(old) is not None))
    return {"activity_id": (body or {}).get("activityId"), "lap_count": len(laps), "laps": laps}


def map_hrv_day(date, body):
    s = (body or {}).get("hrvSummary") or {}
    row = {"date": date}
    if s.get("lastNightAvg") is not None:
        row["last_night_avg_hrv_ms"] = round(s["lastNightAvg"], 1)
    if s.get("weeklyAvg") is not None:
        row["weekly_avg_hrv_ms"] = round(s["weeklyAvg"], 1)
    if s.get("status"):
        row["status"] = s["status"]
    return row if len(row) > 1 else None


def map_sleep_night(date, body):
    daily = (body or {}).get("dailySleepDTO") or {}
    score = ((daily.get("sleepScores") or {}).get("overall") or {}).get("value")
    return {"date": date, "sleep_score": score} if score is not None else None


def map_rhr_day(date, body):
    """get_rhr_day: allMetrics.metricsMap.WELLNESS_RESTING_HEART_RATE[].value (shape not yet seen live)."""
    rows = (((body or {}).get("allMetrics") or {}).get("metricsMap") or {}).get("WELLNESS_RESTING_HEART_RATE") or []
    vals = [r.get("value") for r in rows if isinstance(r, dict) and isinstance(r.get("value"), (int, float))]
    return {"date": date, "resting_hr_bpm": int(round(vals[0]))} if vals else None


def map_rhr_daily(rows):
    """get_rhr_daily(start, end): [{"calendarDate", "value"}], one request for the whole range (the library
    builds this list from the same wellness endpoint get_rhr_day reads; not yet seen live)."""
    out = {}
    for r in rows or []:
        if isinstance(r, dict) and r.get("calendarDate") and isinstance(r.get("value"), (int, float)):
            out[r["calendarDate"]] = {"date": r["calendarDate"], "resting_hr_bpm": int(round(r["value"]))}
    return out


def map_readiness(rows):
    out = []
    for r in rows if isinstance(rows, list) else ([rows] if isinstance(rows, dict) and rows else []):
        mins = r.get("recoveryTime")
        row = {"date": r.get("calendarDate"), "timestamp": r.get("timestampLocal"), "context": r.get("inputContext"),
               "score": r.get("score"), "level": r.get("level"),
               "recovery_time_hours": round(mins / 60.0, 1) if isinstance(mins, (int, float)) and mins >= 0 else None}
        out.append(dict((k, v) for k, v in row.items() if v is not None))
    return out


def recovery_from(readiness, date):
    """The recovery clock as of the latest readiness snapshot, or None. Garmin's own countdown, not an estimate."""
    rows = [r for r in readiness if r.get("recovery_time_hours") is not None]
    if not rows:
        return None
    last = max(rows, key=lambda r: r.get("timestamp") or "")
    hours = last["recovery_time_hours"]
    return {"remaining_hours": hours, "value_type": "snapshot", "as_of": last.get("timestamp"),
            "state": "recovered" if hours <= 0 else "recovering", "source": "training_readiness", "date": date}


def map_vo2(body):
    rows = {}
    for item in body if isinstance(body, list) else [body or {}]:
        g = (item or {}).get("generic") or {}
        v = g.get("vo2MaxPreciseValue", g.get("vo2MaxValue"))
        d = g.get("calendarDate") or (item or {}).get("calendarDate")
        if isinstance(v, (int, float)) and d:
            rows.setdefault(d, {"date": d, "vo2_max": round(v, 1)})
    return {"trend": [rows[d] for d in sorted(rows)]}


# -- the fetch ------------------------------------------------------------------------------

def is_run(activity):
    return "run" in (activity.get("type") or "")


def _read(path):
    if not os.path.exists(path):
        return None
    with open(path) as fh:
        return json.load(fh).get("result")


def _write(path, result, at, written=None, root=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump({"fetched_at": at, "result": result}, fh, indent=1)
        fh.write("\n")
    os.replace(tmp, path)
    if written is not None:
        written.append(os.path.relpath(path, root))


def _days(end, n):
    return [(end - dt.timedelta(days=k)).isoformat() for k in range(n - 1, -1, -1)]


def fetch(client, raw_dir, today, now_iso, pause=PAUSE_S, first_days=FIRST_RUN_DAYS, sleep=time.sleep, memory=None,
          is_reachable=None):
    """Update raw_dir in place (call it on a copy). Returns a report dict.

    Every file is written whole and at once, so whatever was written before a stop is usable: the caller
    keeps it. Raises SignInExpired, RateLimited or Offline, which stop everything (report["written"] then
    still lists what was saved). Any other failure of one source, or of one run's splits, is recorded in the
    report and that source's previous file is kept, with its older fetched_at, so the dashboard shows it as
    stale rather than wrong.

    memory (kept by the caller between refreshes): {"empty": {source: [dates]}, "split_failures": {id: n},
    "needs_splits": [ids]}. A run goes into needs_splits as soon as it is seen new or changed, before its
    splits are asked for, and leaves only after the caller has saved them (report["splits_fetched"]): so a
    429, a lost connection or a crash in between can't leave an edited run with its old laps. A date is remembered as empty only when Garmin answered with no data for it, never
    after an error, and the most recent OVERLAP_DAYS are always asked again because watches sync late.
    """
    memory = memory if memory is not None else {}
    report = {"calls": 0, "new_runs": [], "updated": [], "partial": {}, "kept_old": {}, "written": [],
              "removed": [], "splits_missing": [], "splits_fetched": [], "notes": []}
    written = report["written"]

    def call(name, fn, *args):
        if report["calls"]:
            sleep(pause)
        report["calls"] += 1
        try:
            return fn(*args)
        except Exception as e:
            kind = classify(e)
            if kind == "rate":
                raise RateLimited("Garmin answered 429 (too many requests) on %s" % name)
            if kind == "auth":
                # The same rule as connect(): the library turns a 401/403 into an authentication error, but also
                # "Not authenticated" and a failed DI token renewal, and a renewal that failed for lack of network
                # is swallowed and surfaces as the next request's error. Believe a rejection only when Garmin
                # can be reached.
                if (is_reachable or reachable)():
                    raise SignInExpired(SIGN_IN_HELP)
                raise Offline("could not reach Garmin on %s (%s); will try again on the next run" % (name, type(e).__name__))
            if kind == "offline":
                raise Offline("lost the connection to Garmin on %s (%s)" % (name, type(e).__name__))
            raise

    def source(name, work):
        try:
            problem = work()
            if problem:
                report["partial"][name] = problem
            report["updated"].append(name)
        except (SignInExpired, RateLimited, Offline):
            raise
        except Exception as e:
            report["kept_old"][name] = type(e).__name__     # the class only: a message could quote a request

    # activities: from the newest one already saved, less the overlap, or first_days back
    def activities():
        path = os.path.join(raw_dir, "activities.json")
        # snapshot.load_raw reads every activities*.json, so read them all, and remove an extra file only once
        # its runs are in activities.json; a file that can't be read is left where it is.
        old, extras = [], []
        for name in sorted(os.listdir(raw_dir)):
            if not (name.startswith("activities") and name.endswith(".json")):
                continue
            try:
                body = _read(os.path.join(raw_dir, name))
                rows = body.get("activities") if isinstance(body, dict) else body
                if rows is not None and not isinstance(rows, list):
                    raise ValueError("no activity list")
            except Exception:
                if name != "activities.json":
                    report["notes"].append("left %s alone: it could not be read" % name)
                    continue
                raise
            if name == "activities.json":
                old = list(rows or []) + old       # activities.json wins over an older extra file
            else:
                old = old + list(rows or [])
                extras.append(name)
        seen = set()
        old = [a for a in old if not (a.get("id") in seen or seen.add(a.get("id")))]
        newest = max([a.get("start_time", "")[:10] for a in old] or [""])
        start = (dt.date.fromisoformat(newest) - dt.timedelta(days=OVERLAP_DAYS)) if newest else today - dt.timedelta(days=first_days)
        got = [map_activity(a) for a in call("activities", client.get_activities_by_date, start.isoformat(), today.isoformat()) or []]
        by_id = dict((a["id"], a) for a in old)
        changed = []
        for a in got:
            prev = by_id.get(a["id"])
            if is_run(a) and prev is not None and (prev.get("distance_meters"), prev.get("duration_seconds")) != \
                    (a.get("distance_meters"), a.get("duration_seconds")):
                changed.append(a["id"])
            elif is_run(a) and prev is None:
                changed.append(a["id"])
            by_id[a["id"]] = a
        merged = sorted(by_id.values(), key=lambda a: a.get("start_time", ""))
        _write(path, {"count": len(merged), "activities": merged}, now_iso, written, raw_dir)
        for name in extras:
            os.remove(os.path.join(raw_dir, name))      # its runs are in activities.json now
            report["removed"].append(name)
        report["new_runs"] = changed

        # splits: new or changed runs, then any run of any age still missing them (newest first, a few per
        # refresh, at most SPLIT_ATTEMPTS tries each), each run on its own so one failure never costs the others.
        # Typed splits are optional (not every run has them) and come with the splits, never retried alone.
        fails = memory.setdefault("split_failures", {})
        needs = memory.setdefault("needs_splits", [])
        for aid in changed:
            fails.pop(str(aid), None)                   # a new or edited run starts with a clean count
            if str(aid) not in needs:
                needs.append(str(aid))

        def missing(a):
            return str(a["id"]) in needs or not os.path.exists(os.path.join(raw_dir, "splits", "%s.json" % a["id"]))
        runs = sorted((a for a in merged if is_run(a)), key=lambda a: a.get("start_time", ""), reverse=True)
        retry = [a["id"] for a in runs if a["id"] not in changed and missing(a) and fails.get(str(a["id"]), 0) < SPLIT_ATTEMPTS]
        for aid in [a["id"] for a in runs if a["id"] in changed] + retry[:SPLIT_RUNS_PER_REFRESH]:
            key = str(aid)
            try:
                splits = call("splits", client.get_activity_splits, aid)
                if not splits:
                    raise ValueError("no splits in the answer")
                _write(os.path.join(raw_dir, "splits", key + ".json"), map_splits(splits), now_iso, written, raw_dir)
                fails.pop(key, None)
                report["splits_fetched"].append(key)    # the caller drops it from needs_splits once saved
            except (SignInExpired, RateLimited, Offline):
                raise
            except Exception:
                fails[key] = fails.get(key, 0) + 1
                continue
            try:
                typed = call("typed_splits", client.get_activity_typed_splits, aid)
                if typed:
                    _write(os.path.join(raw_dir, "typed_splits", key + ".json"), typed, now_iso, written, raw_dir)
            except (SignInExpired, RateLimited, Offline):
                raise
            except Exception:
                pass                                      # optional: the splits are what judging needs
        done = set(report["splits_fetched"])
        still = [a for a in runs if str(a["id"]) not in done and missing(a)]
        left = [a["id"] for a in still if fails.get(str(a["id"]), 0) < SPLIT_ATTEMPTS]
        gave_up = [a["id"] for a in still if fails.get(str(a["id"]), 0) >= SPLIT_ATTEMPTS]
        report["splits_missing"] = left + gave_up
        if gave_up:     # settled: mentioned in the log, not a failure of this refresh
            report["notes"].append("no splits for %d run(s) after %d tries; not asked again unless the run changes"
                                   % (len(gave_up), SPLIT_ATTEMPTS))
        if left:
            return "splits still missing for %d run(s), asked again on later refreshes" % len(left)

    def daily(name, key, n, method, mapper, wrap):
        path = os.path.join(raw_dir, name + ".json")
        have = dict((r["date"], r) for r in (_read(path) or {}).get(key) or [])
        days = _days(today, n)
        recent = set(days[-OVERLAP_DAYS:])
        empty = set(memory.setdefault("empty", {}).get(name, []))
        asked = errors = 0
        for d in days:
            if d not in recent and (d in have or d in empty):
                continue
            asked += 1
            try:
                row = mapper(d, call(name, getattr(client, method), d))
            except (SignInExpired, RateLimited, Offline):
                _write(path, wrap([have[x] for x in days if x in have]), now_iso, written, raw_dir)
                memory["empty"][name] = sorted(x for x in empty if x in days)
                raise
            except Exception:
                errors += 1                               # an error is never remembered as an empty night
                continue
            if row:
                have[d] = row
                empty.discard(d)
            else:
                empty.add(d)
        memory["empty"][name] = sorted(x for x in empty if x in days)
        if errors and errors == asked:
            raise RuntimeError("every request failed")
        _write(path, wrap([have[d] for d in days if d in have]), now_iso, written, raw_dir)
        if errors:
            return "%d day(s) could not be read; asked again next time" % errors

    def rhr():
        path = os.path.join(raw_dir, "rhr.json")
        have = dict((r["date"], r) for r in (_read(path) or {}).get("days") or [])
        days = _days(today, RHR_DAYS)
        have.update(map_rhr_daily(call("rhr", client.get_rhr_daily, days[0], days[-1])))
        _write(path, {"days": [have[d] for d in days if d in have]}, now_iso, written, raw_dir)

    def readiness():
        rows = map_readiness(call("readiness", client.get_training_readiness, today.isoformat()))
        _write(os.path.join(raw_dir, "readiness.json"), rows, now_iso, written, raw_dir)
        rec = recovery_from(rows, today.isoformat())
        if rec:
            _write(os.path.join(raw_dir, "recovery_time.json"), rec, now_iso, written, raw_dir)
        else:       # normal before the watch syncs in the morning: a note, not a partial refresh
            report["notes"].append("no recovery time in today's readiness yet; the previous one is kept")

    def vo2():
        start = (today - dt.timedelta(days=VO2_DAYS - 1)).isoformat()
        _write(os.path.join(raw_dir, "vo2max_trend.json"),
               map_vo2(call("vo2max", client.get_max_metrics_range, start, today.isoformat())), now_iso, written, raw_dir)

    try:
        source("activities", activities)
        source("hrv_trend", lambda: daily("hrv_trend", "trend", HRV_DAYS, "get_hrv_data", map_hrv_day, lambda r: {"trend": r}))
        source("sleep", lambda: daily("sleep", "nights", SLEEP_DAYS, "get_sleep_data", map_sleep_night, lambda r: {"nights": r}))
        source("rhr", rhr)
        source("readiness", readiness)
        source("vo2max_trend", vo2)
    except (SignInExpired, RateLimited, Offline) as stop:
        stop.report = report            # what was saved before the stop, so the caller can keep it
        raise
    return report
