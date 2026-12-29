# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""One controller owns managed PR waiting; run by helio followups check/watch."""
from __future__ import annotations

from contextlib import closing
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import runpy
import time
from typing import Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from helio_pr_recovery_store import Store, Wait
    from helio_pr_readiness import DetailedPull

LOADER = runpy.run_path(str(Path(__file__).with_name("helio_loader.py")))
HERE = Path(__file__).resolve().parent
S = LOADER["Lazy"](HERE / "helio_pr_recovery_store.py")
P = LOADER["Lazy"](HERE / "helio_pr_phase.py")
CI = LOADER["Lazy"](HERE / "helio_pr_recovery_ci.py")
A = LOADER["Lazy"](HERE / "helio_pr_recovery_actions.py")
READINESS = LOADER["Lazy"](HERE / "helio_pr_readiness.py")
SYNC = LOADER["Lazy"](HERE / "helio_issue_sync.py")
E = LOADER["Lazy"](HERE / "helio_pr_escalation.py")
POLICY = LOADER["Lazy"](HERE / "helio_runtime_policy.py")
GATE = P["V"]["GATE"]
Runner = Callable[[list[str]], str]
FIELDS = READINESS["FIELDS"] + ",body"


def admitted(home: Path | None = None) -> bool:
    path = (home or Path.home()) / ".dori/elobot/policy/lane-settings.json"
    if not path.is_file():
        return False
    return json.loads(path.read_text()).get("prCustody") is True


def exact_pull(store: Store, wait: Wait, run: Runner, *, open_pulls: list[dict] | None = None) -> DetailedPull:
    pull = json.loads(run(["gh", "pr", "view", wait.data["pr"], "--repo", store.repo, "--json", FIELDS]))
    if (pull.get("url"), pull.get("headRefName"), pull.get("baseRefName"), pull.get("isCrossRepository")) != (
            wait.data["pr"], wait.data["branch"], "main", False):
        raise S["Refused"]("canonical PR identity changed; reconcile its authorized publication")
    P["require_relationship"](pull, wait.issue)
    candidates = open_pulls if open_pulls is not None else json.loads(run(
        ["gh", "pr", "list", "--repo", store.repo, "--state", "open", "--base", "main", "--limit", "10000",
         "--json", "number,url,headRefName,isCrossRepository,closingIssuesReferences"]))
    if any(item["url"] != wait.data["pr"] for item in READINESS["open_for_issue"](candidates, wait.issue)):
        raise S["Refused"]("another canonical PR implements this issue; publication identity needs review")
    return pull


def wake_ready(store: Store, wait: Wait, run: Runner) -> None:
    if wait.data["pr"] is None:
        return  # Initial implementation has no publication to reconcile yet.
    pull = exact_pull(store, wait, run)
    # A re-verify round is bound to the exact moved head it must reconcile; nothing else may be woken against.
    accepted = (wait.data["intent"] or {}).get("expected_head") or wait.data["head"]
    if pull["state"] != "OPEN" or pull["headRefOid"] != accepted:
        raise S["Refused"]("canonical PR changed or is no longer open; repair wake refused")


def actionable(store: Store, wait: Wait, run: Runner, key: str, detail: str, now: float) -> Wait:
    attempts = dict(wait.data.get("attempts") or {})
    if wait.data["last_action"] == key:
        attempts[key] = attempts.get(key, 1) + 1
        if attempts[key] > 2:
            wait = E["escalate"](store, replace(wait, data={**wait.data, "attempts": attempts}), "repair-exhausted",
                                 f"Two repair rounds did not change this observation: {detail[:400]}", now)
            return S["save"](store, replace(wait, data={**wait.data, "escalation": {**wait.data["escalation"], "observation": key}}))
        detail = (f"{detail}. Your previous attempt did not change this observation; diagnose the cause first and "
                  "try a different approach.")
    if wait.data["pending"] != key or attempts != (wait.data.get("attempts") or {}):
        wait = S["save"](store, S["notice"](replace(wait, data={**wait.data, "pending": key, "attempts": attempts,
                                                               "last_action": None}), "repair", detail, now))
    return A["dispatch"](store, wait, run, now)


def repair(before: Wait, after: Wait) -> tuple[Wait, E["Condition"]]:
    """A repair that could not start (the worker is still busy) is a bounded stop, not a silent retry."""
    if after.generation > before.generation or (after.data.get("escalation") or {}).get("question"):
        return after, None
    return after, ("stalled", "an approved repair is waiting for the worker to be released: "
                   + (after.data.get("release_refusal") or "dispatch did not start"))


