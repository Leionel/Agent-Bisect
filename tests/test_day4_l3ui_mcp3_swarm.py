"""Day 4 (12.22) tests: MCP batch 3 (7 tools), SwarmSkill, L3 pivot, extra_rails RFC, zero hardcoding."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from agentbisect.investigator import InvestigationStore
from agentbisect.trace import trace_script

REPO = Path(__file__).resolve().parents[1]
FIXTURE_NOTE = REPO / "tests" / "fixtures" / "dev_note_agent"
SWARM_SKILL = REPO / "src" / "agentbisect" / "skills" / "counterfactual-bug-hunt" / "SKILL.md"
EXTRA_RAILS_VERIFY = REPO / "docs" / "upstream" / "rfc_extra_rails" / "verify_extra_rails.py"

EXPECTED_UNIVERSAL_TOOLS = {
    "scan_agent_repo",
    "snapshot_workspace",
    "diff_snapshots",
    "compare_runs",
    "inspect_container_artifact",
    "run_isolated_trial",
    "export_repro_test",
    "verify_patch_candidate",
    "run_ci_gate_check",
    "audit_mcp_server_manifest",
    "verify_memory_forgetting",
    "attribute_failure_causes",
}


def test_zero_domain_hardcoding_day4_assets():
    forbidden = (
        "experiment.csv",
        "research_agent",
        "compute_stats",
        "stats_cache",
        "fares.csv",
        "trip-helper",
        "tariff.json",
        "replay_ticket",
        "inspect_receipts",
    )
    for path in (
        SWARM_SKILL,
        REPO / "src" / "agentbisect" / "web" / "investigator_panel.js",
    ):
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{path.name} must stay domain-agnostic (found {token!r})"


def test_swarmskill_frontmatter_and_clauses():
    text = SWARM_SKILL.read_text(encoding="utf-8")
    assert "name: counterfactual-bug-hunt" in text
    assert "kind: swarm-skill" in text
    assert "teammate_mode: plan_mode" in text
    assert "fallback_mode: sequential_single_agent" in text
    for role in ("investigator", "skeptic", "verifier"):
        assert role in text
    for status in ("pending", "confirmed", "refuted", "missing_fact", "needs_rule", "missing_tool"):
        assert status in text
    assert "30%" in text
    assert "run_id" in text


def test_universal_mcp_batch3_all_seven_tools(tmp_path: Path):
    repo_copy = tmp_path / "mini_repo"
    repo_copy.mkdir()
    script = repo_copy / "app.py"
    script.write_text(
        'import json, pathlib, sys\n'
        'cfg = json.loads(pathlib.Path("config.json").read_text(encoding="utf-8"))\n'
        'val = cfg["mode"]\n'
        'pathlib.Path("out.txt").write_text(f"mode={val}\\n", encoding="utf-8")\n'
        'print(f"DONE:{val}")\n',
        encoding="utf-8",
    )
    (repo_copy / "config.json").write_text('{"mode": "base"}', encoding="utf-8")
    orig_config = (repo_copy / "config.json").read_text(encoding="utf-8")

    async def check_mcp():
        server = StdioServerParameters(
            env={"PYTHONDONTWRITEBYTECODE": "1"},
            command=sys.executable,
            args=[
                "-I", "-B", "-m", "agentbisect.connector",
                "--output", str(tmp_path / "mcp_out"),
                "--allow-root", str(tmp_path),
            ],
        )
        async with stdio_client(server) as streams:
            async with ClientSession(*streams) as client:
                await client.initialize()
                tools = await client.list_tools()
                names = {t.name for t in tools.tools}
                assert names == EXPECTED_UNIVERSAL_TOOLS

                # 1. Default confirm=false returns plan_only without executing
                plan_res = await client.call_tool(
                    "run_isolated_trial",
                    {
                        "repo_path": str(repo_copy),
                        "script_rel": "app.py",
                        "file_overrides": {"config.json": '{"mode": "override"}'},
                    },
                )
                assert not plan_res.isError
                plan = json.loads(plan_res.content[0].text)
                assert plan["status"] == "plan_only"
                assert plan["confirmed"] is False
                assert not (repo_copy / "out.txt").exists()

                # 2. Path traversal rejected
                bad_res = await client.call_tool(
                    "run_isolated_trial",
                    {
                        "repo_path": str(repo_copy),
                        "script_rel": "../escape.py",
                        "confirm": True,
                    },
                )
                assert bad_res.isError

                # 3. confirm=true executes inside temp copy without touching original repo
                run_res = await client.call_tool(
                    "run_isolated_trial",
                    {
                        "repo_path": str(repo_copy),
                        "script_rel": "app.py",
                        "confirm": True,
                        "file_overrides": {"config.json": '{"mode": "override"}'},
                        "offline": True,
                    },
                )
                assert not run_res.isError
                executed = json.loads(run_res.content[0].text)
                assert executed["status"] == "executed"
                assert executed["returncode"] == 0
                assert "DONE:override" in executed["stdout"]
                assert executed["record_kind"] == "process"
                baseline = await client.call_tool("run_isolated_trial", {
                    "repo_path": str(repo_copy), "script_rel": "app.py", "confirm": True,
                })
                original = json.loads(baseline.content[0].text)
                delta = await client.call_tool("compare_runs", {
                    "left_run_id": original["run_id"], "right_run_id": executed["run_id"],
                })
                assert not delta.isError
                assert json.loads(delta.content[0].text)["output_changed"] is True
                assert (repo_copy / "config.json").read_text(encoding="utf-8") == orig_config
                assert not (repo_copy / "out.txt").exists()

                # 4. export_repro_test generates zero-agentbisect standalone pytest and passes in empty cwd
                exp_res = await client.call_tool(
                    "export_repro_test",
                    {
                        "name": "mode_override_check",
                        "repo_path": str(repo_copy),
                        "script_rel": "app.py",
                        "file_overrides": {"config.json": '{"mode": "repro"}'},
                        "assertions": [
                            {"kind": "returncode", "equals": 0},
                            {"kind": "stdout_contains", "text": "DONE:repro"},
                            {"kind": "file_contains", "path": "out.txt", "text": "mode=repro"},
                            {"kind": "file_changed", "path": "out.txt", "equals": True},
                        ],
                        "run_self_check": True,
                        "confirm": True,
                    },
                )
                assert not exp_res.isError
                exported = json.loads(exp_res.content[0].text)
                assert exported["zero_agentbisect_import"] is True
                test_file = Path(exported["test_file"])
                assert test_file.is_file()
                src = test_file.read_text(encoding="utf-8")
                assert "import agentbisect" not in src
                assert "from agentbisect" not in src
                assert exported["self_check"]["ran"] is True
                assert exported["self_check"]["passed"] is True, exported["self_check"]["output"]

    asyncio.run(check_mcp())


def test_l3_prediction_refuted_pivot_persistence(tmp_path: Path):
    store = InvestigationStore(tmp_path)
    inv = store.create("pivot-proj", "Verify overwrite trigger", repo_root=FIXTURE_NOTE, script_rel="main.py")
    inv_id = inv["inv_id"]
    t1 = trace_script(FIXTURE_NOTE, "main.py", output_dir=tmp_path, project="pivot-proj", script_args=("invoke", "m1"), offline=True)
    t2 = trace_script(
        FIXTURE_NOTE,
        "main.py",
        project="pivot-proj",
        output_dir=tmp_path,
        script_args=("invoke", "m1"),
        interventions={"tool_arg_overrides": {"save_note": {"append_only": False}}},
        offline=True,
    )
    rid1, rid2 = t1["run_ids"][0], t2["run_ids"][0]
    store.record_trial(inv_id, {"label": "wording", "run_id": rid1})
    store.record_trial(inv_id, {"label": "override", "run_id": rid2})
    store.upsert_hypothesis(inv_id, {
        "hyp_id": "H1",
        "statement": "Wording alone changes mode.",
        "prediction": "append_only flips to False.",
        "status": "refuted",
        "evidence_ref": rid1,
    })
    store.append_event(inv_id, "pivot", "investigator", {"from": "H1", "to": "H2"})
    store.upsert_hypothesis(inv_id, {
        "hyp_id": "H2",
        "statement": "append_only flag controls mode.",
        "prediction": "Override flips mode; withdrawing restores default.",
        "status": "confirmed",
        "evidence_ref": rid2,
        "reverse_checked": True,
        "claim_minimal": True,
    })
    reloaded = InvestigationStore(tmp_path).load(inv_id)
    hmap = {h["hyp_id"]: h for h in reloaded["meta"]["hypotheses"]}
    assert hmap["H1"]["status"] == "refuted"
    assert hmap["H2"]["status"] == "confirmed"
    assert hmap["H2"]["reverse_checked"] is False  # no withdrawal trial recorded
    assert any(e["kind"] == "pivot" for e in reloaded["timeline"])


def test_extra_rails_rfc_verify_script(tmp_path: Path):
    out_json = tmp_path / "verify_extra_rails.json"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO / "src")
    proc = subprocess.run(
        [sys.executable, str(EXTRA_RAILS_VERIFY)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    summary = json.loads(proc.stdout.strip().splitlines()[-1])
    assert summary["verified"] is True
    assert summary["checks"]["unset_noop"] is True
    assert summary["checks"]["comma_load_and_dedup"] is True
    assert summary["checks"]["invalid_warning_degrade"] is True
    assert summary["checks"]["existing_rl_env_compatible"] is True
