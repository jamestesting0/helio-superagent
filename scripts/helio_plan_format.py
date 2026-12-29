"""Canonical GitHub rendering and validation of structured plans."""
import base64
import hashlib
import json
import re

MARKER = "<!-- helio-plan v1 -->"
DATA = re.compile(r"<!-- helio-plan-data:([A-Za-z0-9+/=]+) -->\s*\Z")
HASHED = ("title", "size", "live_beta", "in_short", "why", "scope", "decisions", "open_questions", "done_when", "risks")


def helio_decided(decision: dict) -> bool:
    return decision["decided_by"].strip().lower() in ("helio", "helio's recommendation")


def content_hash(data: dict) -> str:
    fields = {key: data.get(key) for key in HASHED}
    if "github_edit" in data:
        fields["github_edit"] = data["github_edit"]
    canonical = json.dumps(fields, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()[:12]


def cell(value: str) -> str:
    return " ".join(value.split()).replace("|", "\\|")


def approved(data: dict) -> bool:
    approval = data.get("approval") or {}
    return approval.get("revision") == data["revision"] and approval.get("hash") == content_hash(data)


def status(data: dict) -> str:
    if data["open_questions"]:
        return "Draft: needs answers"
    if approved(data):
        return "Approved" + (f" · {data['status_note']}" if data.get("status_note") else "")
    return "Awaiting approval"


def visible(issue: int, data: dict) -> str:
    beta = data["live_beta"]
    if data.get("github_edit"):
        return re.sub(r"^\*\*Status:\*\* .*", f"**Status:** {status(data)} · **Revision** {data['revision']} · "
                      f"**Size** {data['size']} · **Live beta test:** {beta}", data["github_edit"], count=1, flags=re.M)
    lines = [MARKER, f"## 📋 Plan for #{issue}: {data['title']}",
             f"**Status:** {status(data)} · **Revision** {data['revision']} · **Size** {data['size']} · **Live beta test:** {beta}",
             "", f"> **In short:** {cell(data['in_short'])}", "", "### Why", *(f"- {cell(why)}" for why in data["why"]),
             "", "### Scope", "| Where | Today | After |", "|---|---|---|",
             *(f"| {cell(c['where'])} | {cell(c['today'])} | {cell(c['after'])} |" for c in data["scope"]["changes"])]
    if data["scope"].get("not_included"):
        lines += ["", "**Not included:** " + "; ".join(cell(item) for item in data["scope"]["not_included"]) + "."]
    if data["decisions"]:
        lines += ["", "### Decisions", "| Question | Decision | Decided by |", "|---|---|---|",
                  *(f"| {cell(d['question'])} | {cell(d['decision'])} | "
                    f"{'Helio' + chr(39) + 's recommendation ⚑' if helio_decided(d) else cell(d['decided_by'])} |" for d in data["decisions"])]
    if data["open_questions"]:
        lines += ["", "### ❓ Needs your answer", *(f"- {cell(q)}" for q in data["open_questions"])]
    if data["done_when"]:
        lines += ["", "### Done when (beyond the Scope table)", *(f"- [ ] {cell(check)}" for check in data["done_when"])]
    if data["risks"]:
        lines += ["", "### Risks", *(f"- {r['level']}: {cell(r['what'])} {cell(r['mitigation'])}" for r in data["risks"])]
    return "\n".join(lines)


def render(issue: int, data: dict) -> str:
    data = dict(data)
    semantic = {key: value for key, value in data.items() if key not in ("posted_at", "publication_id")}
    if "publication_id" in data:
        data["publication_id"] = hashlib.sha256(
            json.dumps([issue, semantic], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    lines = [visible(issue, data)]
    if data.get("technical_notes") and not data.get("github_edit"):
        lines += ["", "<details><summary>Technical notes (optional reading)</summary>", "", data["technical_notes"].strip(), "</details>"]
    history = "; ".join(f"r{h['revision']}: {cell(h['note'])}" for h in data["history"])
    if data["open_questions"]:
        approval = "Approval: answer the open questions first."
    elif approved(data):
        a = data["approval"]
        approval = f"Approved: revision {a['revision']} by {cell(a['by'])} (Discord message {a['message']}), content hash {a['hash']}."
    else:
        approval = "Approval: waiting. Reply **approve** to Helio in Discord, or say what to change."
    encoded = base64.b64encode(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).decode()
    lines += ["", "---", f"Revision history: {history}.", approval, f"<!-- helio-plan-data:{encoded} -->"]
    return "\n".join(lines)


def parse(body: str) -> dict | None:
    match = DATA.search(body.replace("\r\n", "\n"))
    if not body.startswith(MARKER) or not match:
        return None
    try:
        return json.loads(base64.b64decode(match.group(1), validate=True))
    except ValueError:
        return None


def intact(issue: int, body: str, data: dict | None) -> bool:
    return data is not None and render(issue, data) == body.replace("\r\n", "\n").rstrip()