def recorded_update(store: Store, issue: int, digest: str) -> dict | None:
    """The newest completed Helio write that set the requirements, with its stored source, when it produced this digest.
    Status, label and sync writes that keep the requirements and name no source never hide it; an older write that
    happened to produce the same text never lends its source to a later edit made outside Helio."""
    with store.operations() as db:
        rows = db.execute("SELECT before_body,after_body,change FROM operations WHERE repo=? AND issue=? AND completed=1 "
                          "ORDER BY rowid DESC", (store.repo, issue)).fetchall()
    for before, after, raw in rows:
        change = json.loads(raw)
        if (P["requirements"]({"body": before}) == P["requirements"]({"body": after})
                and not change.get("source") and not change.get("unsourced")):
            continue
        return change if P["requirements"]({"body": after}) == digest else None
    return None


def requirements_changed(store: Store, wait: Wait, run: Runner, digest: str, now: float) -> tuple[Wait, E["Condition"]]:
    """R1: a change after handoff sourced by the owner or a currently trusted user reworks the PR automatically (owner
    direction after issue 68); it may add scope."""
    change = recorded_update(store, wait.issue, digest)
    source = (change or {}).get("source") or {}
    settings = POLICY["values"](os.environ)
    owner = settings.get("DORI_DISCORD_OWNER_ID", "")
    staff = {owner, *settings.get("DORI_DISCORD_TRUSTED_IDS", "").split(",")} - {""}
    authorized = wait.data.get("scope_grant") == digest or source.get("author") in staff
    note = ((change or {}).get("note") or "").strip()[:300]
    if not authorized and change is None:
        wait = S["save"](store, S["notice"](wait, "decision",
            f"Issue #{wait.issue} was edited outside Helio after handoff. Review it (helio issue show {wait.issue}) and "
            f"adopt it with helio issue update --issue {wait.issue} --adopt SHA --body-file F --note-file F "
            "--question QID (or --message M --channel C); a change from the owner or a trusted user starts a rework round", now))
        return wait, ("stalled", "issue requirements edited outside Helio after handoff")
    if not authorized:
        who = source.get("author") and f"<@{source['author']}>" or "an unverified source"
        return E["escalate"](store, wait, "scope-authority",
            f"The requirements changed after the PR was handed off, from {who}: {note or 'no note'}. "
            "Including them reworks this PR; otherwise they move to a related issue and this PR keeps the original "
            "requirements.", now), None
    reworked = list(wait.data.get("reworked") or [])
    request = digest + (":" + str(source["id"]) if source.get("id") else "")
    if request in reworked:
        return E["escalate"](store, wait, "repair-exhausted",
            "The worker returned from the requirements rework round without handing off the updated requirements.", now), None
    delivery = {}
    if source.get("kind") == "message" and source.get("channel") and not wait.data.get("feedback_pending"):
        delivery["targets"] = [{"channel": source["channel"], "message": source["id"], "request": request}]
    wait = S["save"](store, replace(wait, data={**wait.data, **delivery, "rescope": digest, "reworked": [*reworked, request]}))
    return repair(wait, actionable(store, wait, run, "scope:" + request,
                      f"Requirements changed after handoff: {note or 'staff decision'}. Update this PR to the current "
                      "requirements, verify and submit again.", now))


def guarded_access(store: Store, wait: Wait, run: Runner, now: float, *, merged: bool = False,
                   issue_data: dict | None = None) -> tuple[Wait, bool, E["Condition"]]:
    """R7: a closed issue is an owner decision; lost authority is a bounded stop; a requester hold is a legitimate wait."""
    try:
        P["access"](store, wait, run, merged=merged, issue_data=issue_data)
        return wait, True, None
    except P["IssueClosed"]:
        return E["escalate"](store, wait, "issue-closed",
            f"Issue #{wait.issue} was closed while its PR is open. Continuing means a linked follow-up issue; "
            "the closed issue stays as it is.", now), False, None
    except P["ScopeChanged"]:
        raise
    except (P["S"]["Refused"], P["AUTH"]["Refused"]) as error:
        if any(text in str(error) for text in ("requester holds or blocks this task", "Held by the requester")):
            return S["save"](store, S["notice"](wait, "held", f"Held at the requester's request: {error}", now)), False, None
        # Possibly transient (a failed read): it clears when access passes again, and reaches the owner at 90 minutes.
        wait = S["save"](store, S["notice"](wait, "held", f"Controller inspection unavailable: {error}", now))
        return wait, False, ("authority", f"The work's authority does not verify: {error}")


