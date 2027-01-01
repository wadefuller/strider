"""The unattended refresh: a fetch through python-garminconnect gives the same files and snapshot as the MCP
route, it is incremental and gentle, failures keep the last good data, the plan is never written, publishing
refuses anything but a confirmed-private GitHub repo, and nothing secret reaches the output. All offline,
with a fake client serving synthetic responses."""
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys

import pytest

from fake_garmin import FakeGarmin
from strider import garmin_fetch as GF, publish as PUB, refresh as R, schedule as SCH, snapshot

HERE = os.path.dirname(os.path.abspath(__file__))
EX = os.path.join(HERE, "..", "..", "examples", "10k")
DASH = os.path.join(HERE, "..", "..", "dashboard", "index.html")
NOW = dt.datetime(2027, 4, 23, 7, 15)          # the example's fetched_at
STAMP = NOW.isoformat(timespec="seconds")


def folder(tmp_path, with_raw=False):
    f = tmp_path / "training"
    f.mkdir()
    for name in ("plan.json", "lifts.json", "athlete.md"):
        shutil.copy(os.path.join(EX, name), f / name)
    if with_raw:
        shutil.copytree(os.path.join(EX, "raw"), f / "data" / "raw")
    return str(f)


def drop_none(x):
    """garmin_mcp leaves out empty fields; the synthetic example sometimes writes them as null."""
    if isinstance(x, dict):
        return dict((k, drop_none(v)) for k, v in x.items() if v is not None)
    if isinstance(x, list):
        return [drop_none(v) for v in x]
    return x


