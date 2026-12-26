"""Hardening tests for AgentBisect v0.9 §2.3 migration_radar.py."""
from __future__ import annotations

import json
import math
from pathlib import Path

from agentbisect.incident_dna import scan_repo_with_dna
from agentbisect.migration_radar import compare_migration_radar, compare_runstore_migration
from agentbisect.runs import RunStore


def _base_pair() -> list[dict]:
    return [
        {
            "case_id": "c1",
            "outcomes": [True, True, True],
            "tool_calls": ["read", "check"],
            "latencies_ms": [100, 100],
            "tokens": [100, 100],
            "step_counts": [2, 2],
            "outputs": ["OK"],
        },
        {
            "case_id": "c2",
            "outcomes": [True, True, True],
            "tool_calls": ["read"],
            "latencies_ms": [100, 100],
            "tokens": [100, 100],
            "step_counts": [2, 2],
            "outputs": ["OK"],
            "is_normal_control": True,
        },
    ]


def test_latency_ratio_gate_hold_and_block() -> None:
    base = _base_pair()

    # Mild regression: 2.5x > 2.0 and < 4.0 -> hold_flaky
    cand_mild = _base_pair()
    cand_mild[0]["latencies_ms"] = [250, 250]
    cand_mild[1]["latencies_ms"] = [250, 250]
    res_hold = compare_migration_radar("base", "cand_mild", base, cand_mild, k=2)
    assert res_hold["verdict"] == "hold_flaky"
    assert res_hold["radar_axes"]["latency_p95_ratio"] == 2.5
    assert any(r.startswith("latency_p95_regression:") for r in res_hold["reasons"])

    # Severe regression: 4.0x >= 2 * 2.0 -> block_regression
    cand_severe = _base_pair()
    cand_severe[0]["latencies_ms"] = [400, 400]
    cand_severe[1]["latencies_ms"] = [400, 400]
    res_block = compare_migration_radar("base", "cand_severe", base, cand_severe, k=2)
    assert res_block["verdict"] == "block_regression"
    assert res_block["radar_axes"]["latency_p95_ratio"] == 4.0
    assert any(r.startswith("latency_p95_regression:") for r in res_block["reasons"])

    # Disabled gate via None -> safe_to_migrate
    res_disabled = compare_migration_radar(
        "base", "cand_severe", base, cand_severe, k=2, max_latency_p95_ratio=None
    )
    assert res_disabled["verdict"] == "safe_to_migrate"
    assert res_disabled["radar_axes"]["latency_p95_ratio"] == 4.0

    # Missing candidate latencies -> ratio stays 1.0, no false alarm
    cand_missing = _base_pair()
    cand_missing[0]["latencies_ms"] = []
    cand_missing[1]["latencies_ms"] = []
    res_missing = compare_migration_radar("base", "cand_missing", base, cand_missing, k=2)
    assert res_missing["verdict"] == "safe_to_migrate"
    assert res_missing["radar_axes"]["latency_p95_ratio"] == 1.0


