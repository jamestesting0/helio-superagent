# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Source-bound worker phase acknowledgment and custody; called by helio pr phase."""
from __future__ import annotations

from dataclasses import replace
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import stat
import time
from typing import Callable, TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from helio_pr_recovery_store import Data, Store, Wait

LOADER = runpy.run_path(str(Path(__file__).with_name("helio_loader.py")))
HERE = Path(__file__).resolve().parent
S = LOADER["Lazy"](HERE / "helio_pr_recovery_store.py")
V = LOADER["Lazy"](HERE / "helio_pr_verification.py")
AUTH = LOADER["Lazy"](HERE / "helio_pr_authority.py")
WORK = LOADER["Lazy"](HERE / "helio-work.py")
LINK = LOADER["Lazy"](HERE / "helio_issue_link.py")
FORMAT = LOADER["Lazy"](HERE / "helio_issue_format.py")
Runner = Callable[[list[str]], str]


class Lane(TypedDict, total=False):
    key: str
    job: str
    source: str
    revision: int
    pane: str
    launchState: str
    status: str
    cwd: str
    session: str
    phase: dict[str, str | int]
    closedAt: str
    receipt: dict[str, str]


def lane(store: Store, wait: Wait) -> Lane:
    key = wait.data["lane"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,60}", key) or ".." in key:
        raise S["Refused"]("invalid managed lane key")
    paths = [store.state / "lanes" / f"{key}.json", store.state / "lanes/archive" / f"{key}.json"]
    path = next((candidate for candidate in paths if candidate.is_file()), None)
    if path is None:
        raise S["Refused"]("managed lane record is missing")
    value: Lane = json.loads(path.read_text())
    if (value.get("key"), value.get("job"), value.get("source")) != (key, wait.job, wait.data["source"]):
        raise S["Refused"]("managed lane source or job binding changed")
    return value


def legacy_objective(wait: Wait) -> str:
    """The objective briefs issued before PHASE_SUPERSEDED existed; a goal created from one still starts its phase."""
    return (f"Complete Helio job {wait.job} phase {wait.generation}. "
            f"Execute this phase's generated brief, verify and publish through its authorized submit path, "
            f"then transfer external waiting with helio pr wait --issue {wait.issue} --generation {wait.generation} "
            "--verification VERIFIED_ID. Finish this worker goal only when "
            f"helio pr phase check --issue {wait.issue} --generation {wait.generation} prints "
            "PHASE_HANDED_OFF, PHASE_READY or PHASE_BLOCKED. Custody is not issue completion, merge or deployment authority.")


def objective(wait: Wait) -> str:
    return (f"Complete Helio job {wait.job} phase {wait.generation}. "
            f"Execute this phase's generated brief, verify and publish through its authorized submit path, "
            f"then transfer external waiting with helio pr wait --issue {wait.issue} --generation {wait.generation} "
            "--verification VERIFIED_ID. Finish this worker goal only when "
            f"helio pr phase check --issue {wait.issue} --generation {wait.generation} prints "
            "PHASE_HANDED_OFF, PHASE_READY, PHASE_BLOCKED, PHASE_REVIEW_PENDING or PHASE_SUPERSEDED. Custody is not issue completion, merge or "
            "deployment authority.")


def scope_bound(wait: Wait) -> bool:
    """Scope is the issue's current confirmed requirements until a verified handoff binds it; an authorized rework
    round reopens it until its own handoff."""
    return wait.data["verification"] is not None and not wait.data.get("rescope")


def bound_scope(wait: Wait) -> str | None:
    """The requirements digest the issue must keep: the handed-off scope, or during an authorized rework round the
    requirements that round was authorized for, so a later change is judged by its own source."""
    return wait.data.get("rescope") or (wait.data["scope"] if wait.data["verification"] is not None else None)


class IssueClosed(S["Refused"]):
    """The issue was closed while its PR is still open (an owner decision, never reopened automatically)."""


class ScopeChanged(S["Refused"]):
    """The issue's requirements no longer match the scope a handoff bound."""


def requirements(issue: dict) -> str:
    return FORMAT["digest"](FORMAT["split"](issue.get("body") or "")[0])


