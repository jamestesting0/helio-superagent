# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Offline visual review: render the EloBot screens a change alters, before and after, and post them on its PR.

Screens are EloBot's catalog (`tests/_visual_*.py`, each module's SCREENS): the exact Discord payloads the bot
sends, built by its real builders from test fixtures. Both sides are captured with the verification interpreter;
only screens whose payload or images differ are rendered (discord-inbound/visuals, Helio's Chrome, no network).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import sys
import subprocess
import tempfile
import time
from typing import Callable, Final
from urllib.parse import quote

HERE: Final = Path(__file__).resolve().parent
PROOF: Final = runpy.run_path(str(HERE / "helio_regression_proof.py"))
# The installed copy: it has the locked dependencies (bun install --offline) and the private font files.
RENDERER: Final = Path.home() / ".dori/discord-inbound/visuals/cli.ts"
# Paths Elo Bot never loads (tests, docs, CI), as release approval defines them; anything else may change a screen.
NOT_DEPLOYED: Final = runpy.run_path(str(HERE / "helio_approval.py"))["NOT_DEPLOYED"]
# The screen fixtures and their helpers are tests, but they decide what a screen shows.
SCREEN_FIXTURE: Final = re.compile(r"tests/_(?!_)[^/]*\.py")
MARKER: Final = "<!-- helio-visuals:"
# Part of the comment's identity: a comment posted by an older layout or renderer for the same screens is replaced.
# Raise it whenever comment() or discord-inbound/visuals changes what is posted.
LAYOUT: Final = 3
SHOWN: Final = 20  # screens with images per comment; gh attaches at most 50 files per command
ATTACHMENT: Final = "](https://github.com/user-attachments/assets/"
LOCAL_IMAGE: Final = re.compile(r"!\[[^\]]*\]\(\./")

# Runs inside each worktree with the verification interpreter and -I. Writes CAPTURES/<key>/screen.json with the
# screen's files and local assets beside it, and RESULTS with a digest (or the error) per screen.
RUNNER: Final = r'''
import hashlib, importlib, json, re, socket, sys, traceback
from pathlib import Path
sys.dont_write_bytecode = True
tree, captures, results_path = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
selected = set(sys.argv[4:])
sys.path.insert(0, str(tree))
def offline(*args, **kwargs):
    raise OSError("visual screens run offline; mock this network call")
socket.socket.connect = socket.socket.connect_ex = socket.socket.sendto = socket.socket.sendmsg = offline
socket.create_connection = socket.getaddrinfo = offline
results = {}
def localize(value, prefixes, assets):
    if isinstance(value, dict):
        return {key: localize(item, prefixes, assets) for key, item in value.items()}
    if isinstance(value, list):
        return [localize(item, prefixes, assets) for item in value]
    if isinstance(value, str):
        for prefix, root in prefixes.items():
            if value.startswith(prefix):
                path = root + value[len(prefix):].split("?")[0]
                if not (tree / path).resolve().is_relative_to(tree.resolve()):
                    raise ValueError(f"{value} points outside the repository")
                assets.add(path)
                return "capture:" + path
    return value
for module_path in sorted((tree / "tests").glob("_visual_*.py")):
    try:
        screens = importlib.import_module("tests." + module_path.stem).SCREENS
    except BaseException:
        results[module_path.stem] = {"error": traceback.format_exc().strip().splitlines()[-1]}
        continue
    for key, build in screens.items():
        if selected and key not in selected:
            continue
        try:
            if key in results:
                raise ValueError(f"duplicate screen key {key!r}")
            if not re.fullmatch(r"[a-z0-9_]+", key):
                raise ValueError(f"screen key {key!r} must be lowercase letters, digits and underscores")
            data = build()
            files = data.pop("files")
            assets = set()
            data = localize(data, data.pop("local_assets"), assets)
            avatar = data["bot"]["avatar"]
            if not (tree / avatar).resolve().is_relative_to(tree.resolve()):
                raise ValueError(f"bot avatar {avatar} points outside the repository")
            assets.add(avatar)
            data["files"] = sorted(files)
            text = json.dumps(data, sort_keys=True, ensure_ascii=False)
            digest = hashlib.sha256(text.encode())
            out = captures / key
            for name in sorted(files):
                if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
                    raise ValueError(f"attachment name {name!r} must be a plain file name")
                (out / "files").mkdir(parents=True, exist_ok=True)
                (out / "files" / name).write_bytes(files[name])
                digest.update(b"\0file\0" + name.encode() + b"\0" + hashlib.sha256(files[name]).digest())
            for path in sorted(assets):
                content = (tree / path).read_bytes()
                (out / path).parent.mkdir(parents=True, exist_ok=True)
                (out / path).write_bytes(content)
                digest.update(b"\0asset\0" + path.encode() + b"\0" + hashlib.sha256(content).digest())
            (out / "screen.json").write_text(text, encoding="utf-8")
            results[key] = {"digest": digest.hexdigest(), "title": data["title"], "where": data["where"]}
        except BaseException:
            results[key] = {"error": traceback.format_exc().strip().splitlines()[-1]}
results_path.write_text(json.dumps(results))
'''


class Refused(RuntimeError):
    """The change cannot be reviewed visually as it stands."""


@dataclass(frozen=True)
class Screen:
    key: str
    title: str
    where: str
    before: Path | None  # PNG; None for a new screen
    after: Path


@dataclass(frozen=True)
class Review:
    screens: tuple[Screen, ...] = ()
    digest: str = ""
    directory: Path | None = None
    counts: dict[str, int] = field(default_factory=dict)
    messages: dict[str, dict] = field(default_factory=dict)


def screen_payload(path: Path) -> dict:
    screen = json.loads(path.read_text())
    payload = screen.get("modal", screen.get("message"))
    if not isinstance(payload, dict):
        raise Refused(f"{path.name} has no message or modal payload")
    return payload


def verify_messages(messages: dict[str, dict], checks: list) -> None:
    """Compare only selected properties of fixture payloads, never execute a user-supplied expression."""
    for check in checks:
        key, path = check["screen"], check["path"]
        try:
            value = messages[key]
            for step in path:
                if not isinstance(value, (dict, list)):
                    raise TypeError
                value = value[step]
        except (IndexError, TypeError, KeyError):
            raise Refused(f"missing visual evidence for {key} at {path}") from None
        if "equals" in check:
            passed = json.dumps(value, sort_keys=True) == json.dumps(check["equals"], sort_keys=True)
        else:
            passed = isinstance(value, str) and check["contains"] in value
        if not passed:
            raise Refused(f"visual mismatch on {key} at {path}: {check['label']}. Inspect the captured payload.")


def run(argv: list[str], cwd: Path, timeout: int = 600, env: dict[str, str] | None = None) -> str:
    try:
        result = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:  # as a refusal, so an upload that timed out is still read back
        raise Refused(f"{argv[0]} {argv[1] if len(argv) > 1 else ''} timed out after {timeout} s") from None
    if result.returncode:
        raise Refused((result.stderr or result.stdout).strip()[-1000:] or f"{argv[0]} failed")
    return result.stdout


def touched(project: Path, base: str, head: str) -> bool:
    # --no-renames lists both ends of a move, so moving an asset out of assets/ still counts.
    paths = run(["git", "diff", "--name-only", "--no-renames", "-z", base, head], project).split("\0")
    return any(SCREEN_FIXTURE.fullmatch(path) or not NOT_DEPLOYED.fullmatch(path) for path in paths if path)


def capture(python: Path, tree: Path, captures: Path, selected: tuple[str, ...] = ()) -> dict[str, dict]:
    """Screens run with an empty environment (no tokens or settings from Helio's) and a throwaway HOME."""
    results = captures / "results.json"
    captures.mkdir(parents=True)
    home = captures.parent / f"{captures.name}-home"
    home.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8", "TZ": "UTC"}
    run([str(python), "-I", "-c", RUNNER, str(tree), str(captures), str(results), *selected], tree, env=env)
    return json.loads(results.read_text())


def proposal(project: Path, revision: str, python: Path, out: Path, keys: list[str], patch: Path | None = None,
             render: Callable | None = None) -> None:
    """Run selected repository builders on a disposable revision, outside the implementation checkout."""
    if not keys or any(not re.fullmatch("[a-z0-9_]+", key) for key in keys) or len(set(keys)) != len(keys):
        raise Refused("select distinct catalog screen keys")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="helio-proposal-") as tmp:
        tree, captures = Path(tmp) / "tree", Path(tmp) / "screens"
        run(["git", "worktree", "add", "--detach", str(tree), revision], project)
        try:
            if patch:
                run(["git", "apply", "--", str(patch.resolve())], tree)
            results = capture(python, tree, captures, tuple(keys))
        finally:
            run(["git", "worktree", "remove", "--force", str(tree)], project)
        for key in keys:
            if "digest" not in results.get(key, {}):
                raise Refused(f"{key}: " + results.get(key, {}).get("error", "no capture for this screen"))
            shutil.copyfile(captures / key / "screen.json", out / f"{key}.json")
        (captures / "results.json").unlink()
        (render or render_captures)(captures, out)


