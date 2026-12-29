"""Path-scoped module identity, freshness and retry under isolated Python."""
import hermetic  # noqa: F401
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

LOADER = Path(__file__).resolve().parents[1] / "scripts/helio_loader.py"


class LoaderTests(unittest.TestCase):
    def test_isolation_refresh_and_recovery(self):
        module = runpy.run_path(str(LOADER))
        load = module["load"]
        with tempfile.TemporaryDirectory() as root:
            a = Path(root) / "helio_cli.py"
            b = Path(root) / "other" / a.name
            b.parent.mkdir()
            a.write_text("class Refused(Exception): pass")
            b.write_bytes(a.read_bytes())
            first = load(a)["Refused"]
            self.assertIs(first, runpy.run_path(str(LOADER))["load"](a)["Refused"])
            self.assertIsNot(first, load(b)["Refused"])
            a.write_text("raise ValueError('bad')")
            with self.assertRaises(ValueError):
                load(a)
            a.write_text(f"import runpy, pathlib\nrunpy.run_path({str(LOADER)!r})['load'](pathlib.Path(__file__))")
            with self.assertRaisesRegex(ImportError, "circular"):
                load(a)
            a.write_text("class Refused(Exception): pass")
            module["clear_cache"]()
            self.assertIsNot(first, load(a)["Refused"])
            config = a.with_name("settings.py")
            config.write_text("import os\nvalue = os.getenv('SETTING')")
            for value in ["first", "second"]:
                with patch.dict(os.environ, SETTING=value):
                    self.assertEqual(load(config)["value"], value)
