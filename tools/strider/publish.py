"""Optional publish step: commit allowlisted files in the training folder and push to a private remote.

Off by default. The training folder must already be a git repository whose remote the runner set up.

- Where it pushes: every URL `git push REMOTE` would push to, resolved the way git resolves them (pushurl,
  pushInsteadOf, several URLs). Each must be a GitHub repository that `gh` confirms is private; anything
  else, or anything that cannot be confirmed, is a refusal. The URLs are resolved again just before the
  push and must not have changed.
- What it sends: a push sends history, not only the current files. Every commit that would be sent is
  checked, and if any of them ever added or removed a forbidden file (tokens, strength-health.json, raw
  Garmin data), it refuses and says which commit. It never rewrites the runner's history.
- It only ever stages files on an explicit allowlist.
- A push that failed is retried on the next run: the last commit pushed to each URL is remembered, so
  "nothing changed" is said only when every destination already has HEAD.
"""

import json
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


def push_urls(folder, remote):
    """Every URL `git push REMOTE` sends to, after pushurl and pushInsteadOf (git's own resolution)."""
    out = _git(folder, "remote", "get-url", "--push", "--all", remote, check=False)
    return [u for u in out.splitlines() if u.strip()]


def _record_path(folder):
    gd = _git(folder, "rev-parse", "--git-dir")
    return os.path.join(gd if os.path.isabs(gd) else os.path.join(folder, gd), "strider-published.json")


def _records(folder):
    try:
        with open(_record_path(folder)) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _save_records(folder, records):
    path = _record_path(folder)
    with open(path + ".tmp", "w") as fh:
        json.dump(records, fh, indent=1)
    os.replace(path + ".tmp", path)


def outgoing(folder, since):
    """Commits HEAD would send to a destination whose last known commit is `since` (None: all of history)."""
    if since and subprocess.run(["git", "-C", folder, "merge-base", "--is-ancestor", since, "HEAD"],
                                capture_output=True).returncode == 0:
        return [c for c in _git(folder, "rev-list", "HEAD", "--not", since).splitlines() if c]
    return [c for c in _git(folder, "rev-list", "HEAD").splitlines() if c]


def forbidden_in_history(folder, commits):
    """(commit, subject, path) for the first commit in `commits` that added, changed or removed a forbidden path."""
    for c in commits:
        paths = _git(folder, "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "-m", c).splitlines()
        bad = [p for p in paths if p and NEVER.search(p)]
        if bad:
            return c, _git(folder, "log", "-1", "--format=%s", c), bad[0]
    return None


def verify(folder, remote, visibility, repo_of):
    """[(url, owner/name)] for every push destination, each confirmed private. Raises Refused otherwise."""
    urls = push_urls(folder, remote)
    if not urls:
        raise Refused("no git remote named %r in the training folder" % remote)
    out = []
    for url in urls:
        repo = repo_of(url)
        if not repo:
            raise Refused("git would push to %s, which is not a GitHub repository; only GitHub remotes are "
                          "supported, because each destination must be confirmed private first (check the "
                          "remote's url, pushurl and any pushInsteadOf setting)" % url)
        seen = visibility(repo)
        if seen != "PRIVATE":
            raise Refused("%s is %s; publishing needs a private repository" % (
                repo, seen.lower() if seen else "of unknown visibility (is the gh command installed and signed in?)"))
        out.append((url, repo))
    return out


def publish(folder, remote="origin", what="dashboard", visibility=gh_visibility, message="Refresh training dashboard",
            repo_of=None):
    """Commit the allowlisted files that exist and push. Returns a short report string. Raises Refused.
    repo_of maps a push URL to owner/name (github_repo by default; tests pass a stand-in for a local remote)."""
    repo_of = repo_of or github_repo
    if _git(folder, "rev-parse", "--is-inside-work-tree", check=False) != "true":
        raise Refused("the training folder is not a git repository; set one up with a private remote first")
    dests = verify(folder, remote, visibility, repo_of)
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
    committed = bool(_git(folder, "diff", "--cached", "--name-only"))
    if committed:
        _git(folder, "commit", "-q", "-m", message, "--", *present)
    head = _git(folder, "rev-parse", "HEAD")
    records = _records(folder)
    todo = [(url, repo) for url, repo in dests if records.get(url) != head]
    if not todo:
        return "nothing changed since the last publish"
    for url, _ in todo:
        hit = forbidden_in_history(folder, outgoing(folder, records.get(url)))
        if hit:
            raise Refused("commit %s (%s) touches %s, and a push sends that commit's contents with the history "
                          "even though the file is gone now. Strider never rewrites your history: remove it yourself "
                          "(for example with git filter-repo) or publish from a new repository, then try again."
                          % (hit[0][:10], hit[1], hit[2]))
    if push_urls(folder, remote) != [u for u, _ in dests]:
        raise Refused("the remote's push URLs changed while publishing; nothing was pushed")
    r = subprocess.run(["git", "-C", folder, "push", "-q", remote, "HEAD"], capture_output=True, text=True)
    if r.returncode != 0:
        detail = ((r.stderr or r.stdout).strip().splitlines() or ["no message"])[-1][:160]
        raise Refused("push failed (%s); the commit is kept and the next publish tries again" % detail)
    for url, _ in dests:
        records[url] = head
    _save_records(folder, records)
    repos = sorted(set(repo for _, repo in dests))
    return "pushed %s to %s (private)" % ("%d file(s)" % len(present) if committed else "an earlier commit",
                                          ", ".join(repos))
