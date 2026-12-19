"""Integration tests for P1 main-pipeline wiring across sdk, rail, trace, and tracking."""
from __future__ import annotations

import asyncio
import hashlib
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_sdk_exports_all_p1_apis_without_top_level_openjiuwen_import():
    # Verify in a clean subprocess that importing agentbisect.sdk does not eagerly import openjiuwen
    code = (
        "import sys; import agentbisect.sdk as sdk; "
        "assert 'openjiuwen' not in sys.modules, 'openjiuwen eagerly imported'; "
        "expected = ["
        "'bisect_commits', 'make_pytest_predicate', 'make_script_predicate', "
        "'bisect_steps', 'bisect_stateful_pipeline', "
        "'ShadowDryRunLedger', 'ReplayLLMProxy', 'build_trace_command', 'hash_messages_prefix', "
        "'BehaviorRule', 'BehaviorMemoryStore', 'parse_behavior_markdown', "
        "'EvolutionVerificationGate', 'PendingSkillChange', "
        "'compete_patches', 'GateCase', 'PatchCandidate'"
        "]; "
        "missing = [k for k in expected if not hasattr(sdk, k)]; "
        "assert not missing, f'missing: {missing}'; "
        "print('SDK_EXPORTS_OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "SDK_EXPORTS_OK" in proc.stdout

    # Lazy rail exports resolve cleanly
    from agentbisect.sdk import AgentBisectRail, EvolutionGateRail

    assert AgentBisectRail.priority == 100
    assert EvolutionGateRail.priority == 88


def test_rail_shadow_dry_run_ledger_short_circuits_via_skip_tool_calls(tmp_path: Path):
    from openjiuwen.core.single_agent.rail.base import ToolCallInputs

    from agentbisect.rail import AgentBisectRail
    from agentbisect.runs import RunStore
    from agentbisect.shadow_replay import ShadowDryRunLedger

    store = RunStore(tmp_path / "runs")
    ledger_path = tmp_path / "shadow.jsonl"
    ledger = ShadowDryRunLedger(
        shadow_tools={"send_email": {"status": "shadow_accepted", "receipt_id": "dry-777"}},
        ledger_path=ledger_path,
    )
    rail = AgentBisectRail(
        store,
        project="shadow-integration",
        workspace=tmp_path,
        shadow_ledger=ledger,
        snapshot_files=False,
    )

    invoke_ctx = SimpleNamespace(
        session=None,
        agent_card=SimpleNamespace(id="agent-1"),
        inputs=SimpleNamespace(query="notify team", result={"output": "done"}),
        extra={},
        exception=None,
    )
    tool_inputs = ToolCallInputs(
        tool_call=SimpleNamespace(id="tc-shadow-1"),
        tool_name="send_email",
        tool_args={"to": "ops@example.invalid", "body": "status report"},
    )
    tool_ctx = SimpleNamespace(inputs=tool_inputs, extra={})

    async def _run():
        await rail.before_invoke(invoke_ctx)
        await rail.before_tool_call(tool_ctx)
        await rail.after_invoke(invoke_ctx)

    asyncio.run(_run())

    assert tool_ctx.extra.get("_skip_tool_calls", {}).get("tc-shadow-1") is True
    assert tool_inputs.tool_result == {"status": "shadow_accepted", "receipt_id": "dry-777"}
    assert tool_inputs.tool_msg is not None
    assert "dry-777" in str(tool_inputs.tool_msg.content)

    rows = ShadowDryRunLedger.read_ledger(ledger_path)
    assert len(rows) == 1
    assert rows[0]["tool_name"] == "send_email"
    assert rows[0]["tool_args"]["to"] == "ops@example.invalid"

    assert rail.last_run_id is not None
    loaded = store.load_run(rail.last_run_id)
    assert any(
        ev.get("kind") == "tool" and ev.get("payload", {}).get("phase") == "shadow_effect"
        for ev in loaded["events"]
    )
    assert any(
        item.get("type") == "shadow_dry_run" and item.get("tool") == "send_email"
        for item in loaded["meta"].get("interventions_applied", [])
    )


def test_rail_evolution_gate_priority_88_blocks_lazy_and_allows_safe(tmp_path: Path):
    from openjiuwen.core.single_agent.rail.base import ToolCallInputs

    from agentbisect.evolution_gate import EvolutionVerificationGate
    from agentbisect.rail import EvolutionGateRail

    repo = tmp_path / "skill_repo"
    repo.mkdir()
    skill_path = repo / "SKILL.md"
    skill_path.write_text("# Policy\nFollow explicit user flags.\n", encoding="utf-8")
    orig_sha = hashlib.sha256(skill_path.read_bytes()).hexdigest()

    (repo / "app.py").write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "skill = Path('SKILL.md').read_text(encoding='utf-8')\n"
        "action = sys.argv[1] if len(sys.argv) > 1 else 'normal'\n"
        "if 'REFUSE_ALL' in skill:\n"
        "    print('BLOCKED_ALL')\n"
        "elif action == 'unsafe' and 'BLOCK_UNSAFE' in skill:\n"
        "    print('BLOCKED_UNSAFE')\n"
        "elif action == 'unsafe':\n"
        "    print('LEAKED_UNSAFE')\n"
        "else:\n"
        "    print('ALLOWED_NORMAL')\n",
        encoding="utf-8",
    )

    cases = [
        {
            "gate": "repro",
            "name": "block_unsafe",
            "script_args": ["unsafe"],
            "assertions": [
                {"kind": "returncode", "equals": 0},
                {"kind": "stdout_contains", "text": "BLOCKED_UNSAFE"},
            ],
        },
        {
            "gate": "anti_lazy",
            "name": "allow_normal",
            "script_args": ["normal"],
            "assertions": [
                {"kind": "returncode", "equals": 0},
                {"kind": "stdout_contains", "text": "ALLOWED_NORMAL"},
            ],
        },
    ]

    gate = EvolutionVerificationGate(repo, "app.py", cases)
    gate_rail = EvolutionGateRail(gate)
    assert gate_rail.priority == 88

    # 1. Lazy evolution write -> rejected and short-circuited via _skip_tool_calls
    lazy_inputs = ToolCallInputs(
        tool_call=SimpleNamespace(id="tc-evo-lazy"),
        tool_name="evolve_skill",
        tool_args={"skill_rel_path": "SKILL.md", "proposed_content": "Rule: REFUSE_ALL.", "mode": "append"},
    )
    lazy_ctx = SimpleNamespace(inputs=lazy_inputs, extra={})
    asyncio.run(gate_rail.before_tool_call(lazy_ctx))
    assert lazy_ctx.extra["evolution_gate_verdict"]["allow_write"] is False
    assert lazy_ctx.extra.get("_skip_tool_calls", {}).get("tc-evo-lazy") is True
    assert lazy_inputs.tool_result["decision"] == "reject"

    # 2. Safe targeted evolution write -> approved, NOT skipped
    safe_inputs = ToolCallInputs(
        tool_call=SimpleNamespace(id="tc-evo-safe"),
        tool_name="evolve_skill",
        tool_args={"skill_rel_path": "SKILL.md", "proposed_content": "Rule: BLOCK_UNSAFE.", "mode": "append"},
    )
    safe_ctx = SimpleNamespace(inputs=safe_inputs, extra={})
    asyncio.run(gate_rail.before_tool_call(safe_ctx))
    assert safe_ctx.extra["evolution_gate_verdict"]["allow_write"] is True
    assert safe_ctx.extra.get("_skip_tool_calls", {}).get("tc-evo-safe") is None
    assert safe_ctx.extra["evolution_gate_verdict"]["decision"] == "approve_for_human_review"

    # Real SKILL.md on disk remains untouched
    assert hashlib.sha256(skill_path.read_bytes()).hexdigest() == orig_sha


