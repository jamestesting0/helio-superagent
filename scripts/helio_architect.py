"""Architect receipts. The controller owns admission, never the reviewer or issue prose."""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import asdict
import fcntl
import json
import os
from pathlib import Path
import re
import runpy
import sqlite3
import subprocess
import sys
import time

LOADER = runpy.run_path(str(Path(__file__).with_name("helio_loader.py")))
HERE = Path(__file__).resolve().parent
FORMAT = LOADER["Lazy"](HERE / "helio_issue_format.py")
POLICY = LOADER["Lazy"](HERE / "helio_runtime_policy.py")
TABLE = """CREATE TABLE IF NOT EXISTS architect_reviews (
 repo TEXT, issue INTEGER, request TEXT, mode TEXT, status TEXT, created REAL, updated REAL,
 priority TEXT, task TEXT, scope TEXT, revision TEXT DEFAULT '', base TEXT DEFAULT '',
 result TEXT DEFAULT '{}', detail TEXT DEFAULT '', summary TEXT DEFAULT '', synced INTEGER DEFAULT 0,
 before_publish INTEGER DEFAULT 0, announced INTEGER DEFAULT 0, PRIMARY KEY(repo,issue,request))"""


def state_dir() -> Path:
    return Path(os.environ.get("DORI_STATE_DIR", str(Path.home() / ".dori/elobot/state")))


def mode() -> str:
    return POLICY["values"](os.environ).get("HELIO_ARCHITECT", "off")


@contextmanager
def database(state: Path):
    state.mkdir(parents=True, exist_ok=True)
    path = state / "issue-updates.sqlite"
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        path.chmod(0o600)
        db.row_factory = sqlite3.Row
        db.execute(TABLE)
        LOADER["load"](Path(__file__).with_name("helio_pr_recovery_store.py"))["migrate"](db)
        yield db


def exists(db: sqlite3.Connection) -> bool:
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='architect_reviews'").fetchone())


def rows(state: Path, repo: str, where: str, args: tuple = ()) -> list[dict]:
    path = state / "issue-updates.sqlite"
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if not exists(db):
            return []
        return [dict(row) for row in db.execute(
            "SELECT * FROM architect_reviews WHERE repo=? AND " + where, (repo, *args))]


