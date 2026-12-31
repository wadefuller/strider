"""Fetch Garmin data without Claude, into the same data/raw/ layout the MCP route writes.

The MCP route: Claude calls garmin_mcp's tools and saves each result under data/raw/ (reference/garmin.md).
This route: a scheduled job calls python-garminconnect (the library garmin_mcp is built on) directly and
writes the same files with the same field names, so `coach.py sync` cannot tell them apart. The mapping
below was written against garminconnect 0.3.22's raw responses and the shapes Strider already reads; the
test suite checks that both routes give the same snapshot.

Rules this module keeps:
- Read only. It calls only get_* methods.
- Saved sign-in only. It never asks for, reads, prints or logs a password or token. If the saved sign-in
  has expired it stops with SignInExpired; signing in again is a step the runner does by hand.
- Gentle. Incremental by date with a small overlap for late edits, splits only for new or changed runs,
  a pause between calls, and on HTTP 429 it stops at once (RateLimited) instead of retrying.

The client is any object with the garminconnect methods used here, so the tests pass a fake one.
"""

import datetime as dt
import json
import os
import time

LIBRARY = "garminconnect==0.3.22"     # the version garmin_mcp 0.1.0 pins
HRV_DAYS, SLEEP_DAYS, RHR_DAYS, VO2_DAYS = 28, 7, 7, 90
FIRST_RUN_DAYS = 42                    # activity history on the first run
OVERLAP_DAYS = 2                       # re-read the last two days for late edits and late syncs
PAUSE_S = 2.0                          # between calls (HEURISTIC: gentle, not a documented limit)
BACKOFF_HOURS = 12                     # after a 429, no call at all for this long (HEURISTIC)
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


SIGN_IN_HELP = ("The saved Garmin sign-in has expired or is missing. Sign in again by hand with garmin_mcp's "
                "sign-in command (see its README; the tokens go to ~/.garminconnect, or $GARMINTOKENS), then "
                "run the refresh again. The scheduled job never signs in with a password.")


def classify(exc):
    """'auth', 'rate' or None, from the library's exception class or the HTTP status in its message."""
    name, text = type(exc).__name__, str(exc)
    if name == "GarminConnectTooManyRequestsError" or "429" in text or "Too Many Requests" in text:
        return "rate"
    if name == "GarminConnectAuthenticationError" or " 401" in text or "Unauthorized" in text:
        return "auth"
    return None


def connect(token_dir=None):
    """A signed-in garminconnect client from the saved tokens only. Import here so the rest stays stdlib."""
    path = os.path.expanduser(token_dir or os.environ.get("GARMINTOKENS") or "~/.garminconnect")
    if not os.path.exists(path):
        raise SignInExpired(SIGN_IN_HELP)
    try:
        from garminconnect import Garmin
    except ImportError:
        raise SystemExit("python-garminconnect is not installed. Run through uv: "
                         "uv run --no-project --with %s python3 tools/coach.py ..." % LIBRARY)
    client = Garmin(email=None, password=None, retry_attempts=1)    # no credentials: a password sign-in is impossible
    try:
        client.login(tokenstore=path)
    except Exception as e:
        if classify(e) == "rate":
            raise RateLimited(str(e).split("\n")[0][:200])
        raise SignInExpired(SIGN_IN_HELP)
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


def _write(path, result, at):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump({"fetched_at": at, "result": result}, fh, indent=1)
        fh.write("\n")
    os.replace(tmp, path)


def _days(end, n):
    return [(end - dt.timedelta(days=k)).isoformat() for k in range(n - 1, -1, -1)]