def collect(project: Path, base: str, head: str, python: Path, root: Path, *, head_tree: Path | None = None) -> dict:
    trees: list[Path] = []
    try:
        before_tree = root / "before"
        run(["git", "worktree", "add", "--detach", str(before_tree), base], project)
        trees.append(before_tree)
        if head_tree is not None:
            after_tree = head_tree
        else:
            after_tree = root / "after"
            run(["git", "worktree", "add", "--detach", str(after_tree), head], project)
            trees.append(after_tree)
        # Base's own catalog first: a head screen module that imports code new on head fails to import on base,
        # and its existing screens would otherwise all look new.
        own = capture(python, before_tree, root / "captures/base")
        # Head's new or edited screen fixtures/helpers run against base's code; skip the second base capture when
        # no screen fixture or non-test helper under tests/ changed.
        fixture_changes = [
            path for path in PROOF["changed_tests"](after_tree, base, head)
            if SCREEN_FIXTURE.fullmatch(path) or not Path(path).name.startswith("test_")
        ]
        if fixture_changes:
            for path in fixture_changes:
                destination = before_tree / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes((after_tree / path).read_bytes())
            before = capture(python, before_tree, root / "captures/before")
            use_before = True
        else:
            before = own
            use_before = False
        after = capture(python, after_tree, root / "captures/after")
    finally:
        for tree in reversed(trees):
            run(["git", "worktree", "remove", "--force", str(tree)], project)
    failed = {key: value["error"] for key, value in after.items() if "error" in value}
    if failed:
        raise Refused("visual screens fail on the task head: "
                      + "; ".join(f"{key}: {error}" for key, error in sorted(failed.items()))[:900])
    messages = {key: screen_payload(root / "captures/after" / key / "screen.json")
                for key in after}
    pending = root / "pending"
    pending.mkdir()
    source = {key: ("before" if use_before and "digest" in before.get(key, {}) else "base") for key in after}
    before = {key: before.get(key, {}) if source[key] == "before" else own.get(key, {}) for key in after}
    shown: list[tuple[str, dict, bool]] = []
    for key, screen in after.items():
        old = before[key]
        if old.get("digest") == screen["digest"]:
            continue
        had_before = "digest" in old
        shown.append((key, screen, had_before))
        shutil.copytree(root / "captures/after" / key, pending / f"{key}--after")
        if had_before:
            shutil.copytree(root / "captures" / source[key] / key, pending / f"{key}--before")
    identity = [LAYOUT, *((key, before.get(key, {}).get("digest"), after[key]["digest"]) for key, _, _ in shown)]
    return {"shown": shown, "messages": messages, "identity": identity}