def enqueue(state: Path, repo: str, issue: int, request: str, policy: str, task: dict, scope: str,
            *, before: bool = False, base: str = "", revision: str = "") -> str:
    now = time.time()
    status = "waiting" if policy == "requested" and not revision else "queued"
    with database(state) as db:
        db.execute("BEGIN IMMEDIATE")
        if policy == "advisory" and db.execute(
                "SELECT count(*) FROM architect_reviews WHERE repo=? AND mode='advisory'", (repo,)).fetchone()[0] >= 10:
            return "pilot_complete"
        db.execute("""INSERT OR IGNORE INTO architect_reviews
            (repo,issue,request,mode,status,created,updated,priority,task,scope,before_publish,base,revision)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (repo, issue, request, policy, status, now, now, task.get("priority", "normal"),
             json.dumps(task), scope, before, base, revision))
        current = db.execute("SELECT * FROM architect_reviews WHERE repo=? AND issue=? AND request=?",
                             (repo, issue, request)).fetchone()
        previous = json.loads(current["task"])
        if request == "initial" and current["status"] in ("queued", "designing", "handoff", "superseded") and (
                current["scope"] != scope or any(previous.get(k) != task.get(k)
                    for k in ("source", "route", "plan_hash")) or tuple(previous.get("holds", ())) != tuple(task.get("holds", ()))):
            db.execute("""UPDATE architect_reviews SET status='superseded',updated=?,announced=0,task=?,scope=?,
                       detail='The task changed before dispatch. Reconcile the current brief.'
                       WHERE repo=? AND issue=? AND request='initial'""", (now, json.dumps(task), scope, repo, issue))
            return "superseded"
        return current["status"]


def kick() -> None:
    subprocess.Popen([sys.executable, str(HERE / "helio-architect.py"), "drain"], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def admit(task, issue: dict) -> str | None:
    policy = mode()
    gate_mode = POLICY["values"](os.environ).get("HELIO_GATE_REVIEW", "off")
    if policy == "off" and gate_mode == "off":
        return None
    state = state_dir()
    lane = runpy.run_path(str(HERE / "helio_task_lane.py"))
    if lane["job_lanes"](state, f"issue-{task.issue}"):
        return None
    content = FORMAT["split"](issue.get("body") or "")[0]
    if gate_mode != "off":
        gate = runpy.run_path(str(HERE / "helio_gate.py"))
        enrolled = gate["admit"](state, task, content, FORMAT["digest"](content), gate_mode, policy)
        if enrolled and policy != "enforced":
            return None
    if policy == "off":
        return None
    try:
        status = enqueue(state, task.repo, task.issue, "initial", policy, asdict(task), FORMAT["digest"](content))
        if status in ("queued", "handoff"):
            kick()
    except (OSError, sqlite3.Error) as error:
        if policy != "advisory":
            raise
        print(f"ARCHITECT_WARN issue={task.issue} {type(error).__name__}")
        return None
    if policy == "enforced":
        if status in ("ready", "pilot_complete", "cancelled"):
            return None
        return f"ARCHITECT_PENDING issue={task.issue} state={status} read=\"helio architect show --issue {task.issue}\""
    return None


def update(state: Path, row: dict, status: str, **fields) -> bool:
    changes = {**fields, "status": status, "updated": time.time(), "announced": 0}
    with database(state) as db:
        return bool(db.execute("UPDATE architect_reviews SET " + ",".join(key + "=?" for key in changes) +
            " WHERE repo=? AND issue=? AND request=? AND updated=? AND status=?",
            (*changes.values(), row["repo"], row["issue"], row["request"], row["updated"], row["status"])).rowcount)


def pending(state: Path, repo: str) -> set[int]:
    return {r["issue"] for r in rows(state, repo,
        "mode='enforced' AND status NOT IN ('ready','cancelled','superseded')")}


def upkeep(state: Path, repo: str) -> list[str]:
    active = rows(state, repo, """(status IN ('queued','designing','handoff') OR
        (announced=0 AND mode!='advisory' AND (status IN
        ('needs_decision','needs_evidence','unavailable','superseded','dispatch_failed') OR
        (mode='requested' AND status='ready'))))""")
    active_work = sum(1 for row in active if row["status"] in ("queued", "designing", "handoff"))
    for _ in range(min(2, active_work)):
        kick()
    notices = []
    for row in active:
        if row["status"] in ("queued", "designing", "handoff"):
            continue
        with database(state) as db:
            if db.execute("""UPDATE architect_reviews SET announced=1 WHERE repo=? AND issue=?
                          AND request=? AND updated=? AND announced=0""",
                          (repo, row["issue"], row["request"], row["updated"])).rowcount:
                notices.append(f'FOLLOWUP_ARCHITECT issue={row["issue"]} state={row["status"]} '
                               f'read="helio architect show --issue {row["issue"]}"')
    return notices


def safe_summary(value: str, content: str) -> str:
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z ,’'().-]{5,279}", value)
            or len(value.split()) > 40 or re.search(r"\w\.\w|\b(?:token|secret|password|credential|private)\b", value, re.I)):
        return ""
    # Only public terms and common connective/design vocabulary can cross the issue boundary.
    vocabulary = set(re.findall("[a-z]+", content.lower()))
    vocabulary.update("""
        a an the by with when without if before after while so it they in on for of from to at and or as is are be
        use uses reuse reuses existing shared same one single each any all other related across both already
        add change adjust fix handle keep preserve apply make match follow show check update validate avoid remove
        always still also instead only between through into this that their its no new default current correct
        common together cause affected first last highest lowest stay stays consistent agree results result order
        ordering optional sort sorting display displayed menu links pages paging path logic behavior user users
        players see data error errors handling cases values missing empty view views input prevent duplicate
        rules checks flow entry points everywhere will can remain remains unchanged separate identical once
    """.split())
    if not set(re.findall("[a-z]+", value.lower())) <= vocabulary:
        return ""
    return " ".join(value.split())


def approach(db: sqlite3.Connection, repo: str, issue: int, content: str) -> str:
    if not content.startswith(FORMAT["POSTS"]["ISSUE_FORMAT"] + "\n") or not exists(db):
        return ""
    row = db.execute("""SELECT summary FROM architect_reviews WHERE repo=? AND issue=? AND request='initial'
        AND status='ready' AND mode='enforced' AND scope=?""", (repo, issue, FORMAT["digest"](content))).fetchone()
    return safe_summary(row[0], content) if row else ""


def require_clear(repo: str, issue: int) -> None:
    if rows(state_dir(), repo, "issue=? AND before_publish=1 AND status NOT IN ('ready','cancelled')", (issue,)):
        raise ValueError(f"Requested review before publication is pending. See helio architect show --issue {issue}")


def candidate(repo: str, issue: int, base: str, head: str, branch: str) -> None:
    state = state_dir()
    for row in rows(state, repo, "issue=? AND status='waiting' AND mode='requested'", (issue,)):
        task = {**json.loads(row["task"]), "branch": branch}
        if update(state, row, "queued", base=base, revision=head, task=json.dumps(task)):
            try:
                kick()
            except OSError:
                # The durable queue will be reclaimed by followups. Only explicit timing can block.
                print(f"ARCHITECT_QUEUED issue={issue} retry=followups")
    require_clear(repo, issue)


class publication_window:
    """Defer background writes while submit compares the complete issue body.

    Use a class because a generator context manager rewrites the traceback on frozen autofix refusals.
    """
    def __init__(self, state: Path, issue: int, *, sync: bool = False):
        self.path = state / f"issue-{issue}.sync.lock"
        self.sync = sync

    def __enter__(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = self.path.open("a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB if self.sync else fcntl.LOCK_SH)
        except BlockingIOError:
            return False
        except OSError:
            self.lock.close()
            raise
        return True

    def __exit__(self, *_: object) -> None:
        self.lock.close()
