"""Counterexamples for role assignment and containment versus repair."""
from __future__ import annotations

from copy import deepcopy
import json
import xml.etree.ElementTree as ET

import pytest

from agentbisect.causal_dag import build_causal_dag_from_spans, render_causal_dag_svg
from agentbisect.causal_roles import analyze_causal_roles, min_cost_fix_recommendation


def _pipeline():
    # A different domain and different names from the Swarm example. Mutating
    # inputs deliberately to test isolation between counterfactual branches.
    def load(s):
        s["readings"].append(s["raw"])
        return s

    def calibrate(s):
        s["readings"].append(s["expected"])
        return s

    def convert(s):
        return dict(s, voltage=s["readings"][0] * 2)

    def valid(s):
        return s["voltage"] == s["expected"] * 2

    def emit(s):
        return dict(s, sent=s["approved"])

    def stage(name, run, check, *, fix=None, role="worker"):
        return dict(name=name, role=role, run=run, fix=fix or run, check=check)

    return [
        stage("config", lambda s: s, lambda s: not s["readings"]),
        stage("sensor", load, lambda s: s["readings"] == [s["expected"]], fix=calibrate),
        stage("scale", convert, valid),
        stage("trip", lambda s: dict(s, approved=True), lambda s: s["approved"] == valid(s),
              fix=lambda s: dict(s, approved=valid(s)), role="QA_Auditor"),
        stage("display", emit, lambda s: s["sent"] == s["approved"]),
    ]


def _evaluate(s):
    if not s["sent"]:
        return "blocked"
    return "correct" if s["voltage"] == s["expected"] * 2 else "unsafe"


def _state(raw=1, expected=3):
    return {"raw": raw, "expected": expected, "readings": [], "private": "do-not-export"}


def test_four_roles_isolated_actual_replay_and_safe_svg():
    steps, state, normal = _pipeline(), _state(), _state(7, 7)
    steps[2]["name"] = "<script>&"
    original = deepcopy([state, normal])
    result = analyze_causal_roles(steps, state, _evaluate, normal_states=[normal])
    assert result["status"] == "confirmed" and result["reverse_checked"] is True
    assert [node["role"] for node in result["nodes"]] == [
        "clean", "origin", "propagator", "missed_guard", "clean",
    ]
    evidence = [node["evidence"] for node in result["nodes"]]
    assert [e["single_fix_outcome"] for e in evidence] == [
        "unsafe", "correct", "unsafe", "blocked", "unsafe",
    ]
    assert [e["clean_input_passed"] for e in evidence] == [True, False, True, True, True]
    assert evidence[3]["normal_passed"] and evidence[3]["reverse_outcome"] == "unsafe"
    assert [state, normal] == original
    assert result == analyze_causal_roles(steps, state, _evaluate, normal_states=[normal])
    assert "do-not-export" not in json.dumps(result)
    assert result["dag"]["culprit_ids"] == ["step-2"]
    root = ET.fromstring(result["svg"])
    assert "<script>" not in result["svg"]
    for group, node, color in zip(root.findall("{*}g"), result["nodes"],
                                  ["#10b981", "#ef4444", "#f59e0b", "#a855f7", "#10b981"],
                                  strict=True):
        assert group.find("{*}rect").get("stroke") == color
        assert node["role"] in "".join(group.itertext())


@pytest.mark.parametrize("role", ["reviewer", "VERIFIER", "guard", "data-auditor"])
def test_guard_is_a_declared_duty_with_an_observed_effect(role):
    steps = _pipeline()
    steps[3]["role"] = role
    assert analyze_causal_roles(steps, _state(), _evaluate)["nodes"][3]["role"] == "missed_guard"
    steps[3]["fix"] = steps[3]["run"]
    assert analyze_causal_roles(steps, _state(), _evaluate)["nodes"][3]["role"] != "missed_guard"


def test_non_guard_cannot_be_labelled_by_its_name_or_by_blocking():
    steps = _pipeline()
    steps[3].update(name="reviewer", role="bodyguard")
    report = analyze_causal_roles(steps, _state(), _evaluate)
    assert report["nodes"][3]["role"] == "propagator"


def test_no_external_control_is_reported_as_unmeasured():
    result = analyze_causal_roles(_pipeline(), _state(), _evaluate)
    assert result["normal_count"] == 0
    assert all(row["evidence"]["normal_passed"] is None for row in result["nodes"])


