"""A fake python-garminconnect client for tests, serving synthetic responses in Garmin's raw shapes.

It is built from a synthetic example's MCP-route files (examples/<name>/raw) by turning each one back into
the raw shape garminconnect returns (the field names garmin_mcp and Strider map from). So a fetch through
this client should give the same data/raw/ files, and the same snapshot, as the MCP route did.
"""
import json
import os


class TooMany(Exception):
    """Stands in for garminconnect's GarminConnectTooManyRequestsError."""


TooMany.__name__ = "GarminConnectTooManyRequestsError"


class AuthGone(Exception):
    pass


AuthGone.__name__ = "GarminConnectAuthenticationError"


def _result(path):
    with open(path) as fh:
        return json.load(fh)["result"]


class FakeGarmin:
    def __init__(self, raw_dir, fail=None, rate_limit_after=None, auth_fails=False):
        self.raw_dir = raw_dir
        self.calls = []
        self.fail = fail or {}                 # method name -> exception to raise
        self.rate_limit_after = rate_limit_after
        self.auth_fails = auth_fails
        self.acts = _result(os.path.join(raw_dir, "activities.json"))["activities"]

    def _hit(self, name):
        self.calls.append(name)
        if self.auth_fails:
            raise AuthGone("API Error 401 Unauthorized")
        if self.rate_limit_after is not None and len(self.calls) > self.rate_limit_after:
            raise TooMany("Too Many Requests")
        if name in self.fail:
            raise self.fail[name]

    # -- the methods garmin_fetch calls ------------------------------------------------
    def get_activities_by_date(self, start, end):
        self._hit("get_activities_by_date")
        out = []
        for a in self.acts:
            if start <= a["start_time"][:10] <= end:
                out.append({"activityId": a["id"], "activityName": a["name"], "activityType": {"typeKey": a["type"]},
                            "eventType": {"typeKey": a["event_type"]}, "startTimeLocal": a["start_time"],
                            "distance": a["distance_meters"], "duration": a["duration_seconds"],
                            "averageHR": a.get("avg_hr_bpm"), "maxHR": a.get("max_hr_bpm"),
                            "elevationGain": a.get("elevation_gain_meters"), "elevationLoss": a.get("elevation_loss_meters"),
                            "calories": 500, "steps": 9000, "ownerDisplayName": "example-only"})
        return out

    def get_activity_splits(self, aid):
        self._hit("get_activity_splits")
        laps = _result(os.path.join(self.raw_dir, "splits", "%s.json" % aid))["laps"]
        back = {"lap_number": "lapIndex", "start_time_gmt": "startTimeGMT", "distance_meters": "distance",
                "duration_seconds": "duration", "avg_hr_bpm": "averageHR", "max_hr_bpm": "maxHR",
                "avg_cadence": "averageRunCadence", "avg_power_watts": "averagePower", "intensity_type": "intensityType",
                "elevation_gain_meters": "elevationGain", "elevation_loss_meters": "elevationLoss"}
        return {"activityId": aid, "lapDTOs": [dict([(back[k], v) for k, v in lap.items()] + [("calories", 60)]) for lap in laps]}

    def get_activity_typed_splits(self, aid):
        self._hit("get_activity_typed_splits")
        path = os.path.join(self.raw_dir, "typed_splits", "%s.json" % aid)
        return _result(path) if os.path.exists(path) else None

    def _rows(self, name, key):
        return dict((r["date"], r) for r in _result(os.path.join(self.raw_dir, name + ".json"))[key])

    def get_hrv_data(self, d):
        self._hit("get_hrv_data")
        r = self._rows("hrv_trend", "trend").get(d)
        if not r:
            return None
        return {"hrvSummary": {"calendarDate": d, "lastNightAvg": r.get("last_night_avg_hrv_ms"),
                               "weeklyAvg": r.get("weekly_avg_hrv_ms"), "status": r.get("status")}}

    def get_sleep_data(self, d):
        self._hit("get_sleep_data")
        r = self._rows("sleep", "nights").get(d)
        return {"dailySleepDTO": {"calendarDate": d, "sleepScores": {"overall": {"value": r["sleep_score"]}} if r else None}}

    def get_rhr_day(self, d):
        self._hit("get_rhr_day")
        r = self._rows("rhr", "days").get(d)
        rows = [{"value": float(r["resting_hr_bpm"]), "calendarDate": d}] if r else []
        return {"allMetrics": {"metricsMap": {"WELLNESS_RESTING_HEART_RATE": rows}}}

    def get_rhr_daily(self, start, end):
        self._hit("get_rhr_daily")
        return [{"calendarDate": d, "value": float(r["resting_hr_bpm"])}
                for d, r in sorted(self._rows("rhr", "days").items()) if start <= d <= end]

    def get_training_readiness(self, d):
        self._hit("get_training_readiness")
        out = []
        for r in _result(os.path.join(self.raw_dir, "readiness.json")):
            out.append({"calendarDate": r["date"], "timestampLocal": r["timestamp"], "inputContext": r["context"],
                        "score": r["score"], "level": r["level"], "recoveryTime": int(r["recovery_time_hours"] * 60)})
        return out

    def get_max_metrics_range(self, start, end):
        self._hit("get_max_metrics_range")
        rows = _result(os.path.join(self.raw_dir, "vo2max_trend.json"))["trend"]
        return [{"generic": {"calendarDate": r["date"], "vo2MaxPreciseValue": r["vo2_max"], "vo2MaxValue": round(r["vo2_max"] * 2) / 2}}
                for r in rows if start <= r["date"] <= end]
