"""Build a fresh, offline Git target. Keep databases outside the candidate tree."""
import json
import shutil
import subprocess
from pathlib import Path

from .executor import initialize


LOCAL_ROOT = Path(__file__).parent / "local"


def bootstrap(root):
    root.mkdir(parents=True, exist_ok=False)
    repo = root / "repo"
    repo.mkdir()
    shutil.copyfile(Path(__file__).with_name("executor.py"), repo / "executor.py")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), "-c", "core.hooksPath=NUL",
                                        "-c", "commit.gpgSign=false", *args], text=True).strip()

    git("init", "-q", "-b", "main")
    git("add", "executor.py")
    git("-c", "user.name=Local fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-q", "-m", "Local release fixture")
    initialize(root / "state")
    return {"head": git("rev-parse", "HEAD"), "clean": not git("status", "--porcelain"),
            "root": str(root.resolve())}


if __name__ == "__main__":
    print(json.dumps(bootstrap(LOCAL_ROOT)))