def worker_condition(store: Store, wait: Wait, run: Runner, current: dict, now: float) -> tuple[Wait, E["Condition"]]:
    if current.get("status", "working") != "working" or not current.get("pane") or not current.get("cwd"):
        return wait, ("stalled", f"the unfinished phase has no active worker (lane {current.get('status', 'working')})")
    try:
        checkpoint, _ = P["checkpoint"](current)
    except P["S"]["Refused"]:
        checkpoint = None
    wait, condition = E["worker"](store, wait, run, current["cwd"], checkpoint, now)
    if condition and now - wait.data["worker_progress"]["at"] >= E["OWNER_AFTER"]:
        # Before asking the owner, try the idle release; its refusal tells whether the session is still busy.
        released, refusal = A["reclaim"](store, wait, run)
        if refusal != (wait.data.get("release_refusal") or ""):
            wait = S["save"](store, replace(wait, data={**wait.data, "release_refusal": refusal}))
    return wait, condition


def closed_before_pr(store: Store, wait: Wait, run: Runner, now: float) -> Wait | None:
    """An issue closed before any PR exists is a decision to stop: nothing is left for the owner to decide.

    Issue 67 was closed as not planned while its worker was blocked; custody kept asking, then parked on the owner.
    """
    issue = json.loads(run(["gh", "issue", "view", str(wait.issue), "--repo", store.repo, "--json", "state"]))
    if issue["state"] == "OPEN":
        return None
    reason = f"Issue #{wait.issue} was closed before any PR; its work stopped"
    # Unpushed commits stay in the kept worktree for review; the closed issue means nobody continues them here.
    retired = run(["dori", "abandon", wait.data["lane"], "--reason", reason, "--with-unpushed"])
    blocked = wait.data.get("blocked") or {}
    asked = {(wait.data.get("escalation") or {}).get("question"), blocked.get("question") if blocked.get("transferred") else None}
    questions = runpy.run_path(str(HERE / "helio-questions.py"))
    for qid in asked - {None}:
        row = E["question"](store, qid)
        if row and row["lane"] == E["lane_key"](wait.issue) and row["status"] != "done":
            with closing(questions["db_connect"]()) as db:
                questions["close"](db, qid)
    wait = replace(wait, data={**wait.data, "terminal": True, "escalation": None})
    return S["save"](store, S["notice"](wait, "decision", f"{reason}. {' '.join(retired.split())[:400]}".rstrip(". "), now))


