"""Executable reductions through the public CLI and guarded workbench transport."""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest
from starlette.testclient import TestClient

from agentbisect.investigator import InvestigationStore
from agentbisect.minimizer import export_minimal_repro_bundle, minimize_workspace_files
from agentbisect.minimizer_replay import check_entry
from agentbisect.provenance import build_provenance_receipt
from agentbisect.tracking import Tracker
from agentbisect.workbench import Source, create_app
from agentbisect.workbench_forensics import InspectionInputError, run_inspection


def _workspace(folder: Path, *, assertion=False):
    folder.mkdir()
    check = ('assert not trigger, "wrong amount"' if assertion else 'raise SystemExit(7 if trigger else 0)')
    (folder / "runner.py").write_text(
        'from pathlib import Path\n'
        'trigger = Path("prices.txt").is_file() and Path("policy.json").is_file()\n'
        'enabled = Path("fixed.txt").read_text(encoding="utf-8") == "yes"\n'
        'trigger = trigger and enabled\n' + check, encoding="utf-8")
    for filename in ("prices.txt", "policy.json", "fixed.txt", "noise.txt"):
        (folder / filename).write_text("yes", encoding="utf-8")


def _verify(dest: Path, *, success=True):
    proc = subprocess.run([sys.executable, "-I", "-B", str(dest / "repro_verify.py")], cwd=dest.parent,
                          capture_output=True, text=True, timeout=40)
    assert proc.returncode == (0 if success else 1), (proc.stdout, proc.stderr)
    if success:
        return json.loads(proc.stdout)
    return proc.stderr


def test_cli_workspace_zip_replays_and_rejects_rehashed_counterexamples(tmp_path):
    workspace, output, unpack = tmp_path / "source", tmp_path / "export", tmp_path / "unpacked"
    _workspace(workspace)
    original = {p.name: p.read_bytes() for p in workspace.iterdir()}
    proc = subprocess.run([
        sys.executable, "-B", "-m", "agentbisect", "minimize", "--kind", "workspace_files",
        "--input", str(workspace), "--candidate", "prices.txt", "--candidate", "noise.txt",
        "--candidate", "policy.json", "--keep-file", "fixed.txt", "--entry", "runner.py",
        "--expected-exit", "7", "--out-dir", str(output),
    ], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert set(data["minimal_files"]) == {"prices.txt", "policy.json"}
    assert data["keep_files"] == ["runner.py", "fixed.txt"]
    assert {p.name: p.read_bytes() for p in workspace.iterdir()} == original
    with zipfile.ZipFile(output / "minimal_repro_bundle.zip") as z:
        assert "artifacts/noise.txt" not in z.namelist()
        assert {"artifacts/runner.py", "artifacts/fixed.txt"} <= set(z.namelist())
        z.extractall(unpack)
    checked = _verify(unpack)
    assert checked["scope"] == "python_exit" and checked["expected_exit"] == 7
    assert checked["reproduced"] and checked["negative_control_passed"] and checked["reverse_drop_count"] == 2

    # Rebuild the entire unsigned integrity chain. A hash-only verifier would accept all three.
    import hashlib
    for source, detail in [
        ("raise SystemExit(0)", "did not reproduce"),
        ("raise SystemExit(7)", "Negative control"),
        ('from pathlib import Path\nraise SystemExit(7 if Path("policy.json").exists() else 0)', "Single deletion"),
    ]:
        (unpack / "artifacts/runner.py").write_bytes(source.encode())
        summary = json.loads((unpack / "summary.json").read_bytes())
        summary["artifact_hashes"]["artifacts/runner.py"] = hashlib.sha256(source.encode()).hexdigest()
        (unpack / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
        build_provenance_receipt(subject_name="summary.json", report_payload=summary,
                                 repro_test_files=[unpack / "repro_verify.py"],
                                 out_path=unpack / "provenance_receipt.json")
        assert detail in _verify(unpack, success=False)


def test_http_uses_tracked_snapshot_and_selected_investigation(tmp_path):
    workspace, output = tmp_path / "local", tmp_path / "runs"
    _workspace(workspace, assertion=True)
    row = Tracker(output).action({"action": "add", "project": "new", "kind": "local", "title": "errors",
                                  "target": str(workspace)}, {})
    store = InvestigationStore(Source(output).store.root)
    inv = store.create(row["project"], "Why was payment denied?")["inv_id"]
    store.append_event(inv, "trial", "test", {"args": "private argument", "exit_code": 1})
    store.append_event(inv, "hypothesis", "test", {"status": "confirmed"})
    with TestClient(create_app(output), base_url="http://localhost", headers={"X-AgentBisect": "workbench"}) as client:
        catalog = client.post("/api/forensics/minimize-sources", json={"project": row["project"]}).json()
        assert catalog["sources"][0]["id"] == row["id"]
        assert catalog["investigations"][0]["id"] == inv
        selected = client.post("/api/forensics/minimize-sources",
                               json={"project": row["project"], "source_id": row["id"]}).json()
        assert "runner.py" in selected["files"]
        body = {"kind": "workspace_files", "project": row["project"], "source_id": row["id"],
                "revision": selected["revision"], "entry": "runner.py", "expected_exit": 1,
                "assertion": "wrong amount", "candidate_files": ["prices.txt", "policy.json", "noise.txt"],
                "keep_files": ["fixed.txt"], "confirm": True, "export_bundle": True}
        route = "/api/forensics/minimize"
        resp = client.post(route, json=body)
        assert resp.status_code == 200, resp.text[:256]
        result = resp.json()
        assert result["metrics"]["original_count"] == 3 and result["metrics"]["minimized_count"] == 2
        assert result["verification"]["reproduced"] is True
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(result["zip_b64"]))) as z:
            z.extractall(tmp_path / "local-zip")
        assert _verify(tmp_path / "local-zip")["expected_exit"] == 1
        for bad in ({"project": "wrong"}, {"confirm": 1}, {"entry": "../runner.py"},
                    {"candidate_files": [".env"]}, {"revision": "old"}, {"command": "run"},
                    {"expected_exit": True}, {"oracle": {"type": "trusted_python_exit"}},
                    {"assertion": "incorrect failure"}):
            assert client.post(route, json={**body, **bad}).status_code == 400, bad
        (workspace / "prices.txt").write_text("changed", encoding="utf-8")
        assert client.post(route, json=body).status_code == 400

        body = {"project": row["project"], "kind": "steps", "inv_id": inv,
                "needles": ["trial", "confirmed"], "export_bundle": True}
        resp = client.post(route, json=body)
        assert resp.status_code == 200, resp.text[:256]
        result = resp.json()
        assert result["result"]["source"]["inv_id"] == inv
        assert result["metrics"]["kept_step_indices"] == [2, 3]
        assert "private argument" not in resp.text
        assert result["verification"]["scope"] == "contains_all"
        for bad in ({"project": "wrong"}, {"inv_id": "../elsewhere"}, {"steps": [{"kind": "fake"}]}):
            assert client.post(route, json={**body, **bad}).status_code == 400


