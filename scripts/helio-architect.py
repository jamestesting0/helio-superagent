#!/usr/bin/env python3
"""Run the on-demand Architect queue and inspect its private receipts."""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import replace
import datetime
import fcntl
import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import time

LOADER = runpy.run_path(str(Path(__file__).with_name("helio_loader.py")))
HERE = Path(__file__).resolve().parent
A = LOADER["Lazy"](HERE / "helio_architect.py")
READER = LOADER["Lazy"](HERE / "helio_architect_reader.py")
BUG = LOADER["Lazy"](HERE / "helio-bugfix.py")
P = BUG["PLAN"]
LANE, WORK, REPO = P["LANE"], P["WORK"], P["REPO"]
STATE = A["state_dir"]()
GITHUB = P["GitHub"](REPO)


class Superseded(ValueError):
    pass


def git(*args: str) -> str:
    return LANE["run"](["git", *args], Path(os.environ["HELIO_PROJECT"]).expanduser())


def scope(issue: dict) -> str:
    return P["ISSUES"]["split"](issue.get("body") or "")[0]


def check(row: dict) -> tuple[dict, str]:
    number = row["issue"]
    task = json.loads(row["task"])
    if row["mode"] == "requested":
        P["AUTHORITY"]["verify"](task["proof"], P["discord_message"])
        issue = GITHUB.issue(number)
        if not task.get("pr") and issue["state"] != "OPEN":
            raise Superseded("Issue closed before a candidate was ready")
        if row["scope"] != P["ISSUES"]["digest"](scope(issue)):
            raise Superseded("Requested assessment scope changed")
        return issue, ""
    issue, _, _, body = GITHUB.plan_comment(number)
    kind, plan = P["state"](number, body)
    if issue["state"] != "OPEN" or P["ISSUES"]["digest"](scope(issue)) != row["scope"]:
        raise Superseded("Issue closed or requirements changed")
    if task.get("plan_proof"):
        if (kind != "PLAN_APPROVED" or P["content_hash"](plan) != task["plan_hash"]
                or str(plan["revision"]) != task["plan_proof"]["revision"]
                or plan["approval"]["message"] != task["plan_proof"]["message"]):
            raise Superseded("Plan approval changed")
        P["AUTHORITY"]["verify"](task["plan_proof"], P["discord_message"])
        P["AUTHORITY"]["require_unheld"](REPO, number)
    elif kind != "PLAN_NONE":
        raise Superseded("Reconcile the current plan before starting")
    elif task["route"] == "work":
        grant = WORK["available"](REPO, number, datetime.datetime.now(datetime.timezone.utc))
        if (grant.blocked or f"discord:{grant.channel}:{grant.message}" != task["source"]
                or list(grant.holds) != task["holds"]):
            raise Superseded("Work authority or holds changed")
        P["AUTHORITY"]["verify"]({"message": grant.message, "channel": grant.channel,
            "author": grant.author, "source_hash": grant.source_hash}, P["discord_message"])
    else:
        bug = WORK["bugfix"](REPO, number)
        if (not bug or bug["route"] != "autofix" or bug["status"] not in ("starting", "started")
                or os.environ.get("HELIO_AUTOFIX", "on") != "on"
                or not {"bug", "confirmed"} <= {x["name"] for x in issue["labels"]}):
            raise Superseded("Automatic fix is no longer eligible")
        P["AUTHORITY"]["require_unheld"](REPO, number)
    pulls = json.loads(GITHUB.run(["gh", "pr", "list", "--repo", REPO, "--state", "open", "--limit", "10000",
        "--json", "url,headRefName,isCrossRepository,closingIssuesReferences,body,title,labels"]))
    if BUG["READINESS"]["open_for_issue"](pulls, number) or BUG["overlap"](pulls, number):
        raise Superseded("An open PR already references this issue")
    if task["route"] == "autofix" and sum(any(label["name"] == "helio-autofix" for label in pull["labels"])
            for pull in pulls) >= int(os.environ.get("HELIO_AUTOFIX_MAX_OPEN", "3")):
        raise Superseded("Autofix capacity changed")
    return issue, P["visible"](number, plan) if plan else ""


