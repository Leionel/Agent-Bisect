"""Tests for 12.20 (V5.1 Day 2): SQLite diff, Web L1 intake, L2 trace/CLI, Universal MCP Batch 1, flight-recorder plugin."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from starlette.testclient import TestClient

from agentbisect.runs import RunStore, diff_sqlite, snapshot_sqlite, snapshot_tree
from agentbisect.trace import trace_script
from agentbisect.workbench import create_app

REPO = Path(__file__).resolve().parents[1]
FIXTURE_NOTE = Path(__file__).resolve().parent / "fixtures" / "dev_note_agent"
PLUGIN_DIR = REPO / "plugins" / "flight-recorder"


def _init_note_db(path: Path) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        con.execute("INSERT INTO notes VALUES (1, 'alpha')")
        con.execute("INSERT INTO notes VALUES (2, 'beta')")
        con.commit()
    finally:
        con.close()


def test_zero_domain_hardcoding_day2_modules():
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
        REPO / "src" / "agentbisect" / "trace.py",
        REPO / "src" / "agentbisect" / "inject" / "sitecustomize.py",
        REPO / "src" / "agentbisect" / "connector.py",
        PLUGIN_DIR / "rails" / "flight_recorder_rail.py",
    ]
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{path.name} must stay domain-agnostic (found {token!r})"


def test_sqlite_snapshot_and_diff(tmp_path):
    db = tmp_path / "library.db"
    _init_note_db(db)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE static_tbl (k TEXT)")
    con.execute("INSERT INTO static_tbl VALUES ('keep')")
    con.commit()
    con.close()

    before = snapshot_sqlite(db)
    con = sqlite3.connect(db)
    con.execute("DELETE FROM notes WHERE id = 1")
    con.execute("UPDATE notes SET body = 'beta-edited' WHERE id = 2")
    con.execute("INSERT INTO notes VALUES (3, 'gamma')")
    con.commit()
    con.close()
    after = snapshot_sqlite(db)

    diff = diff_sqlite(before, after)
    assert diff["changed"] is True
    assert diff["tables"]["static_tbl"]["changed"] is False
    notes = diff["tables"]["notes"]
    assert notes["changed"] is True
    assert notes["row_count_before"] == 2
    assert notes["row_count_after"] == 2
    assert '[1,"alpha"]' in notes["removed_rows"]
    assert '[2,"beta"]' in notes["removed_rows"]
    assert '[2,"beta-edited"]' in notes["added_rows"]
    assert '[3,"gamma"]' in notes["added_rows"]


def test_web_intake_route(tmp_path):
    with TestClient(
        create_app(tmp_path / "runs", manifests_root=REPO / "examples"),
        base_url="http://127.0.0.1",
        headers={"X-AgentBisect": "workbench"},
    ) as client:
        assert client.get("/tracking.js").is_success
        # Register dev fixture as a tracked local source
        added = client.post(
            "/api/tracking",
            json={"action": "add", "project": "new", "title": "Note Fixture", "kind": "local", "target": str(FIXTURE_NOTE), "ref": ""},
        )
        assert added.status_code == 200, added.text
        uid = added.json()["id"]

        res = client.post("/api/intake", json={"id": uid})
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["source_id"] == uid
        assert body["profile"]["classification"] == "openjiuwen_react"
        assert "save_note:" in body["draft_yaml"]

        # Reject unknown source id
        assert client.post("/api/intake", json={"id": "nonexistent"}).status_code == 400
        # Reject arbitrary raw path payload
        assert client.post("/api/intake", json={"path": str(FIXTURE_NOTE)}).status_code == 400


def test_l2_trace_script_and_cli_scan(tmp_path):
    # CLI scan (pure stdlib, fast)
    proc = subprocess.run(
        [sys.executable, "-m", "agentbisect", "scan", str(FIXTURE_NOTE), "--draft-yaml"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "schema: 1" in proc.stdout and "save_note:" in proc.stdout

    before_fixture = snapshot_tree(FIXTURE_NOTE)

    # Normal trace (invoke)
    res_plain = trace_script(
        FIXTURE_NOTE,
        "main.py",
        output_dir=tmp_path / "out_plain",
        script_args=("invoke", "t1"),
        offline=True,
        timeout=90,
    )
    assert res_plain["returncode"] == 0, res_plain["stderr"]
    assert len(res_plain["run_ids"]) == 1
    assert res_plain["runs"][0]["error_count"] == 0
    assert "notes.md" in res_plain["file_diff"]["modified"]
    assert "library.db" in res_plain["sqlite_diff"]

    # Trace with override intervention (append_only=False)
    res_ov = trace_script(
        FIXTURE_NOTE,
        "main.py",
        output_dir=tmp_path / "out_ov",
        script_args=("invoke", "t2"),
        interventions={"tool_arg_overrides": {"save_note": {"append_only": False}}},
        offline=True,
        timeout=90,
    )
    assert res_ov["returncode"] == 0, res_ov["stderr"]
    assert len(res_ov["run_ids"]) == 1
    assert res_ov["runs"][0]["error_count"] == 0
    assert res_ov["runs"][0]["interventions_applied"]
    ov_notes = (Path(res_ov["workspace"]) / "notes.md").read_text(encoding="utf-8")
    assert "existing line 1" not in ov_notes and "new finding 42" in ov_notes

    # Original fixture must remain untouched
    assert snapshot_tree(FIXTURE_NOTE) == before_fixture


def test_universal_mcp_batch1_stdio(tmp_path):
    ws = tmp_path / "research_notes"
    ws.mkdir()
    (ws / "notes.md").write_text("line1\nline2\n", encoding="utf-8")
    _init_note_db(ws / "library.db")

    out_dir = tmp_path / "mcp_out"

    async def check():
        server = StdioServerParameters(
            env={"PYTHONDONTWRITEBYTECODE": "1"},
            command=sys.executable,
            args=["-I", "-B", "-m", "agentbisect.connector", "--output", str(out_dir), "--allow-root", str(ws)],
        )
        async with stdio_client(server) as streams:
            async with ClientSession(*streams) as client:
                await client.initialize()
                tools = await client.list_tools()
                assert {"scan_agent_repo", "snapshot_workspace", "diff_snapshots"}.issubset(
                    {t.name for t in tools.tools}
                )

                # Reject outside root and traversal
                assert (await client.call_tool("snapshot_workspace", {"path": str(tmp_path)})).isError
                assert (await client.call_tool("snapshot_workspace", {"path": str(ws / "..")})).isError

                # Scan dev fixture outside allow-root must fail
                assert (await client.call_tool("scan_agent_repo", {"repo_path": str(FIXTURE_NOTE)})).isError
                # Scan ws succeeds
                scan_res = await client.call_tool("scan_agent_repo", {"repo_path": str(ws)})
                assert not scan_res.isError
                scan_json = json.loads(scan_res.content[0].text)
                assert "profile" in scan_json and "draft_yaml" in scan_json

                # Snapshot -> mutate file + delete 1 sqlite row -> snapshot -> diff
                s1 = json.loads((await client.call_tool("snapshot_workspace", {"path": str(ws), "label": "before"})).content[0].text)
                (ws / "notes.md").write_text("line1\nline2\nline3\n", encoding="utf-8")
                con = sqlite3.connect(ws / "library.db")
                con.execute("DELETE FROM notes WHERE id = 1")
                con.commit()
                con.close()
                s2 = json.loads((await client.call_tool("snapshot_workspace", {"path": str(ws), "label": "after"})).content[0].text)
                diff = json.loads(
                    (await client.call_tool("diff_snapshots", {"before_id": s1["snapshot_id"], "after_id": s2["snapshot_id"]})).content[0].text
                )
                assert "notes.md" in diff["files"]["modified"]
                assert diff["sqlite"]["library.db"]["tables"]["notes"]["row_count_before"] == 2
                assert diff["sqlite"]["library.db"]["tables"]["notes"]["row_count_after"] == 1
                assert '[1,"alpha"]' in diff["sqlite"]["library.db"]["tables"]["notes"]["removed_rows"]

    asyncio.run(check())


def test_flight_recorder_plugin_manifest_and_rail(tmp_path, monkeypatch):
    manifest_path = PLUGIN_DIR / "manifest.json"
    raw = manifest_path.read_text(encoding="utf-8")
    assert "[TODO" not in raw and "{{" not in raw
    manifest = json.loads(raw)
    assert manifest["package_type"] == "plugin"
    assert manifest["id"] == "flight-recorder"
    assert manifest["rails"] and (PLUGIN_DIR / manifest["rails"][0]["file"]).is_file()
    assert manifest["skills"] and (PLUGIN_DIR / manifest["skills"][0]["dir"] / "SKILL.md").is_file()

    # Load FlightRecorderRail dynamically
    rail_file = PLUGIN_DIR / "rails" / "flight_recorder_rail.py"
    spec = importlib.util.spec_from_file_location("flight_recorder_rail", rail_file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    FlightRecorderRail = mod.FlightRecorderRail

    # Load dev fixture module
    fspec = importlib.util.spec_from_file_location("dev_note_main", FIXTURE_NOTE / "main.py")
    fmod = importlib.util.module_from_spec(fspec)
    fspec.loader.exec_module(fmod)

    from openjiuwen.core.single_agent import create_agent_session

    async def run_case(ws: Path, enabled: bool):
        ws.mkdir(parents=True, exist_ok=True)
        (ws / "notes.md").write_text("seed", encoding="utf-8")
        monkeypatch.chdir(ws)
        monkeypatch.setenv("FLIGHT_RECORDER", "1" if enabled else "0")
        store_dir = tmp_path / ("store_on" if enabled else "store_off")
        agent = fmod.make_agent("fr-test-" + ("on" if enabled else "off"))
        rail = FlightRecorderRail(store_dir=store_dir, project="fr-test", workspace=ws)
        await agent.register_rail(rail)
        await agent.invoke({"query": "save"}, session=create_agent_session(session_id="fr-" + ("on" if enabled else "off")))
        return (ws / "notes.md").read_text(encoding="utf-8"), store_dir, rail

    on_md, on_dir, on_rail = asyncio.run(run_case(tmp_path / "ws_on", True))
    off_md, off_dir, off_rail = asyncio.run(run_case(tmp_path / "ws_off", False))

    assert on_md == off_md
    assert on_rail.last_run_id is not None
    assert off_rail.last_run_id is None
    assert not off_dir.exists()
    runs = RunStore(on_dir).list_runs(project="fr-test")
    assert len(runs) == 1 and runs[0]["error_count"] == 0


def test_plugin_same_runtime_chain(tmp_path, monkeypatch):
    from openjiuwen.harness.rails.evolution.evolution_interrupt_rail import EvolutionInterruptRail
    from openjiuwen.core.single_agent import create_agent_session

    def load(path):
        spec = importlib.util.spec_from_file_location(path.stem, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    monkeypatch.setenv("FLIGHT_RECORDER_DIR", str(tmp_path / "runs"))
    for key in ("FLIGHT_RECORDER_WORKSPACE", "EVOLUTION_GATE_WORKSPACE"):
        monkeypatch.setenv(key, str(ws))
    manifest = json.loads((PLUGIN_DIR / "manifest.json").read_text(encoding="utf-8"))
    rails_by_name = {
        row["class"]: getattr(load(PLUGIN_DIR / row["file"]), row["class"])()
        for row in manifest["rails"]
    }
    recorder = rails_by_name["FlightRecorderRail"]
    gate = rails_by_name["FlightEvolutionGateRail"]
    memory_guard = rails_by_name["DreamingMemoryGuardRail"]
    official = EvolutionInterruptRail()
    assert (memory_guard.priority, gate.priority, official.priority) == (87, 88, 89)
    calls = []

    def observe(rail):
        original = type(rail).before_tool_call

        async def wrapped(self, ctx):
            calls.append(type(self).__name__)
            return await original(self, ctx)
        monkeypatch.setattr(type(rail), "before_tool_call", wrapped)

    async def invoke():
        agent = load(FIXTURE_NOTE / "main.py").make_agent("chain-review")
        for rail in (official, gate, memory_guard, recorder):
            observe(rail)
            await agent.register_rail(rail)
        await agent.invoke({"query": "save"}, session=create_agent_session(session_id="chain-review"))

    asyncio.run(invoke())
    assert calls.index(type(official).__name__) < calls.index(type(gate).__name__)
    assert type(memory_guard).__name__ in calls
    assert type(recorder).__name__ in calls and recorder.last_run_id
    assert "new finding 42" in (ws / "notes.md").read_text(encoding="utf8")