@pytest.mark.parametrize("source", [
    "import socket", "import subprocess", 'open("x","w")', 'from pathlib import Path\nPath("../secret").is_file()',
    "import pathlib\npathlib.Path('/etc/passwd').read_text()", "from pathlib import Path\nPath('x').unlink()",
    "import sys\nsys.exit.__call__(1)", "import pathlib\nexit = pathlib.Path\nexit('private').read_text()",
    'from pathlib import Path\nPath("x").read_text(encoding="utf-7")',
])
def test_entry_is_a_restricted_readonly_check(source):
    with pytest.raises(ValueError):
        check_entry(source)


def test_replay_scope_is_honest_for_callables_and_non_reproducing_oracles(tmp_path):
    root = tmp_path / "source"
    _workspace(root)
    result = minimize_workspace_files(root, ["prices.txt", "noise.txt"], lambda ws: (ws / "prices.txt").exists(),
                                      keep_files=["runner.py", "fixed.txt"])
    bundle = export_minimal_repro_bundle(tmp_path / "hash", title="callback", minimized_result=result, source_root=root)
    assert "artifacts/runner.py" in bundle["artifact_files"]
    assert _verify(tmp_path / "hash")["scope"] == "integrity_only"
    with pytest.raises(ValueError, match="did not reproduce"):
        export_minimal_repro_bundle(tmp_path / "bad", title="wrong predicate", minimized_result=result,
                                    source_root=root,
                                    replay_oracle={"type": "python_exit", "entry": "runner.py", "expected_exit": 7})
    assert not (tmp_path / "bad/minimal_repro_bundle.zip").exists()
    with pytest.raises(InspectionInputError):
        run_inspection("minimize", {"mode": "demo", "entry": "runner.py"})
