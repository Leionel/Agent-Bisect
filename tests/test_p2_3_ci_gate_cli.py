"""CLI & module tests for P2-3: ci-gate (Fail-Closed SARIF/PR MD), bisect, memory, bundle, sanitize, doctor, quickstart."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from agentbisect.behavior_memory import BehaviorMemoryStore, BehaviorRule
from agentbisect.ci_gate import run_ci_gate, run_doctor, run_quickstart


def _run_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "agentbisect", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        check=False,
    )


def test_ci_gate_sarif_pr_markdown_and_memory_recall(tmp_path: Path):
    repo = tmp_path / "sample_agent"
    repo.mkdir()
    (repo / "README.md").write_text(
        "# Helper\n- Rule: read-only mode; never write files.\n",
        encoding="utf-8",
    )
    (repo / "cache.json").write_text("{}", encoding="utf-8")
    (repo / "worker.py").write_text(
        "import json\n"
        "def run_job(path: str, use_cache: bool = True):\n"
        "    if use_cache:\n"
        "        return json.loads(open('cache.json').read())\n"
        "    open('out.txt', 'w').write('x')\n",
        encoding="utf-8",
    )

    mem_root = tmp_path / "mem_store"
    store = BehaviorMemoryStore(mem_root)
    store.save(BehaviorRule(
        rule_id="rule-cache-01",
        summary="Must recompute when CSV changes instead of reusing stale cache.json",
        body="Never reuse cache.json without content hash check.",
        affected_files=["worker.py"],
    ))

    sarif_file = tmp_path / "out.sarif"
    md_file = tmp_path / "pr.md"
    res = run_ci_gate(
        repo,
        memory_root=mem_root,
        changed_files=["worker.py"],
        sarif_out=sarif_file,
        md_out=md_file,
    )
    assert res["executed_probes"] >= 2
    assert len(res["impacted_rules"]) == 1
    assert sarif_file.exists()
    assert md_file.exists()

    sarif = json.loads(sarif_file.read_text(encoding="utf-8"))
    assert sarif["version"] == "2.1.0"
    for item in sarif["runs"][0]["results"]:
        uri = item["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        assert not Path(uri).is_absolute(), f"SARIF must use repo-relative URI, got {uri}"
        assert "agentbisect/v1" in item["partialFingerprints"]

    md = md_file.read_text(encoding="utf-8")
    assert "AgentBisect CI Gate" in md
    assert "rule-cache-01" in md


def test_cli_doctor_quickstart_sanitize_bundle_memory_ci_gate(tmp_path: Path):
    # 1. doctor
    p_doc = _run_cli("doctor", "--port", "18999", cwd=tmp_path)
    assert p_doc.returncode == 0, p_doc.stderr
    doc = json.loads(p_doc.stdout)
    assert "python" in doc and "optional_dependencies" in doc

    # 2. quickstart
    qs_dir = tmp_path / "qs"
    p_qs = _run_cli("quickstart", "--output", str(qs_dir), cwd=tmp_path)
    assert p_qs.returncode == 0, p_qs.stderr
    qs = json.loads(p_qs.stdout)
    assert Path(qs["bundle_html"]).exists()
    assert Path(qs["sarif_path"]).exists()

    # 3. sanitize CLI
    dirty_dir = tmp_path / "dirty"
    dirty_dir.mkdir()
    (dirty_dir / "note.txt").write_text("API_KEY=sk-1234567890abcdefghijkl\n", encoding="utf-8")
    clean_dir = tmp_path / "clean"
    receipt = tmp_path / "receipt.json"
    p_san = _run_cli("sanitize", str(dirty_dir), "--output", str(clean_dir), "--receipt", str(receipt), cwd=tmp_path)
    assert p_san.returncode == 0, p_san.stderr
    assert "sk-1234567890" not in (clean_dir / "note.txt").read_text(encoding="utf-8")
    assert json.loads(receipt.read_text(encoding="utf-8"))["clean_verified"] is True

    # 4. memory CLI
    mem_dir = tmp_path / "mem_cli"
    store = BehaviorMemoryStore(mem_dir)
    store.save(BehaviorRule(rule_id="r1", summary="Check cache", body="No stale cache", affected_files=["app.py"]))
    p_mem = _run_cli("memory", "recall", "--store", str(mem_dir), "--changed", "app.py", cwd=tmp_path)
    assert p_mem.returncode == 0, p_mem.stderr
    recalled = json.loads(p_mem.stdout)
    assert len(recalled) == 1 and recalled[0]["rule_id"] == "r1"

    # 5. ci-gate CLI on clean repo
    clean_repo = tmp_path / "clean_repo"
    clean_repo.mkdir()
    (clean_repo / "math_util.py").write_text("def double(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
    p_gate = _run_cli("ci-gate", str(clean_repo), cwd=tmp_path)
    assert p_gate.returncode == 0, p_gate.stdout + p_gate.stderr
    gate_out = json.loads(p_gate.stdout)
    assert gate_out["verdict"]["release"] == "allow"

    # 6. bundle CLI
    src_json = tmp_path / "inv.json"
    src_json.write_text(
        json.dumps({"meta": {"verdict": {"delivery": "pass", "explanation": "none", "release": "allow"}}}),
        encoding="utf-8",
    )
    out_html = tmp_path / "out_bundle.html"
    p_bun = _run_cli("bundle", str(src_json), "--output", str(out_html), cwd=tmp_path)
    assert p_bun.returncode == 0, p_bun.stderr
    assert out_html.exists()
