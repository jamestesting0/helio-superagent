"""Read-only PR readiness, shared by explicit inspection and the follow-up watch."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
import os
import sqlite3
import json
from pathlib import Path
import re
import runpy
import subprocess
from typing import Final, TypedDict

FIELDS: Final = ("number,url,state,headRefName,headRefOid,baseRefName,baseRefOid,"
                 "isCrossRepository,isDraft,mergeable,mergeStateStatus,statusCheckRollup,closingIssuesReferences")
Runner = Callable[[list[str]], str]


class Check(TypedDict, total=False):
    name: str
    context: str
    conclusion: str | None
    status: str
    state: str
    detailsUrl: str
    targetUrl: str


class Reference(TypedDict):
    number: int


class Pull(TypedDict):
    number: int
    url: str
    state: str
    headRefName: str
    headRefOid: str
    baseRefName: str
    baseRefOid: str
    isCrossRepository: bool
    isDraft: bool
    mergeable: str
    mergeStateStatus: str
    statusCheckRollup: list[Check] | None
    closingIssuesReferences: list[Reference]


class DetailedPull(Pull, total=False):
    body: str


class Observation(TypedDict):
    number: int
    url: str
    branch: str
    head: str
    base: str
    repair: list[str]
    waiting: list[str]
    read: str


def current_main(repo: str, run: Runner) -> str:
    base = run(["gh", "api", f"repos/{repo}/branches/main", "--jq", ".commit.sha"]).strip()
    if not re.fullmatch(r"[0-9a-f]{40}", base):
        raise RuntimeError("current main revision is unavailable")
    return base


def review_wait(repo: str, url: str, head: str) -> str:
    """Also cover raw PR-number checks and the custody-off watcher."""
    path = Path(os.environ.get("DORI_STATE_DIR", str(Path.home() / ".dori/elobot/state"))) / "issue-updates.sqlite"
    if not path.exists():
        return ""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "pr_waits" in tables:
            row = db.execute("SELECT data FROM pr_waits WHERE repo=? AND json_extract(data,'$.pr')=?", (repo,url)).fetchone()
            if row:
                wait = json.loads(row[0])
                if wait.get("feedback_pending") or wait.get("feedback_id") != wait.get("feedback_resolved"):
                    return "reconciling current feedback"
        if "gate_jobs" in tables:
            row = db.execute("SELECT data FROM gate_jobs WHERE repo=? AND pr=?", (repo,url)).fetchone()
            if row and (job := json.loads(row[0]))["mode"] == "enforced":
                if job.get("prepared") or job.get("head") != head:
                    return "waiting for reviewed publication"
                verified = db.execute("""SELECT record FROM pr_verifications WHERE repo=? AND pr=? AND head=?
                    AND status='published' ORDER BY published_at DESC LIMIT 1""", (repo,url,head)).fetchone()
                if not verified or json.loads(verified[0])["context"].get("gate") != job.get("current"):
                    return "no current reviewed publication"
    return ""


def inspect(repo: str, pull: Pull, run: Runner) -> tuple[str, Observation]:
    """Bind readiness to the immutable head/base pair observed on GitHub."""
    checker = runpy.run_path(str(Path(__file__).with_name("release-check.py")))
    repair: list[str] = []
    waiting: list[str] = []
    base, head = pull["baseRefOid"], pull["headRefOid"]
    # Being behind main is not a repair: `helio merge` tests the exact combination with current main before merging.
    if pull["isDraft"]:
        waiting.append("draft PR")
    try:
        checker["require_mergeable"](pull["mergeable"], pull["mergeStateStatus"])
    except checker["Refused"] as error:
        target = waiting if pull["mergeable"] == "UNKNOWN" else repair
        target.append(str(error))
    try:
        checker["require_passing"](pull["statusCheckRollup"])
    except checker["Refused"] as error:
        reason = str(error)
        target = waiting if reason.startswith("PR checks still running:") else repair
        target.append(reason)
    if runpy.run_path(str(Path(__file__).with_name("helio_visual_review.py")))["pending"](pull["headRefName"], head):
        repair.append("the visual review comment for this head was not posted; rerun helio pr submit (or helio autofix submit)")
    observation: Observation = {
        "number": pull["number"], "url": pull["url"], "branch": pull["headRefName"],
        "head": head, "base": base, "repair": repair, "waiting": waiting,
        "read": f"helio pr check --number {pull['number']}",
    }
    if reason := review_wait(repo, pull["url"], head):
        waiting.append(reason)
        return "FOLLOWUP_PR_WAIT", observation
    if repair:
        return "FOLLOWUP_PR_REPAIR", observation
    if waiting:
        return "FOLLOWUP_PR_WAIT", observation
    return "FOLLOWUP_PR_READY", observation


def check(repo: str, number: int, run: Runner) -> str:
    pull: Pull = json.loads(run(["gh", "pr", "view", str(number), "--repo", repo, "--json", FIELDS]))
    if pull["state"] != "OPEN" or pull["baseRefName"] != "main" or pull["isCrossRepository"]:
        raise RuntimeError("PR is not open against canonical main; inspect its current target")
    prefix, observation = inspect(repo, {**pull, "baseRefOid": current_main(repo, run)}, run)
    return f"{prefix} {json.dumps(observation)}"


def canonical_branches(issue: int) -> tuple[str, str]:
    return f"helio/issue-{issue}", f"helio/autofix-{issue}"


def open_for_issue(pulls: list[dict], issue: int) -> list[dict]:
    """Open canonical Helio PRs implementing this issue, by task branch or closing reference."""
    return [pull for pull in pulls if pull["headRefName"].startswith("helio/") and not pull.get("isCrossRepository")
            and (pull["headRefName"] in canonical_branches(issue)
                 or any(ref.get("number") == issue for ref in pull.get("closingIssuesReferences") or []))]


def for_issue(repo: str, issue: int, run: Runner) -> str:
    """Readiness of the issue's PR; a merged canonical PR still counts as delivered work."""
    pulls = json.loads(run(["gh", "pr", "list", "--repo", repo, "--state", "open", "--base", "main",
                            "--limit", "10000", "--json", FIELDS]))
    found = open_for_issue(pulls, issue)
    if found:
        prefix, observation = inspect(repo, {**found[0], "baseRefOid": current_main(repo, run)}, run)
        return f"{prefix} {json.dumps(observation)}"
    for branch in canonical_branches(issue):
        merged = json.loads(run(["gh", "pr", "list", "--repo", repo, "--state", "merged", "--head", branch,
                                 "--json", "number,url"]))
        if merged:
            return f"PR_MERGED {json.dumps({'issue': issue, 'number': merged[0]['number'], 'url': merged[0]['url']})}"
    return f"PR_NONE {json.dumps({'issue': issue})}"