def digest(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def refresh(f, client, now=NOW, logs=None):
    out = logs if logs is not None else []
    return R.run(f, lambda: client, now, DASH, pause=0, log=out.append), out


# -- both routes agree -------------------------------------------------------------------

def test_library_route_writes_the_same_files_and_snapshot_as_the_mcp_route(tmp_path):
    raw = str(tmp_path / "raw")
    os.makedirs(raw)
    report = GF.fetch(FakeGarmin(os.path.join(EX, "raw")), raw, NOW.date(), "2027-04-23T07:15:00", pause=0)
    assert report["kept_old"] == {} and len(report["new_runs"]) == 19
    for rel in ["activities.json", "hrv_trend.json", "readiness.json", "recovery_time.json", "sleep.json",
                "vo2max_trend.json", "rhr.json"] + ["splits/" + n for n in os.listdir(os.path.join(EX, "raw", "splits"))] \
            + ["typed_splits/" + n for n in os.listdir(os.path.join(EX, "raw", "typed_splits"))]:
        mine = json.load(open(os.path.join(raw, rel)))["result"]
        theirs = json.load(open(os.path.join(EX, "raw", rel)))["result"]
        if rel == "activities.json":                 # order is not meaningful: compare by id
            mine, theirs = [dict((a["id"], a) for a in x["activities"]) for x in (mine, theirs)]
        assert drop_none(mine) == drop_none(theirs), rel
    plan = json.load(open(os.path.join(EX, "plan.json")))
    a = snapshot.build(plan, *snapshot.load_raw(raw), NOW)
    b = snapshot.build(plan, *snapshot.load_raw(os.path.join(EX, "raw")), NOW)
    assert a == b


def test_mapping_drops_fields_strider_does_not_use():
    a = GF.map_activity({"activityId": 1, "activityType": {"typeKey": "running"}, "ownerDisplayName": "someone",
                         "calories": 400, "startTimeLocal": "2027-01-01 07:00:00"})
    assert a == {"id": 1, "type": "running", "start_time": "2027-01-01 07:00:00"}


# -- gentle and incremental --------------------------------------------------------------

def test_second_run_only_reads_what_is_new(tmp_path):
    f = folder(tmp_path)
    first = FakeGarmin(os.path.join(EX, "raw"))
    assert refresh(f, first)[0] == 0
    second = FakeGarmin(os.path.join(EX, "raw"))
    assert refresh(f, second, NOW + dt.timedelta(hours=6))[0] == 0
    assert "get_activity_splits" not in second.calls                      # no new or changed runs
    assert second.calls.count("get_hrv_data") == GF.OVERLAP_DAYS          # only the overlap days are re-read
    assert second.calls.count("get_sleep_data") == GF.OVERLAP_DAYS
    assert len(second.calls) < len(first.calls) / 4


def test_calls_are_spaced(tmp_path):
    slept = []
    GF.fetch(FakeGarmin(os.path.join(EX, "raw")), str(tmp_path), NOW.date(), STAMP, pause=1.5, sleep=slept.append)
    assert slept and set(slept) == {1.5}


# -- failures ------------------------------------------------------------------------------

def test_partial_failure_keeps_the_old_file_for_that_source(tmp_path):
    f = folder(tmp_path, with_raw=True)
    before = json.load(open(os.path.join(f, "data", "raw", "sleep.json")))
    code, logs = refresh(f, FakeGarmin(os.path.join(EX, "raw"), fail={"get_sleep_data": ValueError("boom")}))
    assert code == R.EXIT["partial"] and any("sleep: kept the previous file" in x for x in logs)
    assert json.load(open(os.path.join(f, "data", "raw", "sleep.json"))) == before      # old fetched_at kept: shows stale
    assert json.load(open(os.path.join(f, "data", "raw", "hrv_trend.json")))["fetched_at"] == STAMP


def test_expired_sign_in_stops_keeps_data_and_waits_for_the_runner(tmp_path):
    f = folder(tmp_path, with_raw=True)
    raw_before = digest(os.path.join(f, "data", "raw", "activities.json"))
    code, logs = refresh(f, FakeGarmin(os.path.join(EX, "raw"), auth_fails=True))
    assert code == 1 and any("tries once more" in x for x in logs)             # a first rejection is provisional
    code, logs = refresh(f, FakeGarmin(os.path.join(EX, "raw"), auth_fails=True), NOW + dt.timedelta(hours=5))
    assert code == 2 and any("Sign in again by hand" in x for x in logs)
    assert digest(os.path.join(f, "data", "raw", "activities.json")) == raw_before
    assert not os.path.exists(os.path.join(f, "data", "raw.new"))
    assert os.path.exists(os.path.join(f, "dashboard", "snapshot.json"))       # still rebuilt, showing its age
    again = FakeGarmin(os.path.join(EX, "raw"))
    assert refresh(f, again, NOW + dt.timedelta(hours=6))[0] == 2 and again.calls == []   # no retry until signed in


def test_connect_never_attempts_a_password_sign_in(tmp_path):
    with pytest.raises(GF.SignInExpired):
        GF.connect(str(tmp_path / "no-tokens-here"))


def test_429_stops_at_once_and_backs_off(tmp_path):
    f = folder(tmp_path, with_raw=True)
    client = FakeGarmin(os.path.join(EX, "raw"), rate_limit_after=3)
    code, logs = refresh(f, client)
    assert code == 3 and len(client.calls) == 4                 # the fourth call got the 429; nothing after it
    state = R.load_state(f)
    assert state["backoff_until"] == (NOW + dt.timedelta(hours=GF.BACKOFF_HOURS)).isoformat(timespec="seconds")
    later = FakeGarmin(os.path.join(EX, "raw"))
    assert refresh(f, later, NOW + dt.timedelta(hours=2))[0] == 3 and later.calls == []
    after = FakeGarmin(os.path.join(EX, "raw"))
    assert refresh(f, after, NOW + dt.timedelta(hours=GF.BACKOFF_HOURS + 1))[0] == 0 and after.calls


def test_overlapping_runs_are_refused(tmp_path):
    f = folder(tmp_path)
    with R.Lock(f):
        client = FakeGarmin(os.path.join(EX, "raw"))
        code, logs = refresh(f, client)
    assert code == 4 and client.calls == [] and "another refresh is running" in logs[0]


def test_the_plan_is_never_written(tmp_path):
    f = folder(tmp_path)
    before = digest(os.path.join(f, "plan.json"))
    refresh(f, FakeGarmin(os.path.join(EX, "raw")))
    assert digest(os.path.join(f, "plan.json")) == before
    snap = json.load(open(os.path.join(f, "dashboard", "snapshot.json")))
    assert any(d.get("status") == "done" for d in snap["days"].values())           # the dashboard still shows matched runs


def test_no_secrets_in_output(tmp_path, capsys):
    f = folder(tmp_path)
    secret = "s3cret-refresh-token-value"
    logs = []
    refresh(f, FakeGarmin(os.path.join(EX, "raw"), fail={"get_hrv_data": RuntimeError("auth header Bearer " + secret)}), logs=logs)
    refresh(f, FakeGarmin(os.path.join(EX, "raw"), auth_fails=True), NOW + dt.timedelta(hours=1), logs=logs)
    text = "\n".join(logs) + capsys.readouterr().out
    for root, _, files in os.walk(f):
        for name in files:
            text += open(os.path.join(root, name), errors="ignore").read()
    assert secret not in text


# -- publish ---------------------------------------------------------------------------------

def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd)] + list(args), capture_output=True, text=True, check=True).stdout


