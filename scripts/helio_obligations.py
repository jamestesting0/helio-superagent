"""Durable requester obligations, settled only by a delivery receipt or a recorded waiver."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import time

SURFACE_EVERY_S = 3600


def state_dir() -> Path:
    return Path(os.environ.get("DORI_STATE_DIR") or Path.home() / ".dori/elobot/state")


def _own(state: Path) -> sqlite3.Connection:
    db = sqlite3.connect(state / "obligations.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS question_links (question TEXT PRIMARY KEY, channel TEXT, topic TEXT, requester TEXT,
            internal TEXT, created_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS waivers (key TEXT PRIMARY KEY, reason TEXT NOT NULL, at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS surfaced (key TEXT PRIMARY KEY, at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS obligations (key TEXT PRIMARY KEY, data TEXT NOT NULL,
            active INTEGER NOT NULL, relay_settled INTEGER NOT NULL DEFAULT 0, settled INTEGER NOT NULL DEFAULT 0);""")
    return db


def _read(path: Path, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    if not path.is_file():
        return []
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        try:
            return db.execute(sql, params).fetchall()
        except sqlite3.OperationalError as error:
            if str(error).startswith("no such table:"):
                return []
            raise


def delivered(state: Path, channel: str, event: str, target: str | None = None) -> bool:
    """Whether reply.ts or evidence.ts recorded a completed send of this event (to this message, when given)."""
    rows = _read(state / "reply-sends.sqlite", "SELECT target FROM reply_sends WHERE text_hash=? AND state='sent'",
                 (f"event:{channel}:{event}",))
    return any(target is None or row["target"] == target for row in rows)


def waive(state: Path, key: str, reason: str) -> None:
    if not reason.strip():
        raise ValueError("a waiver needs a reason")
    with closing(_own(state)) as db, db:
        db.execute("INSERT INTO waivers VALUES (?,?,?) ON CONFLICT(key) DO NOTHING", (key, reason.strip()[:300], time.time()))
    reconcile(state, key)


def waived(state: Path, key: str) -> bool:
    with closing(_own(state)) as db:
        return db.execute("SELECT 1 FROM waivers WHERE key=?", (key,)).fetchone() is not None


def conversation(state: Path, topic: str) -> dict | None:
    rows = _read(state / "discord-conversations.sqlite",
                 "SELECT channel_id, user_id, status FROM conversations WHERE anchor_message_id=?", (topic,))
    return dict(rows[0]) if rows else None


def link_question(state: Path, question: str, topic: str | None, internal: str | None) -> dict:
    if (topic is None) == (internal is None):
        raise ValueError("say who the answer is for: --for TOPIC (the requester's conversation) or --internal REASON")
    found = conversation(state, topic) if topic else None
    if topic and not found:
        raise ValueError(f"no conversation is anchored at {topic}; pass its anchor message ID or --internal REASON")
    if internal is not None and not internal.strip():
        raise ValueError("--internal needs a reason")
    link = {"question": question, "channel": found["channel_id"] if found else None, "topic": topic,
            "requester": found["user_id"] if found else None, "internal": internal.strip()[:300] if internal else None}
    with closing(_own(state)) as db, db:
        db.execute("INSERT INTO question_links VALUES (:question,:channel,:topic,:requester,:internal,:at) "
                   "ON CONFLICT(question) DO NOTHING", {**link, "at": time.time()})
    if topic:
        _record(state, {"key": f"question:{question}", "kind": "question-relay", "question": question,
                       "topic": topic, "channel": link["channel"], "requester": link["requester"],
                       "event": relay_event(question), "since": time.time()}, active=False)
    return link


def question_link(state: Path, question: str) -> dict | None:
    with closing(_own(state)) as db:
        row = db.execute("SELECT * FROM question_links WHERE question=?", (question,)).fetchone()
    return dict(row) if row else None


def relay_event(question: str) -> str:
    return f"question-{question}"


def pr_key(repo: str, issue: int, pr: str | None = None) -> str:
    return f"pr-ready:{repo}#{issue}" + (f":{pr.rsplit('/', 1)[-1]}" if pr else "")


def completion_event(repo: str, pr: str) -> str:
    return f"completion-pr-{repo.replace('/', '-')}-{pr.rsplit('/', 1)[-1]}"


def _record(state: Path, item: dict, active: bool = True) -> None:
    with closing(_own(state)) as db, db:
        db.execute("INSERT INTO obligations(key,data,active) VALUES (?,?,?) ON CONFLICT(key) DO NOTHING",
                   (item["key"], json.dumps(item), int(active)))


def destination(state: Path, repo: str, issue: int, pr: str, target: dict, since: float) -> dict:
    """Keep the original event for old send receipts. Corrections own separate events and waivers."""
    key, event = pr_key(repo, issue, pr), completion_event(repo, pr)
    channel, message = target["channel"], target["message"]
    with closing(_own(state)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT data FROM obligations WHERE key=?", (key,)).fetchone()
        old = json.loads(row[0]) if row else {}
        if target.get("request") or (old and (old["channel"], old["target"]) != (channel, message)):
            import hashlib
            suffix = hashlib.sha256(json.dumps([channel, message, target.get("request")]).encode()).hexdigest()[:20]
            key += ":" + suffix
            # Earlier sends reused one event across targets. Only an exact legacy destination
            # can inherit its receipt. A correction always has a distinct request.
            inherited = not target.get("request") and delivered(state, channel, event, message)
            event += "-" + suffix
        else:
            inherited = False
        item = {"key": key, "kind": "pr-ready", "repo": repo, "issue": issue, "pr": pr,
                "channel": channel, "target": message, "event": event, "since": since}
        db.execute("INSERT INTO obligations(key,data,active) VALUES (?,?,1) ON CONFLICT(key) DO NOTHING",
                   (key, json.dumps(item)))
        if inherited:
            db.execute("UPDATE obligations SET relay_settled=1,settled=1 WHERE key=? AND settled=0", (key,))
        return item


def shown_revision(state: Path, repo: str, issue: int, pr: str, channel: str, reply: str) -> str | None:
    """Resolve the actual result even after its notification has been pruned."""
    sent = _read(state / "reply-sends.sqlite",
                 "SELECT target,text_hash FROM reply_sends WHERE reply_id=? AND state='sent'", (reply,))
    receipts = {(r["target"], r["text_hash"]) for r in sent}
    root = pr_key(repo, issue, pr)
    rows = _read(state / "obligations.sqlite",
                 "SELECT data FROM obligations WHERE key=? OR substr(key,1,?)=?", (root, len(root)+1, root+":"))
    matches = {item.get("head") for row in rows if (item := json.loads(row["data"]))["channel"] == channel
               and (item["target"], f"event:{channel}:{item['event']}") in receipts}
    return matches.pop() if len(matches) == 1 else None


def record_pr(state: Path, repo: str, issue: int, data: dict) -> None:
    pr = data.get("pr")
    if not pr:
        return
    active_keys = set()
    for notice in data.get("notices", []):
        if notice.get("status") not in ("ready", "settled") or notice.get("superseded"):
            continue
        for target in notice.get("targets") or [data.get("authority") or {}]:
            if target.get("channel") and target.get("message"):
                item = destination(state, repo, issue, pr, target, notice.get("at", data.get("last_progress", time.time())))
                active_keys.add(item["key"])
                # Only an unsent result may move to a newer candidate. Never guess a legacy receipt's head.
                if notice.get("head") and not delivered(state, item["channel"], item["event"], item["target"]):
                    with closing(_own(state)) as db, db:
                        db.execute("UPDATE obligations SET data=? WHERE key=? AND settled=0",
                                   (json.dumps(dict(item, head=notice["head"])), item["key"]))
    # Keep pending debts through rework, but never offer an obsolete success to the sender.
    if "status" in data:
        active = data["status"] in ("ready", "settled") and not data.get("feedback_pending")
        with closing(_own(state)) as db, db:
            root = pr_key(repo, issue, pr)
            db.execute("UPDATE obligations SET active=0 WHERE (key=? OR substr(key,1,?)=?) AND settled=0",
                       (root, len(root)+1, root+":"))
            if active:
                db.executemany("UPDATE obligations SET active=1 WHERE key=? AND settled=0", [(k,) for k in active_keys])


def activate_question(state: Path, question: str) -> None:
    with closing(_own(state)) as db, db:
        db.execute("UPDATE obligations SET active=1 WHERE key=?", (f"question:{question}",))


def pr_completion_owed(state: Path, repo: str, issue: int, authority: dict, pr: str) -> bool:
    key = destination(state, repo, issue, pr, authority, time.time())["key"]
    return not reconcile(state, key)[1]


def reconcile(state: Path, key: str) -> tuple[bool, bool]:
    """Latch matching delivery before an acknowledgement can outlive its send receipt."""
    with closing(_own(state)) as db:
        row = db.execute("SELECT * FROM obligations WHERE key=?", (key,)).fetchone()
    if row is None:
        return False, False
    if row["settled"]:
        return True, True
    item = json.loads(row["data"])
    target = item.get("topic") or item["target"]
    sent = bool(row["relay_settled"]) or delivered(state, item["channel"], item["event"], target) or waived(state, key)
    topic = conversation(state, item["topic"]) if item.get("topic") else None
    settled = sent and (not topic or topic["status"] not in ("open", "on_hold"))
    with closing(_own(state)) as db, db:
        db.execute("UPDATE obligations SET relay_settled=?,settled=? WHERE key=?",
                   (int(sent), int(settled), key))
    return sent, settled


def owed(state: Path, repo: str) -> list[dict]:
    """Backfill existing sources, then reconcile persistent debts against receipts."""
    for row in _read(state / "issue-updates.sqlite", "SELECT issue, data FROM pr_waits WHERE repo=?", (repo,)):
        record_pr(state, repo, row["issue"], json.loads(row["data"]))
    answered = {row["id"]: row for row in _read(state / "discord-questions.sqlite",
                                               "SELECT id, status, updated FROM questions WHERE status IN ('answered','done')")}
    with closing(_own(state)) as db:
        links = db.execute("SELECT * FROM question_links WHERE topic IS NOT NULL").fetchall()
    for link in links:
        question = answered.get(link["question"])
        if question:
            _record(state, {"key": f"question:{link['question']}", "kind": "question-relay",
                           "question": link["question"], "channel": link["channel"], "topic": link["topic"],
                           "requester": link["requester"], "event": relay_event(link["question"]),
                           "since": question["updated"] / 1000 if question["updated"] > 1e11 else question["updated"]})
            activate_question(state, link["question"])
    with closing(_own(state)) as db:
        rows = db.execute("SELECT * FROM obligations WHERE active=1 AND settled=0").fetchall()
    items = []
    for row in rows:
        item = json.loads(row["data"])
        if item.get("repo", repo) != repo:
            continue
        sent, settled = reconcile(state, item["key"])
        if settled:
            continue
        item["send"] = (f"close conversation {item['topic']}; the relay is already settled" if sent else
                        f"reply once in channel {item['channel']} " +
                        (f"to message {item['target']} about PR {item['pr']}" if item.get("target") else
                         f"to topic anchor {item['topic']} for its requester, then close that conversation") +
                        f" with --event {item['event']} (evidence.ts or reply.ts)")
        items.append(item)
    return sorted(items, key=lambda item: -item["since"])


def surface(state: Path, repo: str, now: float | None = None) -> list[str]:
    """OBLIGATION_DUE lines for the monitor: each open obligation at most once per hour, until it is discharged."""
    now = time.time() if now is None else now
    lines = []
    items = owed(state, repo)
    with closing(_own(state)) as db, db:
        for item in items:
            last = db.execute("SELECT at FROM surfaced WHERE key=?", (item["key"],)).fetchone()
            if last and now - last["at"] < SURFACE_EVERY_S:
                continue
            db.execute("INSERT INTO surfaced VALUES (?,?) ON CONFLICT(key) DO UPDATE SET at=excluded.at", (item["key"], now))
            lines.append("OBLIGATION_DUE " + json.dumps(item, sort_keys=True))
    return lines