def step(store: Store, wait: Wait, run: Runner, now: float, *, cycle_cache: dict | None = None) -> tuple[Wait, E["Condition"]]:
    """One controller pass. Returns the record and its condition: None for progress or a legitimate wait."""
    if wait.data["terminal"]:
        return wait, None
    current = P["lane"](store, wait)
    if (current.get("receipt") or {}).get("abandoned"):
        wait = replace(wait, data={**wait.data, "terminal": True})
        return S["save"](store, S["notice"](wait, "decision", "Owner abandoned this lane; automatic effects stopped", now)), None
    blocked_now = wait.data.get("blocked") or {}
    if current.get("status") == "paused" and not (blocked_now.get("kind") or blocked_now.get("releasing")):
        return S["save"](store, S["notice"](wait, "held", "Owner paused this lane; no automatic effects", now)), None
    if wait.data["pr"] is None:
        stopped = closed_before_pr(store, wait, run, now)
        if stopped is not None:
            return stopped, None
    blocked = wait.data.get("blocked")
    if blocked:
        pending = wait.data.get("escalation") or {}
        if pending and not pending.get("question") and not blocked.get("parked"):
            # Recorded before its question was linked (an interrupted pass): ask, or link an existing answer, now.
            wait = E["escalate"](store, wait, pending["kind"], pending["detail"], now)
        wait = E["follow"](store, wait, now)
        blocked = wait.data.get("blocked") or {}
        released, refusal = A["reclaim"](store, wait, run)  # A blocked worker that finished its goal frees its slot.
        if (not released and "unanswered question" in refusal and blocked.get("question")
                and not blocked.get("transferred") and blocked["stage"] != "controller"):
            # The worker is idle and only its own open question pins the slot: move it to the custody lane.
            A["transfer"](store, blocked["question"], E["lane_key"](wait.issue))
            # From here the custody lifecycle owns it: one question, then parking; never a reminder or a second question.
            owner_asked = (wait.data.get("escalation") or {}).get("question")
            # An owner question already open (a busy worker reached the 90-minute backstop first) stays the escalation:
            # the staff question is only marked transferred, so neither question is stranded (gate re-review 2026-12-04).
            escalation = wait.data.get("escalation") if owner_asked else {
                "kind": "worker-blocked", "at": now, "question": blocked["question"],
                "options": list(E["OPTIONS"]["worker-blocked"]), "detail": f"The worker asked: {blocked['reason']}"}
            wait = S["save"](store, replace(wait, data={**wait.data, "blocked": {**blocked, "transferred": E["lane_key"](wait.issue)},
                "escalation": escalation}))
            released, refusal = A["reclaim"](store, wait, run)
        if refusal != (wait.data.get("release_refusal") or ""):
            wait = S["save"](store, replace(wait, data={**wait.data, "release_refusal": refusal}))
        escalation = wait.data.get("escalation") or {}
        if blocked.get("parked") or (escalation.get("question") and not E["staff_question"](wait)):
            return wait, None
        kind = blocked.get("kind") if blocked["stage"] == "controller" else "worker-blocked"
        return wait, (kind or "stalled", f"Blocked: {blocked['reason']}")
    waking = wait.data["intent"] is not None and wait.data["intent"]["kind"] == "wake"
    correction = not waking and wait.data.get("feedback_pending")
    review = None if waking or correction else GATE["pending"](store, wait)
    if correction or review:
        if wait.data["pr"]:
            pull = exact_pull(store, wait, run)
            if pull["state"] != "OPEN":
                return S["save"](store, S["notice"](wait, "decision",
                    "PR closed during rework. Preserve unresolved evidence for linked follow-up without reopening.", now)), None
            if pull["headRefOid"] != wait.data["head"]:
                wait = S["save"](store, replace(wait, data={**wait.data, "expected_head": pull["headRefOid"]}))
        issue = json.loads(run(["gh", "issue", "view", str(wait.issue), "--repo", store.repo, "--json", "state,body,labels"]))
        scope = P["requirements"](issue)
        if issue.get("state") == "OPEN" and P["bound_scope"](wait) and scope != P["bound_scope"](wait):
            return requirements_changed(store, wait, run, scope, now)
        if review and review["status"] in ("queued", "running"):
            A["reclaim"](store, wait, run)
            return wait, None
        wait, allowed, condition = guarded_access(store, wait, run, now, issue_data=issue)
        if not allowed:
            return wait, condition
        if correction:
            key = "feedback:" + wait.data["feedback_id"]
            detail = ("Recheck the disputed result against the version shown. Read helio issue brief for all corrections. "
                      "Trace the same cause across consumers. Verify affected and preserved cases and submit on this PR.")
        else:
            key = "gate:" + review["key"]
            detail = ("Approval recorded. Resume the exact prepared submission using the files in helio issue brief."
                      if review["status"] == "APPROVE" else
                      "Read the private review in helio issue brief. Verify or disprove all findings, correct all "
                      "affected paths in scope together, rerun affected checks and submit the revised evidence.")
        return repair(wait, actionable(store, wait, run, key, detail, now))
    if wait.data["acknowledgment"] == wait.generation:
        A["release"](store, wait, run)  # Resource release does not depend on GitHub availability.
    if wait.data["pr"] is None:
        if waking:
            wait, allowed, condition = guarded_access(store, wait, run, now)
            if not allowed:
                return wait, condition
            wait = A["dispatch"](store, wait, run, now)
            return wait, ("stalled", "the implementation worker has not started")
        return worker_condition(store, wait, run, current, now)
    if wait.data["intent"] is None and wait.data["acknowledgment"] != wait.generation:
        return worker_condition(store, wait, run, current, now)  # The active worker still owns its phase.
    open_pulls = None
    if cycle_cache is not None:
        if "open_pulls" in cycle_cache:
            open_pulls = cycle_cache["open_pulls"]
        else:
            if "open_pulls_summary" not in cycle_cache:
                cycle_cache["open_pulls_summary"] = json.loads(run(
                    ["gh", "pr", "list", "--repo", store.repo, "--state", "open", "--base", "main",
                     "--limit", "10000", "--json", "number,url,headRefName,isCrossRepository,closingIssuesReferences"]))
            open_pulls = cycle_cache["open_pulls_summary"]
    pull = exact_pull(store, wait, run, open_pulls=open_pulls)
    state = pull["state"]
    if state == "CLOSED":
        return E["escalate"](store, wait, "pr-closed",
            f"PR {wait.data['pr']} was closed without merge. Nothing is reopened without your answer.", now), None
    if state == "MERGED":
        if wait.data.get("feedback_id") != wait.data.get("feedback_resolved"):
            return S["save"](store, S["notice"](wait, "decision", "Merged before the correction finished. "
                              "Carry unresolved feedback to linked follow-up.", now)), None
        wait, allowed, condition = guarded_access(store, wait, run, now, merged=True)
        if not allowed:
            return wait, condition
        issue = json.loads(run(["gh", "issue", "view", str(wait.issue), "--repo", store.repo, "--json", "body"]))
        # A rework still pending at merge is unfinished work too: the merged PR verified only the bound requirements.
        if (P["scope_bound"](wait) or wait.data.get("rescope")) and P["requirements"](issue) != wait.data["scope"]:
            source = (recorded_update(store, wait.issue, P["requirements"](issue)) or {}).get("source") or {}
            if source.get("kind") == "message":
                wait = S["save"](store, S["notice"](wait, "decision", "Requirements changed after merge; create the linked "
                    f"follow-up from message {source['id']} in channel {source['channel']} (issue-truth-workflow.md)", now))
            elif (not (wait.data.get("escalation") or {}).get("question")
                  and wait.data.get("followup_handled") != P["requirements"](issue)):
                wait = E["escalate"](store, wait, "follow-up", "Requirements changed after merge; the new requirements "
                                     "need a linked follow-up issue. The merged work stays as it is.", now)
        wait = S["save"](store, S["notice"](wait, "ready", "Canonical PR merged; no deployment implied", now))
        finished = A["complete"](store, wait, run, now)
        if finished.data["status"] == "settled":
            if (finished.data.get("escalation") or {}).get("question"):
                return finished, None  # The lane is done; the owner's follow-up decision keeps its ask-then-park lifecycle.
            return S["save"](store, replace(finished, data={**finished.data, "terminal": True})), None
        return finished, ("stalled", "the merged PR's lane has not closed")  # A crash before close stays reconcilable.
    if state != "OPEN":
        return S["save"](store, S["notice"](wait, "unknown", "Canonical PR state is unknown", now)), ("stalled", "PR state is unknown")
    intent = wait.data["intent"] or {}
    expected = intent.get("expected_head")
    if (pull["headRefOid"] not in (wait.data["head"], expected) and intent.get("kind") == "wake"
            and wait.data.get("expected_head") == pull["headRefOid"]):
        # This head's round is still open: an answer or a retry replaced its wake before the worker finished (issue 68).
        # Bind the wake to the head again; only a round that ends without handing it off counts as spent.
        wait = S["save"](store, replace(wait, data={**wait.data, "intent": {**intent, "expected_head": pull["headRefOid"]}}))
        expected = pull["headRefOid"]
    if pull["headRefOid"] != wait.data["head"] and pull["headRefOid"] != expected:
        moved = pull["headRefOid"]
        if "head:" + moved in (wait.data.get("reworked") or []):
            return E["escalate"](store, wait, "repair-exhausted",
                f"The PR branch moved to {moved[:12]} and the re-verify round did not hand it off.", now), None
        wait = S["save"](store, replace(wait, data={**wait.data, "expected_head": moved,
                                                   "reworked": [*(wait.data.get("reworked") or []), "head:" + moved]}))
        return repair(wait, actionable(store, wait, run, "head:" + moved,
                          f"The PR branch moved from {str(wait.data['head'])[:12]} to {moved[:12]} outside this phase. "
                          "Review those commits, merge current main, verify and submit again.", now))
    issue = json.loads(run(["gh", "issue", "view", str(wait.issue), "--repo", store.repo, "--json", "state,body,labels"]))
    if issue.get("state") == "OPEN" and P["bound_scope"](wait) and P["requirements"](issue) != P["bound_scope"](wait):
        return requirements_changed(store, wait, run, P["requirements"](issue), now)
    wait, allowed, condition = guarded_access(store, wait, run, now, issue_data=issue)
    if not allowed:
        return wait, condition
    if waking:
        started = A["dispatch"](store, wait, run, now)
        cause = started.data.get("dispatch_cause")  # queued, retry due or paused: name it for the stop clock
        return started, ("stalled", f"{E['INTERNAL_STALL']}: {cause}" if cause else "the repair worker has not started")
    if wait.data.get("rescope"):
        # The new requirements are not verified yet: never judge readiness on the old verification; keep redispatching.
        return repair(wait, A["dispatch"](store, wait, run, now))
    if cycle_cache is not None:
        if "main_sha" not in cycle_cache:
            cycle_cache["main_sha"] = READINESS["current_main"](store.repo, run)
        main_oid = cycle_cache["main_sha"]
    else:
        main_oid = READINESS["current_main"](store.repo, run)
    prefix, readiness = READINESS["inspect"](store.repo, {**pull, "baseRefOid": main_oid}, run)
    has_open_incidents = any(not item["resolved"] for item in wait.data["incidents"].values())
    observations = CI["observe"](store.repo, wait.issue, pull["headRefOid"], pull.get("statusCheckRollup") or [], run,
                                 open_incidents=has_open_incidents)
    incidents = dict(wait.data["incidents"])
    changed = False
    for observation in observations:
        incident = incidents.get(observation.incident)
        if (incident and not incident["resolved"] and observation.setup_passed and
                observation.finished_at is not None and observation.finished_at > incident["first_at"]):
            incidents[observation.incident] = {**incident, "resolved": True, "resolved_at": observation.finished_at}
            changed = True
    pending = any(item.kind == "pending" for item in observations)
    since = wait.data.get("ci_pending_since")
    since = (since or now) if pending else None
    if changed or since != wait.data.get("ci_pending_since"):
        wait = S["save"](store, replace(wait, data={**wait.data, "incidents": incidents, "ci_pending_since": since}))
    failures = [item for item in observations if item.kind == "repair"]
    infrastructure = [item for item in observations if item.kind == "infra"]
    unknown = [item for item in observations if item.kind == "unknown"]
    # Only a real conflict needs the worker; a PR that is merely behind main is merged by `helio merge`.
    main_repair = ["canonical PR has merge conflicts"] if (
        pull.get("mergeable") == "CONFLICTING" or pull.get("mergeStateStatus") == "DIRTY") else []
    if failures or (main_repair and not infrastructure and not pending):
        key = hashlib.sha256(json.dumps([wait.data["head"], main_repair,
                                        sorted(item.fingerprint for item in failures)]).encode()).hexdigest()
        detail = "; ".join([*main_repair, *[
            f"{item.name}: assertion failure, run={item.run} job={item.job} attempt={item.attempt}" for item in failures]])
        return repair(wait, actionable(store, wait, run, key, detail, now))
    if unknown:  # R3: a diagnosis round instead of a silent hold.
        key = hashlib.sha256(json.dumps([wait.data["head"], sorted(item.fingerprint for item in unknown)]).encode()).hexdigest()
        names = ", ".join(item.name for item in unknown)
        return repair(wait, actionable(store, wait, run, key,
                          f"CI failure needs diagnosis: {names}. Read the failed job logs (gh run view RUN --log-failed), "
                          "find the cause, fix it or record a blocker with the evidence.", now))
    if infrastructure:
        A["release"](store, wait, run)
        details = []
        for observation in infrastructure:
            before = sum(len(item["retries"]) for item in wait.data["incidents"].values())
            wait, detail = A["retry"](store, wait, observation, run, now, pending=pending)
            details.append(f"{observation.name}: {detail}")
            if sum(len(item["retries"]) for item in wait.data["incidents"].values()) > before:
                break  # At most one job/dependency rerun submission per pass.
        text = "; ".join(details)
        wait = S["save"](store, S["notice"](wait, "waiting", text, now))
        if "budget exhausted" in text:
            return wait, ("ci-budget", text)
        if "identity unavailable" in text or "completion time is unavailable" in text:
            return wait, ("ci-identity", text)
        if "rerun rejected" in text or "acceptance uncertain" in text:
            return wait, ("ci-rejected", text)
        return wait, None  # The controller owns the next scheduled probe.
    if pending or readiness["waiting"] or prefix != "FOLLOWUP_PR_READY":
        A["release"](store, wait, run)
        detail = "; ".join(readiness["repair"] + readiness["waiting"]) or "Waiting for current canonical PR checks"
        wait = S["save"](store, S["notice"](wait, "waiting", detail, now))
        if pending and since is not None and now - since < E["CI_PENDING_BOUND"]:
            return wait, None
        computing = pull.get("mergeable") == "UNKNOWN" and now - wait.data.get("progress_at", now) < 30 * 60
        return wait, None if computing and not pending and not readiness["waiting"] else ("stalled", detail)
    if wait.data.get("review") or wait.data.get("feedback_id"):
        P["V"]["read"](store, wait.data["verification"])
    if current.get("closedAt") and wait.data["status"] == "settled":
        return wait, None
    wait = S["save"](store, S["notice"](wait, "ready", "Current canonical head/main and required checks pass", now))
    wait = A["complete"](store, wait, run, now)
    return wait, None if wait.data["status"] == "settled" else ("stalled", "ready, but the worker lane has not closed")