def access(store: Store, wait: Wait, run: Runner, *, merged: bool = False, issue_data: dict | None = None) -> None:
    issue = issue_data if issue_data is not None else json.loads(run(
        ["gh", "issue", "view", str(wait.issue), "--repo", store.repo, "--json", "state,body,labels"]))
    if issue["state"] != "OPEN" and not merged:
        raise IssueClosed("issue scope or open task identity changed: the issue is closed")
    if (wait.generation == 1 and not wait.data.get("started_session") and wait.data.get("design_scope")
            and requirements(issue) != wait.data["design_scope"]):
        raise ScopeChanged("queued brief no longer matches the issue scope")
    if bound_scope(wait) and not merged and requirements(issue) != bound_scope(wait):
        raise ScopeChanged("issue scope or open task identity changed: requirements differ from the authorized scope")
    AUTH["require_unheld"](store.repo, wait.issue)
    try:
        grant = WORK["available"](store.repo, wait.issue, datetime.datetime.now(datetime.timezone.utc), include_used=True)
    except WORK["Refused"]:
        grant = None
    if grant and (grant.holds or grant.blocked):
        raise S["Refused"]("requester holds or blocks this task")
    proof = wait.data["authority"]
    if proof is not None:
        AUTH["verify"](proof)
    elif wait.data["route"] == "autofix":
        if os.environ.get("HELIO_AUTOFIX", "on") != "on" or not {"bug", "confirmed"} <= {
                item["name"] for item in issue.get("labels", [])}:
            raise S["Refused"]("standing automatic-fix authority no longer applies")
    else:
        if grant is None or f"discord:{grant.channel}:{grant.message}" != (wait.data.get("request_source") or wait.data["source"]):
            raise S["Refused"]("recorded work source changed")
        AUTH["verify"]({"message": grant.message, "channel": grant.channel,
                        "author": grant.author, "source_hash": grant.source_hash})


def initialize(store: Store, task, key: str, branch: str, run: Runner) -> Wait:
    current = S["load"](store, task.issue)
    if current is not None:
        if current.data["source"] != task.source or current.job != f"issue-{task.issue}":
            raise S["Refused"](f"issue #{task.issue} is already managed as {current.job} from {current.data['source']}; "
                                f"inspect it with helio pr phase show --issue {task.issue}")
        return current
    issue = json.loads(run(["gh", "issue", "view", str(task.issue), "--repo", store.repo, "--json", "body"]))
    data: Data = {
        "lane": key, "source": task.source, "route": task.route, "title": task.title, "branch": branch,
        "scope": FORMAT["digest"](FORMAT["split"](issue.get("body") or "")[0]), "authority": None,
        "pr": None, "head": None, "base": None, "verification": None, "status": "starting", "terminal": False,
        "acknowledgment": None, "receipt": None, "started_session": None, "pending": None,
        "last_action": None, "intent": {"kind": "wake", "generation": 1, "observation": "initial"},
        "incidents": {}, "notices": [], "last_observation": None, "last_progress": time.time(),
    }
    if getattr(task, "design_scope", ""):
        if data["scope"] != task.design_scope:
            raise ScopeChanged("issue changed while dispatching the design")
        data["design_scope"] = task.design_scope
        data["design_revision"] = task.design_revision
    if getattr(task, "plan_proof", None):
        data["authority"] = task.plan_proof
    wait = S["Wait"](store.repo, task.issue, f"issue-{task.issue}", 1, 0, data)
    access(store, wait, run)
    return S["save"](store, wait)


def checkpoint(current: Lane) -> tuple[Path, str]:
    config_path = Path(os.environ.get("DORI_CONFIG", str(Path.home() / ".dori/elobot/config.json")))
    config = json.loads(config_path.read_text()) if config_path.is_file() else {}
    root = Path(config.get("sessionsDir", str(Path.home() / ".omo/agent/sessions"))).expanduser().resolve()
    session = current.get("session")
    if not session:
        raise S["Refused"]("worker has no registered session checkpoint")
    matches = [Path(session)] if "/" in session else list(root.rglob(f"*_{session}.jsonl"))
    if len(matches) != 1:
        raise S["Refused"]("worker checkpoint is missing or ambiguous")
    path = matches[0]
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or not path.resolve().is_relative_to(root):
        raise S["Refused"]("checkpoint is not an owned session file")
    with path.open() as source:
        header = json.loads(next(source))
    if header.get("type") != "session" or header.get("cwd") != current.get("cwd") or (
            "/" not in session and header.get("id") != session):
        raise S["Refused"]("checkpoint does not belong to this lane")
    return path, header["id"]