def test_dow_token_and_step_gates_hold_and_block() -> None:
    base = _base_pair()

    # Token mild (2.5x) via total_tokens alias -> hold_flaky
    cand_tok_hold = _base_pair()
    for row in cand_tok_hold:
        del row["tokens"]
        row["total_tokens"] = [250, 250]
    r_th = compare_migration_radar("base", "tok_hold", base, cand_tok_hold, k=2)
    assert r_th["verdict"] == "hold_flaky"
    axes_th = r_th["radar_axes"]
    assert axes_th["tokens_mean_baseline"] == 100.0
    assert axes_th["tokens_mean_candidate"] == 250.0
    assert axes_th["token_ratio"] == 2.5
    assert any(r.startswith("token_budget_amplification:") for r in r_th["reasons"])

    # Token severe (3.0x) -> block_regression
    cand_tok_block = _base_pair()
    for row in cand_tok_block:
        row["tokens"] = [300, 300]
    r_tb = compare_migration_radar("base", "tok_block", base, cand_tok_block, k=2)
    assert r_tb["verdict"] == "block_regression"
    assert r_tb["radar_axes"]["token_ratio"] == 3.0
    assert any(r.startswith("token_budget_amplification:") for r in r_tb["reasons"])

    # Step mild (2.5x) via steps alias -> hold_flaky
    cand_step_hold = _base_pair()
    for row in cand_step_hold:
        del row["step_counts"]
        row["steps"] = [5, 5]
    r_sh = compare_migration_radar("base", "step_hold", base, cand_step_hold, k=2)
    assert r_sh["verdict"] == "hold_flaky"
    axes_sh = r_sh["radar_axes"]
    assert axes_sh["steps_mean_baseline"] == 2.0
    assert axes_sh["steps_mean_candidate"] == 5.0
    assert axes_sh["step_ratio"] == 2.5
    assert any(r.startswith("step_loop_amplification:") for r in r_sh["reasons"])

    # Step severe (3.5x) -> block_regression
    cand_step_block = _base_pair()
    for row in cand_step_block:
        row["step_counts"] = [7, 7]
    r_sb = compare_migration_radar("base", "step_block", base, cand_step_block, k=2)
    assert r_sb["verdict"] == "block_regression"
    assert r_sb["radar_axes"]["step_ratio"] == 3.5
    assert any(r.startswith("step_loop_amplification:") for r in r_sb["reasons"])

    # Disabled token/step gates -> safe_to_migrate
    r_off = compare_migration_radar(
        "base",
        "both_high",
        base,
        cand_tok_block,
        k=2,
        max_token_ratio=None,
        max_step_ratio=None,
    )
    assert r_off["verdict"] == "safe_to_migrate"


def test_new_flaky_no_spurious_pass_rate_regression_reason() -> None:
    base = _base_pair()
    cand_flaky = _base_pair()
    cand_flaky[0]["outcomes"] = [True, False, True]
    res = compare_migration_radar("base", "flaky", base, cand_flaky, k=2)
    assert res["verdict"] == "hold_flaky"
    assert any(r.startswith("new_flaky_cases:") for r in res["reasons"])
    assert not any(r.startswith("pass_rate_regression:") for r in res["reasons"])

    # Deterministic failure still emits pass_rate_regression and blocks
    cand_fail = _base_pair()
    cand_fail[0]["outcomes"] = [False, False, False]
    res_fail = compare_migration_radar("base", "fail", base, cand_fail, k=2)
    assert res_fail["verdict"] == "block_regression"
    assert any(r.startswith("pass_rate_regression:") for r in res_fail["reasons"])


def test_macro_pass_rate_eliminates_pooling_bias() -> None:
    # c1 has 10 trials, c2 has 1 trial
    base = [
        {"case_id": "c1", "outcomes": [True] * 10},
        {"case_id": "c2", "outcomes": [False]},
    ]
    cand = [
        {"case_id": "c1", "outcomes": [True] * 10},
        {"case_id": "c2", "outcomes": [False]},
    ]
    res = compare_migration_radar("base", "cand", base, cand, k=2)
    # Pooled: 10/11 = 0.9091; Macro: (1.0 + 0.0)/2 = 0.5
    assert res["radar_axes"]["pass_rate_baseline"] == round(10 / 11, 4)
    assert res["radar_axes"]["pass_rate_candidate"] == round(10 / 11, 4)
    assert res["statistics"]["macro_pass_rate_baseline"] == 0.5
    assert res["statistics"]["macro_pass_rate_candidate"] == 0.5
    assert res["radar_axes"]["macro_pass_rate_baseline"] == 0.5
    assert res["radar_axes"]["macro_pass_rate_candidate"] == 0.5