def free_blocked_worker(store: Store, wait: Wait, run: Runner, now: float) -> Wait | None:
    """A worker that recorded a product blocker has finished its phase; if its session still holds a slot after the
    90-minute backstop while staff have its question, stop it with its checkpoint (the owner's "stop the worker" option,
    done by the controller). The product decision stays with staff on its 24-hour clock (gate review round 3).
    Returns None when the worker was not stopped; the owner's 90-minute question then follows as before."""
    blocked, stop = wait.data.get("blocked") or {}, wait.data.get("stop") or {}
    resuming = bool(blocked.get("releasing"))  # a release this controller started on an earlier pass
    if not resuming and (blocked.get("stage") in (None, "controller") or blocked.get("need") or not blocked.get("question")
            or blocked.get("transferred") or not stop or now - stop["since"] < E["OWNER_AFTER"]
            or (E["question"](store, blocked["question"]) or {}).get("status") not in ("awaiting_answer", "answered", "done")):
        return None
    lane, key = wait.data["lane"], E["lane_key"](wait.issue)
    if not resuming:
        # Journal the release before pausing: a pause this controller made is never mistaken for the owner's hold, and
        # an interrupted release (a transient reclaim refusal) is finished on a later pass instead of stranding a slot.
        blocked = {**blocked, "releasing": True}
        wait = S["save"](store, replace(wait, data={**wait.data, "blocked": blocked}))
    try:
        row = E["question"](store, blocked["question"]) or {}
        if row.get("lane") not in (lane, key):
            raise RuntimeError("the blocker's question belongs to another lane")  # never move another issue's question
        if row.get("status") not in ("done", None) and row.get("lane") != key:
            A["transfer"](store, blocked["question"], key)  # Dori keeps a lane whose own question is open
        if P["lane"](store, wait).get("status") != "paused":
            run(["dori", "pause", lane, "--note", "blocked on a staff decision; freeing the worker slot"])
        run(["dori", "reclaim", lane, "--stop", "--expected-revision", str(P["lane"](store, wait).get("revision", 0))])
    except RuntimeError:
        return None
    blocked = {key_: value for key_, value in blocked.items() if key_ != "releasing"}
    escalation = wait.data.get("escalation") or {"kind": "worker-blocked", "at": now, "question": blocked["question"],
                                                 "options": list(E["OPTIONS"]["worker-blocked"]),
                                                 "detail": f"The worker asked: {blocked['reason']}"}
    return S["save"](store, S["notice"](replace(wait, data={**wait.data, "blocked": {**blocked, "transferred": key},
                                                             "escalation": escalation, "release_refusal": ""}),
                                        "decision", "Stopped the blocked worker to free its slot (checkpoint kept); its "
                                        "question stays with staff", now))


