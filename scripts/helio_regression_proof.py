"""Red/green regression proof shared by automatic fixes and bug-report PR submission.

A changed test module must fail with assertion failures only on main and pass on the branch.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Final

RUNNER: Final = """
import io, json, os, pathlib, signal, sys, threading, unittest
sys.dont_write_bytecode = True
root, output, *paths = sys.argv[1:]
sys.path.insert(0, root)
loader = unittest.TestLoader()
suite = unittest.TestSuite(loader.loadTestsFromName(p[:-3].replace('/', '.')) for p in paths) if paths else loader.discover('tests')
class Outcome(unittest.TextTestResult):
    successes = 0
    def addSuccess(self, test):
        super().addSuccess(test)
        self.successes += 1
    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is None:
            self.successes += 1

def _run_serial(target):
    result = unittest.TextTestRunner(verbosity=2, stream=sys.stderr, resultclass=Outcome).run(target)
    return dict(run=result.testsRun, failures=len(result.failures),
        errors=len(result.errors), skips=len(result.skipped), unexpected=len(result.unexpectedSuccesses),
        successes=result.successes, skipped=[test.id() for test, _ in result.skipped])

def _workers_count(total):
    raw = os.environ.get('HELIO_TEST_WORKERS', '').strip()
    if raw:
        try:
            n = int(raw)
            return max(1, min(n, total))
        except ValueError:
            pass
    return max(1, min(6, os.cpu_count() or 1, total))

top = list(suite) if (not paths and type(suite) is unittest.TestSuite) else []
workers = _workers_count(len(top)) if (hasattr(os, 'fork') and len(top) >= 8 and threading.active_count() == 1) else 1
if workers <= 1:
    payload = _run_serial(suite)
else:
    # Run each discovered top-level test module in a clean CoW fork of the post-discovery parent so
    # modules execute in parallel without leaking runtime mutations (e.g. class-level bindings) across modules.
    out_path = pathlib.Path(output)
    prefix = f'.helio-par-{os.getpid()}-'
    sys.stdout.flush()
    sys.stderr.flush()
    active = {}
    results_by_idx = {}
    next_idx = 0
    failed_child = False
    try:
        while next_idx < len(top) or active:
            while next_idx < len(top) and len(active) < workers:
                idx = next_idx
                next_idx += 1
                part = out_path.parent / f'{prefix}{idx}.json'
                pid = os.fork()
                if pid == 0:
                    try:
                        buf = io.StringIO()
                        res = unittest.TextTestRunner(verbosity=0, stream=buf, resultclass=Outcome).run(top[idx])
                        failed_out = buf.getvalue() if (res.failures or res.errors or res.unexpectedSuccesses) else ''
                        agg = dict(run=res.testsRun, failures=len(res.failures), errors=len(res.errors),
                            skips=len(res.skipped), unexpected=len(res.unexpectedSuccesses),
                            successes=res.successes, skipped=[test.id() for test, _ in res.skipped], stderr=failed_out)
                        part.write_text(json.dumps(agg))
                        os._exit(0)
                    except BaseException as exc:
                        sys.stderr.write(f'parallel worker failed: {exc}\\n')
                        sys.stderr.flush()
                        os._exit(1)
                active[pid] = (idx, part)
            if active:
                try:
                    pid, status = os.waitpid(-1, 0)
                except ChildProcessError:
                    break
                entry = active.pop(pid, None)
                if entry is None:
                    continue
                idx, part = entry
                if not (os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0):
                    failed_child = True
                else:
                    results_by_idx[idx] = json.loads(part.read_text())
                part.unlink(missing_ok=True)
        if failed_child or len(results_by_idx) != len(top):
            raise SystemExit(1)
        payload = dict(run=0, failures=0, errors=0, skips=0, unexpected=0, successes=0, skipped=[])
        for idx in range(len(top)):
            data = results_by_idx[idx]
            if data.get('stderr'):
                sys.stderr.write(data['stderr'])
                sys.stderr.flush()
            for k in ('run', 'failures', 'errors', 'skips', 'unexpected', 'successes'):
                payload[k] += data[k]
            payload['skipped'].extend(data['skipped'])
    finally:
        for pid, (_, part) in list(active.items()):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                os.waitpid(pid, 0)
            except OSError:
                pass
            part.unlink(missing_ok=True)
