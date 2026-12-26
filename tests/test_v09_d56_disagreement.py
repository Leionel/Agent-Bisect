"""Tests for Day 5.6 multi-locator disagreement diagnosis and intervention adjudication."""
from __future__ import annotations

import copy
from typing import Any

import pytest

from agentbisect.disagreement import (
    analyze_locator_disagreement,
    resolve_disagreement_by_intervention,
)
from agentbisect.whowhen_adapter import normalize_whowhen_record


def _make_set_step(name: str, key: str, bad_val: Any, good_val: Any):
    def _bad(state: dict[str, Any]) -> dict[str, Any]:
        state[key] = copy.deepcopy(bad_val)
        return state

    def _good(state: dict[str, Any]) -> dict[str, Any]:
        state[key] = copy.deepcopy(good_val)
        return state

    return (name, _bad, _good)


def _make_upstream_poison_pipeline():
    """4-step pipeline where Step 2 injects bad data and Step 4 merely surfaces the error."""
    def s1(state: dict[str, Any]) -> dict[str, Any]:
        state["plan"] = "export_ledger"
        return state

    def s2_bad(state: dict[str, Any]) -> dict[str, Any]:
        state["payload"] = {"rows": -5, "corrupted": True}
        return state

    def s2_good(state: dict[str, Any]) -> dict[str, Any]:
        state["payload"] = {"rows": 10, "corrupted": False}
        return state

    def s3(state: dict[str, Any]) -> dict[str, Any]:
        state["formatted"] = True
        return state

    def s4_bad(state: dict[str, Any]) -> dict[str, Any]:
        # Downstream writer raises error on negative rows; repaired writer does not alter bad payload
        state["write_ok"] = state["payload"]["rows"] > 0
        state["writer_mode"] = "legacy"
        return state

    def s4_good(state: dict[str, Any]) -> dict[str, Any]:
        state["write_ok"] = state["payload"]["rows"] > 0
        state["writer_mode"] = "strict"
        return state

    steps = [
        ("plan_export", s1, s1),
        ("fetch_ledger", s2_bad, s2_good),
        ("format_table", s3, s3),
        ("write_output", s4_bad, s4_good),
    ]
    agents = ["planner", "fetcher", "formatter", "writer"]

    def evaluator(state: dict[str, Any]) -> dict[str, Any]:
        ok = bool(state.get("write_ok")) and not state.get("payload", {}).get("corrupted", True)
        return {"passed": ok, "detail": "ok" if ok else "invalid_payload_at_writer"}

    return steps, agents, {}, evaluator


# ---------------------------------------------------------------------------
# 1. Static log disagreement analysis: all 4 statuses + extra_candidates + ordering
# ---------------------------------------------------------------------------


def test_analyze_consensus_when_locators_agree():
    record = normalize_whowhen_record({
        "steps": [
            {"actor": "planner", "content": "Outline validation checklist."},
            {"actor": "executor", "content": "ValueError: invalid literal for int()"},
            {"actor": "reporter", "content": "Summary recorded."},
        ]
    })
    res = analyze_locator_disagreement(record)
    assert res["status"] == "consensus"
    assert res["agreed_step"] == 2
    assert res["agreed_agent"] == "executor"
    assert res["active_locator_count"] == 2
    assert res["union_candidate_steps"] == [2]
    assert res["discriminating_experiments"] == []
    assert res["requires_intervention"] is False


def test_analyze_disagreement_requires_intervention_and_upstream_first_experiments():
    record = normalize_whowhen_record({
        "steps": [
            {"actor": "planner", "content": "Define batch export plan."},
            {"actor": "fetcher", "content": "Fetched customer ledger.", "produces": ["ledger-v1"]},
            {"actor": "formatter", "content": "Formatted table headers."},
            {"actor": "writer", "content": "invalid argument while writing batch", "consumes": ["ledger-v1"]},
        ]
    })
    res = analyze_locator_disagreement(record)
    assert res["status"] == "disagreement_requires_intervention"
    assert res["agreed_step"] is None
    assert res["agreed_agent"] is None
    assert res["requires_intervention"] is True

    by_name = {loc["locator"]: loc for loc in res["locators"]}
    assert by_name["signal"]["top_step"] == 4
    assert by_name["signal"]["top_agent"] == "writer"
    assert by_name["upstream"]["top_step"] == 2
    assert by_name["upstream"]["top_agent"] == "fetcher"

    # Union candidates must be deduplicated and sorted ascending (upstream-first)
    assert res["union_candidate_steps"] == [2, 4]
    assert res["earliest_candidate_step"] == 2

    exps = res["discriminating_experiments"]
    assert [e["step"] for e in exps] == [2, 4]
    first = exps[0]
    assert first["step"] == 2
    assert first["agent"] == "fetcher"
    assert first["is_earliest_upstream"] is True
    assert "upstream" in first["proposed_by"]
    assert "S2" in first["intervention"]
    assert "S_min" in first["intervention"]
    assert "S4" in first["if_passes_conclusion"]
    assert "S4" in first["if_still_fails_conclusion"]

    second = exps[1]
    assert second["step"] == 4
    assert second["agent"] == "writer"
    assert second["is_earliest_upstream"] is False
    assert "signal" in second["proposed_by"]
    assert "who_when_ddmin" in second["if_still_fails_conclusion"]


