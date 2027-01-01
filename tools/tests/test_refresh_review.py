"""Regression tests for the review of the unattended refresh (one or more per finding, numbered as in the
review). All offline: a fake Garmin client, a fake garminconnect module, local bare git repositories and
synthetic data only."""
import datetime as dt
import json
import os
import plistlib
import shutil
import subprocess
import sys
import types

import pytest

from fake_garmin import AuthGone, FakeGarmin, TooMany
from strider import garmin_fetch as GF, publish as PUB, refresh as R, schedule as SCH
from test_refresh import DASH, EX, NOW, folder, git, local_as

RAW = os.path.join(EX, "raw")
HERE = os.path.dirname(os.path.abspath(__file__))
COACH = os.path.join(HERE, "..", "coach.py")
LATER = NOW + dt.timedelta(hours=6)


def go(f, client, now=NOW, **kw):
    logs = []
    factory = client if callable(client) and not isinstance(client, FakeGarmin) else (lambda: client)
    code = R.run(f, factory, now, DASH, pause=0, log=logs.append, **kw)
    return code, logs


def sub(tmp_path, name, with_raw=False):
    d = tmp_path / name
    d.mkdir()
    return folder(d, with_raw)


def failing_splits(client, bad):
    """The client answers splits for every run but `bad`."""
    real = client.get_activity_splits

    def splits(aid):
        if aid == bad:
            client.calls.append("get_activity_splits")
            raise ValueError("bad answer")
        return real(aid)
    client.get_activity_splits = splits
    return client


def raw(f, *parts):
    return os.path.join(f, "data", "raw", *parts)


def activities(f):
    return json.load(open(raw(f, "activities.json")))["result"]["activities"]


def fake_library(login_error):
    class Garmin:
        def __init__(self, **kw):
            assert kw.get("email") is None and kw.get("password") is None
        def login(self, tokenstore=None):
            raise login_error
    return types.SimpleNamespace(Garmin=Garmin)


class NetDown(Exception):
    """Stands in for requests' ConnectionError (not a subclass of the builtin one)."""


NetDown.__name__ = "ConnectionError"


# -- 1. offline at wake is not an expired sign-in -----------------------------------------------

@pytest.mark.parametrize("error", [ConnectionError("Failed to resolve host"), TimeoutError("timed out"), NetDown("x"),
                                   RuntimeError("API Error 503 - Service Unavailable")])
def test_1_network_and_server_errors_at_sign_in_are_offline(tmp_path, error):
    (tmp_path / "tokens").mkdir()
    with pytest.raises(GF.Offline):
        GF.connect(str(tmp_path / "tokens"), library=fake_library(error), is_reachable=lambda: True)


def test_1_a_rejection_counts_only_when_garmin_is_reachable(tmp_path):
    (tmp_path / "tokens").mkdir()
    lib = fake_library(AuthGone("Username and password are required"))   # what a failed token refresh raises
    with pytest.raises(GF.Offline):
        GF.connect(str(tmp_path / "tokens"), library=lib, is_reachable=lambda: False)
    with pytest.raises(GF.SignInExpired):
        GF.connect(str(tmp_path / "tokens"), library=lib, is_reachable=lambda: True)


def test_1_offline_run_does_not_lock_out_the_next_one(tmp_path):
    f = folder(tmp_path, with_raw=True)

    def offline():
        raise GF.Offline("could not sign in to Garmin (ConnectionError); will try again on the next run")
    code, logs = go(f, offline)
    assert code == R.EXIT["failed"] and "sign_in_expired" not in R.load_state(f)
    ok = FakeGarmin(RAW)
    assert go(f, ok, LATER)[0] == R.EXIT["ok"] and ok.calls


def test_1_network_error_mid_fetch_stops_and_keeps_what_was_saved(tmp_path):
    f = folder(tmp_path)
    c = FakeGarmin(RAW, fail={"get_hrv_data": ConnectionError("reset by peer")})
    code, logs = go(f, c)
    assert code == R.EXIT["failed"] and "sign_in_expired" not in R.load_state(f)
    assert len(activities(f)) == 19 and len(os.listdir(raw(f, "splits"))) == 19
    assert "get_sleep_data" not in c.calls                     # stopped: no point asking an unreachable host


# -- 2. one run's splits failing costs only that run -----------------------------------------------