def start(store: Store, wait: Wait, run: Runner) -> Wait:
    access(store, wait, run)
    current = lane(store, wait)
    if current.get("phase") != {"owner": "helio-pr", "version": 1, "generation": wait.generation}:
        raise S["Refused"]("worker generation does not match its registered phase")
    if current.get("status", "working") not in ("working", "not-done"):
        raise S["Refused"]("worker is not in an active phase")
    if wait.data.get("design_revision") and wait.generation == 1 and not wait.data.get("started_session"):
        checked = run(["helio", "architect", "check", "--issue", str(wait.issue), "--revision", wait.data["design_revision"],
                       "--scope", wait.data["design_scope"]]).strip()
        if checked.startswith("ARCHITECT_STALE "):
            print(checked)
        elif checked != "ARCHITECT_CURRENT":
            raise S["Refused"]("queued design could not be verified")
    path, session = checkpoint(current)
    goal = None
    with path.open() as source:
        for line in source:
            entry = json.loads(line)
            message = entry.get("message", {})
            if (message.get("role") == "toolResult" and message.get("toolName") in ("create_goal", "update_goal")
                    and not message.get("isError")):
                observed = (message.get("details") or {}).get("goal")
                if observed is not None:
                    goal = observed
    if not goal or (goal.get("threadId"), goal.get("status")) != (session, "active") or goal.get("objective") not in (
            objective(wait), legacy_objective(wait), objective(wait).replace(", PHASE_REVIEW_PENDING", "")):
        raise S["Refused"]("create the exact active phase goal directly before acknowledging phase start")
    if wait.data["started_session"] == session:
        return wait
    intent = wait.data["intent"]
    if intent is None or intent["kind"] != "wake" or intent["generation"] != wait.generation:
        raise S["Refused"]("this phase has no pending wake intent")
    return S["save"](store, replace(wait, data={
        **wait.data, "started_session": session, "status": "implementing",
        "last_action": intent["observation"], "pending": None, "intent": None, "last_progress": time.time(),
    }))


def require_relationship(pull: dict, issue: int) -> None:
    try:
        LINK["require_link"](pull.get("body") or "", {item["number"] for item in pull["closingIssuesReferences"]},
                            pull["baseRefName"], issue=issue)
    except LINK["Refused"] as error:
        raise S["Refused"](str(error)) from error


def recover_receipt(store: Store, wait: Wait, run: Runner) -> str:
    """Recover a lost response only after the journaled publication and visuals have landed."""
    with store.operations() as db:
        row = db.execute("""SELECT v.id,v.status,v.pr,o.completed,o.after_body,o.change
            FROM pr_verifications v LEFT JOIN operations o ON o.id=v.operation AND o.repo=v.repo
            WHERE v.repo=? AND v.issue=? AND v.branch=? ORDER BY v.rowid DESC LIMIT 1""",
            (store.repo, wait.issue, wait.data["branch"])).fetchone()
        if not row or row[1] != "published" or row[3] != 1 or not row[4] or not row[5]:
            raise S["Refused"]("no completed publication for this worker phase")
        change = json.loads(row[5])
        if change.get("verification") != row[0] or change.get("url") != row[2]:
            raise S["Refused"]("publication does not identify this verification")
        context = V["bound"](db, store.repo, change)["context"]
    if context["generation"] != wait.generation or context["issue"] != wait.issue:
        raise S["Refused"]("publication belongs to another phase")
    visuals = runpy.run_path(str(HERE / "helio_visual_review.py"))
    if visuals["pending"](context["branch"], context["head"]):
        raise S["Refused"]("visual publication is incomplete")
    current = run(["gh", "api", f"repos/{store.repo}/branches/main", "--jq", ".commit.sha"]).strip()
    if current != context["base"]:
        raise S["Refused"]("main changed since publication")
    pull = json.loads(run(["gh", "pr", "view", row[2], "--repo", store.repo, "--json", "body"]))
    if pull.get("body") != row[4]:
        raise S["Refused"]("published report changed")
    if change.get("plan_body"):
        plan = runpy.run_path(str(HERE / "helio-plan.py"))
        data = plan["parse"](change["plan_body"])
        data["status_note"] = f"implemented in {row[2]}"
        issue = json.loads(run(["gh", "issue", "view", str(wait.issue), "--repo", store.repo, "--json", "comments"]))
        if not any(item.get("body") == plan["render"](wait.issue, data) for item in issue["comments"]):
            raise S["Refused"]("approved plan changed after publication")
    return row[0]


