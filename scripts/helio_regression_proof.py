"""Red/green regression proof shared by automatic fixes and bug-report PR submission.

A changed test module must fail with assertion failures only on main and pass on the branch.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Final

RUNNER: Final = """
import json, pathlib, sys, unittest
root, output, *paths = sys.argv[1:]
sys.path.insert(0, root)
loader = unittest.TestLoader()
if paths[:1] == ['--as-discovered']:
    # Discovered exactly as the full run discovers them, so every module's imports and what they set up are the same;
    # then only the tests of the named modules run.
    wanted = set(paths[1:])
    def flat(tests):
        for test in tests:
            yield from flat(test) if isinstance(test, unittest.TestSuite) else (test,)
    suite = unittest.TestSuite(test for test in flat(loader.discover('tests')) if test.id().rsplit('.', 2)[0] in wanted)
else:
    suite = unittest.TestSuite(loader.loadTestsFromName(p[:-3].replace('/', '.')) for p in paths) if paths else loader.discover('tests')
result = unittest.TextTestRunner(verbosity=2, stream=sys.stderr).run(suite)
pathlib.Path(output).write_text(json.dumps(dict(run=result.testsRun, failures=len(result.failures),
    errors=len(result.errors), skips=len(result.skipped), unexpected=len(result.unexpectedSuccesses),
    skipped=[test.id() for test, _ in result.skipped])))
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
    skipped: tuple[str, ...] = ()

    def passed(self, touched: list[str] | None = None) -> bool:
        """Every skip fails the run, or with `touched` (the change's test files) only a skip in one of them."""
        skips_ok = not self.skips if touched is None else not touched_skips(self.skips, self.skipped, touched)
        return self.run > 0 and not (self.failures or self.errors or self.unexpected) and skips_ok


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
    """`mod.Class.test` from any skipped-test id, with or without the `tests.` package prefix. A subtest keeps its
    description (`mod.Class.test (case='b')`): each case skips on its own."""
    return re.sub(r"^\w+ \((.*)\)$", r"\1", test).removeprefix("tests.")


def new_skips(python: Path, base_tree: Path, ids: list[str], output: Path) -> list[str]:
    """Of these tests skipped on the branch, the ones that do not skip on main in the same interpreter. A skip in an
    unchanged file can still come from the change (it disabled what the test needs); one main shares is the
    environment's."""
    modules = set()
    for test in ids:
        parts = _test_name(test).split(" ")[0].split(".")
        found = next((".".join(parts[:end]) for end in range(len(parts), 0, -1)
                      if (base_tree / f"tests/{'/'.join(parts[:end])}.py").is_file()), None)
        if found is None:
            return list(ids)  # not on main at all: nothing shows the skip is the environment's
        modules.add(found)
    # The branch's skips come from discovering tests/; main's must be loaded the same way to compare.
    _run([str(python), "-I", "-c", RUNNER, str(base_tree), str(output), "--as-discovered", *sorted(modules)], base_tree)
    # Counted, not a set: subtests can repeat an id, and one more skip of it on the branch is still a new one.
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
                raise Failed(f"tests that run on main are skipped on the branch: {newly[:5]}")
            return before, after, whole
        finally:
            for tree in reversed(trees):
                _run(["git", "worktree", "remove", "--force", str(tree)], project)