def test_2_one_bad_run_keeps_the_others_and_is_retried(tmp_path):
    f = folder(tmp_path)
    c = FakeGarmin(RAW)
    failing_splits(c, c.acts[0]["id"])
    code, logs = go(f, c)
    assert code == R.EXIT["partial"]
    assert len(activities(f)) == 19 and len(os.listdir(raw(f, "splits"))) == 18
    assert not any("kept the previous activities" in x for x in logs)
    assert any("splits still missing for 1 run" in x for x in logs)
    again = FakeGarmin(RAW)
    assert go(f, again, LATER)[0] == R.EXIT["ok"]
    assert len(os.listdir(raw(f, "splits"))) == 19 and again.calls.count("get_activity_splits") == 1


def test_2_older_runs_missing_splits_are_recovered_within_a_limit(tmp_path):
    f = folder(tmp_path, with_raw=True)
    gone = sorted(os.listdir(raw(f, "splits")))[:12]            # twelve older runs lost their splits
    for name in gone:
        os.remove(raw(f, "splits", name))
    first = FakeGarmin(RAW)
    assert go(f, first)[0] == R.EXIT["partial"]
    assert first.calls.count("get_activity_splits") == GF.SPLIT_RUNS_PER_REFRESH
    second = FakeGarmin(RAW)
    assert go(f, second, LATER)[0] == R.EXIT["ok"] and len(os.listdir(raw(f, "splits"))) == 19


def test_2_a_run_that_always_fails_is_given_up_after_a_few_tries(tmp_path):
    f = folder(tmp_path)
    bad = FakeGarmin(RAW).acts[-1]["id"]
    counts = []
    for k in range(GF.SPLIT_ATTEMPTS + 2):
        c = failing_splits(FakeGarmin(RAW), bad)
        go(f, c, NOW + dt.timedelta(hours=6 * k))
        counts.append(c.calls.count("get_activity_splits"))
    assert counts[-1] == 0 and any("no splits for 1 run(s) after" in x for x in go(f, FakeGarmin(RAW), NOW + dt.timedelta(days=3))[1])


# -- 3. total failure is a failure; partial is partial ------------------------------------------------

def test_3_every_source_failing_is_reported_as_failure(tmp_path):
    f = folder(tmp_path, with_raw=True)
    fail = dict((k, ValueError("no")) for k in dir(FakeGarmin) if k.startswith("get_"))
    code, logs = go(f, FakeGarmin(RAW, fail=fail))
    assert code == R.EXIT["failed"] and any(x.startswith("FAILED: every source failed") for x in logs)
    assert not any(x.startswith("fetched:") for x in logs) and "last_success" not in R.load_state(f)


def test_3_partial_is_reported_as_partial_and_success_does_not_move(tmp_path):
    f = folder(tmp_path, with_raw=True)
    assert go(f, FakeGarmin(RAW))[0] == R.EXIT["ok"]
    first = R.load_state(f)["last_success"]
    code, logs = go(f, FakeGarmin(RAW, fail={"get_max_metrics_range": ValueError()}), LATER)
    state = R.load_state(f)
    assert code == R.EXIT["partial"] and any(x.startswith("PARTIAL:") for x in logs)
    assert state["last_success"] == first and state["last_partial"] == LATER.isoformat(timespec="seconds")


# -- 4. files saved by Claude during a refresh survive --------------------------------------------------

def test_4_other_writers_files_are_kept_and_same_file_changes_are_merged(tmp_path):
    f = folder(tmp_path, with_raw=True)
    c = FakeGarmin(RAW)
    real = c.get_hrv_data
    extra = {"id": 555, "name": "synthetic walk saved by Claude", "type": "walking", "start_time": "2027-04-22 18:00:00"}

    def meanwhile(d):
        if not os.path.exists(raw(f, "notes-from-claude.json")):
            json.dump({"fetched_at": "2027-04-23T07:20:00", "result": {}}, open(raw(f, "notes-from-claude.json"), "w"))
            body = json.load(open(raw(f, "activities.json")))
            body["fetched_at"] = "2027-04-23T07:20:00"
            body["result"]["activities"].append(extra)
            json.dump(body, open(raw(f, "activities.json"), "w"))
        return real(d)
    c.get_hrv_data = meanwhile
    code, logs = go(f, c)
    assert code == R.EXIT["ok"] and os.path.exists(raw(f, "notes-from-claude.json"))
    ids = [a["id"] for a in activities(f)]
    assert 555 in ids and len(ids) == 20 and any("merged activities.json" in x for x in logs)


