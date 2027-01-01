"""A macOS launchd job that runs the refresh a few times a day.

StartCalendarInterval, not StartInterval: Apple's launchd.plist(5) says a calendar job missed while the
Mac was asleep starts at the next wake (several missed times coalesce into one run), while a StartInterval
firing during sleep is simply missed. RunAtLoad also runs it once when it is loaded (at log-in).
The job runs through uv so python-garminconnect is available without installing anything system-wide.

launchd starts jobs with a bare PATH (/usr/bin:/bin:/usr/sbin:/sbin), which does not include Homebrew's
/opt/homebrew/bin where uv and gh usually live. So install() looks up uv, git and gh in the installer's own
PATH and writes their folders into the job's PATH; status() checks that each is still there. A custom
$GARMINTOKENS (a folder path) is passed on as a path, never its contents.
"""

import os
import plistlib
import shutil
import subprocess

LABEL = "com.github.strider.refresh"
AGENTS = os.path.expanduser("~/Library/LaunchAgents")
SYSTEM_PATH = ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
TOOLS = {"uv": "runs the refresh", "git": "publishing", "gh": "publishing (checks the repository is private)"}


def resolve_tools(which=shutil.which):
    """name -> full path for uv, git and gh as the installer's PATH finds them (None when missing)."""
    return dict((name, which(name)) for name in TOOLS)


def job_path(tools):
    """The job's PATH: the folders the tools were found in, then the system folders, no duplicates."""
    out = []
    for p in [os.path.dirname(v) for v in tools.values() if v] + SYSTEM_PATH:
        if p not in out:
            out.append(p)
    return ":".join(out)


def token_env(value):
    """The GARMINTOKENS value to pass on, or None. Only a path: the library also accepts the tokens
    themselves as JSON in that variable, and those must never be written into a plist."""
    if not value:
        return None
    if value.strip().startswith(("{", "[")):
        raise SystemExit("GARMINTOKENS holds token contents, not a folder path; the scheduled job only passes "
                         "a path. Point GARMINTOKENS at the token folder and install again.")
    return os.path.abspath(os.path.expanduser(value))


def plist(folder, coach, uv, times, label=LABEL, tools=None, tokens=None):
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
        "EnvironmentVariables": env(uv, tools, tokens),
    }


def env(uv, tools=None, tokens=None):
    tools = dict(tools or {})
    tools["uv"] = uv
    out = {"PATH": job_path(tools)}
    if tokens:
        out["GARMINTOKENS"] = tokens
    return out


def path_for(label=LABEL, agents=AGENTS):
    return os.path.join(agents, label + ".plist")


def _launchctl(*args, runner=subprocess.run):
    return runner(["launchctl"] + list(args), capture_output=True, text=True)


def install(folder, coach, times, agents=AGENTS, runner=subprocess.run, dry_run=False, uv=None, which=shutil.which,
            tokens=None):
    """Write and load the job. Returns (plist path, plist text when dry_run, notes about missing tools)."""
    tools = resolve_tools(which)
    uv = uv or tools["uv"]
    if not uv:
        raise SystemExit("uv is not on PATH; install it (it also runs garmin_mcp) and try again")
    tools["uv"] = uv
    notes = ["%s not found: %s will not work in the scheduled job" % (n, TOOLS[n]) for n in ("git", "gh") if not tools[n]]
    body = plist(folder, coach, uv, times, tools=tools, tokens=token_env(tokens))
    data = plistlib.dumps(body)
    target = path_for(agents=agents)
    if dry_run:
        return target, data.decode(), notes
    os.makedirs(os.path.join(os.path.abspath(folder), "data"), exist_ok=True)
    os.makedirs(agents, exist_ok=True)
    domain = "gui/%d" % os.getuid()
    _launchctl("bootout", domain, target, runner=runner)            # replace an older copy; fine if none
    with open(target, "wb") as fh:
        fh.write(data)
    r = _launchctl("bootstrap", domain, target, runner=runner)
    if r.returncode != 0:
        raise SystemExit("launchctl bootstrap failed: %s" % (r.stderr or r.stdout).strip())
    return target, None, notes


def missing_tools(body, exists=os.access):
    """The tools the installed job cannot find on its own PATH."""
    path = (body.get("EnvironmentVariables") or {}).get("PATH", "")
    out = []
    for name in TOOLS:
        if not any(exists(os.path.join(d, name), os.X_OK) for d in path.split(":") if d):
            out.append("%s (%s)" % (name, TOOLS[name]))
    return out


def status(agents=AGENTS, runner=subprocess.run, exists=os.access):
    from . import refresh
    target = path_for(agents=agents)
    if not os.path.exists(target):
        return "not installed"
    with open(target, "rb") as fh:
        body = plistlib.load(fh)
    lines = []
    r = _launchctl("print", "gui/%d/%s" % (os.getuid(), LABEL), runner=runner)
    if r.returncode != 0:
        lines.append("installed at %s but not loaded" % target)
    else:
        keep = [ln.strip() for ln in r.stdout.splitlines() if ln.strip().startswith(("state =", "last exit code", "runs ="))]
        lines.append("loaded (%s)" % "; ".join(keep) if keep else "loaded")
    gone = missing_tools(body, exists)
    if gone:
        lines.append("MISSING on the job's PATH: %s. Install it, or run schedule install again." % ", ".join(gone))
    folder = (body.get("ProgramArguments") or [""])[-1]
    if folder and os.path.isdir(folder):
        lines.append(refresh.describe_state(folder))
    return "\n".join(lines)


def uninstall(agents=AGENTS, runner=subprocess.run):
    target = path_for(agents=agents)
    _launchctl("bootout", "gui/%d" % os.getuid(), target, runner=runner)
    if os.path.exists(target):
        os.remove(target)
        return "removed %s" % target
    return "was not installed"
