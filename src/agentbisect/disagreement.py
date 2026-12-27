"""Multi-locator disagreement diagnosis and active-intervention adjudicator.

Pure Python standard library (zero third-party dependencies).
Combines deterministic offline locators (`signal`, `upstream`, and optional
external/LLM candidates) under an explicit honesty policy: never fabricate a
weighted black-box vote when locators disagree. Instead, surface the exact
disagreement, rank union candidates upstream-first, synthesize discriminating
experiments starting at the earliest upstream candidate step S_min, and resolve
disagreement on executable pipelines via minimal isolated interventions with
reverse-undo verification and seamless `who_when_ddmin` fallback.
"""
from __future__ import annotations

import copy
from typing import Any, Callable

from .step_bisect import _normalize_outcome, attribute_who_and_when
from .experiment_planner import select_discriminating_experiment
from .upstream import predict_upstream_attribution
from .whowhen_adapter import predict_signal_attribution

__all__ = [
    "analyze_locator_disagreement",
    "resolve_disagreement_by_intervention",
]


def _valid_step(value: Any, step_count: int) -> int | None:
    """Return a 1-based step index within 1..step_count, or None."""
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= step_count:
        return value
    return None


def _dedup_steps(raw_steps: list[Any], step_count: int, *, limit: int | None = None) -> list[int]:
    out: list[int] = []
    seen: set[int] = set()
    for item in raw_steps:
        step = _valid_step(item, step_count)
        if step is not None and step not in seen:
            seen.add(step)
            out.append(step)
            if limit is not None and len(out) >= limit:
                break
    return out


def _extract_step_actors(steps: list[Any]) -> dict[int, str]:
    actors: dict[int, str] = {}
    for idx, step in enumerate(steps, start=1):
        if isinstance(step, dict):
            s_idx = step.get("step_index")
            key = s_idx if (isinstance(s_idx, int) and not isinstance(s_idx, bool) and s_idx >= 1) else idx
            actor = str(step.get("actor") or f"agent_{key}").strip() or f"agent_{key}"
            actors[key] = actor
        else:
            actors[idx] = f"agent_{idx}"
    return actors


def _summarize_signal_locator(
    sig: dict[str, Any],
    *,
    step_count: int,
    step_actors: dict[int, str],
) -> dict[str, Any]:
    """Summarize `predict_signal_attribution` without counting zero-signal fallback as evidence."""
    has_fallback = bool(sig.get("fallback"))
    raw_score = float(sig.get("signal_score") or 0.0)
    top_step = None if (has_fallback or raw_score <= 0.0) else _valid_step(sig.get("predicted_step"), step_count)

    if top_step is None:
        reason = "; ".join(str(x) for x in (sig.get("evidence") or [])) or "no_error_signal_detected"
        return {
            "locator": "signal",
            "top_step": None,
            "top_agent": None,
            "top3_steps": [],
            "reason": reason,
            "abstained": True,
        }

    scored = [
        row
        for row in (sig.get("step_scores") or [])
        if isinstance(row, dict) and float(row.get("raw_score") or 0.0) > 0.0
    ]
    scored.sort(key=lambda r: (-float(r.get("attribution_score") or 0.0), int(r.get("step_index") or 0)))
    top3_steps = _dedup_steps([top_step, *[r.get("step_index") for r in scored]], step_count, limit=3)
    top_agent_raw = sig.get("predicted_agent")
    top_agent = (
        str(top_agent_raw).strip()
        if isinstance(top_agent_raw, str) and top_agent_raw.strip()
        else step_actors.get(top_step)
    )
    reason = "; ".join(str(x) for x in (sig.get("evidence") or [])) or "deterministic_signal_detected"
    return {
        "locator": "signal",
        "top_step": top_step,
        "top_agent": top_agent,
        "top3_steps": top3_steps,
        "reason": reason,
        "abstained": False,
    }


def _summarize_upstream_locator(
    up: dict[str, Any],
    *,
    step_count: int,
    step_actors: dict[int, str],
) -> dict[str, Any]:
    """Summarize `predict_upstream_attribution` output."""
    top_step = (
        None
        if up.get("status") == "insufficient_evidence"
        else _valid_step(up.get("predicted_step"), step_count)
    )
    if top_step is None:
        return {
            "locator": "upstream",
            "top_step": None,
            "top_agent": None,
            "top3_steps": [],
            "reason": "insufficient_evidence",
            "abstained": True,
        }

    raw_cands = [
        c.get("step")
        for c in (up.get("candidates") or [])
        if isinstance(c, dict)
    ]
    top3_steps = _dedup_steps([top_step, *raw_cands], step_count, limit=3)
    top_agent_raw = up.get("predicted_agent")
    top_agent = (
        str(top_agent_raw).strip()
        if isinstance(top_agent_raw, str) and top_agent_raw.strip()
        else step_actors.get(top_step)
    )
    reason = "; ".join(str(x) for x in (up.get("evidence") or [])) or "upstream_handoff_candidate"
    return {
        "locator": "upstream",
        "top_step": top_step,
        "top_agent": top_agent,
        "top3_steps": top3_steps,
        "reason": reason,
        "abstained": False,
    }


