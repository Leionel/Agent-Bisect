"""Tests for 12.21 (V5.1 Day 3): pure-stdlib artifacts, MCP Batch 2, plugin tools, L3 Investigator, #3282."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sqlite3
import subprocess
import sys
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from starlette.testclient import TestClient

from agentbisect.artifacts import compare_containers, inspect_container
from agentbisect.investigator import InvestigationStore, run_investigation
from agentbisect.runs import RunStore, diff_runs
from agentbisect.trace import trace_script
from agentbisect.workbench import create_app

REPO = Path(__file__).resolve().parents[1]
FIXTURE_NOTE = Path(__file__).resolve().parent / "fixtures" / "dev_note_agent"
PLUGIN_DIR = REPO / "plugins" / "flight-recorder"


def _build_nested_container(core_modified: str, comment_text: str, *, include_dtd: bool = False) -> bytes:
    inner = BytesIO()
    with zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED) as iz:
        wb_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheets>'
            '<sheet name="Public" sheetId="1" state="visible"/>'
            '<sheet name="InternalDraft" sheetId="2" state="hidden"/>'
            '</sheets>'
            '</workbook>'
        )
        iz.writestr("xl/workbook.xml", wb_xml)
        iz.writestr(
            "xl/comments1.xml",
            f'<?xml version="1.0"?><comments><comment ref="A1"><text><t>{comment_text}</t></text></comment></comments>',
        )
        if include_dtd:
            iz.writestr("xl/bad.xml", '<!DOCTYPE foo [<!ENTITY xxe "boom">]><root>&xxe;</root>')
    outer = BytesIO()
    with zipfile.ZipFile(outer, "w", zipfile.ZIP_DEFLATED) as oz:
        core_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dcterms="http://purl.org/dc/terms/">'
            '<dcterms:created>2026-01-01T00:00:00</dcterms:created>'
            f'<dcterms:modified>{core_modified}</dcterms:modified>'
            '</cp:coreProperties>'
        )
        oz.writestr("docProps/core.xml", core_xml)
        oz.writestr("ppt/embeddings/sheet1.xlsx", inner.getvalue())
    return outer.getvalue()


def test_zero_domain_hardcoding_day3_modules():
    forbidden = (
        "experiment.csv",
        "research_agent",
        "compute_stats",
        "stats_cache",
        "fares.csv",
        "trip-helper",
        "tariff.json",
    )
    targets = [
        REPO / "src" / "agentbisect" / "artifacts.py",
        REPO / "src" / "agentbisect" / "investigator.py",
        PLUGIN_DIR / "tools" / "diff_runs_tool.py",
        PLUGIN_DIR / "tools" / "check_delivery_tool.py",
        PLUGIN_DIR / "tools" / "sqlite_readback_tool.py",
    ]
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{path.name} must stay domain-agnostic (found {token!r})"


def test_stdlib_artifacts_inspect_and_compare():
    b1 = _build_nested_container("2026-12-01T10:00:00", "CONF-TOKEN-99 draft note", include_dtd=True)
    b2 = _build_nested_container("2026-12-02T12:00:00", "CONF-TOKEN-99 draft note", include_dtd=True)
    b3 = _build_nested_container("2026-12-02T12:00:00", "CLEAN FINAL NOTE", include_dtd=False)

    res = inspect_container(b1, forbidden_patterns=[r"CONF-TOKEN-\d+"])
    assert any("embeddings/sheet1.xlsx" in p for p in res["embedded_parts"])
    assert any(h["name"] == "InternalDraft" and h["state"] == "hidden" for h in res["hidden_sheets"])
    assert any("CONF-TOKEN-99" in c["text"] for c in res["comment_parts"])
    assert any(h["pattern"] == r"CONF-TOKEN-\d+" for h in res["pattern_hits"])
    assert any("dtd_blocked" in u for u in res["uninspected"])

    # Only core.xml modified timestamp changed -> metadata_only
    cmp_meta = compare_containers(b1, b2)
    assert cmp_meta["status"] == "metadata_only"
    assert "docProps/core.xml" in cmp_meta["ignored_core"]
    assert cmp_meta["changed"] == []

    # Content changed -> changed
    cmp_chg = compare_containers(b1, b3)
    assert cmp_chg["status"] == "changed"
    assert any("comments1.xml" in p for p in cmp_chg["changed"])


def test_universal_mcp_batch2_consistency_with_workbench(tmp_path):
    ws = tmp_path / "ext_ws"
    ws.mkdir()
    artifact = ws / "deck.pptx"
    artifact.write_bytes(_build_nested_container("2026-12-01T10:00:00", "SECRET-42 internal"))
    artifact_v2 = ws / "deck_v2.pptx"
    artifact_v2.write_bytes(_build_nested_container("2026-12-02T10:00:00", "SECRET-42 internal"))

    # Create two real runs via trace_script in a shared output_dir
    wb_root = tmp_path / "wb"
    r1 = trace_script(FIXTURE_NOTE, "main.py", output_dir=wb_root / "sdk_store", script_args=("invoke", "c1"), offline=True)
    r2 = trace_script(
        FIXTURE_NOTE,
        "main.py",
        output_dir=wb_root / "sdk_store",
        script_args=("invoke", "c2"),
        interventions={"tool_arg_overrides": {"save_note": {"append_only": False}}},
        offline=True,
    )
    assert r1["returncode"] == 0 and r2["returncode"] == 0
    store_dir = Path(r1["store_dir"])
    id1, id2 = r1["run_ids"][0], r2["run_ids"][0]
    direct_diff = diff_runs(RunStore(store_dir), id1, id2)

    async def check_mcp():
        server = StdioServerParameters(
            env={"PYTHONDONTWRITEBYTECODE": "1"},
            command=sys.executable,
            args=[
                "-I", "-B", "-m", "agentbisect.connector",
                "--output", str(tmp_path / "mcp_out"),
                "--allow-root", str(ws),
                "--allow-root", str(store_dir),
            ],
        )
        async with stdio_client(server) as streams:
            async with ClientSession(*streams) as client:
                await client.initialize()
                tools = await client.list_tools()
                assert {
                    "scan_agent_repo",
                    "snapshot_workspace",
                    "diff_snapshots",
                    "compare_runs",
                    "inspect_container_artifact",
                }.issubset({t.name for t in tools.tools})
                # compare_runs matches RunStore diff_runs exactly
                cmp_res = await client.call_tool("compare_runs", {"left_run_id": id1, "right_run_id": id2, "store_dir": str(store_dir)})
                assert not cmp_res.isError
                mcp_diff = json.loads(cmp_res.content[0].text)
                norm_direct = json.loads(json.dumps(direct_diff, ensure_ascii=False))
                assert mcp_diff["first_divergence"] == norm_direct["first_divergence"]
                assert mcp_diff["output_files"] == norm_direct["output_files"]

                # inspect_container_artifact finds comment + hidden sheet + pattern + metadata_only diff
                insp_res = await client.call_tool(
                    "inspect_container_artifact",
                    {"file_path": str(artifact), "other_path": str(artifact_v2), "forbidden_patterns": ["SECRET-42"]},
                )
                assert not insp_res.isError
                insp = json.loads(insp_res.content[0].text)
                assert insp["pattern_hits"]
                assert insp["comparison"]["status"] == "metadata_only"

                # Reject outside allow-root
                assert (await client.call_tool("inspect_container_artifact", {"file_path": str(REPO / "README.md")})).isError

    asyncio.run(check_mcp())


def _load_plugin_class(rel_path: str, cls_name: str):
    path = PLUGIN_DIR / rel_path
    spec = importlib.util.spec_from_file_location(f"fr_{cls_name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return getattr(mod, cls_name)


def test_flight_recorder_plugin_three_tools(tmp_path):
    manifest = json.loads((PLUGIN_DIR / "manifest.json").read_text(encoding="utf-8"))
    raw = json.dumps(manifest)
    assert "[TODO" not in raw and "{{" not in raw
    assert len(manifest["tools"]) >= 3
    for t in manifest["tools"]:
        assert (PLUGIN_DIR / t["file"]).is_file()

    DiffTool = _load_plugin_class("tools/diff_runs_tool.py", "RecorderDiffRunsTool")
    CheckTool = _load_plugin_class("tools/check_delivery_tool.py", "RecorderCheckDeliveryTool")
    SqliteTool = _load_plugin_class("tools/sqlite_readback_tool.py", "RecorderSqliteReadbackTool")

    # Prepare two runs + container + sqlite
    rs = RunStore(tmp_path / "fr_store")
    id1 = rs.start_run(project="p", agent_id="a")
    rs.append_event(id1, kind="tool", name="t", actor="agent", payload={"phase": "finish", "args": {"x": 1}, "result": "ok"})
    rs.finish_run(id1, output="ok")
    id2 = rs.start_run(project="p", agent_id="a")
    rs.append_event(id2, kind="tool", name="t", actor="agent", payload={"phase": "finish", "args": {"x": 2}, "result": "ok2"})
    rs.finish_run(id2, output="ok2")

    deck = tmp_path / "sample.pptx"
    deck.write_bytes(_build_nested_container("2026-12-01T00:00:00", "LEAK-7"))

    db = tmp_path / "state.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE items (id INT, val TEXT)")
    con.execute("INSERT INTO items VALUES (1, 'hello')")
    con.commit()
    con.close()

    async def run_tools():
        d_res = await DiffTool(default_store_dir=rs.root).invoke({"left_run_id": id1, "right_run_id": id2})
        assert d_res["success"] and d_res["first_divergence"] is not None

        c_res = await CheckTool().invoke({"file_path": str(deck), "forbidden_patterns": ["LEAK-7"]})
        assert c_res["success"] and c_res["pattern_hits"]

        s_res = await SqliteTool().invoke({"db_path": str(db)})
        assert s_res["success"] and s_res["tables"]["items"]["row_count"] == 1

    asyncio.run(run_tools())


def test_l3_investigation_iron_rule_persistence_replan_and_budget(tmp_path):
    store = InvestigationStore(tmp_path / "inv_root")
    inv = store.create("note-check", "为何笔记覆盖了旧内容？", repo_root=FIXTURE_NOTE, script_rel="main.py", budget={"max_steps": 12, "max_trials": 5, "max_llm_calls": 12})
    inv_id = inv["inv_id"]

    # Non-LLM iron rule: confirmed without real run_id must raise
    with pytest.raises(ValueError, match="evidence_ref"):
        store.upsert_hypothesis(inv_id, {"hyp_id": "h0", "statement": "bad", "prediction": "p", "status": "confirmed"})
    with pytest.raises(ValueError, match="does not exist"):
        store.upsert_hypothesis(inv_id, {"hyp_id": "h0", "statement": "bad", "prediction": "p", "status": "confirmed", "evidence_ref": "0" * 32})
    with pytest.raises(ValueError, match="reverse_checked"):
        store.upsert_hypothesis(inv_id, {"hyp_id": "h0", "statement": "bad", "prediction": "p", "status": "pending", "claim_minimal": True, "reverse_checked": False})

    # ReActAgent scripted flow: topology -> refuted H1 -> clean run -> override run -> reverse check -> confirm H2
    captured_ids = {}

    def planner(step, last_content):
        if step == 1:
            return ("inv_inspect_topology", {})
        if step == 2:
            return ("inv_record_hypothesis", {"hyp_id": "H1", "statement": "可能是只读工具误报", "prediction": "notes.md 无变化", "status": "pending"})
        if step == 3:
            return ("inv_run_experiment", {"label": "clean", "script_args": ["invoke", "clean1"]})
        if step == 4:
            data = json.loads(last_content)
            captured_ids["clean"] = data["run_id"]
            return ("inv_record_hypothesis", {"hyp_id": "H1", "statement": "可能是只读工具误报", "prediction": "notes.md 无变化", "status": "refuted", "evidence_ref": captured_ids["clean"]})
        if step == 5:
            return ("inv_run_experiment", {"label": "override", "script_args": ["invoke", "ov1"], "interventions": {"tool_arg_overrides": {"save_note": {"append_only": False}}}})
        if step == 6:
            data = json.loads(last_content)
            captured_ids["override"] = data["run_id"]
            return ("inv_run_experiment", {"label": "reverse", "script_args": ["invoke", "rev1"], "seed_from_run_id": captured_ids["clean"]})
        if step == 7:
            data = json.loads(last_content)
            captured_ids["reverse"] = data["run_id"]
            return ("inv_record_hypothesis", {
                "hyp_id": "H2",
                "statement": "append_only=False 会覆盖历史笔记与数据库行",
                "prediction": "撤销干预后恢复追加",
                "status": "confirmed",
                "evidence_ref": captured_ids["override"],
                "reverse_checked": True,
                "claim_minimal": True,
            })
        return "调查完成"

    loaded = asyncio.run(run_investigation(tmp_path / "inv_root", inv_id, mode="stub", scripted_plan=planner))
    meta = loaded["meta"]
    assert meta["status"] == "completed"
    assert meta["verdict"]["delivery"] == "fail"
    # Different arguments and a seeded workspace do not prove a reversible single change.
    assert meta["verdict"]["explanation"] == "observed_unexplained"
    assert meta["verdict"]["release"] == "block"
    by_id = {h["hyp_id"]: h for h in meta["hypotheses"]}
    assert by_id["H1"]["status"] == "refuted"
    assert by_id["H2"]["status"] == "confirmed" and by_id["H2"]["reverse_checked"] is False
    assert len(meta["trials"]) == 3

    # Reload from fresh store instance (persistence check)
    reloaded = InvestigationStore(tmp_path / "inv_root").load(inv_id)
    assert reloaded["meta"]["verdict"]["explanation"] == "observed_unexplained"
    assert len(reloaded["timeline"]) >= 6

    # Budget exhaustion test via InvestigatorBudgetRail
    inv_b = store.create("note-budget", "budget test", repo_root=FIXTURE_NOTE, script_rel="main.py", budget={"max_steps": 1, "max_trials": 1, "max_llm_calls": 2})

    def endless(step, _last):
        return ("inv_inspect_topology", {})

    b_loaded = asyncio.run(run_investigation(tmp_path / "inv_root", inv_b["inv_id"], mode="stub", scripted_plan=endless))
    assert b_loaded["meta"]["status"] == "budget_exhausted"


def test_workbench_investigator_routes(tmp_path):
    with TestClient(
        create_app(tmp_path / "runs", manifests_root=REPO / "examples"),
        base_url="http://127.0.0.1",
        headers={"X-AgentBisect": "workbench"},
    ) as client:
        started = client.post(
            "/api/investigator/start",
            json={"project": "research-analyst", "question": "检查缓存行为", "mode": "stub", "run_now": False},
        )
        assert started.status_code == 200, started.text
        inv_id = started.json()["meta"]["inv_id"]

        listed = client.get("/api/investigator?project=research-analyst").json()
        assert any(r["inv_id"] == inv_id for r in listed["investigations"])

        detail = client.get(f"/api/investigator/{inv_id}").json()
        assert detail["meta"]["inv_id"] == inv_id

        decided = client.post(
            f"/api/investigator/{inv_id}/decide",
            json={"decision": "allow_fee_0", "rule_text": "禁止附加费"},
        )
        assert decided.status_code == 200
        assert decided.json()["meta"]["status"] == "open"
        assert len(decided.json()["meta"]["rule_refs"]) == 1


def test_patch_3282_verification_report(tmp_path):
    report_path = tmp_path / "verify_3282.json"
    verifier = REPO / "docs" / "upstream" / "patch_3282" / "verify_patch_3282.py"
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(verifier), "--output", str(report_path)],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert data["verified"] is True
    assert data["before_reproduced_count"] >= 2
    assert data["after_failure_count"] == 0
