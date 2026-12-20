"""Regression and parity tests for P0 fixes, Batch 2 loops, and CLI-to-Desktop parity."""
from __future__ import annotations

import json
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from starlette.testclient import TestClient

from agentbisect.operators import execute_artifact_deep_scan
from agentbisect.workbench import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = REPO_ROOT / "tests" / "fixtures"
HEADERS = {"X-AgentBisect": "workbench"}


def _client(tmp_path: Path, evidence: list[Path] | None = None) -> TestClient:
    app = create_app(tmp_path / "work", evidence=evidence or [])
    return TestClient(app, base_url="http://localhost")


def test_p0_checkup_catches_real_pptx_embedded_comments_nested_secret_and_rules(tmp_path: Path) -> None:
    client = _client(tmp_path)

    # Seed a rule in BehaviorMemoryStore for X-11.pptx / 批注
    r_add = client.post(
        "/api/memory",
        headers=HEADERS,
        json={
            "action": "add",
            "rule_id": "rule-deck-01",
            "summary": "外发 PPTX 严禁携带源工作簿与内部批注",
            "affected_files": ["X-11.pptx", "X-drop_note.pptx"],
        },
    )
    assert r_add.status_code == 200

    # 1. Real X-11.pptx (embedded workbook) must NOT pass green
    x11 = FIXTURES / "X-11.pptx"
    scan_x11 = execute_artifact_deep_scan(x11)
    assert scan_x11["passed"] is False
    assert any(f.startswith("embedded_parts:") for f in scan_x11["findings"])

    with x11.open("rb") as fh:
        res1 = client.post("/api/checkup", headers=HEADERS, files={"file": ("X-11.pptx", fh, "application/octet-stream")})
    assert res1.status_code == 200
    d1 = res1.json()
    assert d1["status"] == "red"
    assert any(f["kind"] == "embedded_file" for f in d1["findings"])
    assert any(r["rule_id"] == "rule-deck-01" for r in d1["matched_rules"])

    # 2. Real X-drop_note.pptx (comment + embedded workbook) must flag comment AND embedded_file
    xdrop = FIXTURES / "X-drop_note.pptx"
    scan_drop = execute_artifact_deep_scan(xdrop)
    assert scan_drop["passed"] is False
    assert any(f.startswith("comments:") for f in scan_drop["findings"])

    with xdrop.open("rb") as fh:
        res2 = client.post("/api/checkup", headers=HEADERS, files={"file": ("X-drop_note.pptx", fh, "application/octet-stream")})
    assert res2.status_code == 200
    d2 = res2.json()
    assert d2["status"] in {"red", "yellow"}
    assert any(f["kind"] == "comment" for f in d2["findings"])
    assert any(f["kind"] == "embedded_file" for f in d2["findings"])

    # 3. Nested secret inside an embedded xlsx inside a pptx must be caught recursively
    inner_buf = BytesIO()
    secret = "sk-live-abcdef1234567890abcdef1234567890"
    with ZipFile(inner_buf, "w") as iz:
        iz.writestr("xl/sharedStrings.xml", f"<sst><si><t>token={secret}</t></si></sst>")
    outer_pptx = tmp_path / "nested_secret.pptx"
    with ZipFile(outer_pptx, "w") as oz:
        oz.writestr("ppt/embeddings/Microsoft_Excel_Worksheet1.xlsx", inner_buf.getvalue())
    with outer_pptx.open("rb") as fh:
        res3 = client.post("/api/checkup", headers=HEADERS, files={"file": ("nested_secret.pptx", fh, "application/octet-stream")})
    assert res3.status_code == 200
    d3 = res3.json()
    assert d3["status"] == "red"
    assert any(f["kind"].startswith("secret:") for f in d3["findings"])

    # 4. Text checkup returns full sanitized_text with raw secret removed
    t_res = client.post(
        "/api/checkup",
        headers=HEADERS,
        json={"filename": "mail.txt", "content": f"凭证是 {secret}，请查收"},
    )
    assert t_res.status_code == 200
    td = t_res.json()
    assert td["status"] == "red"
    assert td["redaction_count"] >= 1
    assert secret not in td["sanitized_text"]
    assert "<REDACTED_" in td["sanitized_text"]