def test_4_merge_prefers_the_newer_fetch_row_by_row():
    ours = {"fetched_at": "2027-04-23T08:00:00", "result": {"nights": [{"date": "d1", "sleep_score": 80}]}}
    theirs = {"fetched_at": "2027-04-23T07:00:00", "result": {"nights": [{"date": "d1", "sleep_score": 10},
                                                                          {"date": "d0", "sleep_score": 70}]}}
    out = R.merge("sleep.json", ours, theirs)
    assert out["result"]["nights"] == [{"date": "d0", "sleep_score": 70}, {"date": "d1", "sleep_score": 80}]
    assert R.merge("readiness.json", ours, theirs) is ours


# -- 5. an interrupted refresh never costs the last good data ---------------------------------------------

def test_5_the_old_copy_from_an_interrupted_swap_is_restored_first(tmp_path):
    f = folder(tmp_path, with_raw=True)
    n = len(activities(f))
    os.rename(raw(f), raw(f) + ".old")                           # stopped between the two renames
    code, logs = go(f, FakeGarmin(RAW, fail={"get_activities_by_date": ValueError()}))
    assert any("restored raw" in x for x in logs) and len(activities(f)) == n
    assert not os.path.exists(raw(f) + ".old")


class Crash(Exception):
    pass


def test_5_interruption_at_every_step_of_the_commit(tmp_path):
    steps = []
    go(sub(tmp_path, "probe", True), FakeGarmin(RAW), LATER, hook=steps.append)
    assert any(s.startswith("raw:") for s in steps) and any(s.startswith("dashboard:") for s in steps)
    for k, step in enumerate(steps):
        f = sub(tmp_path, "k%d" % k, True)
        before = set(a["id"] for a in activities(f))

        def hook(what, k=k, seen=[]):
            seen.append(what)
            if len(seen) == k + 1:
                raise Crash(what)
        with pytest.raises(Crash):
            go(f, FakeGarmin(RAW), LATER, hook=hook)
        for root, _, files in os.walk(raw(f)):                   # every live file is whole, old or new
            for name in files:
                if name.endswith(".json"):
                    json.load(open(os.path.join(root, name)))
        assert before <= set(a["id"] for a in activities(f)), step
        code, _ = go(f, FakeGarmin(RAW), LATER + dt.timedelta(hours=1))
        assert code == R.EXIT["ok"], step
        left = [p for p in os.listdir(os.path.join(f, "data")) + os.listdir(f) if p.endswith((".new", ".old"))]
        assert left == [] and os.path.exists(os.path.join(f, "dashboard", "snapshot.json")), step
        assert not any(n.endswith(R.TMP) for _, _, fs in os.walk(raw(f)) for n in fs), step


# -- 6. publish checks where git actually pushes ---------------------------------------------------------

@pytest.fixture
def pub(tmp_path):
    f = folder(tmp_path)
    go(f, FakeGarmin(RAW))
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(f, "init", "-q")
    git(f, "config", "user.email", "example" + "@" + "example.invalid")
    git(f, "config", "user.name", "Example")
    git(f, "remote", "add", "origin", "https://github.com/example/training.git")
    return f, bare


def pushed(bare):
    r = subprocess.run(["git", "-C", str(bare), "rev-parse", "--verify", "-q", "HEAD"], capture_output=True, text=True)
    return r.returncode == 0


def test_6_a_pushurl_elsewhere_is_refused(pub):
    f, bare = pub
    git(f, "remote", "set-url", "--push", "origin", str(bare))    # the fetch URL is GitHub; pushes go elsewhere
    asked = []
    with pytest.raises(PUB.Refused, match="not a GitHub repository"):
        PUB.publish(f, visibility=lambda r: asked.append(r) or "PRIVATE")
    assert asked == [] and not pushed(bare)


def test_6_push_insteadof_is_resolved_before_checking(pub):
    f, bare = pub
    git(f, "config", "url.%s.pushInsteadOf" % bare, "https://github.com/example/training.git")
    with pytest.raises(PUB.Refused, match="not a GitHub repository"):
        PUB.publish(f, visibility=lambda r: "PRIVATE")
    assert not pushed(bare)


def test_6_every_push_url_is_checked(pub):
    f, bare = pub
    git(f, "remote", "set-url", "--push", "origin", str(bare))
    git(f, "remote", "set-url", "--add", "--push", "origin", "https://github.com/example/public-mirror.git")
    asked = []
    seen = lambda r: asked.append(r) or ("PUBLIC" if r == "example/public-mirror" else "PRIVATE")
    with pytest.raises(PUB.Refused, match="public-mirror is public"):
        PUB.publish(f, visibility=seen, repo_of=local_as(bare))
    assert asked == ["example/training", "example/public-mirror"] and not pushed(bare)


# -- 7. history that would be pushed is checked -------------------------------------------------------------

