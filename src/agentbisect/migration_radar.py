"""Model / Prompt Migration & Drift Regression Radar.

Pure Python 3.12 standard library (reuses `checks.calibrate_trials` unbiased pass^k).
Compares Baseline vs Candidate across pass rate (pooled & macro), pass^k consistency,
paired statistics (exact McNemar test & fixed-seed paired bootstrap 95% CI),
tool-call distribution drift (global TV + per-case Jaccard & Jensen-Shannon divergence),
latency p95 ratio, Denial-of-Wallet cost/loop gates (tokens & steps), and output drift.
"""
from __future__ import annotations

import json
import math
import random
from collections import Counter
from datetime import datetime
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


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])


def _extract_numeric_list(case: dict[str, Any], primary_key: str, fallback_key: str) -> list[float]:
    raw = case.get(primary_key)
    if raw is None or (isinstance(raw, (list, tuple)) and len(raw) == 0):
        raw = case.get(fallback_key)
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        out: list[float] = []
        for x in raw:
            if x is None or isinstance(x, bool):
                continue
            try:
                val = float(x)
            except (TypeError, ValueError):
                continue
            if math.isfinite(val):
                out.append(val)
        return out
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
        return [val] if math.isfinite(val) else []
    return []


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


def _tool_jaccard_distance(base_tools: list[str], cand_tools: list[str]) -> float:
    set_b = set(base_tools)
    set_c = set(cand_tools)
    if not set_b and not set_c:
        return 0.0
    union = set_b | set_c
    return round(1.0 - (len(set_b & set_c) / len(union)), 4)


def _tool_jsd_base2(base_tools: list[str], cand_tools: list[str]) -> float:
    c_base = Counter(base_tools)
    c_cand = Counter(cand_tools)
    if not c_base and not c_cand:
        return 0.0
    if not c_base or not c_cand:
        return 1.0
    n_base = sum(c_base.values())
    n_cand = sum(c_cand.values())
    keys = set(c_base) | set(c_cand)
    jsd = 0.0
    for key in keys:
        p = c_base.get(key, 0) / n_base
        q = c_cand.get(key, 0) / n_cand
        m = 0.5 * (p + q)
        if p > 0.0:
            jsd += 0.5 * p * math.log2(p / m)
        if q > 0.0:
            jsd += 0.5 * q * math.log2(q / m)
    return round(max(0.0, min(1.0, jsd)), 4)


def _exact_mcnemar_p(b01: int, b10: int) -> float:
    n = b01 + b10
    if n == 0:
        return 1.0
    k_min = min(b01, b10)
    tail = sum(math.comb(n, i) for i in range(0, k_min + 1))
    num = 2 * tail
    denom = 1 << n
    if num >= denom:
        return 1.0
    shift = max(0, denom.bit_length() - 1020)
    return round((num >> shift) / (denom >> shift), 8)


def _paired_bootstrap_ci95(
    paired_deltas: list[float],
    *,
    samples: int,
    seed: int,
    observed_delta: float,
) -> dict[str, Any]:
    n_samples = max(0, int(samples))
    m = len(paired_deltas)
    if m == 0 or n_samples == 0:
        val = round(observed_delta, 4) if m > 0 else 0.0
        return {
            "low": val,
            "high": val,
            "samples": n_samples,
            "seed": int(seed),
        }
    rng = random.Random(seed)
    boot_means = sorted(
        sum(rng.choice(paired_deltas) for _ in range(m)) / m
        for _ in range(n_samples)
    )
    return {
        "low": round(_quantile(boot_means, 0.025), 4),
        "high": round(_quantile(boot_means, 0.975), 4),
        "samples": n_samples,
        "seed": int(seed),
    }


def _parse_iso_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _extract_usage_tokens(obj: Any) -> float | None:
    if not isinstance(obj, dict):
        return None
    for total_key in ("total", "total_tokens"):
        raw = obj.get(total_key)
        if raw is not None and not isinstance(raw, bool):
            try:
                val = float(raw)
                if math.isfinite(val):
                    return val
            except (TypeError, ValueError):
                pass
    parts = 0.0
    found = False
    for key in ("input", "output", "input_tokens", "output_tokens", "prompt_tokens", "completion_tokens"):
        raw = obj.get(key)
        if raw is not None and not isinstance(raw, bool):
            try:
                val = float(raw)
                if math.isfinite(val):
                    parts += val
                    found = True
            except (TypeError, ValueError):
                pass
    return parts if found else None