def tick(store: Store, wait: Wait, run: Runner, now: float, *, cycle_cache: dict | None = None) -> Wait:
    wait, condition = step(store, wait, run, now, cycle_cache=cycle_cache)
    busy = "is working" in (wait.data.get("release_refusal") or "")
    if (busy or (wait.data.get("blocked") or {}).get("releasing")) and condition is not None:
        freed = free_blocked_worker(store, wait, run, now)
        if freed is not None:
            wait, busy = freed, False
    return E["clock"](store, wait, condition, now, busy=busy)


def damaged(store: Store, issue: int, detail: str, now: float) -> list[str]:
    """An undecodable custody record follows the same ladder: lead at 30 minutes, owner at 90."""
    with store.operations() as db:
        db.execute("CREATE TABLE IF NOT EXISTS custody_damage (repo TEXT, issue INTEGER, since REAL, lead_at REAL, "
                   "owner_at REAL, PRIMARY KEY(repo,issue))")
        db.execute("INSERT OR IGNORE INTO custody_damage(repo,issue,since) VALUES (?,?,?)", (store.repo, issue, now))
        since, lead_at, owner_at = db.execute("SELECT since,lead_at,owner_at FROM custody_damage WHERE repo=? AND issue=?",
                                              (store.repo, issue)).fetchone()
        lines = []
        if now - since >= E["LEAD_AFTER"] and lead_at is None:
            db.execute("UPDATE custody_damage SET lead_at=? WHERE repo=? AND issue=?", (now, store.repo, issue))
            lines.append(f"FOLLOWUP_WARN issue={issue} custody record unreadable for {int((now - since) // 60)} min: {detail}")
        if now - since >= E["OWNER_AFTER"] and owner_at is None:
            db.execute("UPDATE custody_damage SET owner_at=? WHERE repo=? AND issue=?", (now, store.repo, issue))
            qid, _ = E["ask"](store, issue, f"Helio cannot read the custody record for issue #{issue}: {detail[:500]}. "
                              f"Inspect it with helio pr phase show --issue {issue}; reply with what to do.", [])
            lines.append(f"FOLLOWUP_WARN issue={issue} asked owner {qid} about its unreadable custody record")
    return lines