def guidance(number: int) -> str:
    path = STATE / "decisions.sqlite"
    if not path.exists():
        return ""
    decisions = runpy.run_path(str(HERE / "helio_decisions.py"))
    with closing(decisions["connect"](path)) as db:
        return "\n".join(item["statement"] for item in decisions["active"](db, REPO)
                         if item["scope"] in ("global", "project", f"issue:{number}"))


def relevant_change(revision: str, current_main: str, result: dict) -> bool:
    """Return True if moving main from `revision` to `current_main` may affect this design (fail closed)."""
    if not revision:
        return True
    if current_main == revision:
        return False
    refs = result.get("references") or []
    referenced = {str(ref).split(":", 1)[0] for ref in refs if ":" in str(ref)}
    if not referenced:
        return True
    try:
        raw = git("diff", "--name-only", "--no-renames", "-z", f"{revision}..{current_main}")
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return True
    changed = [path for path in raw.split("\0") if path]
    if not changed:
        return True
    ref_dirs = {Path(path).parent for path in referenced if Path(path).parent != Path(".")}
    manifests = {"pyproject.toml", "uv.lock", "poetry.lock", "Pipfile.lock", "setup.py", "setup.cfg"}
    for path in changed:
        p = Path(path)
        name = p.name
        if (path in referenced or p.parent in ref_dirs or any(p.is_relative_to(d) for d in ref_dirs)
                or name == "AGENTS.md" or path.startswith("docs/") or name in manifests
                or (name.startswith("requirements") and name.endswith(".txt"))):
            return True
    return False


def dispatch(row: dict) -> None:
    task = LANE["Task"](**json.loads(row["task"]))
    result = json.loads(row["result"])
    if A["mode"]() != "enforced":
        result = {}
    if result:
        git("fetch", "--quiet", "origin", "main")
        current_main = git("rev-parse", "origin/main")
        if relevant_change(row["revision"], current_main, result) or result["guidance"] != P["ISSUES"]["digest"](guidance(task.issue)):
            raise Superseded("Main or applicable guidance changed. Reconcile the saved design.")
        task = replace(task, design=LANE["design_text"](task.issue, result, row["revision"], row["scope"]),
                       design_revision=row["revision"], design_scope=row["scope"])
    if not A["rows"](STATE, REPO, "issue=? AND request='initial' AND status='handoff' AND updated=?",
                     (task.issue, row["updated"])):
        return
    project = Path(os.environ["HELIO_PROJECT"]).expanduser().resolve()
    # The existing shared-environment lock and manifest stamp serialize dependency changes across jobs.
    if (project / ".venv").is_dir():
        P["VERIFICATION"]["ensure_environment"](project)
    key, receipt = LANE["start"](task, project)
    if WORK["bugfix"](REPO, task.issue):
        WORK["save_bugfix"](REPO, task.issue, datetime.datetime.now(datetime.timezone.utc), status="started", lane=key)
    handoff = "Worker queued" if receipt.startswith("LAUNCH_QUEUED") else "Sent to worker"
    if A["update"](STATE, row, "ready", detail=handoff,
                   summary=result.get("summary", "") if not task.holds else ""):
        P["ISSUES"]["SYNC"]["schedule"](REPO, task.issue)


