# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Bounded stops for managed issue lanes: the stop clock, one owner question per decision, parking.

Used by the PR controller (helio_pr_recovery.py) and `helio pr phase decide` (helio-plan.py).
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
from typing import Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from helio_pr_recovery_store import Store, Wait

HERE = Path(__file__).resolve().parent
LOADER = runpy.run_path(str(HERE / "helio_loader.py"))
S = LOADER["Lazy"](HERE / "helio_pr_recovery_store.py")
Runner = Callable[[list[str]], str]
Condition = tuple[str, str] | None

LEAD_AFTER, OWNER_AFTER = 30 * 60, 90 * 60
# A product decision already put to the requester or trusted staff is theirs; the owner is the fallback after a day.
REQUESTER_AFTER = 24 * 3600
CI_PENDING_BOUND, WORKER_QUIET = 3 * 3600, 30 * 60
STOP, TAKE, TRY = "Stop this work", "I'll take it over", "Try again"
BUSY = "Stop the worker and keep its checkpoint, then try again"
CI = ("Retry CI now", "I'll fix CI", STOP)
OPTIONS: dict[str, tuple[str, ...]] = {
    "repair-exhausted": ("Try once more", TAKE, STOP),
    "startup-failed": (TRY, TAKE, STOP),
    "pr-closed": ("Reopen the PR and continue", STOP),
    "issue-closed": ("Continue under a linked follow-up issue", STOP),
    "authority": (STOP, "Park it"),
    "ci-budget": CI, "ci-identity": CI, "ci-rejected": CI,
    "scope-authority": ("Include the new requirements in this PR", "Leave them for a related issue"),
    "stalled": (TRY, TAKE, STOP),
    "no-progress": (TRY, TAKE, STOP),
    "worker-blocked": ("Unblock and continue", TAKE, STOP),
    "follow-up": ("Create the follow-up issue", "No follow-up"),
}
PARK = {TAKE, "Park it", "I'll fix CI"}
NEXT = {
    "no-progress": "the lead inspects the worker pane and nudges it with a fact or records a blocker",
    "worker-blocked": "the worker's blocker needs its answer, or the requester's or trusted staff's decision "
                      "(helio work unblock --message M --channel C)",
    "worker-blocked:clarification": "the lead answers it with helio work unblock --lead --reason ANSWER",
    "worker-blocked:environment": "the lead repairs the environment and clears it with helio work unblock --lead "
                                  "(it re-checks first)",
    "worker-blocked:authority": "the owner was asked; apply the answer with helio pr phase decide",
    "stalled": "the lead diagnoses it within its authority (helio pr phase show, dori show)",
}
RECORDED = ("queued", "send_failed", "delivery_unknown", "sending", "awaiting_answer", "answered")


def lane_key(issue: int) -> str:
    return f"custody-issue{issue}"


def question(store: Store, qid: str) -> dict | None:
    path = store.state / "discord-questions.sqlite"
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    return dict(row) if row else None


def ask(store: Store, issue: int, text: str, options: tuple[str, ...] | list[str]) -> tuple[str, str]:
    """The real question command; a recorded but undelivered question exits 1 and still counts (it is retried)."""
    argv = [sys.executable, str(HERE / "helio-questions.py"), "ask", "--lane", lane_key(issue), "--audience", "owner",
            "--internal", "custody decision applied with helio pr phase decide", "--text", text]
    for option in options:
        argv += ["--option", option]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=120,
                            env={**os.environ, "DORI_STATE_DIR": str(store.state)})
    try:
        recorded = json.loads(result.stdout)
    except ValueError:
        recorded = None
    if not isinstance(recorded, dict) or not recorded.get("id") or recorded.get("status") not in RECORDED:
        raise RuntimeError("owner question was not recorded: " + (result.stderr or result.stdout).strip()[-300:])
    return recorded["id"], recorded["status"]


def excerpt(text: str, limit: int) -> str:
    """Shorten owner-facing text to whole sentences so a question never ends mid-word."""
    text = text.strip()
    if len(text) <= limit:
        return text
    end = max(text.rfind(mark, 0, limit - 1) for mark in (". ", "! ", "? ", "\n"))
    if end < limit // 2:  # one very long sentence: cut at a word instead
        return text[:text.rfind(" ", 0, limit - 1)].rstrip() + "…"
    return text[:end + 1] + "…"