def test_7_a_forbidden_file_anywhere_in_outgoing_history_is_refused(pub):
    f, bare = pub
    git(f, "remote", "set-url", "--push", "origin", str(bare))
    open(os.path.join(f, "strength-health.json"), "w").write('{"synthetic": 1}')
    git(f, "add", "-f", "strength-health.json")
    git(f, "commit", "-qm", "synthetic: added by mistake")
    git(f, "rm", "-q", "--cached", "strength-health.json")
    git(f, "commit", "-qm", "synthetic: removed again")
    with pytest.raises(PUB.Refused, match="strength-health.json.*never rewrites your history"):
        PUB.publish(f, visibility=lambda r: "PRIVATE", repo_of=local_as(bare))
    assert not pushed(bare)
    assert "strength-health.json" in git(f, "log", "--all", "--name-only", "--format=")   # history left as it was


# -- 9. a failed push is retried --------------------------------------------------------------------------------

def test_9_a_failed_push_is_retried_on_the_next_unchanged_run(pub, tmp_path):
    f, bare = pub
    later = tmp_path / "later.git"
    git(f, "remote", "set-url", "--push", "origin", str(later))   # not created yet: the push fails
    repo_of = lambda url: "example/training" if url == str(later) else None
    with pytest.raises(PUB.Refused, match="push failed"):
        PUB.publish(f, visibility=lambda r: "PRIVATE", repo_of=repo_of)
    subprocess.run(["git", "init", "-q", "--bare", str(later)], check=True)
    out = PUB.publish(f, visibility=lambda r: "PRIVATE", repo_of=repo_of)
    assert out.startswith("pushed") and pushed(later)
    assert PUB.publish(f, visibility=lambda r: "PRIVATE", repo_of=repo_of) == "nothing changed since the last publish"


# -- 8 and 13. the launchd job finds its tools and the token folder ------------------------------------------

def fake_tools(tmp_path, names=("uv", "git", "gh")):
    bindir = tmp_path / "homebrew" / "bin"
    bindir.mkdir(parents=True)
    for n in names:
        p = bindir / n
        p.write_text("#!/bin/sh\n")
        p.chmod(0o755)
    return lambda name: str(bindir / name) if name in names else None, str(bindir)


def test_8_the_job_path_holds_the_folders_uv_git_and_gh_were_found_in(tmp_path):
    f = folder(tmp_path)
    which, bindir = fake_tools(tmp_path)
    _, text, notes = SCH.install(f, "/x/coach.py", ["06:30"], dry_run=True, which=which)
    body = plistlib.loads(text.encode())
    path = body["EnvironmentVariables"]["PATH"].split(":")
    assert path[0] == bindir and "/usr/bin" in path and notes == []
    for tool in ("uv", "git", "gh"):                                   # what launchd would find, without installing
        assert shutil.which(tool, path=body["EnvironmentVariables"]["PATH"]) == os.path.join(bindir, tool)
    assert SCH.missing_tools(body) == []


def test_8_status_and_install_report_a_missing_tool(tmp_path):
    f = folder(tmp_path)
    which, bindir = fake_tools(tmp_path, names=("uv", "git"))
    _, text, notes = SCH.install(f, "/x/coach.py", ["06:30"], dry_run=True, which=which)
    assert notes and "gh not found" in notes[0]
    agents = tmp_path / "agents"
    fake = lambda args, **kw: subprocess.CompletedProcess(args, 0, "state = waiting\n", "")
    SCH.install(f, "/x/coach.py", ["06:30"], agents=str(agents), runner=fake, which=which)
    # Look only in the made-up tool folder: some machines (GitHub's runners) have a real gh in /usr/bin.
    only_ours = lambda path, mode: path.startswith(bindir + os.sep) and os.access(path, mode)
    assert "MISSING on the job's PATH: gh" in SCH.status(agents=str(agents), runner=fake, exists=only_ours)


def test_13_a_custom_token_folder_is_passed_as_a_path_only(tmp_path):
    f = folder(tmp_path)
    which, _ = fake_tools(tmp_path)
    _, text, _ = SCH.install(f, "/x/coach.py", ["06:30"], dry_run=True, which=which, tokens=str(tmp_path / "tok"))
    assert plistlib.loads(text.encode())["EnvironmentVariables"]["GARMINTOKENS"] == str(tmp_path / "tok")
    _, text, _ = SCH.install(f, "/x/coach.py", ["06:30"], dry_run=True, which=which)
    assert "GARMINTOKENS" not in plistlib.loads(text.encode())["EnvironmentVariables"]
    with pytest.raises(SystemExit, match="not a folder path"):
        SCH.install(f, "/x/coach.py", ["06:30"], dry_run=True, which=which, tokens='{"di_token": "synthetic"}')