def test_analyze_single_locator_candidate_signal_only_and_upstream_only():
    # Signal-only: retry signal does not trigger upstream handoff rules
    sig_only = normalize_whowhen_record({
        "steps": [
            {"actor": "planner", "content": "Prepare lookup task."},
            {"actor": "worker", "content": "Retrying lookup call once."},
            {"actor": "reporter", "content": "Recorded note."},
        ]
    })
    res_sig = analyze_locator_disagreement(sig_only)
    assert res_sig["status"] == "single_locator_candidate"
    assert res_sig["agreed_step"] is None
    assert res_sig["active_locator_count"] == 1
    assert res_sig["union_candidate_steps"] == [2]
    assert res_sig["discriminating_experiments"] == []

    # Upstream-only: "mismatch" triggers upstream handoff rule, while signal has no error signal
    up_only = normalize_whowhen_record({
        "steps": [
            {"actor": "fetcher", "content": "Generated draft output.", "produces": ["draft-1"]},
            {"actor": "verifier", "content": "Output mismatch against spec.", "consumes": ["draft-1"]},
        ]
    })
    res_up = analyze_locator_disagreement(up_only)
    assert res_up["status"] == "single_locator_candidate"
    assert res_up["agreed_step"] is None
    assert res_up["active_locator_count"] == 1
    assert res_up["union_candidate_steps"] == [1]
    by_name = {loc["locator"]: loc for loc in res_up["locators"]}
    assert by_name["signal"]["top_step"] is None
    assert by_name["signal"]["abstained"] is True
    assert by_name["upstream"]["top_step"] == 1


def test_analyze_insufficient_evidence_non_empty_and_empty():
    clean = normalize_whowhen_record({
        "steps": [
            {"actor": "planner", "content": "Prepare summary."},
            {"actor": "writer", "content": "Wrote summary."},
        ]
    })
    res_clean = analyze_locator_disagreement(clean)
    assert res_clean["status"] == "insufficient_evidence"
    assert res_clean["agreed_step"] is None
    assert res_clean["agreed_agent"] is None
    assert res_clean["active_locator_count"] == 0
    assert res_clean["union_candidate_steps"] == []
    assert res_clean["discriminating_experiments"] == []

    res_empty = analyze_locator_disagreement({"steps": []})
    assert res_empty["status"] == "insufficient_evidence"
    assert res_empty["union_candidate_steps"] == []
    assert res_empty["discriminating_experiments"] == []


def test_analyze_merges_extra_candidates_and_filters_invalid_steps():
    # Base record: signal -> step 2, upstream -> abstains
    record = normalize_whowhen_record({
        "steps": [
            {"actor": "planner", "content": "Draft query plan."},
            {"actor": "worker", "content": "Retrying query execution."},
            {"actor": "auditor", "content": "Logged execution note."},
        ]
    })

    # External locator agrees with signal -> promotes to consensus
    agreed = analyze_locator_disagreement(
        record,
        extra_candidates=[
            {
                "locator": "llm_judge",
                "predicted_step": 2,
                "predicted_agent": "worker",
                "reason": "Retry loop originates at step 2",
            },
            # Out-of-bounds candidate safely abstains without corrupting consensus
            {
                "locator": "broken_external",
                "predicted_step": 99,
                "predicted_agent": "ghost",
                "reason": "Invalid index",
            },
        ],
    )
    assert agreed["status"] == "consensus"
    assert agreed["agreed_step"] == 2
    assert agreed["agreed_agent"] == "worker"

    # External locator disagrees and contributes top_steps -> triggers upstream-first experiments
    disagreed = analyze_locator_disagreement(
        record,
        extra_candidates=[
            {
                "locator": "llm_critic",
                "predicted_step": 1,
                "predicted_agent": "planner",
                "reason": "Planner emitted incomplete query constraint",
                "top_steps": [1, 3, 99, True],
            }
        ],
    )
    assert disagreed["status"] == "disagreement_requires_intervention"
    assert disagreed["union_candidate_steps"] == [1, 2, 3]
    assert [e["step"] for e in disagreed["discriminating_experiments"]] == [1, 2, 3]
    assert disagreed["discriminating_experiments"][0]["proposed_by"] == ["llm_critic"]
    assert disagreed["discriminating_experiments"][0]["agent"] == "planner"


