"""A macOS launchd job that runs the refresh a few times a day.

StartCalendarInterval, not StartInterval: Apple's launchd.plist(5) says a calendar job missed while the
Mac was asleep starts at the next wake (several missed times coalesce into one run), while a StartInterval
firing during sleep is simply missed. RunAtLoad also runs it once when it is loaded (at log-in).
The job runs through uv so python-garminconnect is available without installing anything system-wide.
"""

import os
import plistlib
import shutil
import subprocess

LABEL = "com.github.strider.refresh"
AGENTS = os.path.expanduser("~/Library/LaunchAgents")


def plist(folder, coach, uv, times, label=LABEL):
    from .garmin_fetch import LIBRARY
    folder = os.path.abspath(folder)
    intervals = []
    for t in times:
        h, m = t.split(":")
        if not (0 <= int(h) <= 23 and 0 <= int(m) <= 59):
            raise ValueError("time %r is not HH:MM" % t)
        intervals.append({"Hour": int(h), "Minute": int(m)})
    log = os.path.join(folder, "data", "refresh.log")
    return {
        "Label": label,
        "ProgramArguments": [uv, "run", "--no-project", "--with", LIBRARY, "python3", os.path.abspath(coach),
                             "refresh", folder],
        "StartCalendarInterval": intervals,
        "RunAtLoad": True,
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin:" + os.path.dirname(uv)},
    }


def path_for(label=LABEL, agents=AGENTS):
    return os.path.join(agents, label + ".plist")


def _launchctl(*args, runner=subprocess.run):
    return runner(["launchctl"] + list(args), capture_output=True, text=True)


def install(folder, coach, times, agents=AGENTS, runner=subprocess.run, dry_run=False, uv=None):
    uv = uv or shutil.which("uv")
    if not uv:
        raise SystemExit("uv is not on PATH; install it (it also runs garmin_mcp) and try again")
    body = plist(folder, coach, uv, times)
    data = plistlib.dumps(body)
    target = path_for(agents=agents)
    if dry_run:
        return target, data.decode()
    os.makedirs(os.path.join(os.path.abspath(folder), "data"), exist_ok=True)
    os.makedirs(agents, exist_ok=True)
    domain = "gui/%d" % os.getuid()
    _launchctl("bootout", domain, target, runner=runner)            # replace an older copy; fine if none
    with open(target, "wb") as fh:
        fh.write(data)
    r = _launchctl("bootstrap", domain, target, runner=runner)
    if r.returncode != 0:
        raise SystemExit("launchctl bootstrap failed: %s" % (r.stderr or r.stdout).strip())
    return target, None


def status(agents=AGENTS, runner=subprocess.run):
    target = path_for(agents=agents)
    if not os.path.exists(target):
        return "not installed"
    r = _launchctl("print", "gui/%d/%s" % (os.getuid(), LABEL), runner=runner)
    if r.returncode != 0:
        return "installed at %s but not loaded" % target
    keep = [ln.strip() for ln in r.stdout.splitlines() if ln.strip().startswith(("state =", "last exit code", "runs ="))]
    return "loaded (%s)" % "; ".join(keep) if keep else "loaded"


def uninstall(agents=AGENTS, runner=subprocess.run):
    target = path_for(agents=agents)
    _launchctl("bootout", "gui/%d" % os.getuid(), target, runner=runner)
    if os.path.exists(target):
        os.remove(target)
        return "removed %s" % target
    return "was not installed"
