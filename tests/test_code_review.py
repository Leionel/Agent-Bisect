"""Review the actual Git snapshots. Only the parent process owns the expected result."""
import io
import json
import os
import subprocess
import sys
from zipfile import ZipFile

from starlette.testclient import TestClient

from agentbisect.workbench import create_app


def test_real_candidates_and_standalone_export(tmp_path):
    with TestClient(create_app(tmp_path/"output"), base_url="http://localhost",
                    headers={"X-AgentBisect":"workbench"}) as http:
        path = "/api/labs/review"
        assert http.post(path, json={"project":"release-lab", "artifact":"../bad"}).status_code == 400
        result = http.post(path, json={"project":"release-lab", "artifact":"qa-custom.98"})
        assert result.status_code == 200, result.text
        report = result.json()
        detail = path + "/" + report["id"]
        assert http.get(detail).json() == report
        assert {k:v["verdict"] for k,v in report["candidates"].items()} == {
            "base":"pass", "version":"fail", "scope":"fail", "both":"pass", "deny":"fail", "extra":"fail"}
        assert len({v["head"] for v in report["candidates"].values()}) == 6
        def result_for(key, condition):
            cell = report["candidates"][key]["cells"][condition]
            assert http.get('/api/sdk/runs/' + cell["run_id"]).json()["meta"]["project"] == "release-lab"
            return cell
        for key in ("version","scope","both"):
            assert all(result_for(key,k)["passed"] for k in ("normal","wrong","before"))
        assert result_for("version","target")["receipts"]
        assert result_for("scope","revoke")["receipts"]
        assert not result_for("deny","normal")["passed"]
        assert not result_for("extra","renew")["passed"]
        assert result_for("both","offline")["decision"] == "unverified"
        assert report["candidates"]["both"]["diff"]
        assert http.post(path, json={"project":"release-lab","artifact":"x","command":"oops"}).status_code==400
        pack = http.get(detail + "/tests.zip")
        assert pack.status_code == 200
    with ZipFile(io.BytesIO(pack.content)) as archive:
        archive.extractall(tmp_path/"empty")
    proc = subprocess.run([sys.executable, "-I", "-m", "pytest", "-q", "--tb=no", "test_review.py"],
                          cwd=tmp_path/"empty", env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD":"1",
                          "AGENTBISECT_CANDIDATE":"both"}, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_false_denial_and_offline_boundary(tmp_path):
    from agentbisect.offline import execute
    from examples.release_repo.contract import evaluate
    def lie(root,args):
        return "accepted"
    row = evaluate(tmp_path, "build-12", "normal", lie)
    assert not row["passed"] and not row["receipts"]
    code = b"""
def probe(root):
    import os,socket
    try:
        socket.socket()
    except PermissionError:
        return 'OPENAI_API_KEY' not in os.environ
    return False
"""
    assert execute(tmp_path,code,"probe",{}) is True
