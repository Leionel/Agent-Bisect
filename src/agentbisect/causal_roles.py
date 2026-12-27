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
from .step_bisect import ddmin_factors, time_travel_intervene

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


def _classify(rows: list[dict[str, Any]], joint: set[int]) -> str:
    """Only assign roles when the entire decomposition has a coherent witness."""
    origins = []
    for row in rows:
        e = row["evidence"]
        if e["normal_passed"] is False:
            return "normal_control_failed"
        if not e["clean_input_passed"]:
            isolated = e["single_fix_outcome"] == "correct" and e["single_fix_all_passed"]
            if e["baseline_passed"] or not (isolated or row["step"] in joint):
                return "isolated_repair_insufficient"
            origins.append(row)
    if len(origins) != 1 and (not joint or joint != {r["step"] for r in origins}):
        return "no_unique_origin"

    origin = origins[0]
    if any(not r["evidence"]["baseline_passed"] for r in rows[:origin["step"] - 1]):
        return "origin_input_not_clean"
    for row in rows:
        e = row["evidence"]
        if row in origins:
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
    equivalent: Callable[[State, State], bool] | None = None,
    checkpoints: Sequence[State] | None = None,
) -> dict[str, Any]:
    """Run single-step forks, fixed-prefix tests and explicit undo replays.

    Each step supplies name, role (declared duty), run(state), fix(state) and
    check(output_state). The last checks the local business contract, including
    whether a guard correctly rejected invalid input. The final evaluator must
    distinguish 'blocked' from 'correct' and 'unsafe'. Provide normal_states for
    independent regression controls in addition to the all-fixed clean path.
    With no such controls, normal_passed is null, never an inferred pass.

    A boolean is_guard overrides the legacy duty-name heuristic. equivalent
    may ignore volatile business fields, never verdicts or local checks.
    checkpoints holds the observed input and each observed output in order.
    Each fork starts at the actual pre-step snapshot and must agree with a
    full replay. Multiple local faults require a verified 1-minimal repair set.
    """
    if not steps:
        raise ValueError("steps must be non-empty")
    if checkpoints is not None and (len(checkpoints) != len(steps) + 1
                                    or not all(isinstance(s, dict) for s in checkpoints)):
        raise ValueError("checkpoints must contain the input and one output per step")

    def same_state(left, right):
        if equivalent is None:
            return left == right
        value = equivalent(deepcopy(left), deepcopy(right))
        if not isinstance(value, bool):
            raise TypeError("equivalent must return a bool")
        return value

    def same_frame(left, right):
        return left["checks"] == right["checks"] and same_state(left["state"], right["state"])

    def same_trial(left, right):
        return left[1] == right[1] and all(same_frame(a, b) for a, b in zip(left[0], right[0], strict=True))

    chain, rows = [], []
    for i, step in enumerate(steps, 1):
        if not isinstance(step.get("name"), str) or not step["name"].strip():
            raise ValueError(f"step {i} requires a nonempty name")
        duty = step.get("role", "")
        if not isinstance(duty, str) or not all(callable(step.get(k)) for k in ("run", "fix", "check")):
            raise TypeError(f"step {i} requires a string role and callable run, fix and check")
        is_guard = step.get("is_guard", bool(_GUARD.search(duty)))
        if not isinstance(is_guard, bool):
            raise TypeError(f"step {i} requires a boolean is_guard")
        chain.append((
            step["name"], _checked(step["run"], step["check"]), _checked(step["fix"], step["check"]),
        ))
        rows.append({"step": i, "name": step["name"], "declared_role": duty, "role": "unresolved",
                     "evidence": {"guard_duty": is_guard}})

    def evaluate(frame: State) -> dict[str, Any]:
        outcome = evaluator(deepcopy(frame["state"]))
        if outcome not in ("correct", "blocked", "unsafe"):
            raise ValueError("evaluator must return 'correct', 'blocked' or 'unsafe'")
        return {"passed": outcome == "correct", "detail": outcome}

    def replay(state: State, fixes=()):
        frames = [{"state": deepcopy(state), "checks": ()}]
        for index, (_, run, fix) in enumerate(chain, 1):
            frames.append((fix if index in fixes else run)(frames[-1]))
        return frames, evaluate(frames[-1])["detail"]

    all_steps = range(1, len(chain) + 1)
    baseline, outcome = replay(initial_state)
    fixed, fixed_outcome = replay(initial_state, all_steps)
    controls = [replay(s) for s in normal_states]
    stable = (
        same_trial(replay(initial_state), (baseline, outcome))
        and same_trial(replay(initial_state, all_steps), (fixed, fixed_outcome))
        and all(same_trial(trial, replay(s)) for s, trial in zip(normal_states, controls))
    )
    if checkpoints is not None:
        for idx, (frame, observed) in enumerate(zip(baseline, checkpoints, strict=True)):
            # Validate each link independently, including its local contract.
            if not same_state(frame["state"], observed):
                raise ValueError(f"checkpoint {idx} does not match replay")
            frame["state"] = deepcopy(observed)
            if idx and (not same_frame(chain[idx - 1][1](baseline[idx - 1]), frame)
                        or steps[idx - 1]["check"](deepcopy(observed)) is not frame["checks"][-1]):
                raise ValueError(f"checkpoint {idx} does not match the preceding handoff")
        if evaluate(baseline[-1])["detail"] != outcome:
            raise ValueError("observed outcome disagrees with replay")
    for idx, row in enumerate(rows):
        step = idx + 1
        # Replay the original operation on a known-good prefix. The downstream
        # contract is checked separately on the one-step intervention.
        on_clean = chain[idx][1](fixed[idx])
        fork = time_travel_intervene(
            chain[idx:], baseline[idx], evaluate, step_index=1, use_repaired_step=True,
        )
        single, single_outcome = replay(initial_state, (step,))
        normal_forks = [replay(s, (step,)) for s in normal_states]
        reverse, reverse_outcome = replay(initial_state)
        stable = stable and (
            same_frame(on_clean, chain[idx][1](fixed[idx]))
            and same_frame(fork["baseline_final_state"], baseline[-1])
            and fork["baseline_detail"] == outcome
            and same_frame(fork["before_step_state"], baseline[idx])
            and same_frame(fork["after_step_state"], single[step])
            and same_frame(fork["intervened_final_state"], single[-1])
            and fork["intervened_detail"] == single_outcome
            and all(same_frame(a, b) for a, b in zip(single[:step], baseline[:step]))
            and all(same_trial(t, replay(s, (step,))) for s, t in zip(normal_states, normal_forks))
            and same_trial((reverse, reverse_outcome), (baseline, outcome))
        )
        row["evidence"].update({
            "baseline_passed": baseline[step]["checks"][-1],
            "clean_input_passed": on_clean["checks"][-1],
            "single_fix_passed": fork["after_step_state"]["checks"][-1],
            "single_fix_all_passed": all(fork["intervened_final_state"]["checks"]),
            "single_fix_outcome": fork["intervened_detail"],
            "reverse_outcome": reverse_outcome,
            "normal_passed": None if not controls else all(
                result == "correct" and all(frames[-1]["checks"])
                for frames, result in controls + normal_forks
            ),
        })

    multi = None
    joint: set[int] = set()
    suspects = [r["step"] for r in rows if not r["evidence"]["clean_input_passed"]]
    if (stable and outcome == "unsafe" and fixed_outcome == "correct"
            and all(fixed[-1]["checks"]) and len(suspects) > 1):
        def repaired(indices):
            nonlocal stable
            trial = replay(initial_state, indices)
            stable = stable and same_trial(trial, replay(initial_state, indices))
            return trial[1] == "correct" and all(trial[0][-1]["checks"])

        result = ddmin_factors(suspects, repaired, labels={i: rows[i-1]["name"] for i in suspects})
        multi = {k: result[k] for k in ("algorithm", "status", "minimal_factors",
                                        "verified_1_minimal", "trials", "budget_exhausted")}
        if result["verified_1_minimal"] and set(result["minimal_factors"]) == set(suspects):
            # Losing one repair must restore the unsafe delivery, not merely
            # fail a local contract or trigger a safe block.
            joint = set(suspects)
            for state in normal_states:
                trial = replay(state, joint)
                stable = stable and same_trial(trial, replay(state, joint))
                if trial[1] != "correct" or not all(trial[0][-1]["checks"]):
                    joint = set()
                    break
            for index in sorted(joint):
                trial = replay(initial_state, joint - {index})
                stable = stable and same_trial(trial, replay(initial_state, joint - {index}))
                rows[index-1]["evidence"]["withdraw_one_outcome"] = trial[1]
                if trial[1] != "unsafe" or trial[0][index]["checks"][-1]:
                    joint = set()
                    break

    if not stable:
        reason = "non_deterministic_trajectory"
    elif outcome != "unsafe":
        reason = "baseline_not_unsafe"
    elif fixed_outcome != "correct" or not all(fixed[-1]["checks"]):
        reason = "clean_path_unverified"
    else:
        reason = _classify(rows, joint)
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
        "multi_cause": multi, "checkpoint_count": len(steps) if checkpoints is not None else 0,
        "nodes": rows, "dag": dag, "svg": render_causal_dag_svg(dag),
    }