def watch(repo: str, run: Runner, excluded: set[int] | None = None,
          *, pulls: list[Pull] | None = None, base: str | None = None) -> list[str]:
    """Repeat unresolved observations; current GitHub state is the durable source."""
    try:
        if pulls is None:
            pulls = json.loads(run(["gh", "pr", "list", "--repo", repo, "--state", "open",
                                    "--base", "main", "--limit", "10000", "--json", FIELDS]))
        managed = [pull for pull in pulls if pull["headRefName"].startswith("helio/") and not pull["isCrossRepository"]]
        if excluded:
            managed = [pull for pull in managed if not any(open_for_issue([pull], issue) for issue in excluded)]
        if not managed:
            return []
        if base is None:
            base = current_main(repo, run)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        return [f"FOLLOWUP_WARN PR inspection unavailable: {error}".replace("\n", " ")[:1000]]
    lines = []
    for pull in managed:
        try:
            prefix, observation = inspect(repo, {**pull, "baseRefOid": base}, run)
            summary = {key: observation[key] for key in ("number", "head", "base", "read")}
            summary["preview"] = "; ".join(observation["repair"] + observation["waiting"])[:300]
            lines.append(f"{prefix} {json.dumps(summary)}")
        except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            lines.append(f"FOLLOWUP_WARN pr={pull['number']} readiness unavailable: {error}".replace("\n", " ")[:1000])
    return lines