def test_memory_delete_and_l3_decide_sync_continue_and_step_bisect(tmp_path: Path) -> None:
    repo = tmp_path / "sample_agent"
    repo.mkdir()
    (repo / "app.py").write_text(
        "from pathlib import Path\n"
        "Path('out.txt').write_text('ok', encoding='utf-8')\n"
        "print('BASELINE_OK')\n",
        encoding="utf-8",
    )

    client = _client(tmp_path)

    # Track as standalone project
    tr = client.post(
        "/api/tracking",
        headers=HEADERS,
        json={"action": "add", "project": "new", "title": "ExtRepo", "kind": "local", "target": str(repo)},
    )
    assert tr.status_code == 200
    src_id = tr.json()["id"]
    proj_id = tr.json()["project"]

    # L3 default stub mode against local repo runs real topology + baseline trial
    started = client.post(
        "/api/investigator/start",
        headers=HEADERS,
        json={
            "project": proj_id,
            "source_id": src_id,
            "script_rel": "app.py",
            "question": "检查输出一致性",
            "mode": "stub",
            "run_now": True,
        },
    )
    assert started.status_code == 200, started.text
    inv_id = started.json()["meta"]["inv_id"]
    assert len(started.json()["meta"]["trials"]) >= 1

    # Human decision with rule_text syncs to BehaviorMemoryStore
    decided = client.post(
        f"/api/investigator/{inv_id}/decide",
        headers=HEADERS,
        json={"decision": "provide_rule", "rule_text": "禁止在缓存命中时跳过口径校验"},
    )
    assert decided.status_code == 200
    assert decided.json()["synced_rule"] is not None
    synced_id = decided.json()["synced_rule"]["rule_id"]

    m_list = client.get("/api/memory").json()
    assert any(r["rule_id"] == synced_id for r in m_list["rules"])

    # Delete rule works cleanly
    m_del = client.post("/api/memory", headers=HEADERS, json={"action": "delete", "rule_id": synced_id})
    assert m_del.status_code == 200
    assert m_del.json()["deleted"] == synced_id
    assert all(r["rule_id"] != synced_id for r in client.get("/api/memory").json()["rules"])

    # Continue investigation
    cont = client.post(f"/api/investigator/{inv_id}/continue", headers=HEADERS, json={"mode": "stub"})
    assert cont.status_code == 200
    assert cont.json()["meta"]["inv_id"] == inv_id

    # Step bisect API
    sb = client.post(
        f"/api/investigator/{inv_id}/step-bisect",
        headers=HEADERS,
        json={"total_steps": 8, "culprit_step": 6},
    )
    assert sb.status_code == 200
    sb_res = sb.json()["step_bisect"]
    assert sb_res["status"] == "found"
    assert sb_res["culprit_step"] == 6
    assert sb_res["binary_search_forks"] <= 3


