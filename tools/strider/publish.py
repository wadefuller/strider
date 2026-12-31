"""Optional publish step: commit allowlisted files in the training folder and push to a private remote.

Off by default. The training folder must already be a git repository whose remote the runner set up. It
refuses to push unless GitHub confirms the repository is private (through the `gh` command-line tool),
and it only ever stages files on an explicit allowlist. Tokens, strength-health.json and the raw Garmin
data are never on it.
"""

import os
import re
import subprocess

DASHBOARD = ["dashboard/index.html", "dashboard/data.js", "dashboard/snapshot.json"]
FOLDER = DASHBOARD + ["plan.json", "decisions.md", "lifts.json", "athlete.md"]
NEVER = re.compile(r"(strength-health\.json|token|oauth|\.garminconnect|secret|credential|\.env$|^data/)", re.I)


class Refused(Exception):
    pass


def _git(folder, *args, check=True):
    r = subprocess.run(["git", "-C", folder] + list(args), capture_output=True, text=True)
    if check and r.returncode != 0:
        raise Refused("git %s failed: %s" % (args[0], (r.stderr or r.stdout).strip()[:200]))
    return r.stdout.strip()


def github_repo(url):
    """owner/name for a github.com remote URL, else None (visibility cannot be checked elsewhere)."""
    m = re.match(r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?$", url or "")
    return m.group(1) if m else None


def gh_visibility(repo):
    """'PRIVATE', 'PUBLIC', 'INTERNAL' or None when it cannot be confirmed."""
    try:
        r = subprocess.run(["gh", "repo", "view", repo, "--json", "visibility", "--jq", ".visibility"],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    return r.stdout.strip().upper() or None


def files_for(what):
    if what not in ("dashboard", "folder"):
        raise Refused("publish what must be dashboard or folder")
    return DASHBOARD if what == "dashboard" else FOLDER


def publish(folder, remote="origin", what="dashboard", visibility=gh_visibility, message="Refresh training dashboard"):
    """Commit the allowlisted files that exist and push. Returns a short report string. Raises Refused."""
    if _git(folder, "rev-parse", "--is-inside-work-tree", check=False) != "true":
        raise Refused("the training folder is not a git repository; set one up with a private remote first")
    url = _git(folder, "remote", "get-url", remote, check=False)
    if not url:
        raise Refused("no git remote named %r in the training folder" % remote)
    repo = github_repo(url)
    if not repo:
        raise Refused("only GitHub remotes are supported, because the repository must be confirmed private first")
    seen = visibility(repo)
    if seen != "PRIVATE":
        raise Refused("%s is %s; publishing needs a private repository" % (
            repo, seen.lower() if seen else "of unknown visibility (is the gh command installed and signed in?)"))
    allow = files_for(what)
    for name in _git(folder, "ls-files").splitlines() + _git(folder, "diff", "--cached", "--name-only").splitlines():
        if NEVER.search(name):
            raise Refused("%s is tracked or staged in the training folder; remove it from git before publishing" % name)
    staged = [n for n in _git(folder, "diff", "--cached", "--name-only").splitlines() if n]
    extra = [n for n in staged if n not in allow]
    if extra:
        raise Refused("other files are already staged (%s); unstage them first" % ", ".join(extra))
    present = [f for f in allow if os.path.exists(os.path.join(folder, f))]
    if not present:
        raise Refused("nothing to publish yet: build the dashboard first")
    _git(folder, "add", "--", *present)
    if not _git(folder, "diff", "--cached", "--name-only"):
        return "nothing changed since the last publish"
    _git(folder, "commit", "-q", "-m", message, "--", *present)
    _git(folder, "push", "-q", remote, "HEAD")
    return "pushed %d file(s) to %s (private)" % (len(present), repo)
