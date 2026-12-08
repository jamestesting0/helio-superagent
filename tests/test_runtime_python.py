"""The isolated runtime starts kit scripts with the system python3 (3.10 on Ubuntu 22.04), not the test interpreter.

2026-12-08: an f-string reusing its own quotes (3.12 syntax) in helio_beta_qa.py made every `helio beta` command fail
to start, because helio-beta.py loads that helper before parsing its arguments.
"""
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SYSTEM = shutil.which("python3", path="/usr/bin")


def runtime_scripts() -> set[Path]:
    """Scripts helio-wsl runs with python3, and every sibling script they name, transitively."""
    entry = re.findall(r'exec python3 "\$HOME/helio-agent/scripts/([\w.-]+\.py)"', (SCRIPTS / "helio-wsl").read_text())
    pending, seen = [SCRIPTS / name for name in entry], set()
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        pending += [SCRIPTS / name for name in re.findall(r'["\']([\w-]+\.py)["\']', path.read_text())
                    if (SCRIPTS / name).is_file()]
    return seen


class RuntimePythonTests(unittest.TestCase):
    def test_every_script_the_runtime_starts_compiles_on_the_system_python(self):
        if SYSTEM is None:
            self.skipTest("no system python3")
        scripts = runtime_scripts()
        self.assertIn(SCRIPTS / "helio_beta_qa.py", scripts)
        code = "import sys\nfor path in sys.argv[1:]:\n    compile(open(path, encoding='utf-8').read(), path, 'exec')\n"
        result = subprocess.run([SYSTEM, "-I", "-c", code, *map(str, sorted(scripts))], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr[-1500:])


if __name__ == "__main__":
    unittest.main()