# ---------------------------------------------------------------------------
# 2. Active intervention adjudication on executable pipelines
# ---------------------------------------------------------------------------


def test_resolve_disagreement_adjudicates_upstream_step2_in_3_runs_and_eliminates_step4():
    steps, agents, initial_state, evaluator = _make_upstream_poison_pipeline()

    # Locator A guessed step 4 (error symptom); Locator B guessed step 2 (upstream poison).
    # Pass unsorted [4, 2, 2, 99, 0] to verify dedup, bounds filter, and upstream-first order.
    verdict = resolve_disagreement_by_intervention(
        steps,
        initial_state,
        evaluator,
        candidate_steps=[4, 2, 2, 99, 0],
        step_agents=agents,
    )

    assert verdict["status"] == "resolved_by_intervention"
    assert verdict["winner_step"] == 2
    assert verdict["winner_steps"] == [2]
    assert verdict["winner_agent"] == "fetcher"
    assert verdict["winner_agents"] == ["fetcher"]
    assert verdict["winner_label"] == "fetch_ledger"
    assert verdict["reverse_checked"] is True
    assert verdict["ordered_candidates"] == [2, 4]
    assert verdict["eliminated_steps"] == [4]
    assert verdict["fallback_used"] is None
    assert verdict["who_when"] is None

    # Exact budget: 1 baseline + 1 isolated repair (step 2) + 1 reverse undo (step 2) = 3
    assert verdict["interventions_used"] == 3
    assert [p["kind"] for p in verdict["probes"]] == [
        "baseline_unpatched_all",
        "single_step_repair",
        "reverse_undo_check",
    ]
    assert verdict["probes"][0]["passed"] is False
    assert verdict["probes"][1]["step"] == 2 and verdict["probes"][1]["passed"] is True
    assert verdict["probes"][2]["step"] == 2 and verdict["probes"][2]["passed"] is False


def test_end_to_end_static_disagreement_to_active_intervention_resolution():
    record = normalize_whowhen_record({
        "steps": [
            {"actor": "planner", "content": "Define batch export plan."},
            {"actor": "fetcher", "content": "Fetched customer ledger.", "produces": ["ledger-v1"]},
            {"actor": "formatter", "content": "Formatted table headers."},
            {"actor": "writer", "content": "invalid argument while writing batch", "consumes": ["ledger-v1"]},
        ]
    })
    analysis = analyze_locator_disagreement(record)
    assert analysis["status"] == "disagreement_requires_intervention"
    assert analysis["union_candidate_steps"] == [2, 4]

    steps, agents, initial_state, evaluator = _make_upstream_poison_pipeline()
    verdict = resolve_disagreement_by_intervention(
        steps,
        initial_state,
        evaluator,
        candidate_steps=analysis["union_candidate_steps"],
        step_agents=agents,
    )
    assert verdict["status"] == "resolved_by_intervention"
    assert verdict["winner_step"] == 2
    assert verdict["winner_agent"] == "fetcher"
    assert verdict["eliminated_steps"] == [4]
    assert verdict["interventions_used"] == 3


def test_resolve_disagreement_falls_back_to_ddmin_when_both_locators_miss():
    # True culprit is step 3, while competing locators guessed [1, 4]
    steps = [
        _make_set_step("s1_init", "k1", "ok", "ok"),
        _make_set_step("s2_prep", "k2", "ok", "ok"),
        _make_set_step("s3_bug", "bug", True, False),
        _make_set_step("s4_emit", "k4", "ok", "ok"),
    ]
    agents = ["planner", "fetcher", "transformer", "writer"]

    def evaluator(state: dict[str, Any]) -> bool:
        return not bool(state.get("bug"))

    verdict = resolve_disagreement_by_intervention(
        steps,
        {},
        evaluator,
        candidate_steps=[4, 1],
        step_agents=agents,
    )
    assert verdict["status"] == "resolved_by_ddmin_fallback"
    assert verdict["fallback_used"] == "who_when_ddmin"
    assert verdict["winner_steps"] == [3]
    assert verdict["winner_agents"] == ["transformer"]
    assert verdict["winner_step"] == 3
    assert verdict["eliminated_steps"] == [1, 4]
    assert verdict["who_when"] is not None
    assert verdict["who_when"]["when_steps"] == [3]
    assert verdict["direct_interventions_used"] == 3  # baseline + step 1 + step 4
    assert verdict["interventions_used"] > verdict["direct_interventions_used"]


