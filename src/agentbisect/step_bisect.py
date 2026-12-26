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


_BUDGET_EXHAUSTED = object()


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


def ddmin_factors(
    items: list[Any],
    oracle: Callable[[list[Any]], bool | dict[str, Any]],
    *,
    labels: dict[Any, str] | None = None,
    verify_minimality: bool = True,
    max_trials: int = 256,
    order_sensitive: bool = False,
    flaky_repeats: int = 1,
) -> dict[str, Any]:
    """Zeller's Generalized Delta Debugging (ddmin) for multi-cause attribution.

    Finds a 1-minimal subset S of `items` such that `oracle(S)` evaluates True,
    while `oracle([])` is False and `oracle(items)` is True. Every evaluated
    subset is memoized so identical subsets are never re-executed.
    """
    candidates = list(items)
    if not candidates:
        raise ValueError("items must be non-empty")
    if flaky_repeats < 1:
        raise ValueError("flaky_repeats must be >= 1")

    repeats = int(flaky_repeats)
    label_map = labels or {}
    cache: dict[Any, bool] = {}
    probes: list[dict[str, Any]] = []
    cache_hits = 0
    trials = 0
    budget_exhausted = False
    flaky_disagreements = 0

    def _cache_key(subset: list[Any]) -> Any:
        if order_sensitive:
            raw_key: Any = tuple(subset)
        else:
            try:
                raw_key = frozenset(subset)
            except TypeError:
                raw_key = tuple(subset)
        try:
            hash(raw_key)
            return raw_key
        except TypeError:
            return None

    def _label(x: Any) -> str:
        try:
            return label_map.get(x, str(x))
        except TypeError:
            return str(x)

    def _budget_result(subset: list[Any]) -> dict[str, Any]:
        return {
            "status": "budget_exhausted",
            "algorithm": "ddmin",
            "reason": "max_trials_exhausted",
            "minimal_factors": list(subset),
            "minimal_labels": [_label(x) for x in subset],
            "cardinality": len(subset),
            "is_multi_cause": len(subset) > 1,
            "verified_1_minimal": False,
            "budget_exhausted": True,
            "trials": trials,
            "cache_hits": cache_hits,
            "flaky_repeats": repeats,
            "flaky_disagreements": flaky_disagreements,
            "probes": probes,
        }

    def _eval(subset: list[Any], phase: str) -> Any:
        nonlocal cache_hits, trials, budget_exhausted, flaky_disagreements
        key = _cache_key(subset)
        if key is not None and key in cache:
            cache_hits += 1
            return cache[key]

        if repeats == 1:
            if trials >= max_trials:
                budget_exhausted = True
                return _BUDGET_EXHAUSTED
            trials += 1
            t0 = time.perf_counter()
            raw = oracle(list(subset))
            hit, detail = _normalize_outcome(raw)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            if key is not None:
                cache[key] = hit
            probes.append({
                "phase": phase,
                "subset": list(subset),
                "labels": [_label(x) for x in subset],
                "matched": hit,
                "detail": detail[:300],
                "elapsed_ms": elapsed_ms,
            })
            return hit

        votes: list[bool] = []
        vote_details: list[str] = []
        t0 = time.perf_counter()
        for _ in range(repeats):
            if trials >= max_trials:
                budget_exhausted = True
                return _BUDGET_EXHAUSTED
            trials += 1
            raw = oracle(list(subset))
            v_hit, v_detail = _normalize_outcome(raw)
            votes.append(v_hit)
            if v_detail:
                vote_details.append(v_detail)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        true_votes = sum(votes)
        false_votes = len(votes) - true_votes
        disagreement = true_votes > 0 and false_votes > 0
        if disagreement:
            flaky_disagreements += 1
        hit = true_votes > false_votes
        detail = vote_details[0] if vote_details else ""
        if key is not None:
            cache[key] = hit
        probes.append({
            "phase": phase,
            "subset": list(subset),
            "labels": [_label(x) for x in subset],
            "matched": hit,
            "detail": detail[:300],
            "elapsed_ms": elapsed_ms,
            "votes": votes,
            "true_votes": true_votes,
            "false_votes": false_votes,
            "disagreement": disagreement,
        })
        return hit

    # Boundary verification (Fail-Closed: never fabricate causes if boundaries break)
    empty_res = _eval([], "boundary_empty")
    if empty_res is _BUDGET_EXHAUSTED:
        return _budget_result([])
    if empty_res:
        return {
            "status": "missing_fact",
            "algorithm": "ddmin",
            "reason": "predicate_holds_for_empty_set",
            "minimal_factors": [],
            "minimal_labels": [],
            "cardinality": 0,
            "is_multi_cause": False,
            "verified_1_minimal": False,
            "budget_exhausted": False,
            "trials": trials,
            "cache_hits": cache_hits,
            "flaky_repeats": repeats,
            "flaky_disagreements": flaky_disagreements,
            "probes": probes,
        }
    full_res = _eval(candidates, "boundary_full")
    if full_res is _BUDGET_EXHAUSTED:
        return _budget_result([])
    if not full_res:
        return {
            "status": "missing_fact",
            "algorithm": "ddmin",
            "reason": "predicate_does_not_hold_for_full_set",
            "minimal_factors": [],
            "minimal_labels": [],
            "cardinality": 0,
            "is_multi_cause": False,
            "verified_1_minimal": False,
            "budget_exhausted": False,
            "trials": trials,
            "cache_hits": cache_hits,
            "flaky_repeats": repeats,
            "flaky_disagreements": flaky_disagreements,
            "probes": probes,
        }

    subset = list(candidates)
    n = 2
    while len(subset) >= 2 and not budget_exhausted:
        chunk_size = len(subset) // n
        remainder = len(subset) % n
        chunks: list[list[Any]] = []
        offset = 0
        for i in range(n):
            sz = chunk_size + (1 if i < remainder else 0)
            if sz > 0:
                chunks.append(subset[offset : offset + sz])
                offset += sz

        reduced = False
        # 1. Try narrowing directly to a single chunk
        for ch in chunks:
            res = _eval(ch, "ddmin_chunk")
            if res is _BUDGET_EXHAUSTED:
                budget_exhausted = True
                break
            if res:
                subset = ch
                n = 2
                reduced = True
                break
        if budget_exhausted:
            break
        if reduced:
            continue

        # 2. Try removing each chunk (complement)
        if n > 2 or len(chunks) > 1:
            for idx in range(len(chunks)):
                comp = [item for j, ch in enumerate(chunks) if j != idx for item in ch]
                if not comp:
                    continue
                res = _eval(comp, "ddmin_complement")
                if res is _BUDGET_EXHAUSTED:
                    budget_exhausted = True
                    break
                if res:
                    subset = comp
                    n = max(n - 1, 2)
                    reduced = True
                    break
        if budget_exhausted:
            break
        if reduced:
            continue

        # 3. Increase granularity until single-element checks finish
        if n < len(subset):
            n = min(len(subset), 2 * n)
        else:
            break

    if budget_exhausted:
        return _budget_result(subset)

    verified_1_minimal = False
    if verify_minimality and subset:
        all_drop_clear = True
        for i in range(len(subset)):
            dropped = subset[:i] + subset[i + 1 :]
            drop_res = _eval(dropped, "verify_1_minimal")
            if drop_res is _BUDGET_EXHAUSTED:
                return _budget_result(subset)
            if drop_res:
                all_drop_clear = False
                break
        if all_drop_clear:
            repro_res = _eval(subset, "verify_minimal_repro")
            if repro_res is _BUDGET_EXHAUSTED:
                return _budget_result(subset)
            verified_1_minimal = bool(repro_res)

    return {
        "status": "found",
        "algorithm": "ddmin",
        "reason": "",
        "minimal_factors": list(subset),
        "minimal_labels": [_label(x) for x in subset],
        "cardinality": len(subset),
        "is_multi_cause": len(subset) > 1,
        "verified_1_minimal": verified_1_minimal,
        "budget_exhausted": False,
        "trials": trials,
        "cache_hits": cache_hits,
        "flaky_repeats": repeats,
        "flaky_disagreements": flaky_disagreements,
        "probes": probes,
    }


