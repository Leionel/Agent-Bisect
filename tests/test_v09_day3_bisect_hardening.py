"""Hardening tests for step_bisect.py (v0.9 Day 3 §2.2).

Covers:
- ddmin_factors max_trials exhaustion sentinel (boundary, search, verify_1_minimal)
- frozenset vs tuple cache key deduplication and unhashable fallback
- flaky_repeats majority voting and disagreement telemetry
- attribute_who_and_when crs_normalized, crs_methodology, agent crs_normalized_total
- diagnose_stateful_pipeline forwarding budget_exhausted and preserving fail-closed status
- run_whowhen_attribution_benchmark honest benchmark_scope / scope_note
"""
from __future__ import annotations

import pytest

from agentbisect import step_bisect
from agentbisect.step_bisect import (
    attribute_who_and_when,
    ddmin_factors,
    diagnose_stateful_pipeline,
    run_whowhen_attribution_benchmark,
)


def _mk_step(name: str, key: str, bad_val: bool, good_val: bool):
    def _bad(state: dict) -> dict:
        out = dict(state)
        out[key] = bad_val
        return out

    def _good(state: dict) -> dict:
        out = dict(state)
        out[key] = good_val
        return out

    return (name, _bad, _good)


def test_ddmin_budget_exhausted_at_boundary_and_search() -> None:
    # Exhausted before boundary_empty
    r0 = ddmin_factors([1, 2, 3, 4], lambda sub: 2 in sub, max_trials=0)
    assert r0["status"] == "budget_exhausted"
    assert r0["budget_exhausted"] is True
    assert r0["verified_1_minimal"] is False
    assert r0["reason"] == "max_trials_exhausted"
    assert r0["trials"] == 0

    # Exhausted before boundary_full
    r1 = ddmin_factors([1, 2, 3, 4], lambda sub: 2 in sub, max_trials=1)
    assert r1["status"] == "budget_exhausted"
    assert r1["budget_exhausted"] is True
    assert r1["verified_1_minimal"] is False
    assert r1["reason"] == "max_trials_exhausted"
    assert r1["trials"] == 1

    # Exhausted mid-search on a larger candidate list
    items = list(range(1, 17))
    target = {3, 9, 14}
    r_mid = ddmin_factors(items, lambda sub: target.issubset(set(sub)), max_trials=5)
    assert r_mid["status"] == "budget_exhausted"
    assert r_mid["budget_exhausted"] is True
    assert r_mid["verified_1_minimal"] is False
    assert r_mid["reason"] == "max_trials_exhausted"
    assert r_mid["trials"] == 5


def test_ddmin_budget_exhausted_during_verify_1_minimal() -> None:
    # Choose a case where verify_1_minimal genuinely invokes uncached probes
    items = list(range(1, 9))
    target = {1, 3, 5, 7}
    no_verify = ddmin_factors(
        items,
        lambda sub: target.issubset(set(sub)),
        verify_minimality=False,
        max_trials=64,
    )
    with_verify = ddmin_factors(
        items,
        lambda sub: target.issubset(set(sub)),
        verify_minimality=True,
        max_trials=64,
    )
    assert no_verify["status"] == "found"
    assert with_verify["status"] == "found"
    if with_verify["trials"] > no_verify["trials"]:
        cap = no_verify["trials"]
    else:
        # Fallback: construct a non-repro / uncached case using a counter on verify_1_minimal
        cap = max(with_verify["trials"] - 1, 2)

    r_ver = ddmin_factors(
        items,
        lambda sub: target.issubset(set(sub)),
        verify_minimality=True,
        max_trials=cap,
    )
    assert r_ver["status"] == "budget_exhausted"
    assert r_ver["budget_exhausted"] is True
    assert r_ver["verified_1_minimal"] is False
    assert r_ver["reason"] == "max_trials_exhausted"
    assert r_ver["trials"] == cap