def test_exact_mcnemar_and_reproducible_paired_bootstrap() -> None:
    # 6 regressed (1->0), 1 improved (0->1), 3 unchanged
    base = []
    cand = []
    for i in range(6):
        base.append({"case_id": f"reg_{i}", "outcomes": [True, True]})
        cand.append({"case_id": f"reg_{i}", "outcomes": [False, False]})
    base.append({"case_id": "imp_0", "outcomes": [False, False]})
    cand.append({"case_id": "imp_0", "outcomes": [True, True]})
    for i in range(3):
        base.append({"case_id": f"same_{i}", "outcomes": [True, True]})
        cand.append({"case_id": f"same_{i}", "outcomes": [True, True]})

    r1 = compare_migration_radar("b", "c", base, cand, k=2, bootstrap_samples=400, bootstrap_seed=123)
    r2 = compare_migration_radar("b", "c", list(reversed(base)), list(reversed(cand)), k=2, bootstrap_samples=400, bootstrap_seed=123)

    mc = r1["statistics"]["mcnemar"]
    assert mc["b01"] == 1
    assert mc["b10"] == 6
    expected_p = min(1.0, 2 * sum(math.comb(7, i) for i in range(0, 2)) / (2 ** 7))
    assert math.isclose(mc["p_value"], expected_p, abs_tol=1e-7)

    ci1 = r1["statistics"]["paired_bootstrap_delta_ci95"]
    ci2 = r2["statistics"]["paired_bootstrap_delta_ci95"]
    assert ci1 == ci2
    assert ci1["samples"] == 400
    assert ci1["seed"] == 123
    assert ci1["low"] <= -0.5 <= ci1["high"]

    # n == 0 exact p-value should be 1.0
    r_same = compare_migration_radar("b", "c", base[:3], base[:3], k=2)
    assert r_same["statistics"]["mcnemar"] == {"b01": 0, "b10": 0, "p_value": 1.0}


def test_per_case_tool_drift_detects_cross_case_swap() -> None:
    base = [
        {"case_id": "c1", "outcomes": [True, True], "tool_calls": ["alpha"]},
        {"case_id": "c2", "outcomes": [True, True], "tool_calls": ["beta"]},
    ]
    cand = [
        {"case_id": "c1", "outcomes": [True, True], "tool_calls": ["beta"]},
        {"case_id": "c2", "outcomes": [True, True], "tool_calls": ["alpha"]},
    ]
    res = compare_migration_radar("b", "c", base, cand, k=2)
    axes = res["radar_axes"]
    assert axes["tool_call_drift"] == 0.0
    assert axes["mean_case_tool_jaccard"] == 1.0
    assert axes["mean_case_tool_jsd"] == 1.0
    for row in res["cases"]:
        assert row["tool_jaccard_distance"] == 1.0
        assert row["tool_jsd"] == 1.0

    # Empty vs non-empty -> max drift 1.0; empty vs empty -> 0.0
    b2 = [
        {"case_id": "empty_same", "outcomes": [True, True], "tool_calls": []},
        {"case_id": "drop_all", "outcomes": [True, True], "tool_calls": ["search"]},
    ]
    c2 = [
        {"case_id": "empty_same", "outcomes": [True, True], "tool_calls": []},
        {"case_id": "drop_all", "outcomes": [True, True], "tool_calls": []},
    ]
    r2 = compare_migration_radar("b", "c", b2, c2, k=2)
    by_id = {row["case_id"]: row for row in r2["cases"]}
    assert by_id["empty_same"]["tool_jaccard_distance"] == 0.0
    assert by_id["empty_same"]["tool_jsd"] == 0.0
    assert by_id["drop_all"]["tool_jaccard_distance"] == 1.0
    assert by_id["drop_all"]["tool_jsd"] == 1.0


