"""Run unittest discovery in independent interpreters, including a private HOME and TMPDIR for each."""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def worker(output: Path, names: list[str]) -> int:
    import hermetic  # noqa: F401  # isolate before importing any tests
    import unittest

    def ids(suite):
        for case in suite:
            if isinstance(case, unittest.TestSuite):
                yield from ids(case)
            else:
                yield case.id()

    loader = unittest.defaultTestLoader
    suite = loader.loadTestsFromNames(names) if names else loader.discover(str(ROOT / "tests"))
    if loader.errors:
        raise RuntimeError("\n".join(loader.errors))
    actual = list(ids(suite))
    output.write_text(json.dumps(actual))
    if not names:
        return 0
    if actual != names:
        raise RuntimeError("Test selection differs from discovery")
    result = unittest.TextTestRunner().run(suite)
    if result.skipped:
        print(f"Skipped {result.skipped}", file=sys.stderr)
    return int(not result.wasSuccessful())


def invoke(names: list[str]) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="helio-shard-") as directory:
        path = Path(directory) / "ids.json"
        env = {**os.environ, "TMPDIR": directory, "PYTHONDONTWRITEBYTECODE": "1"}
        env.pop("HELIO_TEST_ROOT", None)
        proc = subprocess.run([sys.executable, __file__, "--worker", str(path), *names],
                              cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if proc.returncode or "Skipped [" in proc.stdout:
            print(proc.stdout, file=sys.stderr, flush=True)
        if proc.returncode:
            raise RuntimeError(f"Failed {names[:1] or 'discovery'}")
        return json.loads(path.read_text())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-j", "--jobs", type=int, default=min(8, os.cpu_count() or 1))
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("jobs must be positive")
    start = time.monotonic()
    expected = invoke([])
    modules = defaultdict(list)
    for name in expected:
        modules[name.split(".")[0]].append(name)
    # Long integration suites use per-case fixtures. Leave other class/module lifetimes alone.
    shards = []
    for module, names in modules.items():
        count = min(args.jobs, len(names)) if module in {
            "test_never_stuck", "test_pr_custody", "test_lane_lifecycle", "test_helio_plan",
        } else 1
        shards.extend(names[i::count] for i in range(count))
    shards.sort(key=lambda group: (not group[0].startswith("test_never_stuck."), -len(group)))
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        actual = [name for group in pool.map(invoke, shards) for name in group]
    if not actual or sorted(actual) != sorted(expected):
        raise RuntimeError("Incomplete test run")
    print(f"Ran {len(actual)} tests in {time.monotonic()-start:.2f}s across {len(shards)} isolated shards")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        raise SystemExit(worker(Path(sys.argv[2]), sys.argv[3:]))
    raise SystemExit(main())