def min_cost_fix_recommendation(candidates: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Rank measured patch_compete results by changed lines within each goal.

    A guard can contain an incident while failing a gate requiring successful
    delivery. It never qualifies as a repair. Controls cannot win any category.
    """
    costs = {}
    repairs, containment, defense = [], [], []
    categories = {"origin": "repair", "repair": "repair", "guard": "containment",
                  "missed_guard": "containment", "containment": "containment",
                  "combined": "defense", "defense": "defense"}
    seen = set()
    for row in candidates:
        name = row.get("id")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("candidate id must be a nonempty string")
        if name in seen:
            raise ValueError(f"duplicate candidate id: {name}")
        seen.add(name)
        # The id fallback supports pre-category recordings only. Explicit
        # controls always stay out, including a control named "origin".
        kind = row.get("category") or row.get("target_role") or name
        if kind in ("baseline", "control", "lazy_control", "refuse", "withdrawn"):
            continue
        category = categories.get(kind) or categories.get(row.get("target_role"))
        if not category:
            continue
        lines = row.get("changed_lines")
        if type(lines) is not int or lines < 0:
            continue
        costs[name] = lines
        if row.get("normal_passed") is not True or row.get("anti_gaming_blocked"):
            continue
        if category == "containment":
            if row.get("outcome") == "blocked" and row.get("source_clean") is False:
                containment.append((lines, name))
        elif (row.get("outcome") == "correct" and row.get("source_clean") is True
              and row.get("passed_all_four_gates") is True):
            repairs.append((lines, category != "repair", name))
            if category == "defense":
                defense.append((lines, name))
    return {"repair": min(repairs)[-1] if repairs else None,
            "containment": min(containment)[-1] if containment else None,
            "defense": min(defense)[-1] if defense else None, "changed_lines": costs}
