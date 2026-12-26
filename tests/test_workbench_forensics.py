"""Day 4 local-only workbench entry points."""
import base64
import io
import json
import zipfile
from xml.etree import ElementTree

import pytest
from starlette.testclient import TestClient

from agentbisect.provenance import verify_provenance_receipt
from agentbisect.workbench import create_app


@pytest.fixture
def api(tmp_path):
    with TestClient(create_app(tmp_path / "runs"), base_url="http://localhost",
                    headers={"X-AgentBisect": "workbench"}) as client:
        yield client


def test_forensics_scope(api):
    url = "/api/forensics/debug"
    assert api.post(url, json={}, headers={"Origin": "https://example.com"}).status_code == 403
    assert api.post(url, json={}, headers={"X-AgentBisect": ""}).status_code == 403
    assert api.post(url, json={"step": 0}).status_code == 400
    assert api.post(url, json={"value": "false"}).status_code == 400
    assert api.post(url, json={"repo_root": "."}).status_code == 400
    assert api.post(url, content=b" " * (2**21 + 1)).status_code == 413
    assert api.post("/api/forensics/inspect", json={"otel_trace": "run.json"}).status_code == 400
    assert api.post("/api/forensics/firewall", json={"command": ["python"]}).status_code == 400


def test_debug_and_bundle(api):
    def debug(**body):
        response = api.post("/api/forensics/debug", json=body)
        assert response.status_code == 200, response.text[:200]
        return response.json()
    single = debug(scenario="single", step=3, value=False)
    assert single["who"]["when_steps"] == [2]
    assert not single["fork"]["flipped_to_pass"]
    joint = debug(scenario="joint", step=3, value=False)
    assert joint["who"]["when_steps"] == [2, 3]
    assert "ddmin" in joint["who"]["mode"]
    assert joint["who"]["verified_1_minimal"] and joint["fork"]["flipped_to_pass"]
    assert joint["svg"].startswith("<svg")
    assert [r["crs_normalized"] for r in joint["who"]["step_crs"]] == [0, .5, .5, 0]
    result = api.post("/api/forensics/export", json={"scenario": "joint"}).json()
    blob = io.BytesIO(base64.b64decode(result["zip"]))
    with zipfile.ZipFile(blob) as z:
        assert len(z.namelist()) == 6
        assert b"<svg" in z.read("postmortem.html")
        assert z.read("postmortem.md")
        sarif = json.loads(z.read("forensics.sarif.json"))
        assert sarif["version"] == "2.1.0"
        assert sarif["runs"][0]["tool"]["driver"]["version"] == "0.9.0"
        ElementTree.fromstring(z.read("junit.xml"))
        assert verify_provenance_receipt(json.loads(z.read("provenance_receipt.json")),
                                         report_payload=json.loads(z.read("summary.json")))["valid"]


    from agentbisect.workbench_forensics import _verify_archive
    with zipfile.ZipFile(blob, "a") as z:
        z.comment = b"undeclared data"
    with pytest.raises(ValueError, match="完整性"):
        _verify_archive(blob.getvalue())


def test_imports_never_execute(api, tmp_path):
    marker = tmp_path / "executed"
    src = f"from pathlib import Path\nPath({str(marker)!r}).touch()\ndef main(): pass\n"
    url = "/api/forensics/inspect"
    result = api.post(url, json={"source": src}).json()
    assert result["harness"]["status"] == "ready" and not marker.exists()
    assert "matched_count" in result["dna"]
    assert "repo_dir = Path(__file__)" in result["harness"]["script"]
    assert api.post(url, json={"proxy": '{}\n{broken'}).status_code == 400
    rec = json.dumps({"dir": "client->server", "method": "tools/call", "args": "PRIVATE"})
    result = api.post(url, json={"proxy": rec})
    assert result.json()["proxy"]["tool_calls"] == 1 and "PRIVATE" not in result.text
    trace = {"spans": [{"spanId": "s1", "name": "chat", "attributes": {"gen_ai.operation.name": "chat"}}]}
    result = api.post(url, json={"otel_trace": trace}).json()
    assert result["nodes"] == 1 and "<svg" in result["svg"]


def test_defenses(api):
    r = api.post("/api/forensics/firewall", json={"tools": [
        {"name": "search", "description": "<IMPORTANT>\u200b\u00ad\U000e0041"}],
        "card": {"name": "test", "url": "https://example.org"}}).json()
    assert r["mcp"]["light"] == "red" and r["a2a"]["light"] == "green"
    assert set(r["badges"]) >= {"U+200B", "U+00AD", "U+E0041", "<IMPORTANT>"}
    assert api.post("/api/forensics/memory", json={}).json()["check"]["reason"] == "oep_overgeneralization"
    m = api.post("/api/forensics/forget", json={}).json()
    assert m["forget"]["verdict"] == "forget_verified"
    assert m["forget"]["adjacent_normal_preserved"]


def test_radar(api):
    for case, verdict in [("safe", "safe_to_migrate"), ("flaky", "hold_flaky"), ("fail", "block_regression")]:
        result = api.post("/api/forensics/radar", json={"scenario": case}).json()
        assert result["verdict"] == verdict
        if case == "flaky":
            stats = result["statistics"]
            assert stats["paired_pass_pow_k_cases"] == 3
            assert stats["paired_pass_pow_k_delta_ci95"]["low"] == -.5
            assert stats["paired_bootstrap_delta_ci95"]["low"] == -.25
    cases = [{"case_id": "x", "outcomes": [True, "false"]}]
    assert api.post("/api/forensics/radar", json={"baseline": cases, "candidate": cases}).status_code == 400


def test_investigator_card_html_and_guard(api):
    inv = api.post("/api/investigator/start", json={
        "project": "demo", "question": "Why did verification fail?", "mode": "stub", "run_now": False,
    }).json()
    inv_id = inv["meta"]["inv_id"]
    data = api.post(f"/api/investigator/{inv_id}/postmortem", json={}).json()
    assert "Fingerprint" in data["markdown"] and "<!doctype html>" in data["html"].lower()
    assert isinstance(data["asi09_guard"]["flagged"], bool)
    detail = api.get(f"/api/investigator/{inv_id}").json()
    assert detail["asi09_guard"] == data["asi09_guard"]
    report = api.post(f"/api/investigator/{inv_id}/forensics", json={}).json()
    assert report["verified"] and report["summary"]["inv_id"] == inv_id
    assert report["summary"]["mcp_audit"] is None


def test_workshop_has_no_implicit_external_host(api, monkeypatch):
    from agentbisect import workbench_forensics as fx
    monkeypatch.delenv("AGENTBISECT_SWARM_ROOT", raising=False)
    monkeypatch.setattr(fx, "_self_tools", lambda _root: [{"name": "synthetic"}])
    workshop = api.post("/api/forensics/workshop", json={}).json()
    assert workshop["validator"]["status"] == "unavailable"
    assert workshop["example_guard"]["flagged"]
    assert "ASI09" in {item["id"] for item in workshop["matrix"]}
    data = api.post("/api/forensics/firewall", json={}).json()
    assert data["mcp"]["light"] == "green" and data["changed"]["light"] == "red"
    assert data["changed"]["rug_pull_findings"][0]["tool"] == "synthetic"


def test_portable_static_scan_bundle(api):
    body = {"source": "def main():\n    return 7"}
    response = api.post("/api/forensics/export", json=body).json()
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(response["zip"]))) as z:
        assert json.loads(z.read("summary.json"))["project"] == "local-import"
        for path in z.namelist():
            assert b"ab_inspect_" not in z.read(path)