pathlib.Path(output).write_text(json.dumps(payload))
"""


class Failed(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Counts:
    run: int
    failures: int
    errors: int
    skips: int
    unexpected: int
    skipped: tuple[str, ...] = field(default=(), repr=False)
    successes: int = 0

    def passed(self, touched: list[str] | None = None) -> bool:
        """Every skip fails the run, or with `touched` (the change's test files) only a skip in one of them."""
        skips_ok = not self.skips if touched is None else not touched_skips(self.skips, self.skipped, touched)
        return self.successes > 0 and not (self.failures or self.errors or self.unexpected) and skips_ok


def touched_skips(count: int, ids: list[str] | tuple[str, ...], touched: list[str]) -> list[str]:
    """Skipped tests in files the change touched, where a skip could hide the change's own failure; a skip elsewhere
    comes from the environment (a missing tool). Unnamed skips (older evidence) all count as touched.
    Ids are `mod.Class.test` or, for a skip in setUpClass/setUpModule, `setUpClass (mod.Class)`; `mod` starts with
    `tests.` when the run named its modules, not when it discovered `tests` as its top level."""
    if count != len(ids):
        return list(ids) or ["unnamed skips"]
    modules = [path[:-3].replace("/", ".").removeprefix("tests.") for path in touched]
    return [test for test in ids
            if any(re.search(rf"(?:^|\()(?:tests\.)?{re.escape(module)}(?:[.)]|$)", test) for module in modules)]


def _run(argv: list[str], cwd: Path) -> str:
    result = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=600)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip()[-300:] or f"{argv[0]} failed")
    return result.stdout.strip()


def _test_name(test: str) -> str:
    """A skipped-test id without the `tests.` package prefix. A fixture skip keeps its phase (`setUpClass (mod.Class)`)
    and a subtest its description (`mod.Class.test (case='b')`): each skips on its own."""
    return re.sub(r"^(\w+ \()tests\.", r"\1", test).removeprefix("tests.")


def skip_labels(ids: list[str]) -> list[str]:
    """Display test names without the values or messages that unittest puts in a subtest's ID."""
    fixtures = ("setUpModule (", "tearDownModule (", "setUpClass (", "tearDownClass (")
    return [test if test.startswith(fixtures) or test == "unnamed skips" else test.split(" ", 1)[0] for test in ids]


def new_skips(python: Path, base_tree: Path, ids: list[str], output: Path) -> list[str]:
    """Of these tests skipped on the branch, the skips main's full suite does not also have, run exactly as the branch's
    was. A skip in an unchanged file can still come from the change (it disabled what the test needs); one main shares
    is the environment's. Counted, not a set: subtests can repeat an id."""
    _run([str(python), "-I", "-c", RUNNER, str(base_tree), str(output)], base_tree)
    on_main = Counter(_test_name(test) for test in json.loads(output.read_text())["skipped"])
    newly = []
    for test in ids:
        name = _test_name(test)
        if on_main[name]:
            on_main[name] -= 1
        else:
            newly.append(test)
    return newly


def changed_tests(tree: Path, base: str, head: str) -> list[str]:
    paths = _run(["git", "diff", "--name-only", "--diff-filter=AM", "-z", base, head], tree).split("\0")
    return [path for path in paths if path.startswith("tests/") and path.endswith(".py")]


def proof(project: Path, head: str, tests: list[str], *, full: bool = True,
          base: str = "origin/main", python: Path | None = None) -> tuple[Counts, Counts, Counts | None]:
    """`python` is the verification interpreter (helio_pr_verification.interpreter); the project's own by default."""
    if not tests:
        raise Failed("change at least one Python test module under tests/")
    python = python or project / ".venv/bin/python"
    with tempfile.TemporaryDirectory(prefix="helio-proof-") as temporary:
        root = Path(temporary)
        trees = []
        try:
            for name, revision in (("before", base), ("after", head)):
                tree = root / name
                _run(["git", "worktree", "add", "--detach", str(tree), revision], project)
                trees.append(tree)
            for path in tests:
                destination = trees[0] / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes((trees[1] / path).read_bytes())
            runs = [(trees[0], tests), (trees[1], tests)] + ([(trees[1], [])] if full else [])
            results = []
            for index, (tree, modules) in enumerate(runs):
                output = root / f"result-{index}.json"
                _run([str(python), "-I", "-c", RUNNER, str(tree), str(output), *modules], tree)
                results.append(Counts(**json.loads(output.read_text())))
            before, after = results[0], results[1]
            whole = results[2] if full else None
            if not (before.failures >= 1 and before.errors == before.skips == before.unexpected == 0):
                raise Failed(f"main must have assertion failures only: {before}")
            if not after.passed() or (whole is not None and not whole.passed(tests)):
                raise Failed(f"branch tests must pass: changed={after}; full={whole}")
            elsewhere = [test for test in (whole.skipped if whole else ()) if test not in touched_skips(len(whole.skipped), whole.skipped, tests)]
            newly = []
            if elsewhere:
                # Main as it is: the branch's test files copied in above could themselves cause the skip.
                _run(["git", "reset", "--hard", "-q"], trees[0])
                _run(["git", "clean", "-fdxq"], trees[0])
                newly = new_skips(python, trees[0], elsewhere, root / "skips.json")
            if newly:
                raise Failed(f"tests that run on main are skipped on the branch: {skip_labels(newly[:5])}")
            return before, after, whole
        finally:
            for tree in reversed(trees):
                _run(["git", "worktree", "remove", "--force", str(tree)], project)