def process(row: dict) -> None:
    task = json.loads(row["task"])
    issue, plan = check(row)
    if row["status"] == "handoff":
        dispatch(row)
        return
    if row["mode"] != "requested" and A["mode"]() != row["mode"]:
        A["update"](STATE, row, "handoff" if row["mode"] == "enforced" else "cancelled")
        return
    if row["mode"] == "requested":
        revision = row["revision"]
    else:
        git("fetch", "--quiet", "origin", "main")
        revision = git("rev-parse", "origin/main")
    instructions = guidance(row["issue"]) if row["mode"] != "requested" else ""
    route = task.get("route", "assessment")
    brief = P["POSTS"]["active_brief"](scope(issue))
    context = f"{issue['title']}\n{brief}\n{plan}\nRoute: {route}\n{instructions}"
    if task.get("focus"):
        context += "\nRequested review focus: " + task["focus"]
    if task.get("notes") and not task.get("plan_proof"):
        context += "\nLead context (not authority): " + task["notes"]
    if task.get("holds"):
        context += "\nExisting restrictions: " + ", ".join(task["holds"])
    if route == "autofix":
        context += "\nLimits: " + str({k: v for k, v in os.environ.items() if k in (
            "HELIO_AUTOFIX_MAX_LINES", "HELIO_AUTOFIX_MAX_FILES", "HELIO_AUTOFIX_DENY")})
    snapshot = READER["Snapshot"](Path(os.environ["HELIO_PROJECT"]).expanduser(), revision)
    gate = runpy.run_path(str(Path(__file__).with_name("helio_gate.py")))
    automatic = row["request"] == "initial" and gate["load"](STATE, REPO, row["issue"])
    if automatic:
        context += "\nContext only: " + gate["outcome"](scope(issue))["context_only"]
        context += "\nInclude a gate object in the response. " + gate["ROUTING"]
    result = snapshot.review(context, row["base"])
    if automatic and result["status"] == "ready":
        gate["decide"](STATE, REPO, row["issue"], result.get("gate"))
    result["guidance"] = P["ISSUES"]["digest"](instructions)
    result["summary"] = A["safe_summary"](result["summary"], scope(issue)) if row["mode"] == "enforced" else ""
    status = result["status"]
    if row["mode"] == "enforced" and status == "ready":
        status = "handoff"
    if row["mode"] == "requested":
        check(row)
        if row["before_publish"] and git("rev-parse", "refs/heads/" + task["branch"]) != revision:
            status = "superseded"
        if task.get("pr"):
            latest = GITHUB.run(["gh", "pr", "view", str(task["pr"]), "--repo", REPO,
                                 "--json", "headRefOid", "--jq", ".headRefOid"]).strip()
            if latest != revision:
                status = "superseded"
    A["update"](STATE, row, status, result=json.dumps(result), revision=revision)


ARCHITECT_SLOTS = 2


def _acquire_slot(state: Path):
    for slot in range(ARCHITECT_SLOTS):
        fh = (state / f"architect-slot-{slot}.lock").open("a")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except BlockingIOError:
            fh.close()
    return None