def wording(wait: Wait, detail: str, options: list[str], again: bool = False) -> str:
    issue = f"<https://github.com/{wait.repo}/issues/{wait.issue}>"
    pr = f" (<{wait.data['pr']}>)" if wait.data["pr"] else ""
    lines = [f"{issue}, {wait.data['title']}{pr}, needs your decision.", excerpt(detail, 900),
             "Options: " + "; ".join(f"{index}) {option}" + (" (recommended)" if index == 1 else "")
                                     for index, option in enumerate(options, 1)),
             "Tap an option or reply to this message."]
    if again:
        lines.append("(asked again: no answer in 72 hours)")
    return "\n".join(lines)[:1500]


def staff_question(wait: Wait) -> bool:
    """The escalation holds the worker's own question, transferred to custody to free its slot: a question to the
    requester or staff, not to the owner, so the owner backstop clock keeps running."""
    blocked, escalation = wait.data.get("blocked") or {}, wait.data.get("escalation") or {}
    return bool(blocked.get("transferred") and escalation.get("question")
                and escalation["question"] == blocked.get("question"))


def escalate(store: Store, wait: Wait, kind: str, detail: str, now: float, *, busy: bool = False) -> Wait:
    """Ask the owner once. The escalation is durable before the message; a worker's own blocker is never replaced."""
    current = wait.data.get("escalation")
    if current and current.get("kind") == kind and current.get("question") and not staff_question(wait):
        return wait
    if current and staff_question(wait):
        # Unlink the staff question first (the blocker keeps it): if the owner ask fails, the escalation is left
        # without a question and the next pass asks again, instead of the stop clock counting it as asked.
        wait = S["save"](store, replace(wait, data={**wait.data, "escalation": {**current, "question": None}}))
        current = wait.data["escalation"]
    if not current or current.get("kind") != kind:
        options = list((BUSY, TAKE, STOP) if busy and kind in ("stalled", "no-progress", "worker-blocked") else OPTIONS[kind])
        blocked = wait.data.get("blocked") or {"reason": detail[:300], "at": now, "stage": "controller",
                                               "kind": kind, "question": None}
        wait = S["save"](store, S["notice"](replace(wait, data={
            **wait.data, "blocked": blocked,
            "escalation": {"kind": kind, "at": now, "question": None, "options": options, "detail": excerpt(detail, 900)},
        }), "decision", f"Escalating to the owner: {detail[:300]}", now))
    escalation = wait.data["escalation"]
    qid, status = ask(store, wait.issue, wording(wait, escalation["detail"], escalation["options"]), escalation["options"])
    summary = (f"Owner answered {qid}; apply it with helio pr phase decide --issue {wait.issue} --question {qid}"
               if status == "answered" else
               f"Asked owner ({qid}): {escalation['detail'][:200]}; recommended: {escalation['options'][0]}"
               + (f"; the lead may diagnose it and take that round itself first: helio work unblock --issue {wait.issue} "
                  "--lead --reason DIAGNOSIS" if kind == "repair-exhausted" else ""))
    return S["save"](store, S["notice"](replace(wait, data={**wait.data, "escalation": {**escalation, "question": qid}}),
                                        "decision", summary, now))


def park(store: Store, wait: Wait, reason: str, now: float) -> Wait:
    blocked = wait.data.get("blocked") or {"reason": reason[:300], "at": now, "stage": "controller",
                                           "kind": (wait.data.get("escalation") or {}).get("kind", "stalled"),
                                           "question": None}
    stop, stops = wait.data.get("stop"), list(wait.data.get("stops") or [])
    if stop:
        stops = [*stops, {"kind": stop["kind"], "since": stop["since"], "until": now}][-20:]
    return S["save"](store, S["notice"](replace(wait, data={**wait.data, "blocked": {**blocked, "parked": True}, "stop": None,
                                                             "stops": stops}),
        "decision", f"Parked until the owner decides: {reason[:200]}. A later owner message applies with "
                    f"helio pr phase decide --issue {wait.issue} --message M --channel C --option LABEL", now))


