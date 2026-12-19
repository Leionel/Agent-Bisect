"""O(log K) Trajectory Step Bisect for multi-step agent executions.

Pure Python standard library core: pinpoints the exact culprit step k in a K-step
stateful trajectory where state contamination begins, with explicit non-monotonic /
flaky detection that reports `missing_fact` instead of fabricating a root cause.
"""
from __future__ import annotations

import copy
import math
import time
from typing import Any, Callable


def _normalize_outcome(res: bool | dict[str, Any]) -> tuple[bool, str]:
    if isinstance(res, dict):
        return bool(res.get("passed")), str(res.get("detail") or "")
    return bool(res), ""


def bisect_steps(
    total_steps: int,
    run_from_step: Callable[[int, bool], bool | dict[str, Any]],
    *,
    step_labels: list[str] | None = None,
    verify_stability: bool = True,
) -> dict[str, Any]:
    """Locate the exact 1-based culprit step in O(log K) trajectory forks.

    `run_from_step(diverge_after_step, apply_fix)` forks from the checkpoint after
    `diverge_after_step` (0 <= diverge_after_step <= total_steps) and runs the
    remaining steps `diverge_after_step + 1 .. total_steps` with repair applied
    when `apply_fix=True`.

    Invariant for monotonic contamination:
      - diverge_after_step=0, apply_fix=True  -> PASS (repair from start avoids bug)
      - diverge_after_step=K, apply_fix=False -> FAIL (unpatched full trajectory fails)
    """
    k = int(total_steps)
    if k < 1:
        raise ValueError(f"total_steps must be >= 1, got {k}")

    labels = list(step_labels) if step_labels else [f"step_{i}" for i in range(1, k + 1)]
    if len(labels) < k:
        labels.extend(f"step_{i}" for i in range(len(labels) + 1, k + 1))

    probes: list[dict[str, Any]] = []

    def _probe(diverge_after: int, apply_fix: bool, phase: str) -> bool:
        t0 = time.perf_counter()
        raw = run_from_step(diverge_after, apply_fix)
        passed, detail = _normalize_outcome(raw)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        probes.append({
            "phase": phase,
            "diverge_after_step": diverge_after,
            "apply_fix": apply_fix,
            "passed": passed,
            "detail": detail[:300],
            "elapsed_ms": elapsed_ms,
        })
        return passed

    # 1. Verify monotonic boundary conditions
    start_pass = _probe(0, True, "boundary_fix_all")
    end_pass = _probe(k, False, "boundary_unpatched")

    if verify_stability:
        # Repeat boundary check once to detect non-deterministic flakiness immediately
        start_pass_2 = _probe(0, True, "stability_fix_all")
        end_pass_2 = _probe(k, False, "stability_unpatched")
        if start_pass != start_pass_2 or end_pass != end_pass_2:
            return {
                "status": "missing_fact",
                "reason": "non_deterministic_flaky_trajectory",
                "culprit_step": None,
                "culprit_label": None,
                "total_steps": k,
                "binary_search_forks": 0,
                "probes": probes,
            }

    if not start_pass:
        return {
            "status": "missing_fact",
            "reason": "repair_does_not_fix_from_step_0",
            "culprit_step": None,
            "culprit_label": None,
            "total_steps": k,
            "binary_search_forks": 0,
            "probes": probes,
        }
    if end_pass:
        return {
            "status": "missing_fact",
            "reason": "baseline_trajectory_already_passes",
            "culprit_step": None,
            "culprit_label": None,
            "total_steps": k,
            "binary_search_forks": 0,
            "probes": probes,
        }

    # 2. Binary search in O(log K) forks
    lo = 0  # PASS: contamination happens strictly after `lo`
    hi = k  # FAIL: contamination happens at or before `hi`
    forks = 0
    while hi - lo > 1:
        mid = (lo + hi) // 2
        forks += 1
        if _probe(mid, True, "bisect_fork"):
            lo = mid
        else:
            hi = mid

    # 3. Optional stability confirmation around the isolated culprit boundary (lo vs hi)
    if verify_stability:
        check_lo = _probe(lo, True, "stability_culprit_before")
        check_hi = _probe(hi, True, "stability_culprit_at")
        if not check_lo or check_hi:
            return {
                "status": "missing_fact",
                "reason": "non_monotonic_or_flaky_at_culprit_boundary",
                "culprit_step": None,
                "culprit_label": None,
                "total_steps": k,
                "binary_search_forks": forks,
                "probes": probes,
            }

    return {
        "status": "found",
        "reason": "",
        "culprit_step": hi,
        "culprit_label": labels[hi - 1],
        "clean_prefix_steps": lo,
        "total_steps": k,
        "binary_search_forks": forks,
        "theoretical_max_forks": math.ceil(math.log2(max(2, k))),
        "probes": probes,
    }


def bisect_stateful_pipeline(
    steps: list[tuple[str, Callable[[dict[str, Any]], dict[str, Any]], Callable[[dict[str, Any]], dict[str, Any]]]],
    initial_state: dict[str, Any],
    evaluator: Callable[[dict[str, Any]], bool | dict[str, Any]],
    *,
    verify_stability: bool = True,
) -> dict[str, Any]:
    """Record per-step checkpoints of an unpatched K-step pipeline and bisect the culprit step.

    Each item in `steps` is `(step_name, unpatched_fn, repaired_fn)`.
    """
    if not steps:
        raise ValueError("steps must be non-empty")

    # Record baseline checkpoints 0..K (equivalent to snapshot_every=1)
    checkpoints: list[dict[str, Any]] = [copy.deepcopy(initial_state)]
    cur = copy.deepcopy(initial_state)
    for _name, unpatched_fn, _repaired_fn in steps:
        cur = copy.deepcopy(unpatched_fn(copy.deepcopy(cur)))
        checkpoints.append(copy.deepcopy(cur))

    def _run_from_step(diverge_after: int, apply_fix: bool) -> bool | dict[str, Any]:
        state = copy.deepcopy(checkpoints[diverge_after])
        for idx in range(diverge_after, len(steps)):
            _name, unpatched_fn, repaired_fn = steps[idx]
            fn = repaired_fn if apply_fix else unpatched_fn
            state = copy.deepcopy(fn(copy.deepcopy(state)))
        return evaluator(state)

    result = bisect_steps(
        len(steps),
        _run_from_step,
        step_labels=[name for name, _, _ in steps],
        verify_stability=verify_stability,
    )
    result["checkpoints_recorded"] = len(checkpoints)
    return result