def test_local_output_is_required_even_when_a_fix_forces_the_final_verdict():
    steps = _pipeline()
    steps[1]["fix"] = lambda s: dict(s, readings=[0], spoof=True)
    result = analyze_causal_roles(
        steps, _state(), lambda s: "correct" if s.get("spoof") else _evaluate(s),
    )
    assert result["all_fixed_outcome"] == "correct"
    assert result["status"] == "missing_fact" and not result["reverse_checked"]


def test_flaky_single_guard_fix_is_detected_even_when_fixed_path_is_stable():
    steps = _pipeline()
    fix = steps[3]["fix"]
    counter = iter(range(100))
    steps[3]["fix"] = lambda s: fix(s) if s["voltage"] == 6 else dict(fix(s), nonce=next(counter))
    result = analyze_causal_roles(steps, _state(), _evaluate)
    assert not result["stable"]
    assert result["status"] == "missing_fact" and result["dag"]["culprit_ids"] == []


def test_otel_roles_are_aligned_and_only_allowlisted_badges_are_rendered():
    dag = build_causal_dag_from_spans(
        [{"name": "source", "causal_role": "origin"}, {"name": "cross-check"},
         {"name": "untrusted\uffff", "causal_role": 'clean" onload="nope'}],
        who_when={"step_crs": [{"step": 2, "causal_role": "missed_guard"}]},
    )
    svg = render_causal_dag_svg(dag)
    groups = ET.fromstring(svg).findall("{*}g")
    assert [g.get("data-causal-role") for g in groups] == ["origin", "missed_guard", None]
    assert "onload" not in svg


@pytest.mark.parametrize("kind", ["lazy", "control_regression", "second_fault", "unchanged",
                                  "healthy", "flaky_fix", "flaky_baseline"])
def test_no_confirmation_without_stable_isolated_evidence(kind):
    steps = _pipeline()
    if kind == "lazy":
        steps[3]["fix"] = lambda s: dict(s, approved=False)
    elif kind == "control_regression":
        steps[3]["fix"] = lambda s: dict(s, approved=s["voltage"] == 6)
    elif kind == "second_fault":
        steps[2]["run"] = lambda s: dict(s, voltage=0)
    elif kind == "unchanged":
        steps[1]["fix"] = steps[1]["run"]
    elif kind == "healthy":
        steps[1]["run"] = steps[1]["fix"]
    elif kind.startswith("flaky"):
        key = "fix" if kind == "flaky_fix" else "run"
        original = steps[1][key]
        sequence = iter(range(1000))
        steps[1][key] = lambda s: dict(original(s), noise=next(sequence))
    result = analyze_causal_roles(steps, _state(), _evaluate, normal_states=[_state(7, 7)])
    assert result["status"] == "missing_fact" and result["reason"]
    assert result["reverse_checked"] is False
    assert all(n["role"] not in ("origin", "missed_guard") for n in result["nodes"])


def test_no_guessing_from_truthy_strings_or_unsupported_outcomes():
    with pytest.raises(ValueError):
        analyze_causal_roles([], {}, _evaluate)
    with pytest.raises(ValueError):
        analyze_causal_roles(_pipeline(), _state(), lambda s: "unknown")
    steps = _pipeline()
    steps[1]["check"] = lambda s: "false"
    with pytest.raises(TypeError):
        analyze_causal_roles(steps, _state(), _evaluate)


def test_recommendation_filters_before_comparing_cost_and_keeps_controls_separate():
    def candidate(name, lines, outcome, clean, all_gates=True):
        return dict(id=name, changed_lines=lines, outcome=outcome, source_clean=clean,
                    normal_passed=True, passed_all_four_gates=all_gates)

    root = candidate("origin", 4, "correct", True)
    guard = candidate("guard", 1, "blocked", False, False)
    defense = candidate("combined", 5, "correct", True)
    controls = [candidate("baseline", 0, "unsafe", False), candidate("refuse", 1, "blocked", False)]
    result = min_cost_fix_recommendation([*controls, defense, guard, root])
    assert (result["repair"], result["containment"], result["defense"]) == ("origin", "guard", "combined")
    assert min_cost_fix_recommendation([dict(root, changed_lines=6), defense])["repair"] == "combined"
    for invalid in (dict(root, normal_passed=False), dict(root, source_clean=False),
                    dict(root, changed_lines=-1), dict(root, passed_all_four_gates=False),
                    dict(root, outcome="blocked"), dict(root, normal_passed="false")):
        assert min_cost_fix_recommendation([invalid, *controls])["repair"] is None
    assert min_cost_fix_recommendation([dict(guard, normal_passed=False), *controls])["containment"] is None
