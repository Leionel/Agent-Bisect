"""Check the shipped incident data and re-run the actual five-agent entry point."""
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest
from starlette.testclient import TestClient

from agentbisect.behavior_memory import BehaviorMemoryStore
from agentbisect.swarm_incident import recorded
from agentbisect.workbench import create_app
from agentbisect.workbench_forensics import InspectionInputError, run_inspection


def verify_report(data):
    assert data["status"] == "confirmed" and data["reverse_checked"]
    assert data["runtime"]["model_calls"] == 50 and data["runtime"]["live_calls"] == 0
    assert data["runtime"]["rail_priority"] == 89
    assert [n["role"] for n in data["nodes"]] == ["clean", "origin", "propagator", "missed_guard", "clean"]
    trials = data["variants"]
    assert [t["delivered_total"] for t in trials] == [900, 1200, None, 1200, 900]
    assert [t["source_clean"] for t in trials] == [False, True, False, True, False]
    assert trials[0]["source_sha256"] == trials[-1]["source_sha256"]
    ids = [rid for trial in trials for rid in trial["run_ids"]]
    assert len(set(ids)) == len(ids) == 25
    if data["runtime"]["executions"]:
        events = data["runtime"]["executions"]
        assert ids == [row["run_id"] for row in events]
        assert len({row["span_id"] for row in events}) == 25
        assert len({row["session_id"] for row in events}) == 5
        assert data["runtime"]["conflicts"] == 0
    assert [c["id"] for c in data["candidates"] if c["passed_all_four_gates"]] == ["origin", "combined"]
    assert [c["id"] for c in data["candidates"] if not c["normal_passed"]] == ["refuse"]
    assert data["recommendation"]["repair"] == "origin"
    assert data["recommendation"]["containment"] == "guard"
    assert [data["protection"]["ci"][k]["exit_code"] for k in ("baseline", "origin", "withdrawn")] == [1, 0, 1]


def test_recorded_evidence_and_no_browser_supplied_paths(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost", headers={"X-AgentBisect": "workbench"}) as api:
        url = "/api/forensics/swarm"
        response = api.post(url, json={"action": "read"})
        assert response.status_code == 200
        data = response.json()
        verify_report(data)
        assert data["mode"] == "recorded" and len(data["runtime"]["executions"]) == 25
        for fields in ({"action": "live"}, {"action": "run", "live": True},
                       {"action": "run", "swarm_root": "."}, {"action": "run", "command": "echo"}):
            assert api.post(url, json=fields).status_code == 400
        assert api.post(url, json={"action": "run"}, headers={"Origin": "https://example.org"}).status_code == 403
    with pytest.raises(InspectionInputError):
        run_inspection("swarm", {"action": "upload"})


def test_real_offline_worker_bundle_and_independent_recheck(tmp_path):
    from agentbisect.swarm_incident import run_offline
    root = os.environ.get("AGENTBISECT_SWARM_ROOT")
    folder = tmp_path / "work"
    data = run_offline(folder, swarm_root=Path(root) if root else None)
    verify_report(data)
    assert data["mode"] == "executed"
    assert bool(data["runtime"]["executions"]) is bool(root)
    assert data["checkpoint_count"] == len(data["nodes"]) == 5
    assert data["trajectory"]["verified_runs"] == 25
    assert data["trajectory"]["verified_host_spans"] == (25 if root else 0)
    assert [n["run_id"] for n in data["nodes"]] == data["variants"][0]["run_ids"]
    # CLI must recompute the verdict, ignoring edits to the prior analysis.
    original = (folder / "incident.json").read_bytes()
    (folder / "incident.json").write_text(json.dumps(dict(data, nodes=[], status="forged")), encoding="utf8")
    command = [sys.executable, "-B", "-m", "agentbisect", "causal-roles", "--from-archive", str(folder)]
    fresh = json.loads(subprocess.check_output(command, timeout=45))
    assert fresh["mode"] == "archive" and fresh["nodes"] == data["nodes"]
    assert fresh["trajectory"] == data["trajectory"] and fresh["status"] == "confirmed"
    (folder / "incident.json").write_bytes(original)
    assert data["variants"][0]["run_ids"] != recorded()["variants"][0]["run_ids"]
    rule, = BehaviorMemoryStore(folder / "memory").recall(changed_files=["business.py"])
    assert rule["rule_id"] == "procurement-revision"
    with pytest.raises(ValueError):
        run_offline(folder)
    with zipfile.ZipFile(folder / "Swarm-Incident-recheck.zip") as archive:
        assert archive.testzip() is None
        assert not any(name.endswith((".env", ".db", ".sqlite3", ".log")) for name in archive.namelist())
        assert b"import agentbisect" not in archive.read("guard/test_swarm_receipt.py")
        target = tmp_path / "check"
        archive.extractall(target)
    cmd = [sys.executable, "-I", "-S", "-B", "recheck.py"]
    verified = subprocess.run(cmd, cwd=target, capture_output=True, text=True, check=True, timeout=60)
    assert json.loads(verified.stdout)["refuse"] == 0
    (target / "policies/origin/business.py").write_text("raise AssertionError", encoding="utf-8")
    tampered = subprocess.run(cmd, cwd=target, capture_output=True, text=True, timeout=60)
    assert tampered.returncode != 0 and "Integrity check failed" in tampered.stderr