def _summarize_extra_candidate(
    item: dict[str, Any],
    *,
    index: int,
    step_count: int,
    step_actors: dict[int, str],
) -> dict[str, Any]:
    locator = str(item.get("locator") or f"external_{index}").strip() or f"external_{index}"
    raw_step = item.get("predicted_step") if "predicted_step" in item else item.get("top_step")
    top_step = _valid_step(raw_step, step_count)

    raw_top_steps = item.get("top_steps")
    if raw_top_steps is None:
        raw_top_steps = item.get("top3_steps")
    extra_list = list(raw_top_steps) if isinstance(raw_top_steps, (list, tuple)) else []

    if top_step is not None:
        top3_steps = _dedup_steps([top_step, *extra_list], step_count, limit=3)
        raw_agent = item.get("predicted_agent")
        top_agent = (
            str(raw_agent).strip()
            if isinstance(raw_agent, str) and raw_agent.strip()
            else step_actors.get(top_step)
        )
    else:
        top3_steps = _dedup_steps(extra_list, step_count, limit=3)
        top_agent = None

    reason = str(item.get("reason") or "").strip() or ("insufficient_evidence" if top_step is None else "external_candidate")
    return {
        "locator": locator,
        "top_step": top_step,
        "top_agent": top_agent,
        "top3_steps": top3_steps,
        "reason": reason,
        "abstained": top_step is None,
    }


def _build_discriminating_experiments(
    union_candidate_steps: list[int],
    locators: list[dict[str, Any]],
    step_actors: dict[int, str],
) -> list[dict[str, Any]]:
    """Build upstream-first discriminating intervention plans for conflicting candidates."""
    if not union_candidate_steps:
        return []

    proposed_by_map: dict[int, list[str]] = {s: [] for s in union_candidate_steps}
    agent_hint: dict[int, str] = {}
    for loc in locators:
        name = loc["locator"]
        ts = loc["top_step"]
        if ts in proposed_by_map and name not in proposed_by_map[ts]:
            proposed_by_map[ts].append(name)
        if ts is not None and loc.get("top_agent") and ts not in agent_hint:
            agent_hint[ts] = str(loc["top_agent"])
        for s in loc.get("top3_steps") or []:
            if s in proposed_by_map and name not in proposed_by_map[s]:
                proposed_by_map[s].append(name)

    experiments: list[dict[str, Any]] = []
    total = len(union_candidate_steps)
    for pos, step in enumerate(union_candidate_steps):
        agent = step_actors.get(step) or agent_hint.get(step) or f"agent_{step}"
        earlier = union_candidate_steps[:pos]
        downstream = union_candidate_steps[pos + 1 :]
        is_earliest = pos == 0

        if is_earliest:
            downstream_str = ", ".join(f"S{d}" for d in downstream) if downstream else "下游步骤"
            intervention = (
                f"保持 {downstream_str} 与输入不变，只替换最上游候选 S_min=S{step}（{agent}）并重放。"
                "如果恢复通过，只撤销这一次替换，检查原故障能否复现。"
            )
            if_passes = (
                f"若撤销后复现同一故障，支持 S{step} 的改动足以修复本次输入。"
                f"仍需对照 {downstream_str}，不能据此排除多因或替代修复。"
            )
            next_step_label = f"S{downstream[0]}" if downstream else "who_when_ddmin"
            if_fails = (
                f"排除“仅由最上游 S{step} 单步引入导致下游连锁报错”的假设；"
                f"将排查范围收缩至下游候选 {downstream_str} 自身缺陷、并发多因（AND/OR）交互或未覆盖步骤，"
                f"下一步顺次干预 {next_step_label}。"
            )
        else:
            earlier_str = ", ".join(f"S{e}" for e in earlier)
            intervention = (
                f"当上游候选 {earlier_str} 单独修复均未能恢复任务时，隔离干预步骤 S{step}（{agent}）："
                f"仅将 S{step} 替换为修复实现、其余保持原状重放；若通过则执行反向撤销验证以确认单步充分性。"
            )
            if_passes = (
                f"若撤销后再现同一故障，支持 S{step} 的单步修复有效。"
                f"仍需检查与 {earlier_str} 的交互。"
            )
            if pos + 1 < total:
                next_s = union_candidate_steps[pos + 1]
                if_fails = (
                    f"排除 S{step}（{agent}）为独立单步根因，顺次推进至下一候选步 S{next_s}；"
                    f"若全部竞争候选均不能单步恢复，则无缝回退至 who_when_ddmin。"
                )
            else:
                if_fails = (
                    f"全部竞争候选步（{', '.join(f'S{x}' for x in union_candidate_steps)}）单独修复均无法恢复任务，"
                    f"说明存在并发多因（AND/OR）交互或全部静态定位器均猜偏，立即回退 who_when_ddmin 查找最小根因集合。"
                )

        experiments.append({
            "priority": pos + 1,
            "step": step,
            "agent": agent,
            "proposed_by": list(proposed_by_map.get(step, [])),
            "is_earliest_upstream": is_earliest,
            "intervention": intervention,
            "if_passes_conclusion": if_passes,
            "if_still_fails_conclusion": if_fails,
        })

    return experiments