def diagnose_stateful_pipeline(
    steps: list[tuple[str, Callable[[dict[str, Any]], dict[str, Any]], Callable[[dict[str, Any]], dict[str, Any]]]],
    initial_state: dict[str, Any],
    evaluator: Callable[[dict[str, Any]], bool | dict[str, Any]],
    *,
    verify_stability: bool = True,
    fallback_ddmin: bool = True,
) -> dict[str, Any]:
    """Unified O(log K) step bisect with automatic ddmin fallback for multi-cause failures.

    1. Runs `bisect_stateful_pipeline` in O(log K) forks.
    2. When a single step `hi` is nominated, validates both:
       - Conjunctive sufficiency: leaving ONLY `hi` unpatched still fails;
       - Repair sufficiency: repairing ONLY `hi` eliminates the failure.
    3. If either check fails (AND-interaction or OR-redundant multi-cause) or bisect
       detects non-monotonicity, automatically switches to Zeller's `ddmin_factors`
       to isolate the exact 1-minimal fault-triggering or repair combination.
    """
    bisect_res = bisect_stateful_pipeline(
        steps, initial_state, evaluator, verify_stability=verify_stability
    )
    k = len(steps)
    labels = {i + 1: steps[i][0] for i in range(k)}

    def _run_with_unpatched(unpatched_1based: set[int]) -> tuple[bool, str]:
        state = copy.deepcopy(initial_state)
        for idx, (_name, unpatched_fn, repaired_fn) in enumerate(steps, start=1):
            fn = unpatched_fn if idx in unpatched_1based else repaired_fn
            state = copy.deepcopy(fn(copy.deepcopy(state)))
        return _normalize_outcome(evaluator(state))

    if bisect_res["status"] == "found":
        hi = int(bisect_res["culprit_step"])
        # Check A: Does leaving ONLY `hi` unpatched reproduce the failure?
        only_hi_passed, _ = _run_with_unpatched({hi})
        # Check B: Does repairing ONLY `hi` eliminate the failure?
        fix_hi_passed, _ = _run_with_unpatched(set(range(1, k + 1)) - {hi})

        if (not only_hi_passed) and fix_hi_passed:
            return {
                **bisect_res,
                "mode": "single_step_bisect",
                "culprit_steps": [hi],
                "culprit_labels": [labels[hi]],
                "is_multi_cause": False,
                "verified_1_minimal": True,
                "budget_exhausted": False,
                "ddmin": None,
            }

        if not fallback_ddmin:
            return {
                **bisect_res,
                "mode": "single_step_bisect_unverified",
                "budget_exhausted": False,
                "ddmin": None,
            }

        # Conjunctive (AND) multi-cause: `hi` alone did NOT fail -> find 1-minimal unpatched combo that fails
        if only_hi_passed:
            dd = ddmin_factors(
                list(range(1, k + 1)),
                lambda subset: not _run_with_unpatched(set(subset))[0],
                labels=labels,
                verify_minimality=True,
            )
            dd_exhausted = bool(dd.get("budget_exhausted"))
            dd_status = dd["status"]
            return {
                "status": dd_status,
                "mode": "ddmin_conjunctive",
                "reason": dd["reason"],
                "culprit_step": bisect_res["culprit_step"],
                "culprit_steps": dd["minimal_factors"],
                "culprit_labels": dd["minimal_labels"],
                "is_multi_cause": dd["is_multi_cause"],
                "verified_1_minimal": False if dd_status == "budget_exhausted" else dd["verified_1_minimal"],
                "budget_exhausted": dd_exhausted,
                "total_steps": k,
                "binary_search_forks": bisect_res["binary_search_forks"],
                "ddmin_trials": dd["trials"],
                "bisect": bisect_res,
                "ddmin": dd,
            }

        # Disjunctive (OR) redundant faults: fixing `hi` alone did NOT pass -> find 1-minimal repair set
        dd_rep = ddmin_factors(
            list(range(1, k + 1)),
            lambda repair_subset: _run_with_unpatched(set(range(1, k + 1)) - set(repair_subset))[0],
            labels=labels,
            verify_minimality=True,
        )
        dd_rep_exhausted = bool(dd_rep.get("budget_exhausted"))
        dd_rep_status = dd_rep["status"]
        return {
            "status": dd_rep_status,
            "mode": "ddmin_disjunctive_repair",
            "reason": dd_rep["reason"],
            "culprit_step": bisect_res["culprit_step"],
            "culprit_steps": dd_rep["minimal_factors"],
            "culprit_labels": dd_rep["minimal_labels"],
            "is_multi_cause": dd_rep["is_multi_cause"],
            "verified_1_minimal": False if dd_rep_status == "budget_exhausted" else dd_rep["verified_1_minimal"],
            "budget_exhausted": dd_rep_exhausted,
            "total_steps": k,
            "binary_search_forks": bisect_res["binary_search_forks"],
            "ddmin_trials": dd_rep["trials"],
            "bisect": bisect_res,
            "ddmin": dd_rep,
        }

    # Non-monotonic boundary fallback -> attempt ddmin directly
    if fallback_ddmin and bisect_res.get("reason") == "non_monotonic_or_flaky_at_culprit_boundary":
        dd = ddmin_factors(
            list(range(1, k + 1)),
            lambda subset: not _run_with_unpatched(set(subset))[0],
            labels=labels,
            verify_minimality=True,
        )
        dd_exhausted = bool(dd.get("budget_exhausted"))
        dd_status = dd["status"]
        return {
            "status": dd_status,
            "mode": "ddmin_non_monotonic_fallback",
            "reason": dd["reason"],
            "culprit_step": None,
            "culprit_steps": dd["minimal_factors"],
            "culprit_labels": dd["minimal_labels"],
            "is_multi_cause": dd["is_multi_cause"],
            "verified_1_minimal": False if dd_status == "budget_exhausted" else dd["verified_1_minimal"],
            "budget_exhausted": dd_exhausted,
            "total_steps": k,
            "binary_search_forks": bisect_res.get("binary_search_forks", 0),
            "ddmin_trials": dd["trials"],
            "bisect": bisect_res,
            "ddmin": dd,
        }

    return {
        **bisect_res,
        "mode": "bisect_unresolved",
        "culprit_steps": [],
        "culprit_labels": [],
        "budget_exhausted": False,
        "ddmin": None,
    }