def capture_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise Refused("unexpected link in screen captures")
        if path.is_file():
            digest.update(path.relative_to(root).as_posix().encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def review(project: Path, base: str, head: str, python: Path, out: Path,
           render: Callable | None = None, *, inputs: dict | None = None, fresh: bool = False,
           head_tree: Path | None = None) -> Review:
    """Reuse the catalog on an identical retry. Render reuse additionally checks the fully resolved page and browser."""
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    cache = state_dir() / "visuals" / "captures"
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = hashlib.sha256(json.dumps([str(project), base, head, inputs, Path(__file__).read_text(),
                                      Path(PROOF["__file__"]).read_text()], sort_keys=True).encode()).hexdigest()
    slot = cache / key
    with tempfile.TemporaryDirectory(prefix="helio-visuals-") as temporary:
        root = Path(temporary)
        pending = root / "pending"
        data = None
        with (cache / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for old in cache.iterdir():
                if re.fullmatch("[0-9a-f]{64}", old.name) and not 0 <= time.time() - old.stat().st_mtime <= 1800:
                    shutil.rmtree(old, ignore_errors=True)
            if inputs and not fresh and slot.is_dir():
                try:
                    shutil.copytree(slot / "bundle", root / "bundle", symlinks=True)
                    if capture_digest(root / "bundle") == (slot / "checksum").read_text():
                        data = json.loads((root / "bundle/meta.json").read_text())
                        pending = root / "bundle/pending"
                        print(f"VISUAL_CAPTURE_REUSED head={head}", file=sys.stderr)
                except (OSError, ValueError, Refused):
                    data = None
            if data is None:
                shutil.rmtree(slot, ignore_errors=True)
        if data is None:
            data = collect(project, base, head, python, root, head_tree=head_tree)
            if inputs:
                with (cache / ".lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    shutil.rmtree(slot, ignore_errors=True)
                    shutil.copytree(pending, slot / "bundle/pending")
                    (slot / "bundle/meta.json").write_text(json.dumps(data))
                    (slot / "checksum").write_text(capture_digest(slot / "bundle"))
        shown, messages, identity = data["shown"], data["messages"], data["identity"]
        if shown:
            if render:
                render(pending, out)
            else:
                render_captures(pending, out, slot if inputs and not fresh else None)
    screens = tuple(Screen(key, screen["title"], screen["where"],
                           out / f"{key}--before.png" if had_before else None, out / f"{key}--after.png")
                    for key, screen, had_before in shown)
    changed = sum(screen.before is not None for screen in screens)
    return Review(screens, hashlib.sha256(json.dumps(identity).encode()).hexdigest() if screens else "", out,
                  {"changed": changed, "new": len(screens) - changed}, messages)


def render_captures(captures: Path, out: Path, slot: Path | None = None) -> None:
    browser = runpy.run_path(str(HERE / "helio-browser.py"))  # only here: plan commands load this module too
    env = {**os.environ, "HELIO_CHROME": str(browser["CHROME"]), "HELIO_CHROME_PKG": str(browser["PKG"])}
    try:
        run(["bun", str(RENDERER), "render", str(captures), str(out), *([str(slot)] if slot else [])], RENDERER.parent, timeout=300, env=env)
    except Refused as error:
        raise Refused(f"visual render failed: {error}") from None


def summary(result: Review) -> str:
    return ", ".join(f"{count} {name}" for name, count in result.counts.items() if count)


def verification_row(result: Review | None, declared: dict | None) -> tuple[tuple[str, str], ...]:
    """The PR's Verification row: rendered screens, the worker's reason when none changed, nothing if untouched."""
    if result is None:
        return ()
    if result.screens:
        total = len(result.screens)
        return (("Visual review", f"{total} screen{'s' * (total != 1)} ({summary(result)}), shown in the Visual review comment"),)
    if declared is None:
        raise Refused("bot code changed but no visual screen changed: if Discord users see the change, cover it in "
                      "tests/_visual_*.py and check it with helio pr visuals; otherwise add "
                      '"visuals": {"none": "<why nothing visible changed>"} to the result file')
    return (("Visual review", f"none: {declared['none']}"),)


def states(group: list[Screen]) -> list[str]:
    """Row labels. A screen's title names its state; where titles repeat, only the screen keys tell them apart."""
    titles = [screen.title for screen in group]
    if len(set(titles)) == len(titles):
        return titles
    return [screen.key.replace("_", " ").capitalize() for screen in group]


def comment(result: Review) -> tuple[str, list[Path]]:
    """The comment body and the images it shows, in upload order: one section per place a screen appears, one row
    per state. A Before image identical to the row above is not shown again."""
    groups: dict[str, list[Screen]] = {}
    for screen in result.screens[:SHOWN]:
        groups.setdefault(screen.where, []).append(screen)
    lines = [f"{MARKER}{result.digest} -->", "## Visual review", ""]
    images: list[Path] = []
    for where, group in groups.items():
        lines += [f"### {where}", "", "| State | Before | After |", "| --- | --- | --- |"]
        previous = None
        for state, screen in zip(states(group), group):
            state = state.replace("|", "\\|")
            current = hashlib.sha256(screen.before.read_bytes()).digest() if screen.before else None
            if current is None:
                before = "New"
            elif current == previous:
                before = "Same as above"
            else:
                before = f"![{state}, before](./{screen.before.name})"
                images.append(screen.before)
            previous = current
            images.append(screen.after)
            lines.append(f"| {state} | {before} | ![{state}, after](./{screen.after.name}) |")
        lines.append("")
    if len(result.screens) > SHOWN:
        lines += ["Not shown here: " + ", ".join(screen.title for screen in result.screens[SHOWN:]) + ".", ""]
    lines.append("Rendered offline from the bot's payloads with test fixtures, in Discord's dark theme; not live Discord.")
    return "\n".join(lines) + "\n", images


COMMENTS: Final = """query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) { headRefOid headRefName baseRef { target { oid } }
    comments(first: 100, after: $after) { pageInfo { hasNextPage endCursor }
      nodes { id body isMinimized viewerDidAuthor } } } } }"""
MINIMIZE: Final = """mutation($id: ID!) {
  minimizeComment(input: {subjectId: $id, classifier: OUTDATED}) { minimizedComment { isMinimized } } }"""
OURS: Final = re.compile(re.escape(MARKER) + r"[0-9a-f]{64} -->\n")


def gh(argv: list[str], cwd: Path | None = None) -> str:
    return run(argv, cwd or Path.cwd(), timeout=300)


def state_dir() -> Path:
    return Path(os.environ.get("DORI_STATE_DIR", str(Path.home() / ".dori/elobot/state")))


def workspace(issue: int) -> Path:
    """A fresh render directory per submit, so concurrent submits never upload each other's images."""
    root = state_dir() / "visuals"
    root.mkdir(parents=True, exist_ok=True)
    for old in root.glob(f"issue-{issue}-*"):
        if time.time() - old.stat().st_mtime > 86400:
            shutil.rmtree(old, ignore_errors=True)
    return Path(tempfile.mkdtemp(prefix=f"issue-{issue}-", dir=root))


def hold_path(branch: str, head: str) -> Path:
    return state_dir() / "visuals/pending" / quote(branch, safe="") / head


def hold(branch: str, head: str) -> None:
    """Called before the PR is published: until post() finishes for this head, readiness reports a repair.
    One empty file per head, so a submit for another head never clears or rewrites this one."""
    path = hold_path(branch, head)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


def pending(branch: str, head: str) -> bool:
    return hold_path(branch, head).exists()


class exclusive:
    """One submit per branch at a time, from verification to the visual comment: overlapping submits could
    otherwise replace a newer comparison with an older one or clear each other's hold. A second one refuses.

    A class, not @contextmanager: that one rewrites `__traceback__` on exceptions passing through, which frozen
    dataclass exceptions (helio-autofix's Refused) reject."""

    def __init__(self, branch: str) -> None:
        self.branch = branch

    def __enter__(self) -> None:
        locks = state_dir() / "visuals/locks"
        try:  # e.g. an unwritable state directory: a refusal, not a traceback, from either entry point
            locks.mkdir(parents=True, exist_ok=True)
            self.lock = (locks / f"{quote(self.branch, safe='')}.lock").open("a")
        except OSError as error:
            raise Refused(f"cannot lock {self.branch} for this submit: {error}") from None
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock.close()
            raise Refused(f"another submit for {self.branch} is running; let it finish, then check the PR") from None

    def __exit__(self, *_: object) -> None:
        self.lock.close()


def post(url: str, result: Review, head: str, base: str | None, authorize: Callable[[], None] = lambda: None,
         command: Callable[[list[str], Path | None], str] = gh) -> str | None:
    """Make Helio's one current visual-review comment on the PR match `result`; idempotent on retry.

    Comments are matched by a complete marker and by the authenticated account (`viewerDidAuthor`): anyone can
    comment on a public PR, and the owner shares Helio's GitHub account, so neither alone is enough. Callers hold
    `exclusive(branch)`. Every read checks the PR head, and main unless `base` is None (automatic fixes accept main
    advancing during their run), so a submit overtaken by a push or a merge changes nothing but its own comment."""
    match = re.fullmatch(r"https://github\.com/([^/]+)/([^/]+)/pull/(\d+)", url)
    if not match:
        raise Refused(f"not a pull request URL: {url}")
    owner, name, number = match.groups()

    def read() -> tuple[str, dict, list[dict]]:
        nodes: list[dict] = []
        cursor = None
        while True:
            data = json.loads(command(["gh", "api", "graphql", "-f", f"query={COMMENTS}", "-F", f"owner={owner}",
                                       "-F", f"name={name}", "-F", f"number={number}",
                                       *(["-f", f"after={cursor}"] if cursor else [])], None))
            pull = data["data"]["repository"]["pullRequest"]
            nodes += pull["comments"]["nodes"]
            if not pull["comments"]["pageInfo"]["hasNextPage"]:
                moved = ""
                if pull["headRefOid"] != head:
                    moved = f"the PR head is {pull['headRefOid'][:12]}, not the verified {head[:12]}; rerun submit for the current head"
                elif base is not None and pull["baseRef"]["target"]["oid"] != base:
                    moved = "main moved past the base these renders were compared with; rerun submit"
                return moved, pull, [node for node in nodes if node["viewerDidAuthor"] and OURS.match(node["body"])]
            cursor = pull["comments"]["pageInfo"]["endCursor"]

    def complete(node: dict) -> bool:
        return (node["body"].startswith(f"{MARKER}{result.digest} -->") and not LOCAL_IMAGE.search(node["body"])
                and node["body"].count(ATTACHMENT) == expected)

    def minimize(nodes: list[dict]) -> None:
        stale = [node for node in nodes if not node["isMinimized"]]
        if stale:
            authorize()
        for node in stale:
            command(["gh", "api", "graphql", "-f", f"query={MINIMIZE}", "-F", f"id={node['id']}"], None)

    body, images = comment(result) if result.screens else ("", [])
    expected = len(images)
    moved, pull, existing = read()
    if moved:
        raise Refused(moved)
    current = next((node for node in existing if result.screens and complete(node) and not node["isMinimized"]), None)
    if result.screens and current is None:
        assert result.directory is not None
        (result.directory / "comment.md").write_text(body)
        authorize()
        failure = None
        try:
            command(["gh", "pr", "comment", url, "--body-file", "comment.md",
                     *(part for image in images for part in ("--attach", f"./{image.name}"))], result.directory)
        except Refused as error:  # gh may have posted part of the comment: read back before deciding
            failure = error
        known = {node["id"] for node in existing}
        moved, _, after = read()
        posted = [node for node in after if node["id"] not in known]
        if moved:  # overtaken while uploading: this comparison is stale, so it must not stay visible
            minimize(posted)
            raise Refused(moved)
        current = next((node for node in posted if complete(node)), None)
        if current is None:
            minimize(posted)
            raise Refused("the visual review comment did not keep every image; the partial comment was minimized, "
                          "rerun submit to post it again" + (f" ({failure})" if failure else ""))
        existing += posted
    minimize([node for node in existing if current is None or node["id"] != current["id"]])
    hold_path(pull["headRefName"], head).unlink(missing_ok=True)
    if current is None:
        return None
    return f"VISUALS_POSTED screens={len(result.screens)} {summary(result)}".rstrip()
