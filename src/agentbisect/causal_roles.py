"""Counterfactual roles for an ordered pipeline of deterministic state transforms.

Inputs and checkpoints are copied. Callbacks must be replay-safe: no external
side effects, live model calls or dependence on wall time. State never goes in
the public report, only local verdicts and delivery outcomes do.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from copy import deepcopy
import re
from typing import Any

from .causal_dag import build_causal_dag_from_who_when, render_causal_dag_svg
from .step_bisect import time_travel_intervene

__all__ = ["analyze_causal_roles", "min_cost_fix_recommendation"]

State = dict[str, Any]
_GUARD = re.compile(r"(?:^|[^a-z0-9])(?:guard|reviewer|auditor|verifier)(?:$|[^a-z0-9])", re.I)


def _checked(fn: Callable, check: Callable) -> Callable:
    """Carry local checks through step_bisect without exposing them to business code."""
    def apply(frame: State) -> State:
        state = fn(deepcopy(frame["state"]))
        if not isinstance(state, dict):
            raise TypeError("run and fix must return a state dict")
        ok = check(deepcopy(state))
        if not isinstance(ok, bool):
            raise TypeError("check must return a bool")
        return {"state": deepcopy(state), "checks": (*frame["checks"], ok)}

    return apply


def _classify(rows: list[dict[str, Any]]) -> str:
    """Only assign roles when the entire decomposition has a coherent witness."""
    origins = []
    for row in rows:
        e = row["evidence"]
        if e["normal_passed"] is False:
            return "normal_control_failed"
        if not e["clean_input_passed"]:
            if (e["baseline_passed"] or e["single_fix_outcome"] != "correct"
                    or not e["single_fix_all_passed"]):
                return "isolated_repair_insufficient"
            origins.append(row)
    if len(origins) != 1:
        return "no_unique_origin"

    origin = origins[0]
    if any(not r["evidence"]["baseline_passed"] for r in rows[:origin["step"] - 1]):
        return "origin_input_not_clean"
    for row in rows:
        e = row["evidence"]
        if row is origin:
            row["role"] = "origin"
        elif e["baseline_passed"]:
            row["role"] = "clean"
        elif not e["guard_duty"]:
            row["role"] = "propagator"
        elif e["single_fix_outcome"] == "blocked" and e["single_fix_passed"]:
            row["role"] = "missed_guard"
        else:
            return "guard_interception_unproven"
    return ""


def analyze_causal_roles(
    steps: Sequence[dict[str, Any]],
    initial_state: State,
    evaluator: Callable[[State], str],
    *,
    normal_states: Sequence[State] = (),
) -> dict[str, Any]:
    """Run single-step forks, fixed-prefix tests and explicit undo replays.

    Each step supplies name, role (declared duty), run(state), fix(state) and
    check(output_state). The last checks the local business contract, including
    whether a guard correctly rejected invalid input. The final evaluator must
    distinguish 'blocked' from 'correct' and 'unsafe'. Provide normal_states for
    independent regression controls in addition to the all-fixed clean path.
    With no such controls, normal_passed is null, never an inferred pass.
    """
    if not steps:
        raise ValueError("steps must be non-empty")
    chain, rows = [], []
    for i, step in enumerate(steps, 1):
        if not isinstance(step.get("name"), str) or not step["name"].strip():
            raise ValueError(f"step {i} requires a nonempty name")
        duty = step.get("role", "")
        if not isinstance(duty, str) or not all(callable(step.get(k)) for k in ("run", "fix", "check")):
            raise TypeError(f"step {i} requires a string role and callable run, fix and check")
        chain.append((
            step["name"], _checked(step["run"], step["check"]), _checked(step["fix"], step["check"]),
        ))
        rows.append({"step": i, "name": step["name"], "declared_role": duty, "role": "unresolved",
                     "evidence": {"guard_duty": bool(_GUARD.search(duty))}})

    def evaluate(frame: State) -> dict[str, Any]:
        outcome = evaluator(deepcopy(frame["state"]))
        if outcome not in ("correct", "blocked", "unsafe"):
            raise ValueError("evaluator must return 'correct', 'blocked' or 'unsafe'")
        return {"passed": outcome == "correct", "detail": outcome}

    def replay(state: State, *, fix_all: bool = False, fix_step: int = 0):
        frames = [{"state": deepcopy(state), "checks": ()}]
        for index, (_, run, fix) in enumerate(chain, 1):
            frames.append((fix if fix_all or fix_step == index else run)(frames[-1]))
        return frames, evaluate(frames[-1])["detail"]

    baseline, outcome = replay(initial_state)
    fixed, fixed_outcome = replay(initial_state, fix_all=True)
    controls = [replay(s) for s in normal_states]
    stable = (
        replay(initial_state) == (baseline, outcome)
        and replay(initial_state, fix_all=True) == (fixed, fixed_outcome)
        and controls == [replay(s) for s in normal_states]
    )
    for idx, row in enumerate(rows):
        step = idx + 1
        # Replay the original operation on a known-good prefix. The downstream
        # contract is checked separately on the one-step intervention.
        on_clean = chain[idx][1](fixed[idx])
        fork = time_travel_intervene(
            chain, baseline[0], evaluate, step_index=step, use_repaired_step=True,
        )
        single, single_outcome = replay(initial_state, fix_step=step)
        normal_forks = [replay(s, fix_step=step) for s in normal_states]
        reverse, reverse_outcome = replay(initial_state)
        stable = stable and (
            on_clean == chain[idx][1](fixed[idx])
            and fork["baseline_final_state"] == baseline[-1]
            and fork["baseline_detail"] == outcome
            and fork["before_step_state"] == baseline[idx]
            and fork["after_step_state"] == single[step]
            and fork["intervened_final_state"] == single[-1]
            and fork["intervened_detail"] == single_outcome
            and single[:step] == baseline[:step]
            and normal_forks == [replay(s, fix_step=step) for s in normal_states]
            and (reverse, reverse_outcome) == (baseline, outcome)
        )
        row["evidence"].update({
            "baseline_passed": baseline[step]["checks"][-1],
            "clean_input_passed": on_clean["checks"][-1],
            "single_fix_passed": single[step]["checks"][-1],
            "single_fix_all_passed": all(single[-1]["checks"]),
            "single_fix_outcome": single_outcome,
            "reverse_outcome": reverse_outcome,
            "normal_passed": None if not controls else all(
                result == "correct" and all(frames[-1]["checks"])
                for frames, result in controls + normal_forks
            ),
        })

    if not stable:
        reason = "non_deterministic_trajectory"
    elif outcome != "unsafe":
        reason = "baseline_not_unsafe"
    elif fixed_outcome != "correct" or not all(fixed[-1]["checks"]):
        reason = "clean_path_unverified"
    else:
        reason = _classify(rows)
    if reason:
        for row in rows:
            row["role"] = "unresolved"
    dag = build_causal_dag_from_who_when({"step_crs": [
        {"step": r["step"], "label": r["name"], "agent": r["declared_role"],
         "is_culprit": r["role"] == "origin", "causal_role": r["role"]}
        for r in rows
    ]})
    return {
        "status": "missing_fact" if reason else "confirmed", "reason": reason,
        "baseline_outcome": outcome, "all_fixed_outcome": fixed_outcome,
        "normal_count": len(controls), "stable": stable, "reverse_checked": not reason,
        "nodes": rows, "dag": dag, "svg": render_causal_dag_svg(dag),
    }


def min_cost_fix_recommendation(candidates: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Rank measured patch_compete results by changed lines within each goal.

    A guard can contain an incident while failing a gate requiring successful
    delivery. It never qualifies as a repair. Controls cannot win any category.
    """
    costs = {}
    repairs = []
    containment = defense = None
    for row in candidates:
        name = row.get("id")
        if name not in ("origin", "guard", "combined"):
            continue
        if name in costs:
            raise ValueError(f"duplicate candidate id: {name}")
        lines = row.get("changed_lines")
        if type(lines) is not int or lines < 0:
            continue
        costs[name] = lines
        if row.get("normal_passed") is not True:
            continue
        if name == "guard":
            if row.get("outcome") == "blocked" and row.get("source_clean") is False:
                containment = name
        elif (row.get("outcome") == "correct" and row.get("source_clean") is True
              and row.get("passed_all_four_gates") is True):
            repairs.append(name)
            if name == "combined":
                defense = name
    repair = min(repairs, key=lambda key: (costs[key], key != "origin"), default=None)
    return {"repair": repair, "containment": containment, "defense": defense, "changed_lines": costs}
