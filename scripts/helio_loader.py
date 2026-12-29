"""Load siblings without relying on sys.path, including under python -I and -P."""
from collections import UserDict
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import runpy
import sys
import threading

# Only leaves without import-time configuration or mutable operational state.
_SHARED = {"helio_plan_format.py", "helio_cli.py", "helio_regression_proof.py",
           "helio_architect_reader.py", "helio_obligations.py", "helio_issue_link.py",
           "helio_pr_recovery_store.py", "helio_pr_readiness.py"}
_PREFIX = f"_helio:{Path(__file__).resolve()}:"
_lock = vars(sys).setdefault(_PREFIX + "lock", threading.RLock())


def clear_cache():
    with _lock:
        for key in list(sys.modules):
            if key.startswith(_PREFIX):
                del sys.modules[key]


def load(path: Path):
    path = path.resolve()
    if path.name not in _SHARED:
        return runpy.run_path(str(path))
    with _lock:
        stat = path.stat()
        key = f"{_PREFIX}{path}:{stat.st_mtime_ns}:{stat.st_size}"
        if key in sys.modules:
            module = sys.modules[key]
            if not getattr(module, "__helio_ready__", False):
                raise ImportError(f"circular Helio dependency: {path}")
            return vars(module)
        spec = spec_from_file_location(key, path)
        module = module_from_spec(spec)
        sys.modules[key] = module  # dataclasses resolve annotations through this entry
        try:
            # Timestamp-based pyc can miss same-size edits in a single second.
            exec(compile(path.read_bytes(), str(path), "exec"), vars(module))
            module.__helio_ready__ = True
        except BaseException:
            sys.modules.pop(key, None)
            raise
        return vars(module)


class Lazy(UserDict):
    """One private mapping per caller. Defer unused command dependencies."""
    def __init__(self, path):
        self.path = path
        self._data = None

    @property
    def data(self):
        if self._data is None:
            with _lock:
                if self._data is None:
                    self._data = load(self.path).copy()
        return self._data

    def copy(self):
        return self.data.copy()