@pytest.fixture
def repo(tmp_path):
    f = folder(tmp_path)
    refresh(f, FakeGarmin(os.path.join(EX, "raw")))
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(f, "init", "-q")
    git(f, "config", "user.email", "example" + "@" + "example.invalid")   # split so the repo check sees no address
    git(f, "config", "user.name", "Example")
    git(f, "remote", "add", "origin", "https://github.com/example/training.git")
    git(f, "remote", "set-url", "--push", "origin", str(bare))      # pushes go to the local bare repo
    open(os.path.join(f, "strength-health.json"), "w").write("{}")
    return f, bare


def local_as(bare, repo="example/training"):
    """Stand-in for github_repo in tests: the local bare remote plays a GitHub repository."""
    return lambda url: repo if url == str(bare) else PUB.github_repo(url)


def test_publish_refuses_public_or_unknown_visibility(repo):
    f, bare = repo
    for seen in ("PUBLIC", None, "INTERNAL"):
        with pytest.raises(PUB.Refused):
            PUB.publish(f, visibility=lambda r, s=seen: s, repo_of=local_as(bare))


def test_publish_refuses_non_github_remotes(repo):
    f, _ = repo
    git(f, "remote", "set-url", "--push", "origin", "https://gitlab.example/me/training.git")
    with pytest.raises(PUB.Refused, match="only GitHub"):
        PUB.publish(f, visibility=lambda r: "PRIVATE")


def test_publish_pushes_only_the_allowlist(repo):
    f, bare = repo
    out = PUB.publish(f, visibility=lambda r: "PRIVATE", repo_of=local_as(bare))
    assert "pushed 3 file(s) to example/training (private)" == out
    pushed = git(bare, "ls-tree", "-r", "--name-only", "HEAD").split()
    assert pushed == sorted(PUB.DASHBOARD)
    assert PUB.publish(f, visibility=lambda r: "PRIVATE", repo_of=local_as(bare)) == "nothing changed since the last publish"
    PUB.publish(f, what="folder", visibility=lambda r: "PRIVATE", repo_of=local_as(bare))
    pushed = set(git(bare, "ls-tree", "-r", "--name-only", "HEAD").split())
    assert pushed <= set(PUB.FOLDER) and "strength-health.json" not in pushed and not any(p.startswith("data/") for p in pushed)


def test_publish_refuses_when_a_forbidden_file_is_tracked(repo):
    f, bare = repo
    git(f, "add", "strength-health.json")
    with pytest.raises(PUB.Refused, match="strength-health.json"):
        PUB.publish(f, visibility=lambda r: "PRIVATE", repo_of=local_as(bare))


# -- schedule ----------------------------------------------------------------------------------

def test_launchd_job_uses_calendar_intervals_and_installs_only_where_told(tmp_path):
    f = folder(tmp_path)
    body = SCH.plist(f, "/x/coach.py", "/opt/uv", ["06:30", "19:00"])
    assert body["StartCalendarInterval"] == [{"Hour": 6, "Minute": 30}, {"Hour": 19, "Minute": 0}]
    assert "StartInterval" not in body and body["RunAtLoad"] is True
    assert body["ProgramArguments"][:5] == ["/opt/uv", "run", "--no-project", "--with", GF.LIBRARY]
    calls = []
    fake = lambda args, **kw: calls.append(args) or subprocess.CompletedProcess(args, 0, "state = waiting\n", "")
    agents = str(tmp_path / "agents")
    target, _, _ = SCH.install(f, "/x/coach.py", ["06:30"], agents=agents, runner=fake, uv="/opt/uv")
    assert target.startswith(agents) and os.path.exists(target)
    assert [c[1] for c in calls] == ["bootout", "bootstrap"]
    assert SCH.status(agents=agents, runner=fake).startswith("loaded")
    assert SCH.uninstall(agents=agents, runner=fake).startswith("removed") and not os.path.exists(target)
    with pytest.raises(ValueError):
        SCH.plist(f, "/x/coach.py", "/opt/uv", ["25:00"])


def test_cli_refresh_without_a_plan_and_schedule_dry_run(tmp_path):
    coach = os.path.join(HERE, "..", "coach.py")
    r = subprocess.run([sys.executable, coach, "refresh", str(tmp_path)], capture_output=True, text=True)
    assert r.returncode == 1 and "no plan.json" in r.stdout
    f = folder(tmp_path)
    r = subprocess.run([sys.executable, coach, "schedule", "install", "--folder", f, "--dry-run"], capture_output=True, text=True)
    if r.returncode == 0:                                     # needs uv on PATH; never installs with --dry-run
        assert "would write" in r.stdout and "StartCalendarInterval" in r.stdout