def test_13_the_cli_passes_garmintokens_through(tmp_path):
    f = folder(tmp_path)
    env = dict(os.environ, GARMINTOKENS=str(tmp_path / "tok"))
    r = subprocess.run([sys.executable, COACH, "schedule", "install", "--folder", f, "--dry-run"],
                       capture_output=True, text=True, env=env)
    if r.returncode == 0:                                              # needs uv on PATH
        assert "<key>GARMINTOKENS</key>" in r.stdout and str(tmp_path / "tok") in r.stdout


# -- 10. status codes, not stray digits -----------------------------------------------------------------------

class WithStatus(Exception):
    def __init__(self, code):
        super().__init__("request failed")
        self.response = types.SimpleNamespace(status_code=code)


@pytest.mark.parametrize("exc,kind", [
    (RuntimeError("404 Not Found: /activity/9142900018/splits"), None),
    (RuntimeError("could not parse lap 4291 of run 401"), None),
    (RuntimeError("field Unauthorized_count missing"), None),
    (WithStatus(429), "rate"), (WithStatus(401), "auth"), (WithStatus(503), None),
    (RuntimeError("API Error 429 - Too Many Requests"), "rate"),
    (TooMany("anything"), "rate"), (AuthGone("anything"), "auth"),
])
def test_10_classification_is_by_type_or_status(exc, kind):
    assert GF.classify(exc) == kind


def test_10_an_activity_id_containing_429_does_not_back_off(tmp_path):
    f = folder(tmp_path)
    c = FakeGarmin(RAW, fail={"get_activity_splits": RuntimeError("404 Not Found: /activity/9142900018/splits")})
    code, _ = go(f, c)
    assert code == R.EXIT["partial"] and "backoff_until" not in R.load_state(f)


# -- 11. a 429 on the first run keeps what was fetched -----------------------------------------------------------

def test_11_first_run_429_keeps_work_and_resumes_after_the_back_off(tmp_path):
    f = sub(tmp_path, "resumed")
    full = FakeGarmin(RAW)
    go(sub(tmp_path, "uninterrupted"), full)
    first = FakeGarmin(RAW, rate_limit_after=20)
    assert go(f, first)[0] == R.EXIT["rate"]
    assert len(activities(f)) == 19 and len(os.listdir(raw(f, "splits"))) >= 9
    resumed = FakeGarmin(RAW)
    code, _ = go(f, resumed, NOW + dt.timedelta(hours=GF.BACKOFF_HOURS + 1))
    assert resumed.calls.count("get_activity_splits") <= 19 - 9
    assert len(first.calls) - 1 + len(resumed.calls) < len(full.calls) + 12       # no restart from zero


# -- 12. nights with no data are not asked for every run ------------------------------------------------------------

class QuietNights(FakeGarmin):
    """A runner whose watch records no HRV and no sleep score at all."""

    def get_hrv_data(self, d):
        self._hit("get_hrv_data")
        return None

    def get_sleep_data(self, d):
        self._hit("get_sleep_data")
        return {"dailySleepDTO": {"calendarDate": d, "sleepScores": None}}


def test_12_confirmed_empty_nights_are_remembered_but_recent_ones_rechecked(tmp_path):
    f = folder(tmp_path)
    go(f, QuietNights(RAW))
    quiet = QuietNights(RAW)
    go(f, quiet, LATER)
    assert quiet.calls.count("get_hrv_data") == GF.OVERLAP_DAYS and quiet.calls.count("get_sleep_data") == GF.OVERLAP_DAYS
    assert len(quiet.calls) == QUIET_CALLS


def test_12_an_error_is_never_remembered_as_an_empty_night(tmp_path):
    f = folder(tmp_path)
    go(f, FakeGarmin(RAW, fail={"get_hrv_data": ValueError("flaky")}))
    assert R.load_state(f)["memory"]["empty"].get("hrv_trend", []) == []
    again = FakeGarmin(RAW)
    go(f, again, LATER)
    assert again.calls.count("get_hrv_data") == GF.HRV_DAYS                 # every night asked again


QUIET_CALLS = 8     # activities 1, HRV 2, sleep 2, resting HR 1 (one range call), readiness 1, VO2max 1