def _to_finite_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
        return val if math.isfinite(val) else None
    except (TypeError, ValueError):
        return None


def compare_migration_radar(
    baseline_label: str,
    candidate_label: str,
    baseline_cases: list[dict[str, Any]],
    candidate_cases: list[dict[str, Any]],
    *,
    k: int = 2,
    max_tool_drift: float = 0.35,
    max_latency_p95_ratio: float | None = 2.0,
    max_token_ratio: float | None = 2.0,
    max_step_ratio: float | None = 2.0,
    bootstrap_samples: int = 500,
    bootstrap_seed: int = 42,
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
    base_case_rates: list[float] = []
    cand_case_rates: list[float] = []
    paired_deltas: list[float] = []
    base_pass_k_vals: list[float] = []
    cand_pass_k_vals: list[float] = []
    base_tools: list[str] = []
    cand_tools: list[str] = []
    case_jaccards: list[float] = []
    case_jsds: list[float] = []
    base_lats: list[float] = []
    cand_lats: list[float] = []
    base_tokens: list[float] = []
    cand_tokens: list[float] = []
    base_steps: list[float] = []
    cand_steps: list[float] = []
    b01 = 0
    b10 = 0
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
        if b_cal["pass_rate"] is not None:
            base_case_rates.append(float(b_cal["pass_rate"]))
        if c_cal["pass_rate"] is not None:
            cand_case_rates.append(float(c_cal["pass_rate"]))
        if b_cal["pass_rate"] is not None and c_cal["pass_rate"] is not None:
            paired_deltas.append(float(c_cal["pass_rate"]) - float(b_cal["pass_rate"]))
            b_pass = all(b_out)
            c_pass = all(c_out)
            if (not b_pass) and c_pass:
                b01 += 1
            elif b_pass and (not c_pass):
                b10 += 1

        if b_cal["pass_pow_k"] is not None:
            base_pass_k_vals.append(float(b_cal["pass_pow_k"]))
        if c_cal["pass_pow_k"] is not None:
            cand_pass_k_vals.append(float(c_cal["pass_pow_k"]))

        b_case_tools = [str(t) for t in (bc.get("tool_calls") or [])]
        c_case_tools = [str(t) for t in (cc.get("tool_calls") or [])]
        base_tools.extend(b_case_tools)
        cand_tools.extend(c_case_tools)
        tool_jacc = _tool_jaccard_distance(b_case_tools, c_case_tools)
        tool_jsd = _tool_jsd_base2(b_case_tools, c_case_tools)
        case_jaccards.append(tool_jacc)
        case_jsds.append(tool_jsd)

        base_lats.extend(_extract_numeric_list(bc, "latencies_ms", "latency_ms"))
        cand_lats.extend(_extract_numeric_list(cc, "latencies_ms", "latency_ms"))
        base_tokens.extend(_extract_numeric_list(bc, "tokens", "total_tokens"))
        cand_tokens.extend(_extract_numeric_list(cc, "tokens", "total_tokens"))
        base_steps.extend(_extract_numeric_list(bc, "step_counts", "steps"))
        cand_steps.extend(_extract_numeric_list(cc, "step_counts", "steps"))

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
            "tool_jaccard_distance": tool_jacc,
            "tool_jsd": tool_jsd,
        })

    pr_base = round(sum(all_base_outcomes) / len(all_base_outcomes), 4) if all_base_outcomes else 0.0
    pr_cand = round(sum(all_cand_outcomes) / len(all_cand_outcomes), 4) if all_cand_outcomes else 0.0
    macro_pr_base = round(sum(base_case_rates) / len(base_case_rates), 4) if base_case_rates else 0.0
    macro_pr_cand = round(sum(cand_case_rates) / len(cand_case_rates), 4) if cand_case_rates else 0.0
    pk_base = round(sum(base_pass_k_vals) / len(base_pass_k_vals), 4) if base_pass_k_vals else None
    pk_cand = round(sum(cand_pass_k_vals) / len(cand_pass_k_vals), 4) if cand_pass_k_vals else None
    tool_drift, added_tools, removed_tools = _tool_tv_distance(base_tools, cand_tools)
    mean_jacc = round(sum(case_jaccards) / len(case_jaccards), 4) if case_jaccards else 0.0
    mean_jsd = round(sum(case_jsds) / len(case_jsds), 4) if case_jsds else 0.0
    lat_b = _percentile(base_lats, 95)
    lat_c = _percentile(cand_lats, 95)
    lat_ratio = round(lat_c / lat_b, 3) if (base_lats and cand_lats and lat_b > 0) else 1.0
    tok_b_raw = sum(base_tokens) / len(base_tokens) if base_tokens else 0.0
    tok_c_raw = sum(cand_tokens) / len(cand_tokens) if cand_tokens else 0.0
    tok_b = round(tok_b_raw, 4)
    tok_c = round(tok_c_raw, 4)
    token_ratio = round(tok_c_raw / tok_b_raw, 3) if (base_tokens and cand_tokens and tok_b_raw > 0) else 1.0
    step_b_raw = sum(base_steps) / len(base_steps) if base_steps else 0.0
    step_c_raw = sum(cand_steps) / len(cand_steps) if cand_steps else 0.0
    step_b = round(step_b_raw, 4)
    step_c = round(step_c_raw, 4)
    step_ratio = round(step_c_raw / step_b_raw, 3) if (base_steps and cand_steps and step_b_raw > 0) else 1.0
    out_drift_rate = round(output_drifts / len(common_ids), 4)

    mcnemar_p = _exact_mcnemar_p(b01, b10)
    obs_macro_delta = (sum(paired_deltas) / len(paired_deltas)) if paired_deltas else 0.0
    boot_ci = _paired_bootstrap_ci95(
        paired_deltas,
        samples=bootstrap_samples,
        seed=bootstrap_seed,
        observed_delta=obs_macro_delta,
    )

    # The existing interval is for macro pass rate. Only pair cases where both
    # sides have enough trials for pass^k, keeping the denominator explicit.
    pk_deltas = [
        row["candidate"]["pass_pow_k"] - row["baseline"]["pass_pow_k"]
        for row in case_rows
        if row["baseline"]["pass_pow_k"] is not None and row["candidate"]["pass_pow_k"] is not None
    ]
    pk_ci = _paired_bootstrap_ci95(
        pk_deltas, samples=bootstrap_samples, seed=bootstrap_seed,
        observed_delta=sum(pk_deltas) / len(pk_deltas),
    ) if pk_deltas else None

    reasons: list[str] = []
    dow_hold = False
    dow_block = False

    if normal_control_failures:
        reasons.append(f"normal_control_failed:{','.join(normal_control_failures)}")
    if regressions or ((pr_cand + 0.001 < pr_base) and not new_flaky):
        reasons.append(f"pass_rate_regression:{pr_base}->{pr_cand}")
    if new_flaky:
        reasons.append(f"new_flaky_cases:{','.join(new_flaky)}")
    if insufficient_cases:
        reasons.append(f"insufficient_trials:{','.join(insufficient_cases)}")
    if tool_drift > max_tool_drift:
        reasons.append(f"tool_call_drift:{tool_drift}>{max_tool_drift}")
    if (
        max_latency_p95_ratio is not None
        and base_lats
        and cand_lats
        and lat_b > 0
        and lat_ratio > max_latency_p95_ratio
    ):
        reasons.append(f"latency_p95_regression:{lat_ratio}>{max_latency_p95_ratio}")
        if lat_ratio >= 2.0 * max_latency_p95_ratio:
            dow_block = True
        else:
            dow_hold = True
    if (
        max_token_ratio is not None
        and base_tokens
        and cand_tokens
        and tok_b > 0
        and token_ratio > max_token_ratio
    ):
        reasons.append(f"token_budget_amplification:{token_ratio}>{max_token_ratio}")
        if token_ratio >= 2.0 * max_token_ratio or token_ratio >= 3.0:
            dow_block = True
        else:
            dow_hold = True
    if (
        max_step_ratio is not None
        and base_steps
        and cand_steps
        and step_b > 0
        and step_ratio > max_step_ratio
    ):
        reasons.append(f"step_loop_amplification:{step_ratio}>{max_step_ratio}")
        if step_ratio >= 2.0 * max_step_ratio or step_ratio >= 3.0:
            dow_block = True
        else:
            dow_hold = True

    if normal_control_failures or regressions or dow_block:
        verdict = "block_regression"
    elif new_flaky or insufficient_cases or tool_drift > max_tool_drift or dow_hold:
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
            "macro_pass_rate_baseline": macro_pr_base,
            "macro_pass_rate_candidate": macro_pr_cand,
            "pass_pow_k_baseline": pk_base,
            "pass_pow_k_candidate": pk_cand,
            "pass_pow_k_delta": round(pk_cand - pk_base, 4) if (pk_base is not None and pk_cand is not None) else None,
            "tool_call_drift": tool_drift,
            "mean_case_tool_jaccard": mean_jacc,
            "mean_case_tool_jsd": mean_jsd,
            "added_tools": added_tools,
            "removed_tools": removed_tools,
            "latency_p95_baseline_ms": lat_b,
            "latency_p95_candidate_ms": lat_c,
            "latency_p95_ratio": lat_ratio,
            "tokens_mean_baseline": tok_b,
            "tokens_mean_candidate": tok_c,
            "token_ratio": token_ratio,
            "steps_mean_baseline": step_b,
            "steps_mean_candidate": step_c,
            "step_ratio": step_ratio,
            "behavior_output_drift_rate": out_drift_rate,
        },
        "statistics": {
            "mcnemar": {
                "b01": b01,
                "b10": b10,
                "p_value": mcnemar_p,
            },
            "paired_bootstrap_delta_ci95": boot_ci,
            "paired_pass_pow_k_delta_ci95": pk_ci,
            "paired_pass_pow_k_cases": len(pk_deltas),
            "macro_pass_rate_baseline": macro_pr_base,
            "macro_pass_rate_candidate": macro_pr_cand,
        },
        "cases": case_rows,
    }


