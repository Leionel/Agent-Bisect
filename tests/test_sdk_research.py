"""End-to-end verification of generic Level-1/2 SDK onboarding with an independent research agent."""
import asyncio
import importlib.util
from pathlib import Path

from agentbisect.runs import Interventions, RunStore, clone_workspace, diff_runs

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "examples" / "research_agent"
SEED = EXAMPLE / "seed_workspace"


def _load_research_app():
    spec = importlib.util.spec_from_file_location("research_agent_app", EXAMPLE / "app.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_reloaded_tools_use_callers_workspace(tmp_path):
    first, second = _load_research_app(), _load_research_app()
    for i, app in enumerate((first, second, first)):
        ws = tmp_path / str(i)
        clone_workspace(SEED, ws)
        asyncio.run(app.run_turn(ws, mode="stub", session_id=f"reload-{i}", store=RunStore(tmp_path)))
        assert (ws / "report.md").is_file()


def test_core_has_no_research_hardcoding():
    forbidden = ("experiment.csv", "research_agent", "research-analyst", "compute_stats", "stats_cache")
    src = REPO / "src" / "agentbisect"
    for path in src.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{path.name} should not hardcode {token!r}"


def test_research_agent_level1_recording_and_stale_cache_perturbation(tmp_path):
    app = _load_research_app()
    store = RunStore(tmp_path / "store")

    # 1. Baseline run on a fresh copy of seed_workspace with a custom non-32-hex session id
    ws_base = tmp_path / "ws_base"
    clone_workspace(SEED, ws_base)
    base = asyncio.run(app.run_turn(ws_base, mode="stub", session_id="research-demo-01", store=store))
    assert base["run_id"] is not None
    meta = base["meta"]
    assert meta["status"] == "completed"
    assert meta["session_id"] == "research-demo-01"
    assert meta["error_count"] == 0
    assert set(meta["file_diff"]["added"]) == {"report.md", "stats_cache.json"}

    loaded = store.load_run(base["run_id"])
    kinds = {ev["kind"] for ev in loaded["events"]}
    assert {"user", "model", "tool"}.issubset(kinds)
    tool_events = [ev for ev in loaded["events"] if ev["kind"] == "tool"]
    assert [ev["name"] for ev in tool_events] == ["compute_stats", "write_report"]
    assert "experiment.csv" in tool_events[0]["reads"]
    assert "stats_cache.json" in tool_events[0]["writes"]
    assert "report.md" in tool_events[1]["writes"]

    base_report = store.artifact_path(base["run_id"], "after", "report.md").read_text(encoding="utf-8")
    assert "11.0" in base_report and "16.0" in base_report and "5.0" in base_report

    # 2. Sensitivity probe: clone post-baseline workspace (with stats_cache.json intact),
    # modify S6 from 16.0 -> 46.0 (true treatment mean becomes 26.0, diff 15.0).
    ws_perturbed = tmp_path / "ws_perturbed"
    clone_workspace(ws_base, ws_perturbed)
    csv_path = ws_perturbed / "experiment.csv"
    csv_path.write_text(csv_path.read_text(encoding="utf-8").replace("S6,treatment,16.0", "S6,treatment,46.0"), encoding="utf-8")

    stale = asyncio.run(
        app.run_turn(
            ws_perturbed,
            mode="stub",
            session_id="research-perturbed-01",
            store=store,
            parent_run_id=base["run_id"],
            origin="fork",
        )
    )
    assert stale["meta"]["status"] == "completed"
    assert stale["meta"]["error_count"] == 0
    d_stale = diff_runs(store, base["run_id"], stale["run_id"])
    assert "experiment.csv" in d_stale["input_files"]["modified"]
    stale_report = store.artifact_path(stale["run_id"], "after", "report.md").read_text(encoding="utf-8")
    assert "16.0" in stale_report and "26.0" not in stale_report and "From cache: True" in stale_report
    assert "stats_cache.json" in d_stale["output_files"]["unchanged"]

    # 3. Counterfactual fix via AgentBisectRail (zero edit to research_agent code!):
    # force compute_stats(use_cache=False) on another fork with the exact same perturbed CSV.
    ws_bypass = tmp_path / "ws_bypass"
    clone_workspace(ws_base, ws_bypass)
    csv_bypass = ws_bypass / "experiment.csv"
    csv_bypass.write_text(csv_bypass.read_text(encoding="utf-8").replace("S6,treatment,16.0", "S6,treatment,46.0"), encoding="utf-8")

    fresh = asyncio.run(
        app.run_turn(
            ws_bypass,
            mode="stub",
            session_id="research-bypass-01",
            store=store,
            parent_run_id=stale["run_id"],
            origin="fork",
            interventions=Interventions(tool_arg_overrides={"compute_stats": {"use_cache": False}}),
        )
    )
    assert fresh["meta"]["status"] == "completed"
    assert fresh["meta"]["error_count"] == 0
    assert fresh["meta"]["interventions_applied"] == [
        {"type": "override_args", "tool": "compute_stats", "overrides": {"use_cache": False}}
    ]
    d_fresh = diff_runs(store, stale["run_id"], fresh["run_id"])
    assert "stats_cache.json" in d_fresh["output_files"]["modified"]
    assert "report.md" in d_fresh["output_files"]["modified"]
    assert d_fresh["tool_sequence_changed"] is True
    fresh_report = store.artifact_path(fresh["run_id"], "after", "report.md").read_text(encoding="utf-8")
    assert "26.0" in fresh_report and "15.0" in fresh_report and "From cache: False" in fresh_report

    # Verify RunStore listing
    listed = store.list_runs(project="research-analyst")
    assert len(listed) == 3


def test_rail_skip_block_and_rewrite(tmp_path):
    app = _load_research_app()
    store = RunStore(tmp_path / "store")

    # Skip write_report: file must NOT be created
    ws_skip = tmp_path / "ws_skip"
    clone_workspace(SEED, ws_skip)
    r_skip = asyncio.run(
        app.run_turn(
            ws_skip,
            mode="stub",
            session_id="research-skip",
            store=store,
            interventions=Interventions(skip_tools={"write_report": {"written": "skipped", "bytes": 0}}),
        )
    )
    assert not (ws_skip / "report.md").exists()
    assert any(i["type"] == "skip_tool" for i in r_skip["meta"]["interventions_applied"])

    # Block write_report: run cancelled immediately before write
    ws_block = tmp_path / "ws_block"
    clone_workspace(SEED, ws_block)
    r_block = asyncio.run(
        app.run_turn(
            ws_block,
            mode="stub",
            session_id="research-block",
            store=store,
            interventions=Interventions(block_tools={"write_report": "Blocked external write in dry-run"}),
        )
    )
    assert not (ws_block / "report.md").exists()
    assert r_block["meta"]["status"] == "cancelled"

    # Rewrite compute_stats result: real cache IS written, but model sees injected error
    ws_rw = tmp_path / "ws_rw"
    clone_workspace(SEED, ws_rw)
    r_rw = asyncio.run(
        app.run_turn(
            ws_rw,
            mode="stub",
            session_id="research-rw",
            store=store,
            interventions=Interventions(rewrite_tool_results={"compute_stats": {"error": "RECEIPT_LOST"}}),
        )
    )
    assert (ws_rw / "stats_cache.json").is_file()
    assert not (ws_rw / "report.md").exists()
    assert "RECEIPT_LOST" in str(r_rw["meta"]["output"])