def test_12_measured_call_counts_match_the_docs(tmp_path):
    f = folder(tmp_path)
    first = FakeGarmin(RAW)
    go(f, first)
    quiet = FakeGarmin(RAW)
    go(f, quiet, LATER)
    assert (len(first.calls), len(quiet.calls)) == (FIRST_CALLS, QUIET_CALLS)
    doc = open(os.path.join(HERE, "..", "..", "docs", "auto-refresh.md")).read()
    assert "%d calls" % FIRST_CALLS in doc and "%d calls" % QUIET_CALLS in doc


FIRST_CALLS = 77    # the synthetic 10K example: activities 1, 19 runs x 2 (splits, typed), HRV 28, sleep 7, resting HR 1, readiness 1, VO2max 1


# -- 14. signing in again is noticed ------------------------------------------------------------------------------

def test_14_a_renewed_sign_in_resumes_by_itself(tmp_path):
    f = folder(tmp_path, with_raw=True)
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / "garmin_tokens.json").write_text("synthetic-old")
    fp = lambda: GF.token_fingerprint(str(tokens))
    go(f, FakeGarmin(RAW, auth_fails=True), tokens=fp)
    code, logs = go(f, FakeGarmin(RAW, auth_fails=True), NOW + dt.timedelta(hours=3), tokens=fp)
    assert code == R.EXIT["sign_in"] and any(x.startswith("ACTION NEEDED") for x in logs)
    still = FakeGarmin(RAW)
    assert go(f, still, LATER, tokens=fp)[0] == R.EXIT["sign_in"] and still.calls == []
    (tokens / "garmin_tokens.json").write_text("synthetic-renewed-by-signing-in")
    os.utime(tokens / "garmin_tokens.json", (1, 2_000_000_000))
    back = FakeGarmin(RAW)
    code, logs = go(f, back, LATER + dt.timedelta(hours=1), tokens=fp)
    assert code == R.EXIT["ok"] and back.calls and any("sign-in has changed" in x for x in logs)


def test_14_the_instruction_is_in_status(tmp_path):
    f = folder(tmp_path, with_raw=True)
    go(f, FakeGarmin(RAW, auth_fails=True))
    assert "tries once more" in R.describe_state(f) and "ACTION NEEDED" not in R.describe_state(f)
    go(f, FakeGarmin(RAW, auth_fails=True), LATER)
    assert "ACTION NEEDED" in R.describe_state(f) and "--signed-in" in R.describe_state(f)


def test_14_the_fingerprint_never_reads_token_contents(tmp_path):
    (tmp_path / "t").mkdir()
    (tmp_path / "t" / "garmin_tokens.json").write_text("synthetic-secret-value")
    assert "synthetic-secret-value" not in json.dumps(GF.token_fingerprint(str(tmp_path / "t")))


# -- 15. the docs say what happens to the token file ------------------------------------------------------------------

def test_15_docs_do_not_claim_tokens_are_never_written():
    root = os.path.join(HERE, "..", "..")
    text = open(os.path.join(root, "docs", "auto-refresh.md")).read() + open(os.path.join(root, "README.md")).read()
    assert "never stores" not in text.lower() and "rewrites" in text


# -- 16. long verdict chips wrap inside the weekly view's day cards ----------------------------------------------

def test_16_chips_in_day_cards_may_wrap_instead_of_being_clipped():
    """The day cards hide overflow, and chips are nowrap elsewhere, so a long verdict ("Faster than prescribed")
    was cut off on wide screens, where seven cards share the row. Checked by eye at 375, 820, 960, 1100 and 1440 px."""
    html = open(os.path.join(HERE, "..", "..", "dashboard", "index.html")).read()
    rule = html[html.index(".dcard .chip{"):].split("}", 1)[0]
    assert "white-space:normal" in rule and "max-width:100%" in rule
    assert ".dcard{" in html and "overflow:hidden" in html[html.index(".dcard{"):].split("}", 1)[0]


# == Second review (A-D) ==========================================================================================

# -- A. a rejection mid-fetch follows the same rule as at sign-in --------------------------------------------------

def test_A_auth_error_mid_fetch_while_unreachable_is_offline(tmp_path, garmin_reachable):
    f = folder(tmp_path)
    garmin_reachable["up"] = False
    code, logs = go(f, FakeGarmin(RAW, fail={"get_hrv_data": AuthGone("Username and password are required")}))
    assert code == R.EXIT["failed"] and "sign_in_expired" not in R.load_state(f)
    assert garmin_reachable["asked"] == 1 and len(activities(f)) == 19        # what came before is kept
    assert go(f, FakeGarmin(RAW), LATER)[0] == R.EXIT["ok"]                    # and the next run just carries on


