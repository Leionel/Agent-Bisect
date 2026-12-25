"""Tests for 9-tool universal MCP closed loop, missing_imports preflight, budget_exhausted verdict, and new community skills."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from agentbisect.intake import scan_repo
from agentbisect.investigator import InvestigationStore, run_investigation

REPO = Path(__file__).resolve().parents[1]

EXPECTED_9_TOOLS = {
    "scan_agent_repo",
    "snapshot_workspace",
    "diff_snapshots",
    "compare_runs",
    "inspect_container_artifact",
    "run_isolated_trial",
    "export_repro_test",
    "verify_patch_candidate",
    "run_ci_gate_check",
}


def test_scan_repo_reports_missing_third_party_imports(tmp_path: Path) -> None:
    repo = tmp_path / "dep_check_repo"
    pkg = repo / "src" / "local_pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    (pkg / "app.py").write_text(
        "import json\nimport local_pkg.helper\nimport nonexistent_pkg_xyz_98765\n",
        encoding="utf-8",
    )

    profile = scan_repo(repo)
    assert profile["missing_imports"] == ["nonexistent_pkg_xyz_98765"]
    assert any("nonexistent_pkg_xyz_98765" in r for r in profile["capabilities"]["missing_requirements"])


def test_investigator_budget_exhausted_still_records_verdict_and_draft_export(tmp_path: Path) -> None:
    repo = tmp_path / "mini_repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('BUG_HIT')\n", encoding="utf-8")

    store = InvestigationStore(tmp_path / "inv_store")
    created = store.create(
        "mini-budget",
        "Verify budget exhaustion deterministic verdict",
        repo_root=str(repo),
        script_rel="app.py",
        budget={"max_llm_calls": 2, "max_steps": 10, "max_trials": 5},
    )
    inv_id = created["inv_id"]
    state = {"step": 0, "run_id": None}

    def planner(_step, messages):
        state["step"] += 1
        if state["step"] == 1:
            return ("inv_run_experiment", {"label": "baseline"})
        if state["step"] == 2:
            cur_trials = store.load(inv_id)["meta"].get("trials") or []
            state["run_id"] = cur_trials[-1]["run_id"]
            return (
                "inv_record_hypothesis",
                {
                    "hyp_id": "H1",
                    "statement": "app prints BUG_HIT",
                    "prediction": "baseline prints BUG_HIT",
                    "status": "confirmed",
                    "evidence_ref": state["run_id"],
                    "reverse_checked": True,
                },
            )
        return "Done"

    loaded = asyncio.run(run_investigation(store.root, inv_id, mode="stub", scripted_plan=planner))
    meta = loaded["meta"]
    assert meta["status"] == "budget_exhausted"
    assert meta["verdict"] is not None
    assert "budget_exhausted" in (meta["verdict"].get("reasons") or [])
    assert meta["verdict"]["delivery"] == "fail"
    assert len(meta.get("exports") or []) == 1


def test_universal_mcp_9_tools_probe_verify_patch_and_ci_gate(tmp_path: Path) -> None:
    repo = tmp_path / "src_lib_repo"
    pkg = repo / "src" / "calc_lib"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "core.py").write_text(
        "def add_safe(a: int, b: int) -> int:\n    return a - b  # bug\n",
        encoding="utf-8",
    )
    orig_core = (pkg / "core.py").read_text(encoding="utf-8")

    probe_code = (
        "from calc_lib.core import add_safe\n"
        "res = add_safe(7, 3)\n"
        "print(f'SUM={res}')\n"
    )
    patched_core = "def add_safe(a: int, b: int) -> int:\n    return a + b\n"
    assertions = [
        {"kind": "returncode", "equals": 0},
        {"kind": "stdout_contains", "text": "SUM=10"},
    ]

    async def _run() -> None:
        server = StdioServerParameters(
            env={"PYTHONDONTWRITEBYTECODE": "1"},
            command=sys.executable,
            args=[
                "-I", "-B", "-m", "agentbisect.connector",
                "--universal",
                "--output", str(tmp_path / "mcp_out"),
                "--allow-root", str(tmp_path),
            ],
        )
        async with stdio_client(server) as streams:
            async with ClientSession(*streams) as client:
                await client.initialize()
                tools = await client.list_tools()
                assert EXPECTED_9_TOOLS.issubset({t.name for t in tools.tools})

                # 1. run_isolated_trial with probe_code (no script_rel required)
                trial_res = await client.call_tool(
                    "run_isolated_trial",
                    {
                        "repo_path": str(repo),
                        "probe_code": probe_code,
                        "confirm": True,
                    },
                )
                assert not trial_res.isError
                trial_data = json.loads(trial_res.content[0].text)
                assert trial_data["status"] == "executed"
                assert trial_data["script_rel"] == "_ab_probe.py"
                assert trial_data["run_id"]
                assert "SUM=4" in trial_data["stdout"]

                # 2. verify_patch_candidate default confirm=false -> plan_only
                plan_res = await client.call_tool(
                    "verify_patch_candidate",
                    {
                        "repo_path": str(repo),
                        "probe_code": probe_code,
                        "patch_overrides": {"src/calc_lib/core.py": patched_core},
                        "assertions": assertions,
                    },
                )
                assert not plan_res.isError
                assert json.loads(plan_res.content[0].text)["status"] == "plan_only"

                # 3. verify_patch_candidate confirm=true -> fix_verified, original repo untouched
                verify_res = await client.call_tool(
                    "verify_patch_candidate",
                    {
                        "repo_path": str(repo),
                        "probe_code": probe_code,
                        "patch_overrides": {"src/calc_lib/core.py": patched_core},
                        "assertions": assertions,
                        "confirm": True,
                    },
                )
                assert not verify_res.isError
                vdata = json.loads(verify_res.content[0].text)
                assert vdata["verdict"] == "fix_verified"
                assert vdata["unpatched"]["passed"] is False
                assert vdata["patched"]["passed"] is True
                assert vdata["unpatched"]["run_id"]
                assert vdata["patched"]["run_id"]
                assert vdata["writes_original_repo"] is False
                assert (pkg / "core.py").read_text(encoding="utf-8") == orig_core

                # 4. export_repro_test with intent='guard_fix' & run_ci_gate_check
                exp_res = await client.call_tool(
                    "export_repro_test",
                    {
                        "name": "calc_add_guard",
                        "repo_path": str(repo),
                        "script_rel": "_ab_probe.py",
                        "file_overrides": {"_ab_probe.py": probe_code},
                        "assertions": assertions,
                        "mode": "continuous_regression",
                        "intent": "guard_fix",
                        "output_dir": str(tmp_path / "exported_guard"),
                        "run_self_check": False,
                    },
                )
                assert not exp_res.isError
                edata = json.loads(exp_res.content[0].text)
                assert edata["intent"] == "guard_fix"
                assert edata["zero_agentbisect_import"] is True

                # CI gate against unpatched repo should NOT allow
                gate_unpatched = await client.call_tool(
                    "run_ci_gate_check",
                    {
                        "repo_path": str(repo),
                        "repro_tests": [edata["test_file"]],
                    },
                )
                assert not gate_unpatched.isError
                g1 = json.loads(gate_unpatched.content[0].text)
                assert g1["release"] == "block"

                # Apply patch and re-run CI gate -> allow
                (pkg / "core.py").write_text(patched_core, encoding="utf-8")
                gate_patched = await client.call_tool(
                    "run_ci_gate_check",
                    {
                        "repo_path": str(repo),
                        "repro_tests": [edata["test_file"]],
                    },
                )
                assert not gate_patched.isError
                g2 = json.loads(gate_patched.content[0].text)
                assert g2["release"] == "allow"

    asyncio.run(_run())


def test_new_community_skills_are_valid_and_domain_agnostic() -> None:
    forbidden = (
        "experiment.csv",
        "research_agent",
        "compute_stats",
        "stats_cache",
        "fares.csv",
        "trip-helper",
        "tariff.json",
        "mcp-server-sqlite",
        "tomato-reviewer",
    )
    skill_pairs = [
        ("mcp-server-audit", "verify_patch_candidate"),
        ("patch-verify-and-guard", "run_ci_gate_check"),
    ]
    manifest = json.loads((REPO / "plugins" / "flight-recorder" / "manifest.json").read_text(encoding="utf-8"))
    registered_dirs = {s["dir"] for s in manifest.get("skills") or []}

    for slug, must_mention in skill_pairs:
        src_skill = REPO / "src" / "agentbisect" / "skills" / slug / "SKILL.md"
        plug_skill = REPO / "plugins" / "flight-recorder" / "skills" / slug / "SKILL.md"
        assert src_skill.is_file()
        assert plug_skill.is_file()
        assert f"./skills/{slug}" in registered_dirs
        text = src_skill.read_text(encoding="utf-8")
        assert plug_skill.read_text(encoding="utf-8") == text
        assert f"name: {slug}" in text
        assert must_mention in text
        for token in forbidden:
            assert token not in text, f"{slug} SKILL.md must not hardcode {token!r}"