def handoff(store: Store, wait: Wait, identity: str, run: Runner) -> Wait:
    if wait.data["started_session"] is None:
        raise S["Refused"]("phase start has not been acknowledged")
    if wait.data.get("blocked"):
        raise S["Refused"]("this phase has a recorded blocker; clear it with helio work unblock first")
    if identity == "recover":
        identity = recover_receipt(store, wait, run)
    evidence = V["read"](store, identity)
    context = evidence["context"]
    if (context["issue"], context["job"], context["branch"]) != (wait.issue, wait.job, wait.data["branch"]):
        raise S["Refused"]("verification belongs to another task")
    if bound_scope(wait) and context["scope"] != bound_scope(wait):
        raise S["Refused"]("verification belongs to another scope than the one this phase is authorized for")
    if context["generation"] != wait.generation and wait.data["verification"] != identity:
        raise S["Refused"]("verification belongs to another phase")
    if wait.data["acknowledgment"] == wait.generation and wait.data["verification"] != identity:
        raise S["Refused"]("this phase was already handed off with another verification; its receipt is final")
    with store.operations() as db:
        pr = db.execute("SELECT pr FROM pr_verifications WHERE id=?", (identity,)).fetchone()[0]
    # The first handoff binds the scope that submit verified and published; access() then rechecks it live.
    updated = replace(wait, data={**wait.data, "authority": context["authority_proof"], "scope": context["scope"],
                                  "verification": identity})
    access(store, updated, run)
    pull = json.loads(run(["gh", "pr", "view", pr, "--repo", store.repo, "--json",
                           "state,headRefOid,headRefName,baseRefName,isCrossRepository,body,closingIssuesReferences"]))
    if (pull["state"], pull["headRefOid"], pull["headRefName"], pull["baseRefName"], pull["isCrossRepository"]) != (
            "OPEN", context["head"], context["branch"], "main", False):
        raise S["Refused"]("canonical PR no longer represents this verified task")
    require_relationship(pull, wait.issue)
    current = lane(store, wait)
    tree = current["cwd"]
    dirty = run(["git", "-C", tree, "status", "--porcelain", "--untracked-files=all"])
    head = run(["git", "-C", tree, "rev-parse", "HEAD"]).strip()
    remote = run(["git", "-C", tree, "ls-remote", "--heads", "origin", f"refs/heads/{context['branch']}"]).split()
    if dirty.strip() or head != context["head"] or not remote or remote[0] != head:
        raise S["Refused"]("worktree is not the clean, pushed and tested head")
    project = Path(os.environ["HELIO_PROJECT"]).expanduser().resolve()
    if V["snapshot"](project, head, V["PROOF"]["RUNNER"]) != evidence["suite"]["inputs"]:
        raise S["Refused"]("verification environment changed before custody acknowledgment")
    receipt = hashlib.sha256(f"{store.repo}:{wait.issue}:{wait.generation}:{identity}:{pr}".encode()).hexdigest()
    updated = replace(updated, data={
        **updated.data, "pr": pr, "head": head, "base": context["base"], "verification": identity,
        "acknowledgment": wait.generation, "receipt": receipt, "intent": None, "handed_at": time.time(),
        "review": context.get("review"), "feedback_resolved": context.get("feedback"),
        "rescope": None, "scope_grant": None, "expected_head": None,
    })
    return S["save"](store, S["notice"](updated, "waiting", "Implementation verified; controller owns CI waiting", time.time()))


def block(store: Store, wait: Wait, reason: str, stage: str, question: str | None, now: float,
          need: str | None = None, probe: str | None = None) -> Wait:
    """Record a worker blocker; it never creates a PR, receipt or readiness. need="clarification" marks a how-to question
    the lead may answer within the task's existing authority; anything else needs the requester or the owner."""
    if wait.data["terminal"] or wait.data["acknowledgment"] == wait.generation:
        raise S["Refused"]("this phase was already handed off; the controller owns it")
    current = wait.data.get("blocked")
    if current:
        # The documented flow blocks first, asks, then blocks again with --question: link that question to the
        # existing blocker (it was silently dropped before) so its answer clears it and the staff clock applies.
        if question and not current.get("question") and current.get("stage") != "controller":
            return S["save"](store, S["notice"](replace(wait, data={**wait.data, "blocked": {**current, "question": question}}),
                                                "decision", f"Worker blocker linked to question {question}", now))
        return wait
    blocked = {"reason": reason, "at": now, "stage": stage, "question": question, **({"need": need} if need else {}),
               **({"probe": probe} if probe else {})}  # the check an environment repair must make pass
    return S["save"](store, S["notice"](replace(wait, data={**wait.data, "blocked": blocked}),
                                        "decision", f"Worker blocked ({stage}): {reason}", now))


def unblock(store: Store, wait: Wait, evidence: str, now: float, deliver: bool = False) -> Wait:
    """Clear a recorded blocker. A live worker continues its generation; a released one gets one new wake. With
    deliver (a lead's answer), the worker always gets a new wake whose brief carries the evidence."""
    if not wait.data.get("blocked"):
        return wait
    current = lane(store, wait)
    status = "closed" if current.get("closedAt") else current.get("status", "working")
    live = not deliver and status in ("working", "not-done", "paused") and current.get("pane") and current.get("launchState") == "started"
    data = {**wait.data, "blocked": None}
    if live:
        updated = replace(wait, data=data)
    else:
        intent = {"kind": "wake", "observation": f"blocker cleared: {evidence}", "generation": wait.generation + 1}
        if data.get("expected_head"):  # still the moved-branch round; without it the next poll asks the owner (issue 68)
            intent["expected_head"] = data["expected_head"]
        updated = replace(wait, generation=wait.generation + 1, data={
            **data, "status": "starting", "acknowledgment": None, "started_session": None, "intent": intent,
        })
    return S["save"](store, S["notice"](updated, "decision", f"Blocker cleared by {evidence}", now))