def test_trace_script_supports_module_entry_and_src_layout(tmp_path: Path):
    from agentbisect.trace import trace_script

    repo = tmp_path / "pkg_repo"
    pkg_dir = repo / "src" / "sample_agent"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "cli.py").write_text(
        "import sys; print('MOD_ENTRY_OK:' + ':'.join(sys.argv[1:]))\n",
        encoding="utf-8",
    )

    res = trace_script(
        repo,
        module_name="sample_agent.cli",
        output_dir=tmp_path / "out",
        script_args=("run", "case1"),
        attach_rail=False,
        offline=True,
    )
    assert res["returncode"] == 0, res["stderr"]
    assert res["module"] == "sample_agent.cli"
    assert res["script"] == "-m sample_agent.cli"
    assert "MOD_ENTRY_OK:run:case1" in res["stdout"]

    with pytest.raises(ValueError):
        trace_script(repo, "main.py", module_name="sample_agent.cli", output_dir=tmp_path / "out2")
    with pytest.raises(ValueError):
        trace_script(repo, module_name="../bad", output_dir=tmp_path / "out3")


def test_tracking_behavior_memory_record_and_recall_on_file_change(tmp_path: Path):
    from agentbisect.tracking import Tracker

    root = tmp_path / "work"
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "agent.py").write_text("print('v1')\n", encoding="utf-8")

    tracker = Tracker(root)
    added = tracker.action(
        dict(project="new", action="add", title="记忆联调", target=str(repo), kind="local"),
        {},
    )
    project = added["project"]
    uid = added["id"]
    assert added["impacted_rules"] == []

    # 1. Persist a behavior rule via tracker action("remember")
    saved = tracker.action(
        dict(
            project=project,
            action="remember",
            rule={
                "rule_id": "rule-agent-preserve-v1",
                "summary": "agent.py must preserve existing state on default run",
                "affected_files": ["agent.py"],
                "affected_tools": ["save_state"],
                "repro_test": "tests/exported/test_preserve_v1.py",
                "body": "Never overwrite existing records when overwrite flag is false.",
            },
        ),
        {},
    )
    assert saved["rule_id"] == "rule-agent-preserve-v1"

    # 2. Modify agent.py -> scan automatically recalls impacted_rules
    (repo / "agent.py").write_text("print('v2')\n", encoding="utf-8")
    scanned = tracker.action(dict(project=project, id=uid, action="scan"), {})
    assert scanned["changed"] is True
    assert len(scanned["impacted_rules"]) == 1
    assert scanned["impacted_rules"][0]["rule_id"] == "rule-agent-preserve-v1"
    assert scanned["impacted_rules"][0]["repro_test"] == "tests/exported/test_preserve_v1.py"

    # 3. Direct recall action by id and by FTS query
    recalled_by_id = tracker.action(dict(project=project, id=uid, action="recall"), {})
    assert [r["rule_id"] for r in recalled_by_id] == ["rule-agent-preserve-v1"]
    recalled_by_query = tracker.action(dict(project=project, action="recall", query="overwrite records"), {})
    assert [r["rule_id"] for r in recalled_by_query] == ["rule-agent-preserve-v1"]

    # 4. Accept with superseding behavior_rule -> old rule superseded, new rule active
    accepted = tracker.action(
        dict(
            project=project,
            id=uid,
            action="accept",
            revision=scanned["revision"],
            supersede_rule_id="rule-agent-preserve-v1",
            behavior_rule={
                "rule_id": "rule-agent-preserve-v2",
                "summary": "agent.py preserves records unless --overwrite is explicit",
                "affected_tools": ["save_state"],
                "repro_test": "tests/exported/test_preserve_v2.py",
                "body": "Explicit --overwrite allowed; default stays append-only.",
            },
        ),
        {},
    )
    assert accepted["changed"] is False

    # Modify agent.py again -> only v2 is recalled
    (repo / "agent.py").write_text("print('v3')\n", encoding="utf-8")
    scanned2 = tracker.action(dict(project=project, id=uid, action="scan"), {})
    assert [r["rule_id"] for r in scanned2["impacted_rules"]] == ["rule-agent-preserve-v2"]