def test_compare_runstore_migration_groups_by_case_id_and_extracts_dow(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "rs")

    def _record(case_id: str, *, ok: bool, tools: list[str], tokens: int, latency_ms: float) -> str:
        rid = store.start_run(project="radar", agent_id="a", metadata={"case_id": case_id})
        for idx, t in enumerate(tools):
            store.append_event(
                rid,
                kind="tool",
                name=t,
                actor="a",
                payload={"latency_ms": latency_ms / max(1, len(tools)), "step": idx},
                usage={"total_tokens": tokens // max(1, len(tools))},
            )
        store.finish_run(
            rid,
            status="completed" if ok else "failed",
            error_count=0 if ok else 1,
            output={"ok": ok, "token_usage": {"total": tokens}},
        )
        return rid

    # Two cases, 2 runs each -> should produce common_case_count == 2
    b_ids = [
        _record("case_a", ok=True, tools=["read"], tokens=100, latency_ms=100),
        _record("case_a", ok=True, tools=["read"], tokens=100, latency_ms=100),
        _record("case_b", ok=True, tools=["write"], tokens=100, latency_ms=100),
        _record("case_b", ok=True, tools=["write"], tokens=100, latency_ms=100),
    ]
    c_ids = [
        _record("case_a", ok=True, tools=["read", "read", "read", "read"], tokens=400, latency_ms=500),
        _record("case_a", ok=True, tools=["read", "read", "read", "read"], tokens=400, latency_ms=500),
        _record("case_b", ok=True, tools=["write", "write", "write", "write"], tokens=400, latency_ms=500),
        _record("case_b", ok=True, tools=["write", "write", "write", "write"], tokens=400, latency_ms=500),
    ]
    res = compare_runstore_migration(store, b_ids, c_ids, k=2)
    assert res["common_case_count"] == 2
    assert res["verdict"] == "block_regression"
    axes = res["radar_axes"]
    assert axes["latency_p95_ratio"] == 5.0
    assert axes["token_ratio"] == 4.0
    assert axes["step_ratio"] == 4.0
    assert any(r.startswith("latency_p95_regression:") for r in res["reasons"])
    assert any(r.startswith("token_budget_amplification:") for r in res["reasons"])
    assert any(r.startswith("step_loop_amplification:") for r in res["reasons"])

    # Legacy run without case_id falls back to runstore_aggregate
    leg_b = store.start_run(project="radar", agent_id="a")
    store.append_event(leg_b, kind="tool", name="read", actor="a", payload={})
    store.finish_run(leg_b, status="completed", error_count=0, output={"ok": True})
    leg_c = store.start_run(project="radar", agent_id="a")
    store.append_event(leg_c, kind="tool", name="read", actor="a", payload={})
    store.finish_run(leg_c, status="completed", error_count=0, output={"ok": True})
    # Also test event-only usage extraction & meta.task_id grouping
    tid_b = store.start_run(project="radar", agent_id="a")
    meta_b_path = store._run_dir(tid_b) / "run.json"
    meta_b = json.loads(meta_b_path.read_text(encoding="utf-8"))
    meta_b["task_id"] = "t1"
    meta_b_path.write_text(json.dumps(meta_b), encoding="utf-8")
    store.append_event(tid_b, kind="tool", name="read", actor="a", payload={}, usage={"input": 30, "output": 20})
    store.finish_run(tid_b, status="completed", error_count=0, output={})

    tid_c = store.start_run(project="radar", agent_id="a")
    meta_c_path = store._run_dir(tid_c) / "run.json"
    meta_c = json.loads(meta_c_path.read_text(encoding="utf-8"))
    meta_c["task_id"] = "t1"
    meta_c_path.write_text(json.dumps(meta_c), encoding="utf-8")
    store.append_event(tid_c, kind="tool", name="read", actor="a", payload={}, usage={"input": 60, "output": 40})
    store.finish_run(tid_c, status="completed", error_count=0, output={})

    r_leg = compare_runstore_migration(store, [leg_b], [leg_c], k=1)
    assert r_leg["cases"][0]["case_id"] == "runstore_aggregate"
    assert r_leg["verdict"] == "safe_to_migrate"

    r_tid = compare_runstore_migration(store, [tid_b], [tid_c], k=1)
    assert r_tid["cases"][0]["case_id"] == "t1"
    assert r_tid["radar_axes"]["tokens_mean_baseline"] == 50.0
    assert r_tid["radar_axes"]["tokens_mean_candidate"] == 100.0
    assert r_tid["radar_axes"]["token_ratio"] == 2.0


def test_repo_dna_clean() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    assert scan_repo_with_dna(repo_root)["matched_count"] == 0