def test_A_auth_error_mid_fetch_while_reachable_is_a_rejection(tmp_path, garmin_reachable):
    f = folder(tmp_path)
    rejected = lambda: FakeGarmin(RAW, fail={"get_hrv_data": AuthGone("token rejected (HTTP 401)")})
    assert go(f, rejected())[0] == R.EXIT["failed"] and R.load_state(f).get("sign_in_doubt")   # provisional (A2)
    code, _ = go(f, rejected(), LATER)
    assert code == R.EXIT["sign_in"] and R.load_state(f).get("sign_in_expired")


# -- B. an edited run gets its new laps, whatever stops the refresh in between -------------------------------------

def edited_run(f):
    """Make the saved copy of the newest run look like it was edited in Garmin since: its saved distance
    differs from what the fake answers, and its saved splits have no laps (so stale laps are easy to see)."""
    acts = json.load(open(raw(f, "activities.json")))
    run = [a for a in acts["result"]["activities"] if "run" in a["type"]][-1]
    run["distance_meters"] -= 500
    json.dump(acts, open(raw(f, "activities.json"), "w"))
    path = raw(f, "splits", "%s.json" % run["id"])
    body = json.load(open(path))
    body["result"]["laps"] = []
    json.dump(body, open(path, "w"))
    return run["id"], lambda: len(json.load(open(path))["result"]["laps"])


def test_B_edited_run_whose_splits_fail_is_partial_and_fixed_next_time(tmp_path):
    f = folder(tmp_path, with_raw=True)
    aid, laps = edited_run(f)
    code, logs = go(f, failing_splits(FakeGarmin(RAW), aid), LATER)
    assert code == R.EXIT["partial"] and any(x.startswith("PARTIAL") and "splits" in x for x in logs)
    assert laps() == 0
    assert go(f, FakeGarmin(RAW), LATER + dt.timedelta(hours=6))[0] == R.EXIT["ok"] and laps() > 0
    assert R.load_state(f)["memory"]["needs_splits"] == []


@pytest.mark.parametrize("stop", [TooMany("429"), ConnectionError("reset by peer")])
def test_B_a_stop_between_activities_and_splits_keeps_the_run_owed(tmp_path, stop):
    f = folder(tmp_path, with_raw=True)
    aid, laps = edited_run(f)
    code, _ = go(f, FakeGarmin(RAW, fail={"get_activity_splits": stop}), LATER)
    assert code in (R.EXIT["rate"], R.EXIT["failed"])
    assert str(aid) in R.load_state(f)["memory"]["needs_splits"]
    assert go(f, FakeGarmin(RAW), LATER + dt.timedelta(hours=13))[0] == R.EXIT["ok"] and laps() > 0


def test_B_a_crash_at_any_commit_step_keeps_the_run_owed(tmp_path):
    steps = []
    probe = sub(tmp_path, "probe", True)
    edited_run(probe)
    go(probe, FakeGarmin(RAW), LATER, hook=steps.append)
    raw_steps = [s for s in steps if s.startswith("raw:")]
    assert any("activities.json" in s for s in raw_steps) and any("splits/" in s for s in raw_steps)
    for k, step in enumerate(raw_steps):
        f = sub(tmp_path, "k%d" % k, True)
        aid, laps = edited_run(f)

        def hook(what, step=step):
            if what == step:
                raise Crash(what)
        with pytest.raises(Crash):
            go(f, FakeGarmin(RAW), LATER, hook=hook)
        go(f, FakeGarmin(RAW), LATER + dt.timedelta(hours=1))
        assert laps() > 0, step


# -- C. a settled gap is a note, not a failure --------------------------------------------------------------------

def test_C_a_run_that_never_has_splits_stops_making_refreshes_partial(tmp_path):
    f = folder(tmp_path)
    bad = FakeGarmin(RAW).acts[0]["id"]
    for k in range(GF.SPLIT_ATTEMPTS + 3):
        code, logs = go(f, failing_splits(FakeGarmin(RAW), bad), NOW + dt.timedelta(hours=6 * k))
    assert code == R.EXIT["ok"] and R.load_state(f).get("last_success")
    assert any("no splits for 1 run(s)" in x for x in logs) and not any(x.startswith("PARTIAL") for x in logs)


class NotSyncedYet(FakeGarmin):
    """This morning's readiness has no recovery time yet, as before the watch syncs."""
    def get_training_readiness(self, d):
        rows = FakeGarmin.get_training_readiness(self, d)
        for r in rows:
            r.pop("recoveryTime", None)
        return rows


