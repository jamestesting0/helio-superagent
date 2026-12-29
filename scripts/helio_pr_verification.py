# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Submit-owned test evidence; run through helio pr submit or helio autofix submit."""
from __future__ import annotations

from contextlib import AbstractContextManager, contextmanager
from dataclasses import asdict
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Final, Iterable, Iterator, Protocol, TypedDict

LOADER = runpy.run_path(str(Path(__file__).with_name("helio_loader.py")))
GATE = LOADER["Lazy"](Path(__file__).with_name("helio_gate.py"))
PROOF: Final = LOADER["Lazy"](Path(__file__).with_name("helio_regression_proof.py"))
PROBE: Final = """
import importlib.metadata, json, pathlib, sys
print(json.dumps({"python": str(pathlib.Path(sys.executable).resolve()), "version": sys.version,
 "distributions": sorted((d.metadata.get("Name", ""), d.version) for d in importlib.metadata.distributions())}))
"""
# Imports every test module without running it: a missing or incompatible dependency shows up as a loader error.
IMPORT_PROBE: Final = """
import json, pathlib, sys, unittest
root, output = sys.argv[1:]
sys.path.insert(0, root)
loader = unittest.TestLoader()
loader.discover('tests')
pathlib.Path(output).write_text(json.dumps([str(error).strip().splitlines()[-1] for error in loader.errors]))
"""
PROBE_RUNNER: Final = """
import sys, unittest
root, name = sys.argv[1:]
sys.path.insert(0, root)
result = unittest.TextTestRunner(verbosity=1).run(unittest.TestLoader().loadTestsFromName(name))
sys.exit(0 if result.wasSuccessful() and result.testsRun else 1)
"""
STAMP: Final = "helio-requirements.json"  # inside .venv: main's manifests and the installed set it was synced to
MAIN: Final = "origin/main"  # the only reviewed source of shared-interpreter packages


class Refused(RuntimeError):
    """Verification evidence is missing, changed or not bound to this publication."""


class Counts(TypedDict):
    run: int
    failures: int
    errors: int
    skips: int
    unexpected: int


class Inputs(TypedDict):
    python: str
    version: str
    distributions_sha256: str
    manifests: dict[str, str]
    runner_sha256: str


class Regression(TypedDict):
    base: str
    head: str
    tests: list[str]
    before: Counts
    after: Counts


class OptionalEvidence(TypedDict, total=False):
    screen_checks: list[str]
    checks_sha256: str
    touched_tests: list[str]
    reused_at: float
    tier: str
    selected_tests: list[str]


class Suite(OptionalEvidence):
    counts: Counts
    inputs: Inputs
    started_at: float
    finished_at: float
    regressions: list[Regression]


class GateContext(TypedDict, total=False):
    feedback: str
    gate: str
    review: str
    generated: str


class Context(GateContext):
    issue: int
    branch: str
    route: str
    head: str
    base: str
    authority: str
    authority_proof: dict[str, Json]
    scope: str
    job: str
    generation: int | None


class Evidence(TypedDict):
    repo: str
    context: Context
    suite: Suite


Json = str | int | float | bool | None | list["Json"] | dict[str, "Json"]


class Publication(TypedDict):
    issue: int
    head: str
    branch: str
    scope: str
    authority: dict[str, Json]
    url: str
    verification: str


class Pull(TypedDict):
    headRefOid: str
    headRefName: str