def follow(store: Store, wait: Wait, now: float) -> Wait:
    """An asked question: report its answer, or park silently once it expires (no re-ask, no clock, no wakes)."""
    escalation = wait.data.get("escalation")
    if not escalation or not escalation.get("question") or (wait.data.get("blocked") or {}).get("parked"):
        return wait
    row = question(store, escalation["question"])
    status = row["status"] if row else "expired"
    if status == "answered":
        return S["save"](store, S["notice"](wait, "decision", f"Owner answered {escalation['question']}; apply it with "
                                            f"helio pr phase decide --issue {wait.issue} --question {escalation['question']}", now))
    if status not in ("expired", "withdrawn", "cancelled"):
        return wait
    if staff_question(wait):
        # The staff question lapsed, not the owner's: unlink it so the next pass asks the owner instead of parking
        # a decision nobody was asked to make.
        return S["save"](store, S["notice"](replace(wait, data={**wait.data, "escalation": {**escalation, "question": None}}),
                                            "decision", f"Staff question {escalation['question']} lapsed; asking the owner", now))
    # Helio never chases the owner: an unanswered question parks; it stays listed in helio status and health.
    return park(store, wait, f"no answer to {escalation['question']}", now)


def progress_key(wait: Wait) -> str:
    data = wait.data
    incidents = sorted((key, len(item["retries"]), item["resolved"]) for key, item in data["incidents"].items())
    worker = (data.get("worker_progress") or {}).get("at")
    return hashlib.sha256(json.dumps([wait.generation, data["pr"], data["head"], data["verification"], data["acknowledgment"],
                                      incidents, worker, data["terminal"]]).encode()).hexdigest()


def clock(store: Store, wait: Wait, condition: Condition, now: float, *, busy: bool = False) -> Wait:
    """Deadlines run from the stop itself, never from the last notice: lead at 30 minutes, owner at 90."""
    data = dict(wait.data)
    stops = list(data.get("stops") or [])

    def close(stop: dict | None) -> None:
        if stop:
            stops.append({"kind": stop["kind"], "since": stop["since"], "until": now})
            del stops[:-20]

    key = progress_key(wait)
    if data.get("progress_key") != key:
        data["progress_key"], data["progress_at"] = key, now
        if condition is None or (data.get("stop") or {}).get("kind") != "no-progress":
            close(data.get("stop"))
            data["stop"] = None
    if condition is None or data["terminal"]:
        close(data.get("stop"))
        data["stop"] = None
    else:
        kind, detail = condition
        stop = data.get("stop")
        if not stop or stop["kind"] != kind:
            close(stop)
            since = (data.get("worker_progress") or {}).get("at", now) if kind == "no-progress" else now
            data["stop"] = {"kind": kind, "since": since, "detail": detail[:500], "lead_at": None, "owner_at": None}
        elif stop["detail"] != detail[:500]:  # same stall, better-known cause: the escalation decides on the current one
            data["stop"] = {**stop, "detail": detail[:500]}
    data["stops"] = stops
    if data != wait.data:
        wait = S["save"](store, replace(wait, data=data))
    stop = wait.data.get("stop")
    if not stop:
        return wait
    elapsed = now - stop["since"]
    # Who can clear the worker's blocker decides when the owner hears (owner decision 2026-12-04): only the owner can
    # allow an authority blocker, so ask at once; the lead repairs an environment; a decision someone else was asked
    # about stays theirs for a day. Everything else keeps the 90-minute backstop.
    blocked = wait.data.get("blocked") or {}
    worker = blocked if blocked.get("stage") not in (None, "controller") else {}
    need = worker.get("need")
    if elapsed >= LEAD_AFTER and stop["lead_at"] is None:
        hint = NEXT.get(f"{stop['kind']}:{need}") or NEXT.get(stop["kind"], NEXT["stalled"])
        wait = S["save"](store, S["notice"](replace(wait, data={**wait.data, "stop": {**stop, "lead_at": now}}), "diagnosis",
            f"Stopped {int(elapsed // 60)} min: {stop['detail'][:300]}; next: {hint}", now))
        stop = wait.data["stop"]
    asked = bool((wait.data.get("escalation") or {}).get("question")) and not staff_question(wait)
    # Deferred only while the question really is with them (delivered, answered and awaiting handling, or answered
    # back without a decision) and the worker holds no busy slot; an undelivered question or a busy worker keeps the
    # owner's 90-minute backstop.
    with_staff = (worker.get("question") and not need and not busy
                  and (question(store, worker["question"]) or {}).get("status") in ("awaiting_answer", "answered", "done"))
    owner_after = 0 if need == "authority" else REQUESTER_AFTER if with_staff else OWNER_AFTER
    if elapsed >= owner_after and stop["owner_at"] is None and not asked:
        wait = S["save"](store, replace(wait, data={**wait.data, "stop": {**stop, "owner_at": now}}))
        if need == "environment":
            return S["save"](store, S["notice"](wait, wait.data["status"], f"Owner-only incident (environment): stopped "
                                                f"{int(elapsed // 60)} min: {stop['detail'][:300]}. The lead repairs it and "
                                                "clears it with helio work unblock --lead once its re-check passes; no "
                                                "decision is needed.", now))
        if need == "authority":
            return escalate(store, wait, "worker-blocked", f"Needs your authority: {stop['detail']}", now, busy=busy)
        if stop["kind"] == "no-progress" and not wait.data.get("blocked"):
            wait = S["save"](store, replace(wait, data={**wait.data, "blocked": {
                "reason": stop["detail"][:300], "at": now, "stage": "controller", "kind": "no-progress", "question": None}}))
        if stop["detail"].startswith(INTERNAL_STALL) and any(cause in stop["detail"] for cause in INTERNAL_CAUSES):
            # Helio's own dispatch is stuck: the owner has no decision to make. One owner-only incident, no question.
            return S["save"](store, S["notice"](wait, wait.data["status"], f"Owner-only incident (Helio fault): stopped {int(elapsed // 60)} min: "
                                                f"{stop['detail'][:300]}. The controller keeps retrying; no decision is needed.", now))
        kind = stop["kind"] if stop["kind"] in OPTIONS else "stalled"
        wait = escalate(store, wait, kind, f"Stopped {int(elapsed // 60)} min: {stop['detail']}", now, busy=busy)
    return wait


