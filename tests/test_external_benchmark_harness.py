"""Unit test for the Phase 2 external autonomous-discovery benchmark harness."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from agentbisect.sanitize import scan_for_secrets

REPO_ROOT = Path(__file__).resolve().parents[1]
HARNESS = REPO_ROOT / "scripts" / "run_external_benchmark.py"


def _git(repo: Path, *args: str) -> str:
    cp = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        stdin=subprocess.DEVNULL,
        check=True,
    )
    return cp.stdout.strip()


def test_external_benchmark_harness_offline(tmp_path: Path) -> None:
    ext = tmp_path / "ext_sample_repo"
    ext.mkdir()
    _git(ext, "init", "-b", "main")
    _git(ext, "config", "user.email", "ext@example.invalid")
    _git(ext, "config", "user.name", "Ext Author")
    (ext / "README.md").write_text(
        "# External Sample\n- Rule: must always recompute latest totals from input.\n",
        encoding="utf-8",
    )
    (ext / "cache.json").write_text('{"total": 10}\n', encoding="utf-8")
    (ext / "app.py").write_text(
        "import json\n"
        "from pathlib import Path\n"
        "def run(use_cache: bool = True):\n"
        "    if use_cache and Path('cache.json').exists():\n"
        "        return json.loads(Path('cache.json').read_text(encoding='utf-8'))\n"
        "    return {'total': 25}\n"
        "if __name__ == '__main__':\n"
        "    print(json.dumps(run()))\n",
        encoding="utf-8",
    )
    _git(ext, "add", ".")
    _git(ext, "commit", "-m", "initial external repo")
    sha = _git(ext, "rev-parse", "HEAD")

    out_dir = tmp_path / "bench_out"
    cp = subprocess.run(
        [
            sys.executable,
            str(HARNESS),
            "--repo",
            str(ext),
            "--slug",
            "ext-sample",
            "--output",
            str(out_dir),
            "--mode",
            "offline",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        timeout=120,
        check=False,
    )
    assert cp.returncode == 0, cp.stderr or cp.stdout

    for name in ("manifest.json", "arm_a_static.json", "arm_b_passive_llm.json", "arm_c_agentbisect.json", "summary.json"):
        fp = out_dir / name
        assert fp.is_file(), f"missing {name}"
        assert scan_for_secrets(fp.read_text(encoding="utf-8")) == []

    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["frozen_commit_sha"] == sha
    assert manifest["zero_agentbisect_imports"] is True

    arm_b = json.loads((out_dir / "arm_b_passive_llm.json").read_text(encoding="utf-8"))
    assert arm_b["skipped"] is True and arm_b["llm_calls"] == 0

    arm_c = json.loads((out_dir / "arm_c_agentbisect.json").read_text(encoding="utf-8"))
    assert arm_c["trials_executed"] >= 1
    assert arm_c["llm_calls_used"] == 0