class Store(Protocol):
    repo: str
    state: Path

    def operations(self) -> AbstractContextManager[sqlite3.Connection]: ...


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def canonical(value: Evidence | Suite | Context | Inputs) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def migrate(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS pr_verifications (
        id TEXT PRIMARY KEY, repo TEXT NOT NULL, issue INTEGER NOT NULL,
        head TEXT NOT NULL, base TEXT NOT NULL, branch TEXT NOT NULL,
        record TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'verified',
        pr TEXT, operation TEXT, created_at REAL NOT NULL, published_at REAL)""")


def command(argv: list[str], cwd: Path) -> str:
    result = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=600)
    if result.returncode:
        raise Refused((result.stderr or result.stdout).strip()[-1000:] or f"{argv[0]} failed")
    return result.stdout


def requirement_files(project: Path, revision: str) -> dict[str, str]:
    """The repository-root requirements*.txt files at `revision`, as path -> blob id."""
    files = {}
    for record in command(["git", "ls-tree", "-z", revision], project).split("\0"):
        if not record:
            continue
        metadata, path = record.split("\t", 1)
        if path.startswith("requirements") and path.endswith(".txt"):
            files[path] = metadata.split()[2]
    return files


def installed(python: Path, cwd: Path) -> str:
    """Digest of the distributions an interpreter has now (detects hand edits a stamp alone would miss)."""
    environment = json.loads(command([str(python), "-I", "-c", PROBE], cwd))
    return digest(json.dumps(environment["distributions"], sort_keys=True))


def uv_command() -> tuple[str, dict[str, str]]:
    uv = shutil.which("uv") or str(Path.home() / ".local/bin/uv")
    if not os.access(uv, os.X_OK):
        raise Refused("uv is required to sync an interpreter with main's requirements")
    # Inherited UV_*/PIP_* settings (an index URL, a constraint file) must not redirect what gets installed.
    env = {key: value for key, value in os.environ.items() if not key.startswith(("UV_", "PIP_"))}
    env["UV_INDEX_STRATEGY"] = "unsafe-best-match"  # requirements.txt adds PyTorch indexes, as in CI
    # uv's 30 s default failed three issue 68 submits on a stalled read of a 600 MB CUDA wheel.
    env["UV_HTTP_TIMEOUT"] = "300"
    return uv, env


CUDA_PIN = re.compile(r"^[ \t]*([A-Za-z0-9][A-Za-z0-9._-]*)[ \t]*==[ \t]*([^\s;#+]+)\+cu\d+", re.MULTILINE)


def cpu_overrides(texts: Iterable[str]) -> str:
    """One `name==version+cpu` override per CUDA-pinned requirement, as EloBot's CI installs them
    (.github/actions/setup-python-deps): verification never needs a GPU, and the CUDA build was 7 GB."""
    lines = dict.fromkeys(f"{name}=={version}+cpu" for text in texts for name, version in CUDA_PIN.findall(text))
    return "".join(line + "\n" for line in lines)


def uv_requirements(project: Path, files: dict[str, str], python: Path, overrides: str = "") -> None:
    """`uv pip install` (dependencies resolved) of main's root requirements files, from the exact blobs that were
    hashed, so a fetch in between cannot change what is installed; never a task's files, never the checkout's uv
    configuration."""
    uv, env = uv_command()
    with tempfile.TemporaryDirectory(prefix="helio-requirements-") as temporary:
        argv = [uv, "pip", "install", "--no-config", "--python", str(python)]
        for path, blob in sorted(files.items()):  # root-level names only; -r lines inside resolve next to them
            (Path(temporary) / path).write_text(command(["git", "cat-file", "blob", blob], project))
            argv += ["-r", str(Path(temporary) / path)]
        if overrides:
            (Path(temporary) / "helio-overrides.txt").write_text(overrides)
            argv += ["--overrides", str(Path(temporary) / "helio-overrides.txt")]
        result = subprocess.run(argv, cwd=temporary, capture_output=True, text=True, timeout=3600, env=env)
    if result.returncode:
        raise Refused("installing main's requirements failed: " + (result.stderr or result.stdout).strip()[-600:])


def sync(project: Path) -> None:
    """Install main's requirements into the shared interpreter unless it already matches them (caller holds the lock).

    The shared .venv also serves beta, the browser helper and workers' focused tests, so it is only ever added to,
    never pruned; proofs do not use it (see `interpreter`). The stamp holds main's manifests digest and the installed
    digest, so a hand edit is synced again."""
    files = requirement_files(project, MAIN)
    if not files:
        return
    python, stamp = project / ".venv/bin/python", project / ".venv" / STAMP
    wanted = digest(json.dumps(files, sort_keys=True))
    try:
        recorded = json.loads(stamp.read_text())
    except (OSError, ValueError):
        recorded = {}
    if recorded.get("manifests") == wanted and recorded.get("installed") == installed(python, project):
        return
    uv_requirements(project, files, python)
    stamp.write_text(json.dumps({"manifests": wanted, "installed": installed(python, project)}) + "\n")


@contextmanager
def environment(project: Path) -> Iterator[None]:
    """The shared interpreter, synced with main's requirements under its lock (exclusive to sync, shared while used).

    The shared .venv stayed on a three-week-old requirements set while main moved to interactions.py 6.0 and added
    discord.py-self, so every proof failed to import tests until someone patched it by hand (issue 67, 2026-12-04)."""
    venv = project / ".venv"
    if not venv.is_dir():
        yield  # no shared interpreter here; its user reports a missing python itself
        return
    with (venv / "helio-sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        sync(project)
        fcntl.flock(lock, fcntl.LOCK_SH)
        yield


def ensure_environment(project: Path) -> None:
    """Sync the shared interpreter once without holding it (beta: a long-running bot must not block later syncs)."""
    with environment(project):
        pass


def bare_interpreter(project: Path) -> Path:
    """Main declares no requirements: verify with a clean standard-library venv of the project's Python, never the
    shared one, so a package left behind there (or by a removed last requirements file) cannot pass a proof."""
    root = verification_root()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = root / "no-requirements"
    python, stamp = target / "bin/python", target / "helio-verified.json"
    with (root / "build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            recorded = json.loads(stamp.read_text())
        except (OSError, ValueError):
            recorded = {}
        if not python.exists() or recorded.get("installed") != installed(python, project):
            shutil.rmtree(target, ignore_errors=True)
            base = project / ".venv/bin/python"
            if not base.exists():
                raise Refused(f"{base} is missing; it is the Python version the project is verified with")
            command([str(base), "-m", "venv", "--without-pip", str(target)], project)
            stamp.write_text(json.dumps({"manifests": None, "installed": installed(python, project)}) + "\n")
    return python


def verification_root() -> Path:
    return Path(os.environ.get("DORI_STATE_DIR", str(Path.home() / ".dori/elobot/state"))) / "verify-venvs"


def interpreter(project: Path) -> Path:
    """The interpreter every proof and suite runs with.

    A dedicated environment per main requirements set, built from an empty venv with a resolving install, so it
    holds main's requirements and their dependencies and nothing else, as CI's fresh install does: a package
    installed by hand, or one main dropped, can never make a proof pass that CI would fail. It lives under Helio's
    state, is used by nothing else, and is rebuilt if its installed set ever differs from what was built. Builds
    other than this one and the newest previous are removed once a day old, so no running proof loses its own.
    A repository without requirements files keeps using its project interpreter."""
    files = requirement_files(project, MAIN)
    if not files:
        return bare_interpreter(project)
    ensure_environment(project)  # the shared interpreter follows main too, for workers' focused tests and beta
    # CPU builds here only: the shared .venv also runs beta, so its torch build is left to main's requirements.
    overrides = cpu_overrides(command(["git", "cat-file", "blob", blob], project) for blob in files.values())
    wanted = digest(json.dumps([files, overrides], sort_keys=True))
    root = verification_root()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = root / wanted[:16]
    python, stamp = target / "bin/python", target / "helio-verified.json"
    with (root / "build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # one builder; a concurrent proof waits and then finds it ready
        try:
            recorded = json.loads(stamp.read_text())
        except (OSError, ValueError):
            recorded = {}
        if recorded.get("manifests") == wanted and python.exists() and recorded.get("installed") == installed(python, project):
            return python
        shutil.rmtree(target, ignore_errors=True)  # missing, half-built or edited: build it again from nothing
        uv, env = uv_command()
        base = project / ".venv/bin/python"
        result = subprocess.run([uv, "venv", "--quiet", "--no-config", *(["--python", str(base)] if base.exists() else []),
                                 str(target)], cwd=root, capture_output=True, text=True, timeout=600, env=env)
        if result.returncode:
            raise Refused("creating the verification interpreter failed: " + (result.stderr or result.stdout).strip()[-600:])
        uv_requirements(project, files, python, overrides)
        stamp.write_text(json.dumps({"manifests": wanted, "installed": installed(python, project)}) + "\n")
        built = lambda path: (path / "helio-verified.json").stat().st_mtime if (path / "helio-verified.json").exists() else 0
        others = sorted((path for path in root.iterdir() if path.is_dir() and path != target), key=built)
        for old in others[:-1]:
            if time.time() - built(old) > 86400:
                shutil.rmtree(old, ignore_errors=True)
    return python


def environment_check(project: Path, revision: str, probe: str | None = None) -> str:
    """The lead's re-check before clearing an environment blocker: main's requirements are installed, every test
    module of the task's revision imports with the verification interpreter, and the check that failed (the worker's
    recorded probe: a unittest name) now passes."""
    command(["git", "fetch", "--quiet", "origin", "main"], project)  # main as it is now
    python = interpreter(project)
    with tempfile.TemporaryDirectory(prefix="helio-env-") as temporary:
        tree, output = Path(temporary) / "tree", Path(temporary) / "errors.json"
        command(["git", "worktree", "add", "--detach", str(tree), revision], project)
        try:
            command([str(python), "-I", "-c", IMPORT_PROBE, str(tree), str(output)], tree)
            errors = json.loads(output.read_text())
            if not errors and probe:
                # Isolated (-I) like the proof's runner: no PYTHONPATH or user site can make it pass only here.
                failed = subprocess.run([str(python), "-I", "-c", PROBE_RUNNER, str(tree), probe], cwd=tree,
                                        capture_output=True, text=True, timeout=600)
                if failed.returncode:
                    raise Refused(f"the recorded probe {probe} still fails: " + (failed.stderr or failed.stdout).strip()[-400:])
        finally:
            command(["git", "worktree", "remove", "--force", str(tree)], project)
    if errors:
        raise Refused(f"{len(errors)} test module(s) still fail to import: " + "; ".join(errors[:3])[:600])
    return f"revision={revision[:12]} imports=ok" + (f" probe={probe} passed" if probe else "")


def snapshot(project: Path, head: str, runner: str, python: Path | None = None) -> Inputs:
    """Read the actual test interpreter and immutable dependency manifests."""
    environment = json.loads(command([str(python or interpreter(project)), "-I", "-c", PROBE], project))
    manifests = {}
    for record in command(["git", "ls-tree", "-r", "-z", head], project).split("\0"):
        if not record:
            continue
        metadata, path = record.split("\t", 1)
        name = Path(path).name
        if name in ("pyproject.toml", "uv.lock", "poetry.lock", "Pipfile.lock", "setup.cfg", "setup.py") or (
                name.startswith("requirements") and name.endswith(".txt")):
            manifests[path] = metadata.split()[2]
    return {"python": environment["python"], "version": environment["version"],
            "distributions_sha256": digest(json.dumps(environment["distributions"], sort_keys=True)),
            "manifests": manifests, "runner_sha256": digest(runner)}


def check_suite(suite: Suite) -> None:
    counts = suite["counts"]
    skipped = PROOF["touched_skips"](counts["skips"], counts.get("skipped", []), suite.get("touched_tests", [])) \
        if "touched_tests" in suite else counts["skips"]
    docs_only_empty = (suite.get("tier") == "docs_assets"
                       and suite.get("selected_tests") == []
                       and counts["run"] == 0)
    if (not docs_only_empty and counts["run"] <= 0) or skipped or any(
            counts[key] for key in ("failures", "errors", "unexpected")):
        shown = {key: value for key, value in counts.items() if key != "skipped"}
        detail = f"; skipped in changed test files: {PROOF['skip_labels'](skipped[:5])}" if isinstance(skipped, list) else ""
        raise Refused(f"full unit suite must pass: {shown}{detail}")
    if not docs_only_empty and counts.get("successes", counts["run"]) <= 0:
        raise Refused("full unit suite must pass: no test passed")
    if suite["finished_at"] < suite["started_at"] or not suite["inputs"]["runner_sha256"]:
        raise Refused("suite evidence has invalid timing or runner identity")
    for regression in suite["regressions"]:
        before, after = regression["before"], regression["after"]
        if not regression["tests"] or before["failures"] < 1 or any(
                before[key] for key in ("errors", "skips", "unexpected")) or after["run"] <= 0 or any(
                after[key] for key in ("failures", "errors", "skips", "unexpected")):
            raise Refused("regression evidence must be assertion-red on main and green on the task head")


def cached_base_skips(state: Path | None, project: Path, base: str, python: Path, inputs: Inputs,
                      elsewhere: list[str]) -> list[str]:
    """Compare branch skips against main's full-suite skips, caching main's skip list per (base, inputs, env)."""
    if state is None:
        with tempfile.TemporaryDirectory(prefix="helio-skips-") as temporary:
            tree = Path(temporary) / "main"
            command(["git", "worktree", "add", "--detach", str(tree), base], project)
            try:
                return PROOF["new_skips"](python, tree, elsewhere, Path(temporary) / "skips.json")
            finally:
                command(["git", "worktree", "remove", "--force", str(tree)], project)
    directory = state / "base-skips"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    # `base` uniquely fixes base's own manifests; excluding head's `manifests` lets branches that edit
    # requirements*.txt or pyproject.toml still hit the cached skip list for unchanged `base`.
    base_inputs = {k: v for k, v in inputs.items() if k != "manifests"}
    key = digest(json.dumps([str(project.resolve()), base, base_inputs, digest(Path(__file__).read_text()),
                             digest(Path(PROOF["__file__"]).read_text()), sorted(os.environ.items())], sort_keys=True))
    path = directory / f"{key}.json"
    with (directory / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for old in directory.glob("*.json"):
            try:
                if not 0 <= time.time() - old.stat().st_mtime <= 86400:
                    old.unlink(missing_ok=True)
            except OSError:
                pass
        base_skipped: list[str] | None = None
        if path.is_file():
            try:
                cached = json.loads(path.read_text())
                if (cached.get("key") == key and isinstance(cached.get("skipped"), list)
                        and cached.get("checksum") == digest(key + canonical(cached["skipped"]))
                        and 0 <= time.time() - float(cached.get("finished_at", 0)) <= 86400):
                    base_skipped = cached["skipped"]
            except (OSError, ValueError, KeyError, TypeError):
                base_skipped = None
        if base_skipped is None:
            path.unlink(missing_ok=True)
            with tempfile.TemporaryDirectory(prefix="helio-skips-") as temporary:
                tree = Path(temporary) / "main"
                output = Path(temporary) / "skips.json"
                command(["git", "worktree", "add", "--detach", str(tree), base], project)
                try:
                    command([str(python), "-I", "-c", PROOF["RUNNER"], str(tree), str(output)], tree)
                    base_skipped = list(json.loads(output.read_text())["skipped"])
                finally:
                    command(["git", "worktree", "remove", "--force", str(tree)], project)
            with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as out:
                json.dump({"key": key, "skipped": base_skipped, "finished_at": time.time(),
                           "checksum": digest(key + canonical(base_skipped))}, out)
            os.replace(out.name, path)
    from collections import Counter
    on_main = Counter(PROOF["_test_name"](test) for test in base_skipped)
    newly = []
    for test in elsewhere:
        name = PROOF["_test_name"](test)
        if on_main[name]:
            on_main[name] -= 1
        else:
            newly.append(test)
    return newly


def retry_suite(state: Path, issue: int, project: Path, base: str, head: str, scope: str, fresh: bool = False,
                *, python: Path | None = None, head_tree: Path | None = None, inputs: Inputs | None = None) -> Suite:
    """Reuse only a recent passing unit run. Authority, regression proof and publication are always checked anew."""
    directory = state / "unit-runs"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / f"{issue}.json"
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # Include the runner's surrounding skip policy and inherited environment without saving its values.
        key = digest(json.dumps([str(project.resolve()), base, head, scope, digest(Path(__file__).read_text()),
                                 digest(Path(PROOF["__file__"]).read_text()), sorted(os.environ.items())]))
        current_inputs = inputs
        if not fresh and path.is_file():
            try:
                cached = json.loads(path.read_text())
                suite = cached["suite"]
                if (cached["key"] == key and cached["checksum"] == digest(key + canonical(suite))
                        and 0 <= time.time() - suite["finished_at"] <= 1800 and not suite["regressions"]):
                    if current_inputs is None:
                        current_inputs = snapshot(project, head, PROOF["RUNNER"], python)
                    if suite["inputs"] == current_inputs:
                        check_suite(suite)
                        print(f"UNIT_SUITE_REUSED issue={issue} head={head} finished={suite['finished_at']}", file=sys.stderr)
                        return {**suite, "reused_at": time.time()}
            except (ValueError, KeyError, TypeError, Refused):
                pass  # Corrupt or outdated local evidence requires a new run.
        path.unlink(missing_ok=True)
        if full_suite is _DEFAULT_FULL_SUITE:
            suite = full_suite(project, head, python=python, inputs=current_inputs, state=state, head_tree=head_tree)
        else:
            suite = full_suite(project, head)
        check_suite(suite)
        with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as output:
            json.dump({"key": key, "suite": suite, "checksum": digest(key + canonical(suite))}, output)
        os.replace(output.name, path)
        return suite


def full_suite(project: Path, head: str, *, python: Path | None = None, inputs: Inputs | None = None,
               state: Path | None = None, head_tree: Path | None = None, force_full: bool = False) -> Suite:
    started = time.time()
    runner = PROOF["RUNNER"]
    resolved_python = python or interpreter(project)
    resolved_inputs = inputs if inputs is not None else snapshot(project, head, runner, resolved_python)
    base = command(["git", "merge-base", "origin/main", head], project).strip()
    changed = PROOF["changed_paths"](project, base, head)
    touched = PROOF["changed_tests"](project, base, head)
    is_docs_assets = PROOF["non_code_only"](changed)
    selected: list[str] | None = None
    with tempfile.TemporaryDirectory(prefix="helio-pr-") as temporary:
        output = Path(temporary) / "result.json"
        if head_tree is not None:
            selected = None if force_full else PROOF["scoped_tests"](head_tree, changed)
            if selected == [] and is_docs_assets:
                counts = {"run": 0, "failures": 0, "errors": 0, "skips": 0, "unexpected": 0, "successes": 0, "skipped": []}
            else:
                if selected == []:
                    selected = None
                command([str(resolved_python), "-I", "-c", runner, str(head_tree), str(output), *(selected or ())], head_tree)
                counts = json.loads(output.read_text())
        else:
            tree = Path(temporary) / "tree"
            command(["git", "worktree", "add", "--detach", str(tree), head], project)
            try:
                selected = None if force_full else PROOF["scoped_tests"](tree, changed)
                if selected == [] and is_docs_assets:
                    counts = {"run": 0, "failures": 0, "errors": 0, "skips": 0, "unexpected": 0, "successes": 0, "skipped": []}
                else:
                    if selected == []:
                        selected = None
                    command([str(resolved_python), "-I", "-c", runner, str(tree), str(output), *(selected or ())], tree)
                    counts = json.loads(output.read_text())
            finally:
                command(["git", "worktree", "remove", "--force", str(tree)], project)
    skipped = counts.get("skipped", [])
    elsewhere = [test for test in skipped if test not in PROOF["touched_skips"](len(skipped), skipped, touched)]
    if elsewhere:
        newly = cached_base_skips(state, project, base, resolved_python, resolved_inputs, elsewhere)
        if newly:
            raise Refused(f"tests that run on main are skipped on this branch: {PROOF['skip_labels'](newly[:5])}")
    tier = "full" if selected is None else ("docs_assets" if is_docs_assets else "scoped")
    # touched_tests: the test files the change touched; check_suite fails a skip only in one of them.
    suite: Suite = {"counts": counts, "inputs": resolved_inputs, "started_at": started, "finished_at": time.time(),
                    "regressions": [], "touched_tests": touched, "tier": tier}
    if selected is not None:
        suite["selected_tests"] = selected
    check_suite(suite)
    if snapshot(project, head, runner, resolved_python) != resolved_inputs:
        raise Refused("test interpreter or dependencies changed during verification")
    return suite


_DEFAULT_FULL_SUITE = full_suite


def regression(project: Path, head: str, tests: list[str], suite: Suite, *, base: str) -> Suite:
    python = interpreter(project)
    try:
        before, after, _ = PROOF["proof"](project, head, tests, full=False, base=base, python=python)
    except PROOF["Failed"] as error:
        raise Refused(str(error)) from error
    if snapshot(project, head, PROOF["RUNNER"], python) != suite["inputs"]:
        raise Refused("verification inputs changed during regression proof")
    result: Suite = {**suite, "finished_at": time.time(), "regressions": [
        {"base": base, "head": head, "tests": tests, "before": asdict(before), "after": asdict(after)}]}
    check_suite(result)
    return result


def combined(project, head, python, visual_runner, visuals, verify):
    """Both readers observe the same detached checkout. Join them before removing it, even on failure."""
    from concurrent.futures import ThreadPoolExecutor
    inputs = snapshot(project, head, PROOF["RUNNER"], python)
    visual_inputs = {**inputs, "runner_sha256": digest(visual_runner)}
    with tempfile.TemporaryDirectory(prefix="helio-submit-head-") as directory:
        tree = Path(directory) / "head"
        command(["git", "worktree", "add", "--detach", str(tree), head], project)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                screens = pool.submit(visuals, tree, visual_inputs)
                proof = pool.submit(verify, tree, inputs)
                return screens.result(), proof.result()
        finally:
            command(["git", "worktree", "remove", "--force", str(tree)], project)


def autofix_result(project: Path, head: str, tests: list[str], *, base: str | None = None,
                   python: Path | None = None, head_tree: Path | None = None, inputs: Inputs | None = None) -> Suite:
    started = time.time()
    resolved_python = python or interpreter(project)
    inputs = inputs or snapshot(project, head, PROOF["RUNNER"], resolved_python)
    base = base or command(["git", "rev-parse", "origin/main"], project).strip()
    try:
        before, after, whole = PROOF["proof"](project, head, tests, base=base, python=resolved_python, head_tree=head_tree)
    except PROOF["Failed"] as error:
        raise Refused(str(error)) from error
    if whole is None:
        raise Refused("automatic-fix verification omitted the full suite")
    if snapshot(project, head, PROOF["RUNNER"], resolved_python) != inputs:
        raise Refused("verification inputs changed during automatic-fix proof")
    result: Suite = {"counts": asdict(whole), "inputs": inputs, "started_at": started,
                     "finished_at": time.time(), "touched_tests": tests, "regressions": [
                         {"base": base, "head": head, "tests": tests, "before": asdict(before), "after": asdict(after)}]}
    check_suite(result)
    return result


def continuation(store, issue, project, branch, base, head, scope, checks, result, summary, *, python=None):
    job = GATE["load"](store.state, store.repo, issue)
    if not job or not job.get("prepared") or job["runs"][-1]["status"] != "APPROVE":
        return None
    prepared = job["prepared"]
    context, suite = prepared["context"], prepared["suite"]
    if (context["branch"], context["base"], context["head"], context["scope"]) != (branch, base, head, scope):
        return None
    if (job["resume"]["inputs"] != GATE["digest"]([result, summary])
            or not 0 <= time.time() - suite["finished_at"] <= 1800
            or suite.get("checks_sha256") != (digest(json.dumps(checks, sort_keys=True)) if checks else None)
            or snapshot(project, head, PROOF["RUNNER"], python) != suite["inputs"]):
        return None
    check_suite(suite)
    return suite


def checkpoint(store, project, context, suite, content, result, summary, visuals, existing, args, generated):
    check_suite(suite)
    context["generated"] = digest(generated)
    resume = {"inputs": GATE["digest"]([result, summary]),
              "files": {name: str(path.resolve()) for name in ("result_file", "summary_file", "report_file")
                        if (path := getattr(args, name, None))}}
    pending = GATE["prepare"](store, project, context, suite, content, result, generated, visuals, existing, resume)
    if pending:
        return None, pending
    verification = record(store, context, suite)
    with store.operations() as db:
        GATE["guard"](db, store.repo, context, existing)
    return verification, None


def record(store: Store, context: Context, suite: Suite) -> str:
    check_suite(suite)
    if context["authority"] != digest(json.dumps(context["authority_proof"], sort_keys=True)):
        raise Refused("verification source proof does not match its authority fingerprint")
    if context["route"] in ("autofix", "bug-report") and not suite["regressions"] and suite.get("tier") != "docs_assets":
        raise Refused("this publication requires submit-owned regression evidence")
    if any((item["base"], item["head"]) != (context["base"], context["head"]) for item in suite["regressions"]):
        raise Refused("regression execution does not match the receipt's immutable base and head")
    evidence: Evidence = {"repo": store.repo, "context": context, "suite": suite}
    serialized = canonical(evidence)
    identity = digest(serialized)
    with store.operations() as db:
        db.execute("""INSERT OR IGNORE INTO pr_verifications
            (id,repo,issue,head,base,branch,record,created_at) VALUES (?,?,?,?,?,?,?,?)""",
                   (identity, store.repo, context["issue"], context["head"], context["base"],
                    context["branch"], serialized, time.time()))
    return identity


def phase(store: Store, issue: int) -> int | None:
    """Legacy tasks have no recovery row; managed tasks retain their generation."""
    with store.operations() as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='pr_waits'").fetchone() is None:
            return None
        row = db.execute("SELECT generation FROM pr_waits WHERE repo=? AND issue=?",
                         (store.repo, issue)).fetchone()
    return row[0] if row else None


def bound(db: sqlite3.Connection, repo: str, change: Publication) -> Evidence:
    """Check the receipt before any publication write, including journal recovery."""
    identity = change["verification"]
    row = db.execute("SELECT record FROM pr_verifications WHERE id=? AND repo=?", (identity, repo)).fetchone()
    if row is None or digest(row[0]) != identity:
        raise Refused("publication has no intact submit-owned verification receipt")
    evidence: Evidence = json.loads(row[0])
    context = evidence["context"]
    expected = (change["issue"], change["head"], change["branch"], change["scope"], digest(json.dumps(change["authority"], sort_keys=True)))
    if (context["issue"], context["head"], context["branch"], context["scope"], context["authority"]) != expected:
        raise Refused("verification receipt does not belong to this publication")
    if context.get("generated") and context["generated"] != digest(change.get("generated", "")):
        raise Refused("proposed PR body differs from the verified claims")
    GATE["guard"](db, repo, context, change.get("url"))
    return evidence


def published(db: sqlite3.Connection, repo: str, operation: str, change: Publication, pull: Pull) -> None:
    evidence = bound(db, repo, change)
    GATE["bind_pr"](db, repo, change["issue"], change["url"])
    context = evidence["context"]
    if pull.get("headRefOid") != context["head"] or pull.get("headRefName") != context["branch"]:
        raise Refused("PR does not represent the tested publication")
    db.execute("""UPDATE pr_verifications SET status='published',pr=?,operation=?,published_at=?
        WHERE id=?""", (change["url"], operation, time.time(), change["verification"]))


def read(store: Store, identity: str) -> Evidence:
    with store.operations() as db:
        row = db.execute("SELECT record,status FROM pr_verifications WHERE id=? AND repo=?",
                         (identity, store.repo)).fetchone()
    if row is None or row[1] != "published" or digest(row[0]) != identity:
        raise Refused("missing, unpublished or damaged verification receipt")
    evidence: Evidence = json.loads(row[0])
    with store.operations() as db:
        GATE["guard"](db, store.repo, evidence["context"])
    check_suite(evidence["suite"])
    return evidence


def with_checks(suite: Suite, checks: list) -> Suite:
    if not checks:
        return suite
    return {**suite, "screen_checks": [row["label"] for row in checks],
            "checks_sha256": digest(json.dumps(checks, sort_keys=True))}


def current_evidence(store: Store, issue: int, pull: dict, scope: str, checks: list) -> Suite:
    """The open PR, compared revisions and requirements must all match the published receipt."""
    with store.operations() as db:
        row = db.execute("""SELECT id FROM pr_verifications WHERE repo=? AND issue=? AND pr=? AND head=?
            AND base=? AND branch=? AND status='published' ORDER BY published_at DESC LIMIT 1""",
            (store.repo, issue, pull["url"], pull["head"], pull["base"], pull["branch"])).fetchone()
    if not row:
        raise Refused("No published verification matches this PR head and current main.")
    evidence = read(store, row[0])
    suite = evidence["suite"]
    expected = digest(json.dumps(checks, sort_keys=True)) if checks else None
    if evidence["context"]["scope"] != scope or suite.get("checks_sha256") != expected:
        raise Refused("The published verification does not cover the current requirements and screen checks.")
    return suite
