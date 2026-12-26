"""Recheck a generated case kit in a clean directory with pytest, mcp and Git."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def verify(root):
    root = root.resolve()
    report = json.loads((root / "ablation.json").read_bytes())
    guard = root / "guard/test_write_receipts.py"
    if hashlib.sha256(guard.read_bytes()).hexdigest() != report["guard_sha256"]:
        raise RuntimeError("Test changed")
    with tempfile.TemporaryDirectory() as scratch:
        scratch = Path(scratch)
        original = root / "history/fixture"
        fixed = scratch / "candidate"
        shutil.copytree(original, fixed)
        subprocess.run(["git", "init", "-q"], cwd=fixed, check=True)
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply", str(root / "candidate.patch")],
                       cwd=fixed, check=True)
        for repo, i in [(original, 0), (fixed, 3)]:
            source = (repo / "src/mcp_server_sqlite/server.py").read_bytes()
            if hashlib.sha256(source).hexdigest() != report["trials"][i]["source_sha256"]:
                raise RuntimeError("Source differs from recorded arm")
        for phase, test, repo, code in (
            ("historical", root / "history/test_write_receipts.py", None, 0),
            ("original", guard, original, 1),
            ("combined", guard, fixed, 0),
            ("withdrawn", guard, original, 1),
        ):
            env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONDONTWRITEBYTECODE="1")
            for key in ("AGENTBISECT_TARGET_REPO", "PYTHONPATH", "PYTEST_ADDOPTS"):
                env.pop(key, None)
            if repo:
                env["AGENTBISECT_TARGET_REPO"] = str(repo)
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-m", "pytest", "-q", "--noconftest", "-p", "no:cacheprovider",
                 "--rootdir", str(scratch), str(test)],
                cwd=scratch, env=env, capture_output=True, text=True, timeout=150,
            )
            if result.returncode != code or (code and "stdout differs from the expected value" not in result.stdout):
                raise RuntimeError((result.stdout + result.stderr)[-1200:])
            print(f"{phase}: expected={code}, pytest={result.returncode}", flush=True)


if __name__ == "__main__":
    verify(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent)