def test_resolve_disagreement_falls_back_to_ddmin_on_conjunctive_and_multi_cause():
    # Conjunctive (AND) failure: fails ONLY when BOTH step 2 AND step 4 are unpatched.
    # Repairing step 2 alone flips fail -> pass, yet reverse-undo (only step 2 unpatched)
    # does NOT reproduce failure -> must NOT convict only step 2; must fall back to ddmin
    # and recover BOTH [2, 4].
    steps = [
        _make_set_step("s1_init", "init", "ok", "ok"),
        _make_set_step("s2_flag_a", "bad_a", True, False),
        _make_set_step("s3_noop", "mid", "ok", "ok"),
        _make_set_step("s4_flag_b", "bad_b", True, False),
    ]
    agents = ["planner", "extractor", "formatter", "validator"]

    def evaluator(state: dict[str, Any]) -> bool:
        return not (bool(state.get("bad_a")) and bool(state.get("bad_b")))

    verdict = resolve_disagreement_by_intervention(
        steps,
        {},
        evaluator,
        candidate_steps=[2, 4],
        step_agents=agents,
    )
    assert verdict["status"] == "resolved_by_ddmin_fallback"
    assert verdict["fallback_used"] == "who_when_ddmin"
    assert verdict["fallback_reason"] == "reverse_undo_failed_conjunctive_or_masking"
    assert verdict["winner_steps"] == [2, 4]
    assert verdict["winner_agents"] == ["extractor", "validator"]
    assert verdict["who_when"]["diagnosis"]["mode"] == "ddmin_conjunctive"
    assert verdict["who_when"]["verified_1_minimal"] is True
    assert verdict["probes"][-1]["kind"] == "reverse_undo_check"
    assert verdict["probes"][-1]["reverse_reproduced_failure"] is False


def test_resolve_disagreement_falls_back_to_ddmin_on_disjunctive_or_multi_cause():
    # Disjunctive (OR) failure: fails when EITHER step 2 OR step 4 is unpatched.
    steps = [
        _make_set_step("s1_init", "init", "ok", "ok"),
        _make_set_step("s2_bug_a", "bad_a", True, False),
        _make_set_step("s3_noop", "mid", "ok", "ok"),
        _make_set_step("s4_bug_b", "bad_b", True, False),
    ]
    agents = ["planner", "extractor", "formatter", "validator"]

    def evaluator(state: dict[str, Any]) -> bool:
        return (not bool(state.get("bad_a"))) and (not bool(state.get("bad_b")))

    verdict = resolve_disagreement_by_intervention(
        steps,
        {},
        evaluator,
        candidate_steps=[2, 4],
        step_agents=agents,
    )
    assert verdict["status"] == "resolved_by_ddmin_fallback"
    assert verdict["fallback_used"] == "who_when_ddmin"
    assert verdict["winner_steps"] == [2, 4]
    assert verdict["winner_agents"] == ["extractor", "validator"]
    assert verdict["who_when"]["diagnosis"]["mode"] == "ddmin_disjunctive_repair"


def test_resolve_disagreement_baseline_already_passes_fail_closed():
    steps = [
        _make_set_step("s1", "x", 1, 1),
        _make_set_step("s2", "y", 2, 2),
    ]

    verdict = resolve_disagreement_by_intervention(
        steps,
        {},
        lambda st: True,
        candidate_steps=[1, 2],
        step_agents=["a", "b"],
    )
    assert verdict["status"] == "baseline_already_passes"
    assert verdict["interventions_used"] == 1
    assert verdict["winner_step"] is None
    assert verdict["winner_steps"] == []
    assert verdict["fallback_used"] is None
    assert len(verdict["probes"]) == 1


def test_resolve_disagreement_unresolved_when_all_repaired_still_fails():
    steps = [
        _make_set_step("s1", "x", 1, 2),
        _make_set_step("s2", "y", 3, 4),
    ]
    verdict = resolve_disagreement_by_intervention(
        steps,
        {},
        lambda st: False,
        candidate_steps=[1, 2],
        step_agents=["a", "b"],
    )
    assert verdict["status"] == "unresolved"
    assert verdict["fallback_used"] == "who_when_ddmin"
    assert verdict["winner_steps"] == []
    assert verdict["winner_agents"] == []


def test_invalid_inputs_raise_value_error():
    with pytest.raises(ValueError):
        analyze_locator_disagreement("not-a-dict")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        resolve_disagreement_by_intervention([], {}, lambda s: True, candidate_steps=[1])
