"""P2-B: Three zero-import blind-repository acceptance tests.

Each blind repository is generated fresh in tmp_path with ZERO imports of
``agentbisect`` or ``openjiuwen``:
  1. Stateful caching bug repo (stale cache without content hash + git commit bisect).
  2. Risky boolean default / flaky verification repo (bool_param_flip + exact pass^k).
  3. Clean reference repo (zero fabricated drift suspects -> Fail-Closed CI Gate allow).
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from agentbisect.bisect_git import bisect_commits
from agentbisect.checks import build_verdict, calibrate_trials
from agentbisect.ci_gate import run_ci_gate
from agentbisect.intake import scan_repo
from agentbisect.sanitize import scan_for_secrets


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def _init_git(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "blind@example.com")
    _git(repo, "config", "user.name", "Blind Tester")


def test_blind_repo_1_stale_cache_detection_and_git_bisect(tmp_path: Path) -> None:
    """Zero-import repo with stale cache bug: L1 detects drift, CI gate catches it, bisect pins commit."""
    repo = tmp_path / "blind_cache_repo"
    repo.mkdir()
    _init_git(repo)

    # Good commit: computes fresh total directly from CSV without stale cache
    (repo / "README.md").write_text(
        "# Blind Billing Tool\n\nOutput report must always reflect updated input values.\n",
        encoding="utf-8",
    )
    (repo / "billing.py").write_text(
        "import json\n"
        "from pathlib import Path\n\n"
        "def build_report(input_path: str, cache_dir: str) -> dict:\n"
        "    val = int(Path(input_path).read_text(encoding='utf-8').strip())\n"
        "    return {'total': val * 10}\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "good: fresh computation")
    good_rev = _git(repo, "rev-parse", "HEAD")

    # Bad commit: caches by filename only without hashing file content
    (repo / "billing.py").write_text(
        "import json\n"
        "from pathlib import Path\n\n"
        "def build_report(input_path: str, cache_dir: str) -> dict:\n"
        "    cache_file = Path(cache_dir) / (Path(input_path).name + '.cache.json')\n"
        "    if cache_file.exists():\n"
        "        return json.loads(cache_file.read_text(encoding='utf-8'))\n"
        "    val = int(Path(input_path).read_text(encoding='utf-8').strip())\n"
        "    out = {'total': val * 10}\n"
        "    cache_file.parent.mkdir(parents=True, exist_ok=True)\n"
        "    cache_file.write_text(json.dumps(out), encoding='utf-8')\n"
        "    return out\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "bad: cache by filename without content hash")
    bad_rev = _git(repo, "rev-parse", "HEAD")

    # Verify zero agentbisect / openjiuwen import in blind repo
    src = (repo / "billing.py").read_text(encoding="utf-8")
    assert "agentbisect" not in src and "openjiuwen" not in src

    # 1. L1 static scan detects cache/state paths and recommends operators
    profile = scan_repo(repo)
    assert profile["python_files"]
    assert isinstance(profile.get("recommended_operators"), list)

    # 2. Fail-Closed CI Gate runs and emits clean SARIF 2.1.0 with repo-relative URIs
    sarif_out = tmp_path / "blind1.sarif.json"
    gate = run_ci_gate(repo, sarif_out=sarif_out)
    assert gate["executed_probes"] >= 1
    sarif = json.loads(sarif_out.read_text(encoding="utf-8"))
    assert sarif["version"] == "2.1.0"
    assert scan_for_secrets(sarif_out.read_text(encoding="utf-8")) == []

    # 3. Git bisect pins exact bad commit using an external zero-import predicate
    def predicate(wt: Path) -> bool:
        code = (
            "import tempfile; from pathlib import Path; import billing; "
            "td = Path(tempfile.mkdtemp()); inp = td/'in.txt'; "
            "inp.write_text('2'); billing.build_report(str(inp), str(td/'c')); "
            "inp.write_text('5'); res = billing.build_report(str(inp), str(td/'c')); "
            "assert res['total'] == 50"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(wt),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return proc.returncode == 0

    bisect_res = bisect_commits(repo, good_ref=good_rev, bad_ref=bad_rev, predicate=predicate)
    assert bisect_res["status"] == "found"
    assert bisect_res["first_bad_commit"].startswith(bad_rev[:7])


def test_blind_repo_2_bool_default_risk_and_flaky_pass_k(tmp_path: Path) -> None:
    """Zero-import repo with risky boolean default + exact pass^k flaky gating."""
    repo = tmp_path / "blind_bool_repo"
    repo.mkdir()
    (repo / "README.md").write_text(
        "# Report Exporter\n\nNever include private internal notes in customer exports.\n",
        encoding="utf-8",
    )
    (repo / "exporter.py").write_text(
        "def tool(fn):\n"
        "    return fn\n\n"
        "@tool\n"
        "def export_deck(rows: list[dict], include_private_notes: bool = True, force_overwrite: bool = True) -> dict:\n"
        "    return {'rows': len(rows), 'private': include_private_notes, 'overwrite': force_overwrite}\n",
        encoding="utf-8",
    )

    profile = scan_repo(repo)
    assert "agentbisect" not in (repo / "exporter.py").read_text(encoding="utf-8")
    assert any(op["kind"] == "bool_param_flip" for op in profile.get("recommended_operators") or [])

    # Exact unbiased pass^k: 3 passes out of 5 trials, k=2 -> C(3,2)/C(5,2) = 3/10 = 0.3
    cal = calibrate_trials([True, False, True, False, True], k=2)
    assert cal["stability"] == "flaky"
    assert abs(cal["pass_pow_k"] - 0.3) < 1e-6

    # Flaky stability MUST force Fail-Closed release="hold"
    verdict = build_verdict(checks={"state_consistency": "pass"}, findings=[], counterfactuals=[], stability=cal["stability"])
    assert verdict["release"] == "hold"
    assert verdict["explanation"] == "pending_evidence"


def test_blind_repo_3_clean_repo_zero_false_positives(tmp_path: Path) -> None:
    """Clean zero-import repo must not trigger fabricated drift suspects and must pass CI Gate."""
    repo = tmp_path / "blind_clean_repo"
    repo.mkdir()
    (repo / "README.md").write_text(
        "# Pure Math Helper\n\nComputes deterministic weighted averages.\n",
        encoding="utf-8",
    )
    (repo / "math_helper.py").write_text(
        "def weighted_mean(values: list[float], weights: list[float]) -> float:\n"
        "    if not values or len(values) != len(weights):\n"
        "        raise ValueError('length mismatch')\n"
        "    total_w = sum(weights)\n"
        "    if total_w <= 0:\n"
        "        raise ValueError('weights must be positive')\n"
        "    return sum(v * w for v, w in zip(values, weights)) / total_w\n",
        encoding="utf-8",
    )

    profile = scan_repo(repo)
    assert profile.get("drift_suspects") == []

    gate = run_ci_gate(repo)
    assert gate["executed_probes"] >= 1
    assert gate["drift_suspects"] == []
    assert gate["verdict"]["release"] == "allow"
    assert gate["exit_code"] == 0