def _extract_run_latency_ms(
    meta: dict[str, Any],
    meta_md: dict[str, Any],
    output: dict[str, Any],
    events: list[dict[str, Any]],
) -> float | None:
    for container in (meta, meta_md, output):
        for key in ("latency_ms", "duration_ms"):
            val = _to_finite_float(container.get(key))
            if val is not None and val >= 0.0:
                return val
    ev_lats: list[float] = []
    for ev in events:
        payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
        for key in ("latency_ms", "duration_ms"):
            val = _to_finite_float(payload.get(key))
            if val is not None and val >= 0.0:
                ev_lats.append(val)
                break
    if ev_lats:
        return round(sum(ev_lats), 3)
    t_start = _parse_iso_dt(meta.get("created_at"))
    t_end = _parse_iso_dt(meta.get("finished_at"))
    if t_start is not None and t_end is not None:
        delta_ms = (t_end - t_start).total_seconds() * 1000.0
        if delta_ms >= 0.0:
            return round(delta_ms, 3)
    ev_times = [dt for dt in (_parse_iso_dt(ev.get("utc")) for ev in events) if dt is not None]
    if len(ev_times) >= 2:
        delta_ms = (max(ev_times) - min(ev_times)).total_seconds() * 1000.0
        if delta_ms >= 0.0:
            return round(delta_ms, 3)
    return None


