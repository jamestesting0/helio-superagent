#!/usr/bin/env python3
"""Check that Helio's own tools still fit Elo Bot's current main, so a change there that breaks them is caught the
day it lands rather than when someone next needs the tool.

A failing check is a kit defect: Helio's tooling, not Elo Bot, needs a fix, and only the owner can make it. Each
defect is recorded once in state/kit-defects.json and announced once; it closes itself when the check passes again.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import runpy
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
GLOB = re.compile(r"[*?\[]")


def git(project: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True, timeout=120)


def unmatched(patterns: list[str], files: list[str]) -> list[str]:
    """Autofix protections that name a place in the repository but match nothing there: what they protected moved.
    A catch-all such as `**/migrations/**` or `*.env*` may legitimately match nothing yet."""
    anchored = [pattern for pattern in patterns if pattern and not GLOB.search(pattern.split("/", 1)[0])]
    return [pattern for pattern in anchored if not any(fnmatch.fnmatch(name, pattern) for name in files)]


def run_checks(home: Path, project: Path, entry: str, deny: list[str], probe=None, identify=None) -> tuple[str, dict[str, str | None]]:
    """Main's revision and each check's problem (None when it passes)."""
    fetched = git(project, "fetch", "-q", "origin", "main")
    # A cached origin/main could be days old: report nothing rather than a stale verdict. git's message is left out,
    # since it can quote a remote URL with credentials in it.
    if fetched.returncode:
        raise RuntimeError(f"fetching origin/main failed (git exit {fetched.returncode})")
    main = git(project, "rev-parse", "--verify", "origin/main").stdout.strip()
    files = git(project, "ls-tree", "-r", "--name-only", main).stdout.splitlines()
    results: dict[str, str | None] = {}
    beta = runpy.run_path(str(HERE / "helio_beta_run.py"))
    problems = [] if entry in files else [f"the beta entry file {entry} (HELIO_BETA_ENTRY) is not on main"]
    try:
        beta["environment"](home, os.getuid(), probe or beta["database_probe"], identify or beta["discord_bot_id"])
    except beta["RunError"] as error:
        problems.append(str(error))
    except OSError as error:
        problems.append(f"the beta environment files are unreadable ({type(error).__name__})")
    results["beta-launch"] = "; ".join(problems) or None
    missing = unmatched(deny, files)
    results["autofix-paths"] = (
        "HELIO_AUTOFIX_DENY protects " + ", ".join(missing) + ", which match no file on main; the protected code "
        "may have moved, so automatic fixes could now edit it") if missing else None
    return main, results


def load(state: Path) -> dict:
    try:
        return json.loads((state / "kit-defects.json").read_text())
    except FileNotFoundError:
        return {"checked_main": "", "open": {}}


def save(state: Path, data: dict) -> None:
    path = state / "kit-defects.json"
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    temporary.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
    os.replace(temporary, path)


def record(state: Path, main: str, results: dict[str, str | None], now: float) -> list[str]:
    """Event lines for defects that opened or closed with this result. A transient failure (a database timeout)
    words itself differently each time, so a changed reason is recorded for `helio doctor` without a new event."""
    data, lines = load(state), []
    opened = data.setdefault("open", {})
    for check, problem in results.items():
        known = opened.get(check)
        if problem:
            opened[check] = {"reason": problem, "main": main, "since": (known or {}).get("since", int(now))}
            if not known:
                lines.append(f'FOLLOWUP_KIT_DEFECT check={check} main={main[:12]} reason="{problem}" audience=owner')
        elif known:
            del opened[check]
            lines.append(f"FOLLOWUP_KIT_DEFECT_RESOLVED check={check} main={main[:12]}")
    # While a defect is open, every cycle checks again: a recovered database or a corrected setting closes it
    # without waiting for main to move.
    data["checked_main"] = "" if opened else main
    save(state, data)
    return lines


def settings() -> tuple[str, list[str]]:
    entry = os.environ.get("HELIO_BETA_ENTRY", "")
    if not entry:
        raise RuntimeError("HELIO_BETA_ENTRY is not set; run helio update")
    return entry, [item for item in os.environ.get("HELIO_AUTOFIX_DENY", "").split(",") if item]


def due(home: Path, project: Path, state: Path, now: float | None = None) -> list[str]:
    """Run the checks when main moved since the last run; the follow-ups watcher calls this every cycle."""
    remote = git(project, "ls-remote", "origin", "refs/heads/main").stdout.split()
    if not remote or remote[0] == load(state).get("checked_main"):
        return []
    entry, deny = settings()
    main, results = run_checks(home, project, entry, deny)
    return record(state, main, results, time.time() if now is None else now)


def report(record_defects: bool = False) -> int:
    """`helio beta canary`: run every check now and show the result; --record also updates the defect records."""
    home = Path.home()
    project = Path(os.environ.get("HELIO_PROJECT", home / "PythonProjects/elo-bot"))
    entry, deny = settings()
    revision, results = run_checks(home, project, entry, deny)
    for check, problem in results.items():
        print(f"CANARY_{'FAIL' if problem else 'OK'} {check}" + (f": {problem}" if problem else "") + f" (main {revision[:12]})")
    if record_defects:
        for line in record(home / ".dori/elobot/state", revision, results, time.time()):
            print(line)
    return 1 if any(results.values()) else 0


if __name__ == "__main__":
    import sys
    raise SystemExit(report("--record" in sys.argv[1:]))