def time_travel_intervene(
    steps: list[tuple[str, Callable[[dict[str, Any]], dict[str, Any]], Callable[[dict[str, Any]], dict[str, Any]]]],
    initial_state: dict[str, Any],
    evaluator: Callable[[dict[str, Any]], bool | dict[str, Any]],
    *,
    step_index: int,
    state_patch: dict[str, Any] | None = None,
    use_repaired_step: bool = False,
    custom_step_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Fork from checkpoint before `step_index` (1-based), apply one intervention, and replay tail."""
    if not steps:
        raise ValueError("steps must be non-empty")
    k = len(steps)
    idx = int(step_index)
    if idx < 1 or idx > k:
        raise ValueError(f"step_index must be within 1..{k}, got {idx}")

    t0 = time.perf_counter()
    checkpoints: list[dict[str, Any]] = [copy.deepcopy(initial_state)]
    cur = copy.deepcopy(initial_state)
    for _name, unpatched_fn, _repaired_fn in steps:
        cur = copy.deepcopy(unpatched_fn(copy.deepcopy(cur)))
        checkpoints.append(copy.deepcopy(cur))
    baseline_final_state = cur
    baseline_passed, baseline_detail = _normalize_outcome(evaluator(copy.deepcopy(baseline_final_state)))

    before_step_state = copy.deepcopy(checkpoints[idx - 1])
    step_label, unpatched_fn, repaired_fn = steps[idx - 1]
    if custom_step_fn is not None:
        after_step_state = copy.deepcopy(custom_step_fn(copy.deepcopy(before_step_state)))
    elif use_repaired_step:
        after_step_state = copy.deepcopy(repaired_fn(copy.deepcopy(before_step_state)))
    else:
        after_step_state = copy.deepcopy(unpatched_fn(copy.deepcopy(before_step_state)))
    if state_patch:
        for pk, pv in state_patch.items():
            after_step_state[pk] = copy.deepcopy(pv)

    tail = copy.deepcopy(after_step_state)
    for _n, tail_unpatched, _tail_repaired in steps[idx:]:
        tail = copy.deepcopy(tail_unpatched(copy.deepcopy(tail)))
    intervened_final_state = tail
    intervened_passed, intervened_detail = _normalize_outcome(evaluator(copy.deepcopy(intervened_final_state)))

    all_keys = sorted(set(baseline_final_state.keys()) | set(intervened_final_state.keys()))
    changed_keys = [
        key for key in all_keys
        if baseline_final_state.get(key) != intervened_final_state.get(key)
    ]

    return {
        "step_index": idx,
        "step_label": step_label,
        "baseline_passed": baseline_passed,
        "baseline_detail": baseline_detail[:300],
        "intervened_passed": intervened_passed,
        "intervened_detail": intervened_detail[:300],
        "flipped_to_pass": (not baseline_passed) and intervened_passed,
        "before_step_state": before_step_state,
        "after_step_state": after_step_state,
        "baseline_final_state": baseline_final_state,
        "intervened_final_state": intervened_final_state,
        "changed_keys": changed_keys,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _state_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    delta: dict[str, Any] = {}
    for key in sorted(set(before.keys()) | set(after.keys())):
        if before.get(key) != after.get(key):
            delta[key] = {"before": before.get(key), "after": after.get(key)}
    return delta


def attribute_who_and_when(
    steps: list[tuple[str, Callable[[dict[str, Any]], dict[str, Any]], Callable[[dict[str, Any]], dict[str, Any]]]],
    initial_state: dict[str, Any],
    evaluator: Callable[[dict[str, Any]], bool | dict[str, Any]],
    *,
    step_agents: list[str] | None = None,
    verify_stability: bool = True,
) -> dict[str, Any]:
    """Compute Who&When attribution, Causal Responsibility Scores (CRS), and contrastive pairs."""
    if not steps:
        raise ValueError("steps must be non-empty")
    k = len(steps)
    agents = [
        str(step_agents[i]) if step_agents and i < len(step_agents) else f"agent_{i + 1}"
        for i in range(k)
    ]

    diag = diagnose_stateful_pipeline(
        steps, initial_state, evaluator, verify_stability=verify_stability, fallback_ddmin=True
    )
    culprit_steps = [int(s) for s in (diag.get("culprit_steps") or [])]
    culprit_set = set(culprit_steps)
    mode = str(diag.get("mode") or "")

    def _run_with_unpatched(unpatched_1based: set[int]) -> tuple[bool, dict[str, Any]]:
        st = copy.deepcopy(initial_state)
        for idx, (_nm, u_fn, r_fn) in enumerate(steps, start=1):
            fn = u_fn if idx in unpatched_1based else r_fn
            st = copy.deepcopy(fn(copy.deepcopy(st)))
        ok, _ = _normalize_outcome(evaluator(copy.deepcopy(st)))
        return ok, st

    all_steps = set(range(1, k + 1))
    joint_flip_ok, _ = _run_with_unpatched(all_steps - culprit_set) if culprit_set else (False, {})
    joint_reverse_fail = (not _run_with_unpatched(culprit_set)[0]) if (culprit_set and mode != "ddmin_disjunctive_repair") else (
        (not _run_with_unpatched(all_steps)[0]) if culprit_set else False
    )

    step_crs: list[dict[str, Any]] = []
    for idx in range(1, k + 1):
        label = steps[idx - 1][0]
        agent = agents[idx - 1]
        if idx in culprit_set:
            if len(culprit_set) == 1:
                crs = 1.0 if (joint_flip_ok and joint_reverse_fail) else 0.75
            else:
                # Marginal necessity inside minimal set S
                if mode == "ddmin_disjunctive_repair":
                    # Removing idx from repair set lets fault reappear
                    dropped_repair_fails = not _run_with_unpatched((all_steps - culprit_set) | {idx})[0]
                    marginal = 1.0 if dropped_repair_fails else 0.0
                else:
                    # Removing idx from unpatched culprit set clears conjunctive fault
                    dropped_unpatched_passes = _run_with_unpatched(culprit_set - {idx})[0]
                    marginal = 1.0 if dropped_unpatched_passes else 0.0
                crs = round((0.5 / len(culprit_set)) + (0.5 * marginal), 4)
        else:
            # Non-member check: does single-step fix flip the full failure on its own?
            solo_fix_ok, _ = _run_with_unpatched(all_steps - {idx})
            crs = 0.25 if solo_fix_ok and mode != "single_step_bisect" else 0.0
        step_crs.append({
            "step": idx,
            "label": label,
            "agent": agent,
            "is_culprit": idx in culprit_set,
            "crs": crs,
        })

    # Normalize CRS shares to sum to 1.0 (or all 0.0 when raw total is 0)
    raw_crs_total = sum(row["crs"] for row in step_crs)
    if raw_crs_total > 0.0:
        norm_vals = [round(row["crs"] / raw_crs_total, 4) for row in step_crs]
        diff = round(1.0 - sum(norm_vals), 4)
        if diff != 0.0:
            max_idx = max(range(len(norm_vals)), key=lambda i: step_crs[i]["crs"])
            norm_vals[max_idx] = round(norm_vals[max_idx] + diff, 4)
        for row, nv in zip(step_crs, norm_vals):
            row["crs_normalized"] = nv
    else:
        for row in step_crs:
            row["crs_normalized"] = 0.0

    # Contrastive pairs (wrong_step -> minimal_corrected_step) on clean prefix
    clean_prefix_states: list[dict[str, Any]] = [copy.deepcopy(initial_state)]
    pcur = copy.deepcopy(initial_state)
    for _nm, _u_fn, r_fn in steps:
        pcur = copy.deepcopy(r_fn(copy.deepcopy(pcur)))
        clean_prefix_states.append(copy.deepcopy(pcur))

    contrastive_pairs: list[dict[str, Any]] = []
    for idx in culprit_steps:
        label, u_fn, r_fn = steps[idx - 1]
        base_in = clean_prefix_states[idx - 1]
        wrong_out = copy.deepcopy(u_fn(copy.deepcopy(base_in)))
        fixed_out = copy.deepcopy(r_fn(copy.deepcopy(base_in)))
        contrastive_pairs.append({
            "step": idx,
            "agent": agents[idx - 1],
            "label": label,
            "wrong_delta": _state_delta(base_in, wrong_out),
            "corrected_delta": _state_delta(base_in, fixed_out),
        })

    # Aggregate agent-level CRS
    agent_scores: dict[str, float] = {}
    agent_norm_scores: dict[str, float] = {}
    for row in step_crs:
        ag = row["agent"]
        agent_scores[ag] = round(agent_scores.get(ag, 0.0) + row["crs"], 4)
        agent_norm_scores[ag] = round(agent_norm_scores.get(ag, 0.0) + row["crs_normalized"], 4)
    ranked_agents = sorted(
        (
            {
                "agent": ag,
                "crs_total": sc,
                "crs_normalized_total": agent_norm_scores[ag],
            }
            for ag, sc in agent_scores.items()
        ),
        key=lambda x: (-x["crs_total"], x["agent"]),
    )
    who_agents = list(dict.fromkeys(agents[idx - 1] for idx in culprit_steps))
    who_agent = who_agents[0] if len(who_agents) == 1 else (ranked_agents[0]["agent"] if ranked_agents else None)
    minimality = round(1.0 / len(culprit_steps), 4) if (culprit_steps and diag.get("verified_1_minimal")) else 0.0

    return {
        "status": diag.get("status"),
        "mode": mode,
        "who_agent": who_agent,
        "who_agents": who_agents,
        "when_steps": culprit_steps,
        "when_labels": [steps[i - 1][0] for i in culprit_steps],
        "verified_1_minimal": bool(diag.get("verified_1_minimal")),
        "task_recovered": bool(joint_flip_ok),
        "reverse_check_reproduced": bool(joint_reverse_fail),
        "minimality_score": minimality,
        "crs_methodology": (
            "crs is a Marginal Causal Responsibility Score in [0, 1] combining "
            "minimal-set cardinality share and leave-one-out marginal necessity; "
            "under conjunctive multi-cause failures, raw crs values may sum to > 1.0. "
            "crs_normalized rescales raw crs to sum to 1.0 (or 0.0 when all are zero). "
            "This is NOT a full Monte Carlo Shapley value."
        ),
        "step_crs": step_crs,
        "agent_responsibility": ranked_agents,
        "contrastive_pairs": contrastive_pairs,
        "diagnosis": diag,
    }


def _make_set_step(name: str, key: str, bad_val: Any, good_val: Any):
    def _bad(s: dict[str, Any]) -> dict[str, Any]:
        s[key] = copy.deepcopy(bad_val)
        return s

    def _good(s: dict[str, Any]) -> dict[str, Any]:
        s[key] = copy.deepcopy(good_val)
        return s

    return (name, _bad, _good)


def run_whowhen_attribution_benchmark() -> dict[str, Any]:
    """Evaluate Who&When + CRS active intervention vs last-step heuristic across 6 multi-agent scenarios."""
    scenarios: list[dict[str, Any]] = [
        {
            "id": "S1_single_stale_cache",
            "steps": [
                _make_set_step("fetch_index", "index_ok", True, True),
                _make_set_step("cache_lookup", "cache_fresh", False, True),
                _make_set_step("draft_report", "drafted", True, True),
                _make_set_step("deliver_final", "delivered", True, True),
            ],
            "agents": ["planner", "cache_worker", "writer", "delivery_agent"],
            "evaluator": lambda s: bool(s.get("cache_fresh")),
            "gt_steps": [2],
            "gt_agents": ["cache_worker"],
        },
        {
            "id": "S2_single_scope_drop",
            "steps": [
                _make_set_step("parse_request", "parsed", True, True),
                _make_set_step("handoff_filter", "scope_kept", False, True),
                _make_set_step("tool_execute", "executed", True, True),
                _make_set_step("deliver_final", "delivered", True, True),
            ],
            "agents": ["router", "handoff_agent", "executor", "delivery_agent"],
            "evaluator": lambda s: bool(s.get("scope_kept")),
            "gt_steps": [2],
            "gt_agents": ["handoff_agent"],
        },
        {
            "id": "S3_single_sql_commit_miss",
            "steps": [
                _make_set_step("plan_sql", "sql_ready", True, True),
                _make_set_step("build_cte", "cte_ok", True, True),
                _make_set_step("commit_guard", "committed", False, True),
                _make_set_step("deliver_final", "delivered", True, True),
            ],
            "agents": ["planner", "sql_builder", "db_worker", "delivery_agent"],
            "evaluator": lambda s: bool(s.get("committed")),
            "gt_steps": [3],
            "gt_agents": ["db_worker"],
        },
        {
            "id": "S4_conjunctive_cache_and_auth",
            "steps": [
                _make_set_step("init_ctx", "ctx_ok", True, True),
                _make_set_step("cache_check", "stale_cache", True, False),
                _make_set_step("summarize", "summary_ok", True, True),
                _make_set_step("auth_recheck", "auth_skipped", True, False),
                _make_set_step("deliver_final", "delivered", True, True),
            ],
            "agents": ["planner", "cache_worker", "writer", "auth_guard", "delivery_agent"],
            "evaluator": lambda s: not (bool(s.get("stale_cache")) and bool(s.get("auth_skipped"))),
            "gt_steps": [2, 4],
            "gt_agents": ["cache_worker", "auth_guard"],
        },
        {
            "id": "S5_conjunctive_retry_and_lock",
            "steps": [
                _make_set_step("load_job", "job_ok", True, True),
                _make_set_step("retry_gate", "dup_retry", True, False),
                _make_set_step("lock_service", "lock_bypassed", True, False),
                _make_set_step("format_out", "formatted", True, True),
                _make_set_step("deliver_final", "delivered", True, True),
            ],
            "agents": ["planner", "retry_worker", "lock_guard", "writer", "delivery_agent"],
            "evaluator": lambda s: not (bool(s.get("dup_retry")) and bool(s.get("lock_bypassed"))),
            "gt_steps": [2, 3],
            "gt_agents": ["retry_worker", "lock_guard"],
        },
        {
            "id": "S6_disjunctive_dual_leak",
            "steps": [
                _make_set_step("load_doc", "doc_ok", True, True),
                _make_set_step("comment_strip", "comment_leaked", True, False),
                _make_set_step("hidden_sheet_strip", "sheet_leaked", True, False),
                _make_set_step("deliver_final", "delivered", True, True),
            ],
            "agents": ["reader", "comment_guard", "sheet_guard", "delivery_agent"],
            "evaluator": lambda s: (not bool(s.get("comment_leaked"))) and (not bool(s.get("sheet_leaked"))),
            "gt_steps": [2, 3],
            "gt_agents": ["comment_guard", "sheet_guard"],
        },
    ]

    details: list[dict[str, Any]] = []
    base_agent_ok = 0
    base_step_ok = 0
    ab_agent_ok = 0
    ab_step_ok = 0
    ab_recovered = 0
    min_scores: list[float] = []

    for sc in scenarios:
        k = len(sc["steps"])
        last_step = [k]
        last_agent = [sc["agents"][-1]]
        b_ag = set(last_agent) == set(sc["gt_agents"])
        b_st = set(last_step) == set(sc["gt_steps"])
        base_agent_ok += int(b_ag)
        base_step_ok += int(b_st)

        res = attribute_who_and_when(
            sc["steps"],
            {},
            sc["evaluator"],
            step_agents=sc["agents"],
            verify_stability=True,
        )
        a_ag = set(res["who_agents"]) == set(sc["gt_agents"])
        a_st = set(res["when_steps"]) == set(sc["gt_steps"])
        ab_agent_ok += int(a_ag)
        ab_step_ok += int(a_st)
        ab_recovered += int(res["task_recovered"])
        min_scores.append(res["minimality_score"])

        details.append({
            "id": sc["id"],
            "mode": res["mode"],
            "ground_truth_steps": sc["gt_steps"],
            "ground_truth_agents": sc["gt_agents"],
            "baseline_pred_steps": last_step,
            "baseline_pred_agents": last_agent,
            "agentbisect_pred_steps": res["when_steps"],
            "agentbisect_pred_agents": res["who_agents"],
            "task_recovered": res["task_recovered"],
            "verified_1_minimal": res["verified_1_minimal"],
            "minimality_score": res["minimality_score"],
        })

    n = len(scenarios)
    return {
        "benchmark": "whowhen-crs-v1",
        "benchmark_scope": "synthetic_deterministic_6_scenarios",
        "scope_note": (
            "6-scenario offline synthetic deterministic attribution smoke benchmark "
            "(NOT external ICML Who&When 127-case LLM benchmark)."
        ),
        "total_scenarios": n,
        "baseline_last_step_heuristic": {
            "acc_agent": round(base_agent_ok / n, 4),
            "acc_step": round(base_step_ok / n, 4),
            "task_recovery_rate": 0.0,
        },
        "agentbisect_active_intervention": {
            "acc_agent": round(ab_agent_ok / n, 4),
            "acc_step": round(ab_step_ok / n, 4),
            "task_recovery_rate": round(ab_recovered / n, 4),
            "avg_minimality_score": round(sum(min_scores) / n, 4),
            "behavioral_drift": 0.0,
        },
        "scenarios": details,
    }
