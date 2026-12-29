"""Clone a test's real git setup once, then give each case independent repos and a private remote."""
import hermetic
from pathlib import Path
import shutil
import subprocess
import tempfile


def repositories(work: Path, setup) -> None:
    origin = work.parent / "origin.git"
    template = hermetic.ROOT / ("fixture-" + setup.__module__ + "-" + setup.__qualname__)
    if not template.exists():
        setup()
        with tempfile.TemporaryDirectory(dir=hermetic.ROOT) as temp:
            pair = Path(temp) / "pair"
            for repo in (origin, work):
                shutil.copytree(repo, pair / repo.name, symlinks=True)
            pair.rename(template)
    else:
        for repo in (origin, work):
            shutil.copytree(template / repo.name, repo, symlinks=True)
        subprocess.run(["git", "remote", "set-url", "origin", str(origin)], cwd=work, check=True)