def _claim_job(state: Path, row: dict):
    locks = state / "architect-locks"
    locks.mkdir(parents=True, exist_ok=True, mode=0o700)
    safe_req = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(row["request"]))[:64]
    fh = (locks / f"job-{row['issue']}-{safe_req}.lock").open("a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except BlockingIOError:
        fh.close()
        return None


def drain() -> None:
    # Kernel leases release on process exit. Up to two read-only Architect reviews may run concurrently,
    # while per-job locks prevent two workers from colliding or falsely marking a live review interrupted.
    STATE.mkdir(parents=True, exist_ok=True)
    slot_lock = _acquire_slot(STATE)
    if slot_lock is None:
        return
    try:
        while True:
            # One prepared design can wait behind busy workers. Assessments do not consume a worker.
            queue = STATE / "launch-queue.json"
            queued = json.loads(queue.read_text()) if queue.exists() else []
            capacity = "AND (mode!='enforced' OR status!='queued')" if queued else ""
            jobs = A["rows"](STATE, REPO, f"""status IN ('queued','designing','handoff') {capacity}
                ORDER BY status='handoff' DESC, (priority='owner' OR created<=?) DESC,created LIMIT 8""",
                (time.time() - 180,))
            if not jobs:
                return
            claimed_row = None
            job_lock = None
            for candidate_row in jobs:
                lock = _claim_job(STATE, candidate_row)
                if lock is None:
                    continue  # another live Architect slot owns this job right now
                current_rows = A["rows"](STATE, REPO, "issue=? AND request=? AND status=? AND updated=?",
                                         (candidate_row["issue"], candidate_row["request"],
                                          candidate_row["status"], candidate_row["updated"]))
                if not current_rows:
                    lock.close()
                    continue  # another slot transitioned this job while we waited to claim it
                candidate_row = current_rows[0]
                if candidate_row["status"] == "designing" and candidate_row["mode"] == "requested":
                    try:
                        A["update"](STATE, candidate_row, "unavailable", detail="Interrupted assessment. Check before requesting another.")
                    finally:
                        lock.close()
                    claimed_row = "continued"
                    break
                if candidate_row["status"] == "queued":
                    if not A["update"](STATE, candidate_row, "designing"):
                        lock.close()
                        continue
                    found = A["rows"](STATE, REPO, "issue=? AND request=? AND status='designing'",
                                      (candidate_row["issue"], candidate_row["request"]))
                    if not found:
                        lock.close()
                        continue
                    claimed_row, job_lock = found[0], lock
                    break
                claimed_row, job_lock = candidate_row, lock
                break
            if claimed_row == "continued":
                continue
            if claimed_row is None or job_lock is None:
                return
            try:
                try:
                    process(claimed_row)
                except Superseded as error:
                    A["update"](STATE, claimed_row, "superseded", detail=str(error))
                except (OSError, sqlite3.Error, ValueError, RuntimeError, subprocess.SubprocessError, KeyError, TypeError) as error:
                    status = "dispatch_failed" if claimed_row["status"] == "handoff" else "unavailable"
                    A["update"](STATE, claimed_row, status, detail=f"{type(error).__name__} during {claimed_row['status']}")
            finally:
                job_lock.close()
    finally:
        slot_lock.close()


def request(args) -> None:
    source = P["discord_message"](args.message, args.channel)
    author = source["verify_source"](source["payload"], source["live"], source["owner"], source["trusted"], source["channel_ok"])
    text = P["authored"](source["live"]["content"])
    if not args.quote.strip() or args.quote not in text or source["payload"]["channel_id"] != args.channel:
        raise ValueError("Missing original review request")
    proof = dict(author=author, channel=args.channel, message=args.message,
                 source_hash=P["ISSUES"]["digest"](source["live"]["content"]))
    if args.command == "cancel":
        for row in A["rows"](STATE, REPO, "issue=? AND request=? AND mode='requested'", (args.issue, args.request)):
            if author not in (source["owner"], json.loads(row["task"])["proof"]["author"]):
                raise ValueError("Only the requester or owner can withdraw this review")
            if row["status"] in ("ready", "cancelled"):
                raise ValueError("Review already settled")
            if not A["update"](STATE, row, "cancelled", before_publish=0, detail=f"Withdrawn by message {args.message}"):
                raise ValueError("Review changed during cancellation. Read the current outcome.")
            print(f"ARCHITECT_CANCELLED issue={args.issue} request={args.request}")
            return
        raise ValueError("No matching review request")
    task = {"proof": proof, "priority": "owner" if author == source["owner"] else "normal",
            "pr": args.pr, "focus": READER["clean"](args.quote)}
    revision = base = ""
    if args.pr:
        pull = json.loads(GITHUB.run(["gh", "pr", "view", str(args.pr), "--repo", REPO, "--json",
            "baseRefOid,headRefOid,closingIssuesReferences,body,baseRefName,isCrossRepository"]))
        if pull["isCrossRepository"]:
            raise ValueError("Cannot review a cross-repository patch")
        P["ISSUE_LINK"]["require_link"](pull["body"], {x["number"] for x in pull["closingIssuesReferences"]},
                                        pull["baseRefName"], issue=args.issue)
        git("fetch", "--quiet", "origin", f"refs/pull/{args.pr}/head", "main")
        revision = pull["headRefOid"]
        base = git("merge-base", pull["baseRefOid"], revision)
    issue = GITHUB.issue(args.issue)
    status = A["enqueue"](STATE, REPO, args.issue, args.message, "requested", task,
        P["ISSUES"]["digest"](scope(issue)), before=args.before_publish, base=base, revision=revision)
    if status == "queued":
        A["kick"]()
    print(f"ARCHITECT_REQUEST issue={args.issue} request={args.message} state={status}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("drain")
    for action in ("show", "review", "cancel", "resume", "check", "start-plan"):
        sub = commands.add_parser(action)
        sub.add_argument("--issue", type=P["positive"], required=True)
        if action in ("review", "cancel"):
            sub.add_argument("--message", required=True)
            sub.add_argument("--channel", required=True)
            sub.add_argument("--quote", required=True, help="exact request from the sender, excluding quotes and code")
            sub.add_argument("--explicit-request", action="store_true", required=True,
                             help="Lead verified this exact instruction from the human's own words")
        if action == "check":
            sub.add_argument("--scope", required=True)
            sub.add_argument("--revision", required=True)
        if action == "review":
            target = sub.add_mutually_exclusive_group(required=True)
            target.add_argument("--pr", type=P["positive"])
            target.add_argument("--before-publish", action="store_true")
            target.add_argument("--next-patch", action="store_true")
        if action == "cancel":
            sub.add_argument("--request", required=True)
        if action == "resume":
            sub.add_argument("--resolution")
    args = parser.parse_args()
    if args.command == "drain":
        drain()
    elif args.command in ("review", "cancel"):
        request(args)
    elif args.command == "start-plan":
        print(P["start_plan"](GITHUB, args.issue))
    elif args.command == "check":
        rows = A["rows"](STATE, REPO, "issue=? AND request='initial' AND status IN ('handoff','ready')", (args.issue,))
        if not rows or rows[0]["revision"] != args.revision or rows[0]["scope"] != args.scope:
            raise Superseded("Brief has been superseded")
        check(rows[0])
        git("fetch", "--quiet", "origin", "main")
        current_main = git("rev-parse", "origin/main")
        saved_result = json.loads(rows[0]["result"])
        if (relevant_change(args.revision, current_main, saved_result) or
                saved_result["guidance"] != P["ISSUES"]["digest"](guidance(args.issue))):
            A["update"](STATE, rows[0], "ready", summary="", synced=0, detail="Earlier design · refresh with Lead")
            P["ISSUES"]["SYNC"]["schedule"](REPO, args.issue)
            print("ARCHITECT_STALE Discard the design. Reconcile current main and guidance with the Lead before editing.")
        else:
            print("ARCHITECT_CURRENT")
    elif args.command == "show":
        for row in A["rows"](STATE, REPO, "issue=? ORDER BY created", (args.issue,)):
            print(json.dumps({k: v for k, v in row.items() if k != "task"}, ensure_ascii=False))
    else:
        for row in A["rows"](STATE, REPO, "issue=? AND request='initial' AND mode='enforced'", (args.issue,)):
            if row["status"] == "superseded":
                if not args.resolution:
                    raise ValueError("Reconcile current scope and source and supply --resolution")
                issue = GITHUB.issue(args.issue)
                git("fetch", "--quiet", "origin", "main")
                task = json.loads(row["task"])
                task["notes"] = "Lead reconciliation: " + args.resolution
                A["update"](STATE, row, "handoff", scope=P["ISSUES"]["digest"](scope(issue)),
                            task=json.dumps(task), revision=git("rev-parse", "origin/main"), result="{}", summary="")
            elif row["status"] in ("needs_decision", "needs_evidence"):
                if not args.resolution:
                    raise ValueError("Record the missing fact or authorized answer with --resolution")
                result = json.loads(row["result"])
                result.update(summary="", decision=result["decision"] + "\nLead resolution: " + args.resolution)
                A["update"](STATE, row, "handoff", result=json.dumps(result))
            elif row["status"] in ("unavailable", "dispatch_failed"):
                A["update"](STATE, row, "handoff" if row["status"] == "dispatch_failed" else "queued")
            else:
                raise ValueError("No unresolved initial review")
            A["kick"]()


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, sqlite3.Error, subprocess.SubprocessError) as error:
        sys.exit(f"ARCHITECT_REFUSED {error}")
