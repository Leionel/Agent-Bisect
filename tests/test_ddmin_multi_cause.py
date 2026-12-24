"""Tests for Generalized Delta Debugging (ddmin) multi-cause attribution."""
from __future__ import annotations

from agentbisect.step_bisect import ddmin_factors, diagnose_stateful_pipeline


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


def test_single_cause_stays_in_fast_bisect() -> None:
    steps = [
        _mk_step(f"step_{i}", f"f{i}", i == 5, False)
        for i in range(1, 9)
    ]
    res = diagnose_stateful_pipeline(
        steps,
        initial_state={},
        evaluator=lambda st: not st.get("f5", False),
    )
    assert res["status"] == "found"
    assert res["mode"] == "single_step_bisect"
    assert res["culprit_steps"] == [5]
    assert res["is_multi_cause"] is False
    assert res["verified_1_minimal"] is True
    assert res["ddmin"] is None
    assert res["binary_search_forks"] <= 3


def test_conjunctive_two_factor_auto_falls_back_to_ddmin() -> None:
    """Failure occurs ONLY when step 2 (stale_cache) AND step 5 (skip_auth_recheck) co-occur."""
    names = [
        "load_request",
        "stale_cache",
        "format_plan",
        "build_artifact",
        "skip_auth_recheck",
        "prepare_manifest",
        "sign_package",
        "publish_release",
    ]
    steps = [
        _mk_step(name, name, True, False)
        for name in names
    ]

    def _evaluator(st: dict) -> bool:
        # Passes unless BOTH stale_cache AND skip_auth_recheck are active
        return not (st.get("stale_cache") and st.get("skip_auth_recheck"))

    res = diagnose_stateful_pipeline(steps, initial_state={}, evaluator=_evaluator)
    assert res["status"] == "found"
    assert res["mode"] == "ddmin_conjunctive"
    assert res["culprit_steps"] == [2, 5]
    assert res["culprit_labels"] == ["stale_cache", "skip_auth_recheck"]
    assert res["is_multi_cause"] is True
    assert res["verified_1_minimal"] is True
    assert res["ddmin"]["cardinality"] == 2


def test_disjunctive_redundant_faults_isolate_minimal_repair_set() -> None:
    """Failure occurs if EITHER step 2 OR step 6 is unpatched, so BOTH must be repaired."""
    names = [f"stage_{i}" for i in range(1, 9)]
    steps = [_mk_step(name, name, True, False) for name in names]

    def _evaluator(st: dict) -> bool:
        return not (st.get("stage_2") or st.get("stage_6"))

    res = diagnose_stateful_pipeline(steps, initial_state={}, evaluator=_evaluator)
    assert res["status"] == "found"
    assert res["mode"] == "ddmin_disjunctive_repair"
    assert res["culprit_steps"] == [2, 6]
    assert res["culprit_labels"] == ["stage_2", "stage_6"]
    assert res["is_multi_cause"] is True
    assert res["verified_1_minimal"] is True


def test_ddmin_three_factor_interaction_and_memoization() -> None:
    factors = list(range(1, 13))
    target = {2, 7, 11}
    res = ddmin_factors(
        factors,
        lambda sub: target.issubset(set(sub)),
        labels={i: f"factor_{i}" for i in factors},
        verify_minimality=True,
    )
    assert res["status"] == "found"
    assert res["minimal_factors"] == [2, 7, 11]
    assert res["minimal_labels"] == ["factor_2", "factor_7", "factor_11"]
    assert res["verified_1_minimal"] is True
    assert res["trials"] < 60
    assert res["cache_hits"] > 0


def test_ddmin_fail_closed_on_invalid_boundaries() -> None:
    res_empty = ddmin_factors([1, 2, 3], lambda _sub: True)
    assert res_empty["status"] == "missing_fact"
    assert res_empty["reason"] == "predicate_holds_for_empty_set"

    res_full = ddmin_factors([1, 2, 3], lambda _sub: False)
    assert res_full["status"] == "missing_fact"
    assert res_full["reason"] == "predicate_does_not_hold_for_full_set"