# Set by helio_pr_recovery.repair(): a repair that could not start for a reason inside Helio.
INTERNAL_STALL = "an approved repair is waiting for the worker to be released"
# Causes inside Helio; a busy or owner-paused worker still reaches the owner as a decision.
INTERNAL_CAUSES = ("dispatch did not start", "launch is queued for a free slot", "start retry is due")


def worker_tree(run: Runner, cwd: str) -> tuple[str, str]:
    """Branch head and a digest of every uncommitted change, including further edits to already-dirty files."""
    head = run(["git", "-C", cwd, "rev-parse", "HEAD"]).strip()
    diff = run(["git", "-C", cwd, "diff", "HEAD"])
    names = sorted(name for name in run(["git", "-C", cwd, "ls-files", "--others", "--exclude-standard", "-z"]).split("\0") if name)
    untracked = []
    for name in names:
        try:
            info = (Path(cwd) / name).stat()
            untracked.append([name, info.st_size, info.st_mtime_ns])
        except OSError:
            untracked.append([name, None, None])
    return head, hashlib.sha256(json.dumps([diff, untracked]).encode()).hexdigest()


def continuations(checkpoint: Path | None) -> int:
    if checkpoint is None or not checkpoint.is_file():
        return 0
    with checkpoint.open(encoding="utf-8", errors="replace") as lines:
        return sum('"goal-continuation"' in line for line in lines)


def worker(store: Store, wait: Wait, run: Runner, cwd: str, checkpoint: Path | None, now: float) -> tuple[Wait, Condition]:
    """W2: an active worker is bounded by time without a branch, worktree or verification change."""
    head, tree = worker_tree(run, cwd)
    count = continuations(checkpoint)
    previous = wait.data.get("worker_progress")
    marker = [head, tree, wait.data["verification"]]
    if previous is None or [previous["head"], previous["tree"], previous.get("verification")] != marker:
        wait = S["save"](store, replace(wait, data={**wait.data, "worker_progress": {
            "head": head, "tree": tree, "verification": wait.data["verification"], "continuations": count, "at": now}}))
    progress = wait.data["worker_progress"]
    quiet = now - progress["at"]
    if quiet < WORKER_QUIET:
        return wait, None
    return wait, ("no-progress", f"Worker {wait.data['lane']} made no change for {int(quiet // 60)} min "
                                 f"({max(0, count - progress['continuations'])} goal continuations)")