def fetch(client, raw_dir, today, now_iso, pause=PAUSE_S, first_days=FIRST_RUN_DAYS, sleep=time.sleep):
    """Update raw_dir in place (call it on a copy). Returns a report dict.

    Raises SignInExpired or RateLimited, which stop everything. Any other failure of one source is
    recorded in the report and that source's previous file is kept, with its older fetched_at, so the
    dashboard shows it as stale rather than wrong.
    """
    report = {"calls": 0, "new_runs": [], "updated": [], "kept_old": {}}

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
                raise SignInExpired(SIGN_IN_HELP)
            raise

    def source(name, work):
        try:
            work()
            report["updated"].append(name)
        except (SignInExpired, RateLimited):
            raise
        except Exception as e:
            report["kept_old"][name] = type(e).__name__     # the class only: a message could quote a request

    # activities: from the newest one already saved, less the overlap, or first_days back
    def activities():
        path = os.path.join(raw_dir, "activities.json")
        old = (_read(path) or {}).get("activities") or []
        newest = max([a.get("start_time", "")[:10] for a in old] or [""])
        start = (dt.date.fromisoformat(newest) - dt.timedelta(days=OVERLAP_DAYS)) if newest else today - dt.timedelta(days=first_days)
        got = [map_activity(a) for a in call("activities", client.get_activities_by_date, start.isoformat(), today.isoformat()) or []]
        by_id = dict((a["id"], a) for a in old)
        changed = []
        for a in got:
            prev = by_id.get(a["id"])
            if is_run(a) and (prev is None or (prev.get("distance_meters"), prev.get("duration_seconds")) !=
                              (a.get("distance_meters"), a.get("duration_seconds")) or
                              not os.path.exists(os.path.join(raw_dir, "splits", "%s.json" % a["id"]))):
                changed.append(a["id"])
            by_id[a["id"]] = a
        merged = sorted(by_id.values(), key=lambda a: a.get("start_time", ""))
        _write(path, {"count": len(merged), "activities": merged}, now_iso)
        for name in os.listdir(raw_dir):
            if name.startswith("activities") and name != "activities.json" and name.endswith(".json"):
                os.remove(os.path.join(raw_dir, name))      # merged into activities.json
        for aid in changed:
            splits = call("splits", client.get_activity_splits, aid)
            if splits:
                _write(os.path.join(raw_dir, "splits", "%s.json" % aid), map_splits(splits), now_iso)
            typed = call("typed_splits", client.get_activity_typed_splits, aid)
            if typed:
                _write(os.path.join(raw_dir, "typed_splits", "%s.json" % aid), typed, now_iso)
        report["new_runs"] = changed

    def daily(name, key, n, method, mapper, wrap):
        path = os.path.join(raw_dir, name + ".json")
        have = dict((r["date"], r) for r in (_read(path) or {}).get(key) or [])
        days = _days(today, n)
        recent = set(days[-OVERLAP_DAYS:])
        for d in days:
            if d in have and d not in recent:
                continue
            row = mapper(d, call(name, getattr(client, method), d))
            if row:
                have[d] = row
        _write(path, wrap([have[d] for d in days if d in have]), now_iso)

    def readiness():
        rows = map_readiness(call("readiness", client.get_training_readiness, today.isoformat()))
        _write(os.path.join(raw_dir, "readiness.json"), rows, now_iso)
        rec = recovery_from(rows, today.isoformat())
        if rec:
            _write(os.path.join(raw_dir, "recovery_time.json"), rec, now_iso)
        else:
            report["kept_old"]["recovery_time"] = "no recovery time in today's readiness"

    def vo2():
        start = (today - dt.timedelta(days=VO2_DAYS - 1)).isoformat()
        _write(os.path.join(raw_dir, "vo2max_trend.json"),
               map_vo2(call("vo2max", client.get_max_metrics_range, start, today.isoformat())), now_iso)

    source("activities", activities)
    source("hrv_trend", lambda: daily("hrv_trend", "trend", HRV_DAYS, "get_hrv_data", map_hrv_day, lambda r: {"trend": r}))
    source("sleep", lambda: daily("sleep", "nights", SLEEP_DAYS, "get_sleep_data", map_sleep_night, lambda r: {"nights": r}))
    source("rhr", lambda: daily("rhr", "days", RHR_DAYS, "get_rhr_day", map_rhr_day, lambda r: {"days": r}))
    source("readiness", readiness)
    source("vo2max_trend", vo2)
    return report