def test_C_no_recovery_time_yet_is_not_a_partial_refresh(tmp_path):
    f = folder(tmp_path)
    code, logs = go(f, NotSyncedYet(RAW))
    assert code == R.EXIT["ok"] and R.load_state(f).get("last_success")
    assert any("no recovery time" in x for x in logs)


# -- D. every activities*.json is merged before any is removed -----------------------------------------------------

def split_activities(f, first, keep_main=True):
    body = json.load(open(raw(f, "activities.json")))
    rows = body["result"]["activities"]
    gone = dict(rows[0], id=999000001, type="strength_training", start_time="2020-01-05 08:00:00")    # synthetic; Garmin won't send it again
    rows = [gone] + rows
    json.dump({"fetched_at": body["fetched_at"], "result": {"count": first, "activities": rows[:first]}},
              open(raw(f, "activities-older.json"), "w"))
    if keep_main:
        body["result"]["activities"] = rows[first:]
        json.dump(body, open(raw(f, "activities.json"), "w"))
    else:
        os.remove(raw(f, "activities.json"))
    return set(a["id"] for a in rows)


@pytest.mark.parametrize("keep_main", [True, False])
def test_D_runs_in_every_activities_file_are_kept(tmp_path, keep_main):
    f = folder(tmp_path, with_raw=True)
    ids = split_activities(f, 6, keep_main)
    assert go(f, FakeGarmin(RAW), LATER)[0] == R.EXIT["ok"]
    assert ids <= set(a["id"] for a in activities(f))
    assert not os.path.exists(raw(f, "activities-older.json"))


def test_D_an_unreadable_activities_file_is_left_alone(tmp_path):
    # At the fetch level: the dashboard rebuild (snapshot.load_raw) still stops on a file that isn't JSON.
    work = str(tmp_path / "raw")
    shutil.copytree(RAW, work)
    with open(os.path.join(work, "activities-older.json"), "w") as fh:
        fh.write("{not json")
    report = GF.fetch(FakeGarmin(RAW), work, LATER.date(), LATER.isoformat(), pause=0, memory={})
    assert os.path.exists(os.path.join(work, "activities-older.json")) and report["removed"] == []
    assert any("left activities-older.json alone" in x for x in report["notes"])


# -- A2. one rejection while Garmin is reachable can be a passing token-renewal failure ---------------------------
# garminconnect 0.3.22 swallows a failed DI token renewal (client/session.py _refresh_session) and retries the
# request with the old token; its 401 then arrives as an authentication error although Garmin is reachable.

def test_A2_a_single_rejection_is_provisional_and_recovers(tmp_path):
    f = folder(tmp_path, with_raw=True)
    first = FakeGarmin(RAW, auth_fails=True)
    code, logs = go(f, first)
    state = R.load_state(f)
    assert code == R.EXIT["failed"] and "sign_in_expired" not in state and state.get("sign_in_doubt")
    assert any("tries once more" in x for x in logs) and not any(x.startswith("ACTION NEEDED") for x in logs)
    assert len(first.calls) == 1                                    # no retry within the run
    ok = FakeGarmin(RAW)
    assert go(f, ok, LATER)[0] == R.EXIT["ok"] and ok.calls         # the next scheduled run tries again
    assert "sign_in_doubt" not in R.load_state(f)                    # and success clears the doubt


def test_A2_a_rejection_in_a_later_run_too_stops_for_good(tmp_path):
    f = folder(tmp_path, with_raw=True)
    go(f, FakeGarmin(RAW, auth_fails=True))
    code, logs = go(f, FakeGarmin(RAW, auth_fails=True), LATER)
    assert code == R.EXIT["sign_in"] and any(x.startswith("ACTION NEEDED") for x in logs)
    quiet = FakeGarmin(RAW)
    assert go(f, quiet, LATER + dt.timedelta(hours=6))[0] == R.EXIT["sign_in"] and quiet.calls == []


def test_A2_a_passing_outage_between_rejections_does_not_clear_the_doubt(tmp_path, garmin_reachable):
    f = folder(tmp_path, with_raw=True)
    go(f, FakeGarmin(RAW, auth_fails=True))
    garmin_reachable["up"] = False
    assert go(f, FakeGarmin(RAW, auth_fails=True), LATER)[0] == R.EXIT["failed"]     # offline: no verdict
    assert R.load_state(f).get("sign_in_doubt") and "sign_in_expired" not in R.load_state(f)
    garmin_reachable["up"] = True
    assert go(f, FakeGarmin(RAW, auth_fails=True), LATER + dt.timedelta(hours=6))[0] == R.EXIT["sign_in"]