def analyze_locator_disagreement(
    record: dict[str, Any],
    *,
    extra_candidates: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run complementary static locators and honestly diagnose agreement vs disagreement.

    Never fabricates a weighted score to force a guess when locators disagree.
    Returns one of four explicit statuses:
      - ``consensus``: >=2 locators emitted a valid top step and all agree.
      - ``disagreement_requires_intervention``: >=2 distinct valid top steps exist.
      - ``single_locator_candidate``: exactly 1 locator emitted a valid top step.
      - ``insufficient_evidence``: no locator emitted a valid top step.
    """
    if not isinstance(record, dict):
        raise ValueError("record must be a dict")

    steps = record.get("steps")
    step_list = steps if isinstance(steps, list) else []
    step_count = len(step_list)
    step_actors = _extract_step_actors(step_list)

    sig_pred = predict_signal_attribution(record)
    up_pred = predict_upstream_attribution(record)

    locators: list[dict[str, Any]] = [
        _summarize_signal_locator(sig_pred, step_count=step_count, step_actors=step_actors),
        _summarize_upstream_locator(up_pred, step_count=step_count, step_actors=step_actors),
    ]

    if extra_candidates:
        for idx, item in enumerate(extra_candidates, start=1):
            if not isinstance(item, dict):
                continue
            locators.append(
                _summarize_extra_candidate(
                    item, index=idx, step_count=step_count, step_actors=step_actors
                )
            )

    active_locators = [loc for loc in locators if loc["top_step"] is not None]
    unique_top_steps = sorted({int(loc["top_step"]) for loc in active_locators})

    candidate_pool: set[int] = set()
    for loc in locators:
        if loc["top_step"] is not None:
            candidate_pool.add(int(loc["top_step"]))
        for s in loc["top3_steps"]:
            candidate_pool.add(int(s))
    union_candidate_steps = sorted(candidate_pool)

    agreed_step: int | None = None
    agreed_agent: str | None = None

    if not active_locators:
        status = "insufficient_evidence"
        rationale = "所有定位器均未检出有效候选步骤，保持诚实弃权，不进行猜测。"
    elif len(active_locators) == 1:
        only = active_locators[0]
        status = "single_locator_candidate"
        rationale = (
            f"仅单个定位器（{only['locator']}）给出候选步 S{only['top_step']}，"
            f"缺乏独立定位器交叉印证，建议通过可执行隔离干预验证后再下结论。"
        )
    elif len(unique_top_steps) == 1:
        status = "consensus"
        agreed_step = unique_top_steps[0]
        agreed_agent = step_actors.get(agreed_step) or active_locators[0].get("top_agent")
        names = ", ".join(loc["locator"] for loc in active_locators)
        rationale = (
            f"全部有效定位器（{names}）首选一致指向 S{agreed_step}（{agreed_agent}），"
            f"静态口径无分歧。"
        )
    else:
        status = "disagreement_requires_intervention"
        votes = ", ".join(f"{loc['locator']}->S{loc['top_step']}" for loc in active_locators)
        rationale = (
            f"两种线索指向不同步骤（{votes}）。先单独干预上游候选 S{union_candidate_steps[0]}，再检查下游。"
        )

    discriminating_experiments = (
        _build_discriminating_experiments(union_candidate_steps, locators, step_actors)
        if status == "disagreement_requires_intervention"
        else []
    )

    recommendation = None
    if discriminating_experiments:
        # Unit cost counts changed steps, not model tokens or elapsed time.
        # Each competing single-source explanation makes one positive prediction.
        probes = [{"exp_id": f"step_{e['step']:08d}", "description": e["intervention"],
                   "cost": 1, "requires_llm": False} for e in discriminating_experiments]
        competing = [{"hyp_id": f"S{step}", "predictions": {
            p["exp_id"]: step == e["step"] for p, e in zip(probes, discriminating_experiments)
        }} for step in union_candidate_steps]
        best = select_discriminating_experiment(competing, probes)["selected"]
        if best:
            recommendation = {
                "step": int(best["exp_id"].split("_")[-1]),
                "description": best["description"], "changed_steps": int(best["cost"]),
                "distinguished_pairs": best["distinguished_pairs"], "total_pairs": best["total_pairs"],
                "assumption": "按单步故障假设比较，成本只计算改动步数。同成本时先查上游。尚未执行干预。",
            }

    return {
        "status": status,
        "recommended_experiment": recommendation,
        "step_count": step_count,
        "agreed_step": agreed_step,
        "agreed_agent": agreed_agent,
        "locator_count": len(locators),
        "active_locator_count": len(active_locators),
        "locators": locators,
        "union_candidate_steps": union_candidate_steps,
        "earliest_candidate_step": union_candidate_steps[0] if union_candidate_steps else None,
        "discriminating_experiments": discriminating_experiments,
        "requires_intervention": status == "disagreement_requires_intervention",
        "rationale": rationale,
    }


def resolve_disagreement_by_intervention(
    steps: list[tuple[str, Callable[[dict[str, Any]], dict[str, Any]], Callable[[dict[str, Any]], dict[str, Any]]]],
    initial_state: dict[str, Any],
    evaluator: Callable[[dict[str, Any]], bool | dict[str, Any]],
    *,
    candidate_steps: list[int],
    step_agents: list[str] | None = None,
    verify_stability: bool = True,
) -> dict[str, Any]:
    """Adjudicate conflicting candidate steps on an executable pipeline via minimal interventions.

    Protocol:
      1. Run full unpatched baseline. If it already passes, fail closed (`baseline_already_passes`).
      2. Deduplicate, bounds-filter (1..len(steps)), and sort `candidate_steps` ascending
         (upstream-first). For each candidate `s`, repair ONLY `s` and replay:
           - If the outcome flips from fail -> pass, run reverse undo verification
             (leave ONLY `s` unpatched, all others repaired).
           - If reverse undo reproduces the failure (`reverse_checked=True`), adjudicate
             immediately as `resolved_by_intervention` and eliminate all other candidates.
           - If reverse undo does NOT reproduce the failure (`reverse_checked=False`),
             step `s` is necessary but not sufficient alone (conjunctive multi-cause / masking);
             do not falsely blame a single step—fall back seamlessly to `who_when_ddmin`.
      3. If no candidate yields a verified single-step resolution, invoke
         `attribute_who_and_when(..., verify_stability=verify_stability)` and return
         `resolved_by_ddmin_fallback` (or `unresolved` if `who_when` cannot isolate).
    """
    if not steps:
        raise ValueError("steps must be non-empty")

    k = len(steps)
    agents = [
        str(step_agents[i]) if step_agents and i < len(step_agents) else f"agent_{i + 1}"
        for i in range(k)
    ]
    labels = [steps[i][0] for i in range(k)]
    all_steps = set(range(1, k + 1))

    ordered_candidates = sorted({
        s
        for s in (candidate_steps or [])
        if isinstance(s, int) and not isinstance(s, bool) and 1 <= s <= k
    })

    def _run_with_unpatched(unpatched_1based: set[int]) -> tuple[bool, str]:
        state = copy.deepcopy(initial_state)
        for idx, (_name, unpatched_fn, repaired_fn) in enumerate(steps, start=1):
            fn = unpatched_fn if idx in unpatched_1based else repaired_fn
            state = copy.deepcopy(fn(copy.deepcopy(state)))
        return _normalize_outcome(evaluator(copy.deepcopy(state)))

    probes: list[dict[str, Any]] = []
    interventions_used = 0

    # 1. Full unpatched baseline
    base_ok, base_detail = _run_with_unpatched(all_steps)
    interventions_used += 1
    probes.append({
        "kind": "baseline_unpatched_all",
        "step": None,
        "agent": None,
        "label": None,
        "repaired_steps": [],
        "unpatched_steps": sorted(all_steps),
        "passed": base_ok,
        "detail": base_detail,
    })

    if base_ok:
        return {
            "status": "baseline_already_passes",
            "winner_step": None,
            "winner_steps": [],
            "winner_agent": None,
            "winner_agents": [],
            "winner_label": None,
            "winner_labels": [],
            "reverse_checked": False,
            "ordered_candidates": ordered_candidates,
            "eliminated_steps": [],
            "probes": probes,
            "interventions_used": interventions_used,
            "direct_interventions_used": interventions_used,
            "fallback_evaluations": 0,
            "fallback_used": None,
            "fallback_reason": None,
            "who_when": None,
            "detail": base_detail,
        }

    # 2. Upstream-first isolated single-step interventions + immediate reverse undo verification
    fallback_reason = "no_valid_candidates" if not ordered_candidates else "no_candidate_single_step_recovery"

    for s in ordered_candidates:
        unpatched = all_steps - {s}
        flip_ok, flip_detail = _run_with_unpatched(unpatched)
        interventions_used += 1
        probes.append({
            "kind": "single_step_repair",
            "step": s,
            "agent": agents[s - 1],
            "label": labels[s - 1],
            "repaired_steps": [s],
            "unpatched_steps": sorted(unpatched),
            "passed": flip_ok,
            "detail": flip_detail,
        })

        if flip_ok:
            rev_ok, rev_detail = _run_with_unpatched({s})
            interventions_used += 1
            reverse_checked = not rev_ok
            probes.append({
                "kind": "reverse_undo_check",
                "step": s,
                "agent": agents[s - 1],
                "label": labels[s - 1],
                "repaired_steps": sorted(all_steps - {s}),
                "unpatched_steps": [s],
                "passed": rev_ok,
                "reverse_reproduced_failure": reverse_checked,
                "detail": rev_detail,
            })

            if reverse_checked:
                return {
                    "status": "resolved_by_intervention",
                    "winner_step": s,
                    "winner_steps": [s],
                    "winner_agent": agents[s - 1],
                    "winner_agents": [agents[s - 1]],
                    "winner_label": labels[s - 1],
                    "winner_labels": [labels[s - 1]],
                    "reverse_checked": True,
                    "ordered_candidates": ordered_candidates,
                    "eliminated_steps": [x for x in ordered_candidates if x != s],
                    "probes": probes,
                    "interventions_used": interventions_used,
                    "direct_interventions_used": interventions_used,
                    "fallback_evaluations": 0,
                    "fallback_used": None,
                    "fallback_reason": None,
                    "who_when": None,
                }

            # Step `s` alone repaired the failure, yet leaving only `s` unpatched
            # did NOT reproduce the failure -> conjunctive (AND) multi-cause or masking.
            # Do not falsely convict a single step; fall back to full `who_when_ddmin`.
            fallback_reason = "reverse_undo_failed_conjunctive_or_masking"
            break

    # 3. Seamless fallback to full `attribute_who_and_when` (bisect + ddmin)
    fallback_evals = 0

    def _counted_evaluator(state: dict[str, Any]) -> bool | dict[str, Any]:
        nonlocal fallback_evals
        fallback_evals += 1
        return evaluator(state)

    who_when = attribute_who_and_when(
        steps,
        initial_state,
        _counted_evaluator,
        step_agents=agents,
        verify_stability=verify_stability,
    )
    direct_interventions = interventions_used
    interventions_used += fallback_evals

    winner_steps = [int(x) for x in (who_when.get("when_steps") or [])]
    winner_agents = list(who_when.get("who_agents") or [])
    winner_labels = list(who_when.get("when_labels") or [])
    resolved = who_when.get("status") == "found" and bool(winner_steps)

    return {
        "status": "resolved_by_ddmin_fallback" if resolved else "unresolved",
        "winner_step": winner_steps[0] if len(winner_steps) == 1 else None,
        "winner_steps": winner_steps,
        "winner_agent": winner_agents[0] if len(winner_agents) == 1 else (who_when.get("who_agent") if resolved else None),
        "winner_agents": winner_agents,
        "winner_label": winner_labels[0] if len(winner_labels) == 1 else None,
        "winner_labels": winner_labels,
        "reverse_checked": bool(who_when.get("reverse_check_reproduced")),
        "ordered_candidates": ordered_candidates,
        "eliminated_steps": [x for x in ordered_candidates if x not in set(winner_steps)],
        "probes": probes,
        "interventions_used": interventions_used,
        "direct_interventions_used": direct_interventions,
        "fallback_evaluations": fallback_evals,
        "fallback_used": "who_when_ddmin",
        "fallback_reason": fallback_reason,
        "who_when": who_when,
    }