def _extract_run_tokens(
    meta: dict[str, Any],
    meta_md: dict[str, Any],
    output: dict[str, Any],
    events: list[dict[str, Any]],
) -> float | None:
    for container in (output, meta, meta_md):
        tu = _extract_usage_tokens(container.get("token_usage"))
        if tu is not None:
            return tu
        tot = _to_finite_float(container.get("total_tokens"))
        if tot is not None and tot >= 0.0:
            return tot
    ev_total = 0.0
    found = False
    for ev in events:
        tu = _extract_usage_tokens(ev.get("usage"))
        if tu is None:
            payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
            tu = _extract_usage_tokens(payload.get("token_usage"))
            if tu is None:
                tu = _extract_usage_tokens(payload.get("usage"))
        if tu is not None:
            ev_total += tu
            found = True
    return ev_total if found else None


def _extract_run_steps(
    meta: dict[str, Any],
    meta_md: dict[str, Any],
    output: dict[str, Any],
    events: list[dict[str, Any]],
) -> float | None:
    for container in (meta, meta_md, output):
        for key in ("step_count", "steps"):
            val = _to_finite_float(container.get(key))
            if val is not None and val >= 0.0:
                return val
    tool_events = [ev for ev in events if ev.get("kind") == "tool"]
    if tool_events:
        finished = [
            ev for ev in tool_events
            if isinstance(ev.get("payload"), dict) and ev["payload"].get("phase") == "finish"
        ]
        return float(len(finished) if finished else len(tool_events))
    if events:
        return float(len(events))
    ev_cnt = _to_finite_float(meta.get("event_count"))
    if ev_cnt is not None and ev_cnt >= 0.0:
        return ev_cnt
    return None


