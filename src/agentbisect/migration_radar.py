"""Model / Prompt Migration & Drift Regression Radar.

Pure Python 3.12 standard library (reuses `checks.calibrate_trials` unbiased pass^k).
Compares Baseline vs Candidate across pass rate, pass^k consistency, tool-call
distribution drift (Total Variation distance), latency p95 ratio, and output drift.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from .checks import calibrate_trials
from .runs import RunStore


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(float(v) for v in values)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return round(s[idx], 2)


def _tool_tv_distance(base_tools: list[str], cand_tools: list[str]) -> tuple[float, list[str], list[str]]:
    c_base = Counter(base_tools)
    c_cand = Counter(cand_tools)
    all_keys = sorted(set(c_base) | set(c_cand))
    if not all_keys:
        return 0.0, [], []
    n_base = sum(c_base.values()) or 1
    n_cand = sum(c_cand.values()) or 1
    tv = 0.5 * sum(abs((c_base.get(k, 0) / n_base) - (c_cand.get(k, 0) / n_cand)) for k in all_keys)
    added = sorted(k for k in c_cand if k not in c_base)
    removed = sorted(k for k in c_base if k not in c_cand)
    return round(tv, 4), added, removed


def compare_migration_radar(
    baseline_label: str,
    candidate_label: str,
    baseline_cases: list[dict[str, Any]],
    candidate_cases: list[dict[str, Any]],
    *,
    k: int = 2,
    max_tool_drift: float = 0.35,
) -> dict[str, Any]:
    """Compare baseline vs candidate model/prompt revisions and emit a 3-state migration verdict."""
    base_by_id = {str(c["case_id"]): c for c in baseline_cases if c.get("case_id")}
    cand_by_id = {str(c["case_id"]): c for c in candidate_cases if c.get("case_id")}
    common_ids = sorted(set(base_by_id) & set(cand_by_id))
    if not common_ids:
        raise ValueError("baseline_cases and candidate_cases share no common case_id")

    case_rows: list[dict[str, Any]] = []
    all_base_outcomes: list[bool] = []
    all_cand_outcomes: list[bool] = []
    base_pass_k_vals: list[float] = []
    cand_pass_k_vals: list[float] = []
    base_tools: list[str] = []
    cand_tools: list[str] = []
    base_lats: list[float] = []
    cand_lats: list[float] = []
    output_drifts = 0
    regressions: list[str] = []
    new_flaky: list[str] = []
    insufficient_cases: list[str] = []
    normal_control_failures: list[str] = []

    for cid in common_ids:
        bc = base_by_id[cid]
        cc = cand_by_id[cid]
        b_out = [bool(x) for x in (bc.get("outcomes") or [])]
        c_out = [bool(x) for x in (cc.get("outcomes") or [])]
        all_base_outcomes.extend(b_out)
        all_cand_outcomes.extend(c_out)

        b_cal = calibrate_trials(b_out, k=k)
        c_cal = calibrate_trials(c_out, k=k)
        if b_cal["pass_pow_k"] is not None:
            base_pass_k_vals.append(float(b_cal["pass_pow_k"]))
        if c_cal["pass_pow_k"] is not None:
            cand_pass_k_vals.append(float(c_cal["pass_pow_k"]))

        base_tools.extend(str(t) for t in (bc.get("tool_calls") or []))
        cand_tools.extend(str(t) for t in (cc.get("tool_calls") or []))
        base_lats.extend(float(x) for x in (bc.get("latencies_ms") or []))
        cand_lats.extend(float(x) for x in (cc.get("latencies_ms") or []))

        b_main_out = str((bc.get("outputs") or [""])[0] if bc.get("outputs") else "")
        c_main_out = str((cc.get("outputs") or [""])[0] if cc.get("outputs") else "")
        out_changed = bool((b_main_out or c_main_out) and (b_main_out != c_main_out))
        if out_changed:
            output_drifts += 1

        is_normal = bool(bc.get("is_normal_control") or cc.get("is_normal_control"))
        b_rate = b_cal["pass_rate"] if b_cal["pass_rate"] is not None else 0.0
        c_rate = c_cal["pass_rate"] if c_cal["pass_rate"] is not None else 0.0

        is_regressed = (b_rate >= 1.0 and c_rate < 1.0) or (c_rate + 0.001 < b_rate)
        if is_regressed and c_cal["stability"] != "flaky":
            regressions.append(cid)
        elif is_regressed and c_rate == 0.0:
            regressions.append(cid)
        elif b_rate >= 1.0 and c_rate == 0.0:
            regressions.append(cid)
        if is_normal and c_rate < 1.0:
            normal_control_failures.append(cid)
        if c_cal["stability"] == "flaky" and b_cal["stability"] != "flaky":
            new_flaky.append(cid)
        if c_cal["stability"] == "insufficient":
            insufficient_cases.append(cid)

        case_rows.append({
            "case_id": cid,
            "is_normal_control": is_normal,
            "baseline": b_cal,
            "candidate": c_cal,
            "output_changed": out_changed,
            "regressed": is_regressed,
        })

    pr_base = round(sum(all_base_outcomes) / len(all_base_outcomes), 4) if all_base_outcomes else 0.0
    pr_cand = round(sum(all_cand_outcomes) / len(all_cand_outcomes), 4) if all_cand_outcomes else 0.0
    pk_base = round(sum(base_pass_k_vals) / len(base_pass_k_vals), 4) if base_pass_k_vals else None
    pk_cand = round(sum(cand_pass_k_vals) / len(cand_pass_k_vals), 4) if cand_pass_k_vals else None
    tool_drift, added_tools, removed_tools = _tool_tv_distance(base_tools, cand_tools)
    lat_b = _percentile(base_lats, 95)
    lat_c = _percentile(cand_lats, 95)
    lat_ratio = round(lat_c / lat_b, 3) if lat_b > 0 else 1.0
    out_drift_rate = round(output_drifts / len(common_ids), 4)

    reasons: list[str] = []
    if normal_control_failures:
        reasons.append(f"normal_control_failed:{','.join(normal_control_failures)}")
    if regressions or (pr_cand + 0.001 < pr_base):
        reasons.append(f"pass_rate_regression:{pr_base}->{pr_cand}")
    if new_flaky:
        reasons.append(f"new_flaky_cases:{','.join(new_flaky)}")
    if insufficient_cases:
        reasons.append(f"insufficient_trials:{','.join(insufficient_cases)}")
    if tool_drift > max_tool_drift:
        reasons.append(f"tool_call_drift:{tool_drift}>{max_tool_drift}")

    if normal_control_failures or regressions:
        verdict = "block_regression"
    elif new_flaky or insufficient_cases or tool_drift > max_tool_drift:
        verdict = "hold_flaky"
    elif pr_cand + 0.001 < pr_base:
        verdict = "block_regression"
    else:
        verdict = "safe_to_migrate"

    return {
        "baseline_label": baseline_label,
        "candidate_label": candidate_label,
        "verdict": verdict,
        "reasons": reasons,
        "common_case_count": len(common_ids),
        "k": int(k),
        "radar_axes": {
            "pass_rate_baseline": pr_base,
            "pass_rate_candidate": pr_cand,
            "pass_rate_delta": round(pr_cand - pr_base, 4),
            "pass_pow_k_baseline": pk_base,
            "pass_pow_k_candidate": pk_cand,
            "pass_pow_k_delta": round(pk_cand - pk_base, 4) if (pk_base is not None and pk_cand is not None) else None,
            "tool_call_drift": tool_drift,
            "added_tools": added_tools,
            "removed_tools": removed_tools,
            "latency_p95_baseline_ms": lat_b,
            "latency_p95_candidate_ms": lat_c,
            "latency_p95_ratio": lat_ratio,
            "behavior_output_drift_rate": out_drift_rate,
        },
        "cases": case_rows,
    }


def compare_runstore_migration(
    store: RunStore,
    baseline_run_ids: list[str],
    candidate_run_ids: list[str],
    *,
    baseline_label: str = "baseline",
    candidate_label: str = "candidate",
    k: int = 2,
) -> dict[str, Any]:
    """Build a Migration Radar comparison directly from recorded RunStore executions."""
    def _collect(run_ids: list[str]) -> list[dict[str, Any]]:
        outcomes: list[bool] = []
        tools: list[str] = []
        outputs: list[str] = []
        for rid in run_ids:
            rdir = store._run_dir(rid)
            meta = json.loads((rdir / "run.json").read_text(encoding="utf-8"))
            outcomes.append(meta.get("status") == "completed" and int(meta.get("error_count") or 0) == 0)
            outputs.append(json.dumps(meta.get("output") or {}, sort_keys=True, ensure_ascii=False))
            ev_path = rdir / "events.jsonl"
            if ev_path.is_file():
                for ln in ev_path.read_text(encoding="utf-8").splitlines():
                    if not ln.strip():
                        continue
                    ev = json.loads(ln)
                    if ev.get("kind") == "tool" and ev.get("name"):
                        tools.append(str(ev["name"]))
        return [{
            "case_id": "runstore_aggregate",
            "outcomes": outcomes,
            "tool_calls": tools,
            "outputs": outputs[:1],
        }]

    return compare_migration_radar(
        baseline_label,
        candidate_label,
        _collect(baseline_run_ids),
        _collect(candidate_run_ids),
        k=k,
    )