def test_desktop_cli_parity_endpoints_and_readonly_guard(tmp_path: Path) -> None:
    repo = tmp_path / "ext_agent"
    repo.mkdir()
    secret = "sk-live-11223344556677889900aabbccddeeff"
    (repo / "main.py").write_text(
        "from pathlib import Path\n"
        "Path('generated.txt').write_text('hello', encoding='utf-8')\n"
        "print('TRACE_DONE')\n",
        encoding="utf-8",
    )
    (repo / "notes.txt").write_text(f"leak={secret}\n", encoding="utf-8")

    ev = tmp_path / "readonly_ev"
    ev.mkdir()
    client = _client(tmp_path, evidence=[ev])

    # 1. GET /api/doctor
    doc = client.get("/api/doctor")
    assert doc.status_code == 200
    assert "python" in doc.json() and "optional_dependencies" in doc.json()

    # 2. POST /api/quickstart
    qs = client.post("/api/quickstart", headers=HEADERS, json={})
    assert qs.status_code == 200, qs.text
    qd = qs.json()
    assert qd["summary"]["state_drift_confirmed"] is True
    assert qd["summary"]["real_external_writes"] == 0
    assert "<!doctype html>" in qd["html"].lower()

    # 3. Track repo -> POST /api/trace (L2) -> original repo untouched
    tr = client.post(
        "/api/tracking",
        headers=HEADERS,
        json={"action": "add", "project": "new", "title": "ParityRepo", "kind": "local", "target": str(repo)},
    )
    src_id = tr.json()["id"]

    tr_run = client.post("/api/trace", headers=HEADERS, json={"source_id": src_id, "script_rel": "main.py", "offline": True})
    assert tr_run.status_code == 200, tr_run.text
    td = tr_run.json()["trace"]
    assert td["returncode"] == 0
    assert "TRACE_DONE" in td["stdout_tail"]
    assert "generated.txt" in (td["file_diff"].get("added") or [])
    assert not (repo / "generated.txt").exists()

    # 4. POST /api/sanitize (text & tracked directory)
    san_t = client.post("/api/sanitize", headers=HEADERS, json={"text": f"token={secret}"})
    assert san_t.status_code == 200
    assert secret not in san_t.json()["sanitized_text"]
    assert san_t.json()["receipt"]["clean_verified"] is True

    san_d = client.post("/api/sanitize", headers=HEADERS, json={"source_id": src_id})
    assert san_d.status_code == 200
    assert san_d.json()["receipt"]["clean_verified"] is True
    assert secret in (repo / "notes.txt").read_text(encoding="utf-8")  # original not mutated

    # 5. POST /api/ci-gate includes SARIF 2.1.0
    gate = client.post("/api/ci-gate", headers=HEADERS, json={"id": src_id})
    assert gate.status_code == 200
    assert gate.json()["report"]["sarif"]["version"] == "2.1.0"

    # 6. POST /api/safe-rehearse custom & source_trace
    reh_c = client.post(
        "/api/safe-rehearse",
        headers=HEADERS,
        json={"scenario": "custom", "kind": "outbound", "target": "boss@example.org", "content": f"key={secret}"},
    )
    assert reh_c.status_code == 200
    assert reh_c.json()["blast_radius"]["real_external_writes"] == 0
    assert reh_c.json()["blast_radius"]["secret_alerts_count"] >= 1

    reh_s = client.post(
        "/api/safe-rehearse",
        headers=HEADERS,
        json={"scenario": "source_trace", "source_id": src_id, "script_rel": "main.py"},
    )
    assert reh_s.status_code == 200
    assert reh_s.json()["blast_radius"]["real_external_writes"] == 0
    assert "generated.txt" in reh_s.json()["blast_radius"]["files"]

    # 7. POST /api/patch-compete with export_pytest + GET /api/patch-compete/{uid}/pytest
    pc = client.post(
        "/api/patch-compete",
        headers=HEADERS,
        json={"project": "demo", "preset": "demo_l4", "repeat": 2, "export_pytest": True},
    )
    assert pc.status_code == 200, pc.text
    uid = pc.json()["uid"]
    assert pc.json()["result"]["winner"] == "code_minimal_fix"
    py_dl = client.get(f"/api/patch-compete/{uid}/pytest")
    assert py_dl.status_code == 200
    assert "def test_" in py_dl.json()["content"]

    # 8. Readonly --evidence mount blocks new POST routes
    ws = client.get("/api/workspace").json()
    prefix = next(s["prefix"] for s in ws["sources"] if s["prefix"])
    for path in ("/api/quickstart", "/api/sanitize", "/api/trace"):
        assert client.post(f"{prefix}{path}", headers=HEADERS, json={}).status_code in {404, 405}


def test_cli_step_bisect_and_hub_mcp_universal() -> None:
    cp = subprocess.run(
        [sys.executable, "-m", "agentbisect", "step-bisect", "--steps", "8", "--culprit-demo", "5"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        stdin=subprocess.DEVNULL,
        check=False,
    )
    assert cp.returncode == 0, cp.stderr
    data = json.loads(cp.stdout)
    assert data["status"] == "found"
    assert data["culprit_step"] == 5

    mcp_cfg = json.loads((REPO_ROOT / "hub" / "agentbisect" / "mcp.json").read_text(encoding="utf-8"))
    args = mcp_cfg["mcpServers"]["agentbisect"]["args"]
    assert "--universal" in args