def compare_runstore_migration(
    store: RunStore,
    baseline_run_ids: list[str],
    candidate_run_ids: list[str],
    *,
    baseline_label: str = "baseline",
    candidate_label: str = "candidate",
    k: int = 2,
    max_tool_drift: float = 0.35,
    max_latency_p95_ratio: float | None = 2.0,
    max_token_ratio: float | None = 2.0,
    max_step_ratio: float | None = 2.0,
    bootstrap_samples: int = 500,
    bootstrap_seed: int = 42,
) -> dict[str, Any]:
    """Build a Migration Radar comparison directly from recorded RunStore executions."""
    def _collect(run_ids: list[str]) -> list[dict[str, Any]]:
        grouped: dict[str, dict[str, Any]] = {}
        for rid in run_ids:
            rdir = store._run_dir(rid)
            meta = json.loads((rdir / "run.json").read_text(encoding="utf-8"))
            meta_md = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else {}
            output = meta.get("output") if isinstance(meta.get("output"), dict) else {}
            case_id = str(
                meta_md.get("case_id")
                or meta.get("case_id")
                or meta.get("task_id")
                or "runstore_aggregate"
            )
            bucket = grouped.setdefault(case_id, {
                "case_id": case_id,
                "outcomes": [],
                "tool_calls": [],
                "outputs": [],
                "latencies_ms": [],
                "tokens": [],
                "step_counts": [],
                "is_normal_control": False,
            })
            if meta_md.get("is_normal_control") or meta.get("is_normal_control"):
                bucket["is_normal_control"] = True
            bucket["outcomes"].append(
                meta.get("status") == "completed" and int(meta.get("error_count") or 0) == 0
            )
            bucket["outputs"].append(
                json.dumps(meta.get("output") or {}, sort_keys=True, ensure_ascii=False)
            )
            events: list[dict[str, Any]] = []
            ev_path = rdir / "events.jsonl"
            if ev_path.is_file():
                for ln in ev_path.read_text(encoding="utf-8").splitlines():
                    if not ln.strip():
                        continue
                    ev = json.loads(ln)
                    events.append(ev)
                    if ev.get("kind") == "tool" and ev.get("name"):
                        bucket["tool_calls"].append(str(ev["name"]))
            lat_ms = _extract_run_latency_ms(meta, meta_md, output, events)
            if lat_ms is not None:
                bucket["latencies_ms"].append(lat_ms)
            tok = _extract_run_tokens(meta, meta_md, output, events)
            if tok is not None:
                bucket["tokens"].append(tok)
            steps = _extract_run_steps(meta, meta_md, output, events)
            if steps is not None:
                bucket["step_counts"].append(steps)

        cases: list[dict[str, Any]] = []
        for bucket in grouped.values():
            bucket["outputs"] = bucket["outputs"][:1]
            cases.append(bucket)
        return cases

    return compare_migration_radar(
        baseline_label,
        candidate_label,
        _collect(baseline_run_ids),
        _collect(candidate_run_ids),
        k=k,
        max_tool_drift=max_tool_drift,
        max_latency_p95_ratio=max_latency_p95_ratio,
        max_token_ratio=max_token_ratio,
        max_step_ratio=max_step_ratio,
        bootstrap_samples=bootstrap_samples,
        bootstrap_seed=bootstrap_seed,
    )