def watch(store: Store, run: Runner, seen: set[str], now: float | None = None,
          *, only: set[int] | None = None, cycle_cache: dict | None = None) -> list[str]:
    lines = []
    clock = time.time() if now is None else now
    cache = cycle_cache if cycle_cache is not None else {}
    with store.operations() as db:
        rows = db.execute("SELECT repo,issue,job,generation,revision,data FROM pr_waits WHERE repo=? ORDER BY issue",
                          (store.repo,)).fetchall()
        damage = set()
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='custody_damage'").fetchone():
            damage = {r[0] for r in db.execute("SELECT issue FROM custody_damage WHERE repo=?", (store.repo,))}
    for row in rows:
        issue = row[1]
        if only is not None and issue not in only:
            continue
        wait = None
        try:
            wait = S["decode"](row)
            # Other issues may have taken minutes. Never act on a superseded revision.
            if issue in damage or not wait.data.get("terminal"):
                with store.operations() as db:
                    current = db.execute("SELECT revision FROM pr_waits WHERE repo=? AND issue=?",
                                         (store.repo, issue)).fetchone()
                    if not current or current[0] != wait.revision:
                        continue
                    if issue in damage:
                        db.execute("DELETE FROM custody_damage WHERE repo=? AND issue=?", (store.repo, issue))
            wait = tick(store, wait, run, clock, cycle_cache=cache)
        except (S["Changed"], A["S"]["Changed"], P["S"]["Changed"]):
            continue  # A different controller owns the committed effect; reconcile next pass.
        except (RuntimeError, ValueError, OSError, KeyError) as error:
            # Keep unknown identity and authority failures visible without repeating model work.
            detail = "Controller inspection unavailable: " + SYNC["safe_detail"](str(error))[:400]
            if wait is None:
                identity = f"damaged-custody:{issue}"
                if identity not in seen:
                    lines.append(f"FOLLOWUP_WARN issue={issue} {detail}")
                    seen.add(identity)
                lines.extend(damaged(store, issue, detail, clock))
                continue
            current = S["load"](store, wait.issue)
            if current is None:
                raise
            if current.revision != wait.revision:
                continue
            status = {
                P["S"]["Refused"]: "held", P["AUTH"]["Refused"]: "held",
                A["P"]["S"]["Refused"]: "held", A["P"]["AUTH"]["Refused"]: "held",
                P["ScopeChanged"]: "held", P["IssueClosed"]: "held",
                S["Refused"]: "decision",
            }.get(type(error), "unknown")
            wait = S["save"](store, S["notice"](current, status, detail, clock))
            wait = E["clock"](store, wait, ("stalled", detail), clock)
        lines.extend(S["notices"](wait, seen))
    return lines