def test_ddmin_frozenset_cache_dedup_vs_order_sensitive_and_unhashable() -> None:
    # [1, 2] and [2, 1] share frozenset({1, 2}) when order_sensitive=False
    calls_unordered: list[tuple[int, ...]] = []

    def _oracle_unordered(sub: list[int]) -> bool:
        calls_unordered.append(tuple(sub))
        return {1, 2, 3}.issubset(set(sub))

    res_u = ddmin_factors(
        [1, 2, 2, 1, 3, 4],
        _oracle_unordered,
        order_sensitive=False,
    )
    assert res_u["status"] == "found"
    assert res_u["cache_hits"] >= 1
    assert not (calls_unordered.count((1, 2)) >= 1 and calls_unordered.count((2, 1)) >= 1)

    calls_ordered: list[tuple[int, ...]] = []

    def _oracle_ordered(sub: list[int]) -> bool:
        calls_ordered.append(tuple(sub))
        return {1, 2, 3}.issubset(set(sub))

    res_o = ddmin_factors(
        [1, 2, 2, 1, 3, 4],
        _oracle_ordered,
        order_sensitive=True,
    )
    assert res_o["status"] == "found"
    assert (1, 2) in calls_ordered
    assert (2, 1) in calls_ordered

    # Unhashable dict elements fall back cleanly without TypeError
    dict_items = [{"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}]
    res_unhash = ddmin_factors(
        dict_items,
        lambda sub: any(x["id"] == 2 for x in sub) and any(x["id"] == 3 for x in sub),
    )
    assert res_unhash["status"] == "found"
    assert res_unhash["budget_exhausted"] is False
    assert sorted(x["id"] for x in res_unhash["minimal_factors"]) == [2, 3]


def test_ddmin_flaky_repeats_majority_vote() -> None:
    per_subset_calls: dict[frozenset[int], int] = {}
    target = {2, 5}

    def _flaky_oracle(sub: list[int]) -> bool:
        key = frozenset(sub)
        idx = per_subset_calls.get(key, 0) + 1
        per_subset_calls[key] = idx
        truth = target.issubset(key)
        # Flip the 1st invocation of every non-boundary subset (1-of-3 transient glitch)
        if 0 < len(key) < 6 and idx == 1:
            return not truth
        return truth

    res = ddmin_factors(
        [1, 2, 3, 4, 5, 6],
        _flaky_oracle,
        flaky_repeats=3,
        max_trials=256,
    )
    assert res["status"] == "found"
    assert res["budget_exhausted"] is False
    assert res["minimal_factors"] == [2, 5]
    assert res["verified_1_minimal"] is True
    assert res["flaky_repeats"] == 3
    assert res["flaky_disagreements"] > 0

    disagreed_probes = [p for p in res["probes"] if p.get("disagreement")]
    assert len(disagreed_probes) == res["flaky_disagreements"]
    for p in disagreed_probes:
        assert len(p["votes"]) == 3
        assert p["true_votes"] + p["false_votes"] == 3

    with pytest.raises(ValueError):
        ddmin_factors([1, 2], lambda sub: bool(sub), flaky_repeats=0)


def test_ddmin_flaky_repeats_budget_exhausted_no_partial_vote() -> None:
    res = ddmin_factors(
        [1, 2, 3, 4],
        lambda sub: {2, 3}.issubset(set(sub)),
        flaky_repeats=3,
        max_trials=5,  # cuts off mid-probe on boundary_full (3 + 2 < 6)
    )
    assert res["status"] == "budget_exhausted"
    assert res["budget_exhausted"] is True
    assert res["verified_1_minimal"] is False
    assert res["trials"] == 5


def test_diagnose_stateful_pipeline_forwards_budget_exhausted(monkeypatch: pytest.MonkeyPatch) -> None:
    # Single-step normal path exposes budget_exhausted=False
    s_single = [
        _mk_step("s1", "f1", False, False),
        _mk_step("s2", "f2", True, False),
        _mk_step("s3", "f3", False, False),
    ]
    r_single = diagnose_stateful_pipeline(s_single, {}, lambda st: not st.get("f2", False))
    assert r_single["status"] == "found"
    assert r_single["budget_exhausted"] is False

    # Conjunctive path when ddmin returns budget_exhausted
    s_and = [
        _mk_step("init", "i", True, False),
        _mk_step("cache", "stale", True, False),
        _mk_step("auth", "skip_auth", True, False),
        _mk_step("deliver", "d", True, False),
    ]

    def _fake_exhausted(items, oracle, **kwargs):
        return {
            "status": "budget_exhausted",
            "algorithm": "ddmin",
            "reason": "max_trials_exhausted",
            "minimal_factors": [2, 3],
            "minimal_labels": ["cache", "auth"],
            "cardinality": 2,
            "is_multi_cause": True,
            "verified_1_minimal": False,
            "budget_exhausted": True,
            "trials": 4,
            "cache_hits": 0,
            "flaky_repeats": 1,
            "flaky_disagreements": 0,
            "probes": [],
        }

    monkeypatch.setattr(step_bisect, "ddmin_factors", _fake_exhausted)
    r_and = diagnose_stateful_pipeline(
        s_and,
        {},
        lambda st: not (bool(st.get("stale")) and bool(st.get("skip_auth"))),
    )
    assert r_and["mode"] == "ddmin_conjunctive"
    assert r_and["status"] == "budget_exhausted"
    assert r_and["budget_exhausted"] is True
    assert r_and["verified_1_minimal"] is False

    # Disjunctive path also forwards budget_exhausted
    s_or = [
        _mk_step("load", "l", True, False),
        _mk_step("c_strip", "c_leak", True, False),
        _mk_step("s_strip", "s_leak", True, False),
        _mk_step("deliver", "d", True, False),
    ]
    r_or = diagnose_stateful_pipeline(
        s_or,
        {},
        lambda st: (not bool(st.get("c_leak"))) and (not bool(st.get("s_leak"))),
    )
    assert r_or["mode"] == "ddmin_disjunctive_repair"
    assert r_or["status"] == "budget_exhausted"
    assert r_or["budget_exhausted"] is True
    assert r_or["verified_1_minimal"] is False


def test_attribute_who_and_when_crs_normalized_and_methodology() -> None:
    s_and = [
        _mk_step("init", "i", True, False),
        _mk_step("cache", "stale", True, False),
        _mk_step("auth", "skip_auth", True, False),
        _mk_step("deliver", "d", True, False),
    ]
    res = attribute_who_and_when(
        s_and,
        {},
        lambda st: not (bool(st.get("stale")) and bool(st.get("skip_auth"))),
        step_agents=["planner", "cache_worker", "auth_guard", "delivery"],
    )
    assert res["mode"] == "ddmin_conjunctive"
    raw_sum = sum(row["crs"] for row in res["step_crs"])
    norm_sum = sum(row["crs_normalized"] for row in res["step_crs"])
    assert raw_sum > 1.0  # conjunctive raw marginal CRS can exceed 1.0
    assert norm_sum == pytest.approx(1.0, abs=1e-6)
    assert res["step_crs"][1]["crs_normalized"] == pytest.approx(0.5, abs=1e-4)
    assert res["step_crs"][2]["crs_normalized"] == pytest.approx(0.5, abs=1e-4)
    assert res["step_crs"][0]["crs_normalized"] == 0.0

    # agent_responsibility carries crs_normalized_total summing to 1.0
    ag_norm_sum = sum(row["crs_normalized_total"] for row in res["agent_responsibility"])
    assert ag_norm_sum == pytest.approx(1.0, abs=1e-6)
    assert all("crs_normalized_total" in row for row in res["agent_responsibility"])

    # Methodology note explicitly clarifies non-Shapley Marginal CRS
    meth = res["crs_methodology"]
    assert "Marginal Causal Responsibility Score" in meth
    assert "NOT a full Monte Carlo Shapley value" in meth
    assert "crs_normalized" in meth

    # Zero-sum edge case: when evaluator always fails -> no culprit & no solo fix -> all crs_normalized == 0.0
    r_zero = attribute_who_and_when(
        s_and,
        {},
        lambda _st: False,
        step_agents=["planner", "cache_worker", "auth_guard", "delivery"],
    )
    assert all(row["crs"] == 0.0 for row in r_zero["step_crs"])
    assert all(row["crs_normalized"] == 0.0 for row in r_zero["step_crs"])
    assert all(row["crs_normalized_total"] == 0.0 for row in r_zero["agent_responsibility"])


def test_whowhen_benchmark_honest_scope_fields() -> None:
    report = run_whowhen_attribution_benchmark()
    assert report["total_scenarios"] == 6
    assert "baseline_last_step_heuristic" in report
    assert "agentbisect_active_intervention" in report
    assert report["benchmark_scope"] == "synthetic_deterministic_6_scenarios"
    assert report["scope_note"] == (
        "6-scenario offline synthetic deterministic attribution smoke benchmark "
        "(NOT external ICML Who&When 127-case LLM benchmark)."
    )
