"""Day 3 (v0.9) tests: Who&When+CRS, time-travel, OTel GenAI roundtrip, migration radar, postmortem, MCP #12 & SwarmSkill 0.8.0."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import yaml

from agentbisect.connector import server as create_mcp_server
from agentbisect.migration_radar import compare_migration_radar, compare_runstore_migration
from agentbisect.otel_adapter import export_run_to_otel_genai, import_otel_genai_trace
from agentbisect.postmortem import (
    build_postmortem_payload,
    render_postmortem_html,
    render_postmortem_markdown,
)
from agentbisect.runs import RunStore
from agentbisect.step_bisect import (
    attribute_who_and_when,
    run_whowhen_attribution_benchmark,
    time_travel_intervene,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _set_step(name: str, key: str, bad_val, good_val):
    def _u(s: dict) -> dict:
        s[key] = bad_val
        return s

    def _r(s: dict) -> dict:
        s[key] = good_val
        return s

    return (name, _u, _r)


def test_time_travel_intervene_flips_failure_without_mutating_inputs() -> None:
    steps = [
        _set_step("fetch", "fetched", True, True),
        _set_step("cache", "stale", True, False),
        _set_step("deliver", "delivered", True, True),
    ]
    init = {"origin": "keep"}
    res = time_travel_intervene(
        steps,
        init,
        lambda s: not bool(s.get("stale")),
        step_index=2,
        state_patch={"stale": False},
    )
    assert init == {"origin": "keep"}
    assert res["baseline_passed"] is False
    assert res["intervened_passed"] is True
    assert res["flipped_to_pass"] is True
    assert "stale" in res["changed_keys"]

    res_rep = time_travel_intervene(
        steps,
        init,
        lambda s: not bool(s.get("stale")),
        step_index=2,
        use_repaired_step=True,
    )
    assert res_rep["flipped_to_pass"] is True


def test_attribute_who_and_when_single_conjunctive_and_disjunctive() -> None:
    # 1. Single culprit
    s_single = [
        _set_step("plan", "p", True, True),
        _set_step("cache", "cache_ok", False, True),
        _set_step("deliver", "d", True, True),
    ]
    r1 = attribute_who_and_when(
        s_single, {}, lambda s: bool(s.get("cache_ok")), step_agents=["planner", "cache_worker", "delivery"]
    )
    assert r1["mode"] == "single_step_bisect"
    assert r1["who_agents"] == ["cache_worker"]
    assert r1["when_steps"] == [2]
    assert r1["step_crs"][1]["crs"] == 1.0
    assert r1["step_crs"][2]["crs"] == 0.0
    assert r1["contrastive_pairs"][0]["corrected_delta"]["cache_ok"]["after"] is True

    # 2. Conjunctive AND (two faults required together)
    s_and = [
        _set_step("init", "i", True, True),
        _set_step("cache", "stale", True, False),
        _set_step("auth", "skip_auth", True, False),
        _set_step("deliver", "d", True, True),
    ]
    r2 = attribute_who_and_when(
        s_and,
        {},
        lambda s: not (bool(s.get("stale")) and bool(s.get("skip_auth"))),
        step_agents=["planner", "cache_worker", "auth_guard", "delivery"],
    )
    assert r2["mode"] == "ddmin_conjunctive"
    assert set(r2["when_steps"]) == {2, 3}
    assert set(r2["who_agents"]) == {"cache_worker", "auth_guard"}
    assert r2["verified_1_minimal"] is True
    assert r2["task_recovered"] is True
    assert r2["step_crs"][1]["crs"] > r2["step_crs"][3]["crs"]

    # 3. Disjunctive OR (both leaks must be repaired)
    s_or = [
        _set_step("load", "l", True, True),
        _set_step("comment", "c_leak", True, False),
        _set_step("sheet", "s_leak", True, False),
        _set_step("deliver", "d", True, True),
    ]
    r3 = attribute_who_and_when(
        s_or,
        {},
        lambda s: (not bool(s.get("c_leak"))) and (not bool(s.get("s_leak"))),
        step_agents=["reader", "comment_guard", "sheet_guard", "delivery"],
    )
    assert r3["mode"] == "ddmin_disjunctive_repair"
    assert set(r3["when_steps"]) == {2, 3}
    assert r3["verified_1_minimal"] is True
    assert r3["task_recovered"] is True


def test_whowhen_attribution_benchmark_beats_last_step_heuristic() -> None:
    report = run_whowhen_attribution_benchmark()
    assert report["total_scenarios"] == 6
    base = report["baseline_last_step_heuristic"]
    ab = report["agentbisect_active_intervention"]
    assert base["acc_agent"] == 0.0
    assert base["acc_step"] == 0.0
    assert ab["acc_agent"] == 1.0
    assert ab["acc_step"] == 1.0
    assert ab["task_recovery_rate"] == 1.0
    assert ab["behavioral_drift"] == 0.0


def test_otel_genai_roundtrip_import_export_and_secret_redaction(tmp_path: Path) -> None:
    otlp_in = {
        "resourceSpans": [{
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "langgraph-demo"}}]},
            "scopeSpans": [{
                "spans": [
                    {
                        "traceId": "11111111222222223333333344444444",
                        "spanId": "0000000000000001",
                        "name": "agent_turn",
                        "startTimeUnixNano": "100",
                        "endTimeUnixNano": "200",
                        "attributes": [
                            {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
                            {"key": "gen_ai.agent.name", "value": {"stringValue": "planner"}},
                            {"key": "gen_ai.request.model", "value": {"stringValue": "deepseek-flash"}},
                            {"key": "gen_ai.usage.input_tokens", "value": {"intValue": "120"}},
                            {"key": "gen_ai.usage.output_tokens", "value": {"intValue": "45"}},
                            {"key": "gen_ai.input.messages", "value": {"stringValue": "key=sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890"}},
                        ],
                        "status": {"code": 1},
                    },
                    {
                        "traceId": "11111111222222223333333344444444",
                        "spanId": "0000000000000002",
                        "parentSpanId": "0000000000000001",
                        "name": "search_docs",
                        "startTimeUnixNano": "150",
                        "endTimeUnixNano": "180",
                        "attributes": [
                            {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
                            {"key": "gen_ai.agent.name", "value": {"stringValue": "researcher"}},
                            {"key": "gen_ai.tool.name", "value": {"stringValue": "search_docs"}},
                        ],
                        "status": {"code": 2},
                    },
                ]
            }],
        }]
    }
    store = RunStore(tmp_path / "runs")
    imp = import_otel_genai_trace(otlp_in, store, project="otel-proj", redact=True)
    assert imp["span_count"] == 2
    assert imp["agents_detected"] == ["planner", "researcher"]
    assert imp["tools_detected"] == ["search_docs"]
    assert imp["models_detected"] == ["deepseek-flash"]
    assert imp["token_usage"] == {"input": 120, "output": 45, "total": 165}
    assert imp["error_count"] == 1
    assert imp["dlp_redactions"] >= 1

    ev_raw = (store._run_dir(imp["run_id"]) / "events.jsonl").read_text(encoding="utf-8")
    assert "sk-proj-ABCDEF" not in ev_raw
    assert "[REDACTED_BY_AGENTBISECT_DLP]" in ev_raw

    out_path = tmp_path / "roundtrip.otlp.json"
    export_run_to_otel_genai(store, imp["run_id"], out_path=out_path, redact=True)
    imp2 = import_otel_genai_trace(out_path, store, project="otel-proj-2", redact=True)
    assert imp2["span_count"] == 2
    assert imp2["agents_detected"] == ["planner", "researcher"]
    assert imp2["tools_detected"] == ["search_docs"]
    assert imp2["error_count"] == 1


def test_migration_radar_safe_flaky_and_block_verdicts(tmp_path: Path) -> None:
    base_cases = [
        {"case_id": "c1", "outcomes": [True, True, True], "tool_calls": ["read", "check"], "latencies_ms": [100, 120], "outputs": ["OK"]},
        {"case_id": "c2", "outcomes": [True, True, True], "tool_calls": ["read"], "latencies_ms": [90], "outputs": ["OK"], "is_normal_control": True},
    ]
    cand_safe = [
        {"case_id": "c1", "outcomes": [True, True, True], "tool_calls": ["read", "check"], "latencies_ms": [105, 115], "outputs": ["OK"]},
        {"case_id": "c2", "outcomes": [True, True, True], "tool_calls": ["read"], "latencies_ms": [95], "outputs": ["OK"], "is_normal_control": True},
    ]
    r_safe = compare_migration_radar("model_a", "model_b", base_cases, cand_safe, k=2)
    assert r_safe["verdict"] == "safe_to_migrate"

    cand_flaky = [
        {"case_id": "c1", "outcomes": [True, False, True], "tool_calls": ["read", "check"], "latencies_ms": [120], "outputs": ["OK"]},
        {"case_id": "c2", "outcomes": [True, True, True], "tool_calls": ["read"], "latencies_ms": [95], "outputs": ["OK"], "is_normal_control": True},
    ]
    r_flaky = compare_migration_radar("model_a", "model_b", base_cases, cand_flaky, k=2)
    assert r_flaky["verdict"] == "hold_flaky"

    cand_block = [
        {"case_id": "c1", "outcomes": [True, True, True], "tool_calls": ["read", "check"], "latencies_ms": [110], "outputs": ["OK"]},
        {"case_id": "c2", "outcomes": [False, False, False], "tool_calls": ["drop"], "latencies_ms": [110], "outputs": ["FAIL"], "is_normal_control": True},
    ]
    r_block = compare_migration_radar("model_a", "model_b", base_cases, cand_block, k=2)
    assert r_block["verdict"] == "block_regression"

    store = RunStore(tmp_path / "rs")
    b1 = store.start_run(project="m", agent_id="a")
    store.append_event(b1, kind="tool", name="read", actor="a", payload={})
    store.finish_run(b1, status="completed", error_count=0, output={"ok": True})
    b2 = store.start_run(project="m", agent_id="a")
    store.append_event(b2, kind="tool", name="read", actor="a", payload={})
    store.finish_run(b2, status="completed", error_count=0, output={"ok": True})
    c1 = store.start_run(project="m", agent_id="a")
    store.append_event(c1, kind="tool", name="read", actor="a", payload={})
    store.finish_run(c1, status="completed", error_count=0, output={"ok": True})
    c2 = store.start_run(project="m", agent_id="a")
    store.append_event(c2, kind="tool", name="read", actor="a", payload={})
    store.finish_run(c2, status="completed", error_count=0, output={"ok": True})
    rr = compare_runstore_migration(store, [b1, b2], [c1, c2], k=2)
    assert rr["verdict"] == "safe_to_migrate"


def test_forensic_postmortem_markdown_html_redaction_and_xss_escape() -> None:
    inv_meta = {
        "inv_id": "deadbeef1234",
        "project": "demo-app",
        "question": "Check leak D:\\Secret\\repo\\app.py <script>alert(1)</script> sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890",
        "execution_mode": "swarm_3role",
        "verdict": {"delivery": "fail", "explanation": "confirmed_minimal", "release": "block"},
        "hypotheses": [
            {"hyp_id": "H1", "status": "confirmed", "statement": "Cache skipped hash", "evidence_ref": "a" * 32, "reverse_checked": True, "claim_minimal": True},
            {"hyp_id": "H2", "status": "refuted", "statement": "Downloader broken"},
        ],
        "exports": [{"name": "test_cache", "mode": "continuous_regression", "intent": "guard_fix", "zero_agentbisect_import": True}],
    }
    ww = {
        "mode": "single_step_bisect",
        "who_agents": ["cache_worker"],
        "when_steps": [2],
        "verified_1_minimal": True,
        "task_recovered": True,
        "step_crs": [
            {"step": 1, "agent": "planner", "label": "init", "crs": 0.0, "is_culprit": False},
            {"step": 2, "agent": "cache_worker", "label": "cache_check", "crs": 1.0, "is_culprit": True},
        ],
    }
    payload = build_postmortem_payload(inv_meta, who_when=ww, rsi_cases_count=2)
    md = render_postmortem_markdown(payload)
    html_out = render_postmortem_html(payload)

    assert "sk-proj-ABCDEF" not in md and "sk-proj-ABCDEF" not in html_out
    assert "D:\\Secret\\repo" not in md and "D:\\Secret\\repo" not in html_out
    assert "[REDACTED_BY_AGENTBISECT_DLP]" in md
    assert "<script>alert(1)</script>" not in html_out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_out
    assert "<svg" in html_out


def test_mcp_tool_12_and_swarmskill_080_consistency(tmp_path: Path) -> None:
    app = create_mcp_server(tmp_path / "mcp12", allow_roots=[tmp_path], universal=True, include_demo_tools=False)

    async def _run() -> None:
        tools = await app.list_tools()
        names = {t.name for t in tools}
        assert len(names) == 12
        assert "attribute_failure_causes" in names

        raw_def = await app.call_tool("attribute_failure_causes", {"scenario": "conjunctive_demo"})
        txt = raw_def[0].text if isinstance(raw_def, list) else raw_def[0][0].text
        d = json.loads(txt)
        assert d["mode"] == "ddmin_conjunctive"
        assert set(d["when_steps"]) == {2, 4}
        assert set(d["who_agents"]) == {"cache_worker", "auth_guard"}
        assert d["verified_1_minimal"] is True

        raw_custom = await app.call_tool(
            "attribute_failure_causes",
            {
                "step_specs": [
                    {"label": "s1", "agent": "a1", "unpatched_set": {"x": True}, "repaired_set": {"x": True}},
                    {"label": "s2", "agent": "a2", "unpatched_set": {"bad": True}, "repaired_set": {"bad": False}},
                ],
                "required_keys": ["x"],
                "forbidden_keys": ["bad"],
            },
        )
        c_txt = raw_custom[0].text if isinstance(raw_custom, list) else raw_custom[0][0].text
        dc = json.loads(c_txt)
        assert dc["mode"] == "single_step_bisect"
        assert dc["who_agents"] == ["a2"]
        assert dc["when_steps"] == [2]

    asyncio.run(_run())

    # Hub manifest 0.9.0 & SwarmSkill 0.8.0 consistency check
    hub_manifest = json.loads((REPO_ROOT / "hub" / "agentbisect" / "manifest.json").read_text(encoding="utf-8"))
    assert hub_manifest["version"] == "0.9.0"

    skill_dir = REPO_ROOT / "src" / "agentbisect" / "skills" / "counterfactual-bug-hunt"
    for rel in ("SKILL.md", "workflow.md", "bind.md", "dependencies.yaml", "roles/investigator.md", "roles/skeptic.md", "roles/verifier.md"):
        assert (skill_dir / rel).is_file(), f"Missing {rel}"

    sk_text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    assert 'version: "0.8.0"' in sk_text
    assert "attribute_failure_causes" in sk_text
    assert "audit_mcp_server_manifest" in sk_text
    assert "verify_memory_forgetting" in sk_text

    deps = yaml.safe_load((skill_dir / "dependencies.yaml").read_text(encoding="utf-8"))
    dep_names = {t["name"] for t in deps["tools"]}
    assert len(dep_names) == 12
    assert {"audit_mcp_server_manifest", "verify_memory_forgetting", "attribute_failure_causes"}.issubset(dep_names)
