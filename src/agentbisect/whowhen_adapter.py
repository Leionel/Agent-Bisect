"""Who&When external trajectory import adapter and offline attribution evaluation harness.

Pure Python standard library (zero third-party dependencies, zero network access).
Reuses `.runs.RunStore` and `.sanitize.sanitize_text` for safe, redacted ingestion
of HuggingFace `Kevin355/Who_and_When`-style multi-agent traces (both
Algorithm-Generated and Hand-Crafted schemas).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Callable

from .runs import RunStore
from .sanitize import sanitize_text

_STEP_ARRAY_KEYS = ("history", "trajectory", "messages", "steps")
_ACTOR_KEYS = ("name", "agent", "sender", "role", "actor")
_CONTENT_KEYS = ("content", "text", "message", "output", "response")
_GT_AGENT_KEYS = ("mistake_agent", "responsible_agent", "who", "ground_truth_agent", "error_agent")
_GT_STEP_KEYS = ("mistake_step", "decisive_error_step", "when", "ground_truth_step", "error_step")
_CASE_ID_KEYS = ("question_ID", "question_id", "case_id", "id", "task_id")
_QUESTION_KEYS = ("question", "task", "query", "prompt", "instruction")
_CORRECT_KEYS = ("is_correct", "correct", "success")
_REASON_KEYS = ("mistake_reason", "reason", "explanation")

_EMPTY_LABEL_TOKENS = frozenset({"", "none", "null", "n/a", "na"})
_STEP_NUM_RE = re.compile(r"^(?:step|turn|msg)?[\s_#-]*(-?\d+)$", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[a-z0-9_\u4e00-\u9fff]+")

_TRACEBACK_RE = re.compile(
    r"(?i)(?:traceback\s*\(most recent call last\)"
    r"|\b(?:typeerror|valueerror|keyerror|attributeerror|indexerror|syntaxerror"
    r"|runtimeerror|zerodivisionerror|filenotfounderror|importerror"
    r"|modulenotfounderror|nameerror|assertionerror|jsondecodeerror|oserror"
    r"|timeout(?:error)?|segfault)\b"
    r"|\bexception\b|\berror\s*:"
    r"|\bpanic\s*:"
    r"|\bexit\s+(?:code|status)\s+[1-9]\d*"
    r"|\b(?:http|status)\s*(?:code\s*)?[45]\d{2}\b"
    r"|\berrno\b"
    r"|报错|异常栈|崩溃)"
)

_TOOL_FAILURE_RE = re.compile(
    r"(?i)(?:tool\s+(?:call\s+)?(?:failed|error)"
    r"|execution\s+failed|command\s+failed|failed\s+to\b|error\s+executing"
    r"|no\s+such\s+file|not\s+found|no\s+results?\b"
    r"|empty\s+(?:result|output|response|list)"
    r"|returned\s+(?:none|null|empty)"
    r"|unable\s+to\s+find|cannot\s+find|could\s+not\s+(?:parse|find|load|open)"
    r"|invalid\s+json|parse\s+error"
    r"|工具调用失败|调用失败|执行失败|解析失败|返回为空|空结果|未找到)"
)

_POLICY_PARAM_RE = re.compile(
    r"(?i)(?:permission\s+denied|access\s+denied|unauthorized|forbidden"
    r"|invalid\s+(?:argument|parameter|param|path|option|schema)"
    r"|missing\s+required|unknown\s+(?:argument|parameter|flag)"
    r"|unexpected\s+keyword|path\s+does\s+not\s+exist|outside\s+workspace"
    r"|path\s+traversal|read[\s-]only|constraint\s+violat|not\s+allowed"
    r"|bad\s+request"
    r"|权限不足|拒绝访问|参数错误|缺少必填|非法路径|越界访问|不允许)"
)

_RETRY_RE = re.compile(
    r"(?i)(?:\bretry(?:ing)?\b|\btrying\s+again\b|\btry\s+again\b"
    r"|\battempt\s+#?\d+\b|\bre-?run(?:ning)?\b"
    r"|重试|再次尝试|重新执行)"
)

_CORRECTION_REF_RE = re.compile(
    r"(?i)(?:\b(?:previous|prior|earlier|last)\s+(?:step|turn|message|agent|attempt)\b"
    r"|\bearlier\s+mistake\b|\bmy\s+mistake\b|\bwrong\s+(?:tool|argument|param|path|step|answer)\b"
    r"|\bcorrection\s*:|\bwe\s+should\s+have\b|\binstead\s+of\b"
    r"|\bforgot\s+to\b|\bdidn['’]t\s+actually\b|\bmade\s+an\s+error\b"
    r"|\bactually,\s+(?:the|we|it|that)\b"
    r"|上一步(?:出错|错了|有误)?|之前(?:写错|弄错|出错)|更正|纠正|应该使用|改为使用)"
)

_SIGNAL_WEIGHTS: dict[str, float] = {
    "traceback_exception": 4.0,
    "tool_failure_empty": 3.2,
    "policy_param_violation": 3.0,
    "retry_loop": 2.2,
    "downstream_correction_ref": 2.5,
    "downstream_correction_notice": 0.4,
}


def wilson_ci_95(
    successes: int,
    total: int,
    z: float = 1.959963984540054,
) -> dict[str, float]:
    """Compute the Wilson score confidence interval (pure math.sqrt, clamped to [0, 1])."""
    n = int(total)
    if n <= 0:
        return {"low": 0.0, "high": 0.0}
    k = max(0, min(int(successes), n))
    z_val = max(0.0, float(z))
    p = k / n
    z2 = z_val * z_val
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    spread = (z_val / denom) * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)
    low = max(0.0, min(1.0, center - spread))
    high = max(0.0, min(1.0, center + spread))
    return {"low": round(low, 4), "high": round(high, 4)}


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _clean_text(value: Any, *, redact: bool = True) -> tuple[str, int]:
    text = _stringify(value)
    if not text or not redact:
        return text, 0
    cleaned, counts = sanitize_text(text)
    return cleaned, sum(counts.values())


def _first_present(mapping: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _clean_optional_label(value: Any, *, redact: bool = True) -> tuple[str | None, int]:
    if value is None or isinstance(value, bool):
        return None, 0
    raw = _stringify(value).strip()
    if raw.lower() in _EMPTY_LABEL_TOKENS:
        return None, 0
    if not redact:
        return raw, 0
    cleaned, counts = sanitize_text(raw)
    cleaned = cleaned.strip()
    if cleaned.lower() in _EMPTY_LABEL_TOKENS:
        return None, sum(counts.values())
    return cleaned, sum(counts.values())


def _parse_step_number(value: Any, *, step_index_base: int = 0) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        num = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            return None
        num = int(value)
    else:
        raw = str(value).strip()
        if raw.lower() in _EMPTY_LABEL_TOKENS:
            return None
        match = _STEP_NUM_RE.fullmatch(raw)
        if not match:
            return None
        num = int(match.group(1))
    one_based = num + (1 - int(step_index_base))
    return one_based if one_based >= 1 else None


def _parse_bool_optional(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "correct"):
            return True
        if low in ("false", "0", "no", "incorrect"):
            return False
    return None


def _normalize_for_dup(text: str) -> str:
    return _WS_RE.sub(" ", text.strip().lower())


def _is_near_duplicate(text: str, prev_texts: list[str]) -> bool:
    norm = _normalize_for_dup(text)
    if len(norm) < 20:
        return False
    tokens = set(_WORD_RE.findall(norm))
    for prev in prev_texts:
        pnorm = _normalize_for_dup(prev)
        if len(pnorm) < 20:
            continue
        if norm == pnorm:
            return True
        if tokens:
            ptokens = set(_WORD_RE.findall(pnorm))
            union_len = len(tokens | ptokens)
            if union_len and (len(tokens & ptokens) / union_len) >= 0.85:
                return True
    return False


def _detect_step_signals(content: str, *, prev_contents: list[str]) -> tuple[list[dict[str, Any]], bool]:
    """Detect deterministic, explainable error signals for a single step."""
    text = str(content or "")
    hits: list[dict[str, Any]] = []
    if not text:
        return hits, False

    has_correction_ref = bool(_CORRECTION_REF_RE.search(text))
    dampen = 0.45 if has_correction_ref else 1.0

    for name, pattern in (
        ("traceback_exception", _TRACEBACK_RE),
        ("tool_failure_empty", _TOOL_FAILURE_RE),
        ("policy_param_violation", _POLICY_PARAM_RE),
    ):
        match = pattern.search(text)
        if match:
            weight = round(_SIGNAL_WEIGHTS[name] * dampen, 4)
            hits.append({
                "signal": name,
                "weight": weight,
                "evidence": match.group(0)[:80],
            })

    retry_match = _RETRY_RE.search(text)
    if retry_match or _is_near_duplicate(text, prev_contents):
        ev = retry_match.group(0)[:80] if retry_match else "near_duplicate_step_content"
        hits.append({
            "signal": "retry_loop",
            "weight": _SIGNAL_WEIGHTS["retry_loop"],
            "evidence": ev,
        })

    if has_correction_ref:
        corr_match = _CORRECTION_REF_RE.search(text)
        hits.append({
            "signal": "downstream_correction_notice",
            "weight": _SIGNAL_WEIGHTS["downstream_correction_notice"],
            "evidence": corr_match.group(0)[:80] if corr_match else "correction_reference",
        })

    return hits, has_correction_ref


def normalize_whowhen_record(
    raw: dict[str, Any],
    *,
    index: int = 0,
    step_index_base: int = 0,
) -> dict[str, Any]:
    """Normalize a single Who&When record into a redacted, 1-based canonical schema."""
    if not isinstance(raw, dict):
        raise ValueError("Who&When record must be a dict")
    if step_index_base not in (0, 1):
        raise ValueError(f"step_index_base must be 0 or 1, got {step_index_base!r}")

    total_redactions = 0

    case_id_raw = _first_present(raw, _CASE_ID_KEYS)
    case_id, n = _clean_optional_label(case_id_raw, redact=True)
    total_redactions += n
    if not case_id:
        case_id = f"whowhen-{index:04d}"

    question_raw = _first_present(raw, _QUESTION_KEYS)
    question, n = _clean_text(question_raw, redact=True)
    total_redactions += n

    raw_steps = _first_present(raw, _STEP_ARRAY_KEYS)
    step_items = raw_steps if isinstance(raw_steps, list) else []
    steps: list[dict[str, Any]] = []
    for i, item in enumerate(step_items, start=1):
        if isinstance(item, dict):
            actor_raw = _first_present(item, _ACTOR_KEYS)
            actor, n_actor = _clean_optional_label(actor_raw, redact=True)
            total_redactions += n_actor
            if not actor:
                actor = f"agent_{i}"

            role_val = item.get("role")
            role, n_role = _clean_optional_label(role_val, redact=True)
            total_redactions += n_role
            if not role:
                role = actor

            content_raw = _first_present(item, _CONTENT_KEYS)
            if content_raw is None:
                fallback_parts = []
                for extra_key in ("tool_calls", "function_call", "error"):
                    if item.get(extra_key) is not None:
                        fallback_parts.append(f"{extra_key}: {_stringify(item[extra_key])}")
                content_raw = "\n".join(fallback_parts)
            content, n_content = _clean_text(content_raw, redact=True)
            total_redactions += n_content
        else:
            actor = f"step_{i}"
            role = actor
            content, n_content = _clean_text(item, redact=True)
            total_redactions += n_content

        steps.append({
            "step_index": i,
            "actor": actor,
            "role": role,
            "content": content,
        })

        if isinstance(item, dict):
            # Only opaque references are needed for matching. Never export these values.
            for field in ("produces", "consumes"):
                values = item.get(field)
                if isinstance(values, list):
                    steps[-1][field] = [
                        hashlib.sha256(v.encode("utf-8")).hexdigest()
                        for v in values if isinstance(v, str) and v.strip()
                    ]

    gt_agent_raw = _first_present(raw, _GT_AGENT_KEYS)
    gt_agent, n_gt = _clean_optional_label(gt_agent_raw, redact=True)
    total_redactions += n_gt

    gt_step_raw = _first_present(raw, _GT_STEP_KEYS)
    gt_step = _parse_step_number(gt_step_raw, step_index_base=step_index_base)

    is_correct = _parse_bool_optional(_first_present(raw, _CORRECT_KEYS))

    record: dict[str, Any] = {
        "case_id": case_id,
        "question": question,
        "steps": steps,
        "ground_truth_agent": gt_agent,
        "ground_truth_step": gt_step,
        "is_correct": is_correct,
        "step_index_base": int(step_index_base),
        "redaction_count": total_redactions,
    }
    reason_raw = _first_present(raw, _REASON_KEYS)
    if reason_raw is not None:
        reason, n_reason = _clean_text(reason_raw, redact=True)
        total_redactions += n_reason
        record["mistake_reason"] = reason
        record["redaction_count"] = total_redactions
    return record


def load_whowhen_dataset(
    path: Path | str,
    *,
    max_samples: int = 50,
    step_index_base: int = 0,
) -> list[dict[str, Any]]:
    """Load and normalize Who&When records from a local `.json` or `.jsonl` file."""
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"Who&When dataset file not found: {target}")
    if max_samples <= 0:
        return []

    suffix = target.suffix.lower()
    raw_items: list[dict[str, Any]] = []
    if suffix == ".jsonl":
        for line_no, line in enumerate(target.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            obj = json.loads(stripped)
            if not isinstance(obj, dict):
                raise ValueError(f"JSONL line {line_no} must be a JSON object")
            raw_items.append(obj)
            if len(raw_items) >= max_samples:
                break
    else:
        payload = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            items = payload
        elif isinstance(payload, dict):
            container = None
            for key in ("records", "data", "items", "examples"):
                if isinstance(payload.get(key), list):
                    container = payload[key]
                    break
            if container is None:
                raise ValueError("JSON dataset dict must contain a list under 'records' or 'data'")
            items = container
        else:
            raise ValueError("JSON dataset root must be a list or an object containing 'records'/'data'")
        raw_items = [obj for obj in items[:max_samples]]

    return [
        normalize_whowhen_record(item, index=idx, step_index_base=step_index_base)
        for idx, item in enumerate(raw_items)
    ]


def import_whowhen_record_to_runstore(
    record: dict[str, Any],
    store: RunStore,
    *,
    project: str = "whowhen-import",
    redact: bool = True,
) -> dict[str, Any]:
    """Import a Who&When record into a RunStore, preserving per-step previews and signals."""
    total_redactions = 0

    case_id, n = _clean_optional_label(record.get("case_id"), redact=redact)
    total_redactions += n
    case_id = case_id or "whowhen-case"

    question, n = _clean_text(record.get("question", ""), redact=redact)
    total_redactions += n

    gt_agent, n = _clean_optional_label(record.get("ground_truth_agent"), redact=redact)
    total_redactions += n

    gt_step = record.get("ground_truth_step")
    if not (isinstance(gt_step, int) and not isinstance(gt_step, bool) and gt_step >= 1):
        gt_step = None

    run_id = store.start_run(
        project=project,
        session_id=case_id,
        agent_id=gt_agent or project,
        origin="imported",
        metadata={
            "source": "whowhen",
            "case_id": case_id,
            "question": question[:500],
            "ground_truth_agent": gt_agent,
            "ground_truth_step": gt_step,
            "is_correct": record.get("is_correct"),
            "redacted": bool(redact),
        },
    )

    steps = record.get("steps") or []
    prev_contents: list[str] = []
    error_step_count = 0
    steps_with_signals = 0

    for idx, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            continue
        step_index = int(step.get("step_index") or idx)
        actor, n_actor = _clean_optional_label(step.get("actor"), redact=redact)
        total_redactions += n_actor
        actor = actor or f"agent_{step_index}"

        content, n_content = _clean_text(step.get("content", ""), redact=redact)
        total_redactions += n_content

        hits, _ = _detect_step_signals(content, prev_contents=prev_contents)
        prev_contents.append(content)
        signal_names = [h["signal"] for h in hits]
        signal_score = round(sum(float(h["weight"]) for h in hits), 4)
        if hits:
            steps_with_signals += 1
        if any(h["signal"] in ("traceback_exception", "tool_failure_empty", "policy_param_violation") for h in hits):
            error_step_count += 1

        preview = content[:240]
        store.append_event(
            run_id,
            kind="whowhen_step",
            name=f"step_{step_index}",
            actor=actor,
            payload={
                "step_index": step_index,
                "actor": actor,
                "content_preview": preview,
                "content": content,
                "error_signals": signal_names,
                "signal_details": hits,
                "signal_score": signal_score,
            },
        )

    store.finish_run(
        run_id,
        status="completed",
        output={
            "case_id": case_id,
            "event_count": len(steps),
            "steps_with_signals": steps_with_signals,
            "error_step_count": error_step_count,
            "redaction_count": total_redactions,
        },
        error_count=error_step_count,
    )

    return {
        "run_id": run_id,
        "project": project,
        "case_id": case_id,
        "event_count": len(steps),
        "steps_with_signals": steps_with_signals,
        "error_step_count": error_step_count,
        "redaction_count": total_redactions,
    }


def predict_last_step_baseline(record: dict[str, Any]) -> dict[str, Any]:
    """Baseline heuristic: attribute failure to the final step and its speaking agent."""
    steps = record.get("steps") or []
    if not steps:
        return {
            "predicted_step": None,
            "predicted_agent": None,
            "strategy": "last_step_baseline",
        }
    last = steps[-1]
    step_index = int(last.get("step_index") or len(steps))
    actor = last.get("actor")
    return {
        "predicted_step": step_index,
        "predicted_agent": actor,
        "strategy": "last_step_baseline",
    }


def predict_signal_attribution(record: dict[str, Any]) -> dict[str, Any]:
    """Deterministic signal-based attribution locating the earliest decisive error step."""
    steps = record.get("steps") or []
    if not steps:
        return {
            "predicted_step": None,
            "predicted_agent": None,
            "signal_score": 0.0,
            "evidence": [],
            "step_scores": [],
            "strategy": "deterministic_signal_attribution",
        }

    step_scores: list[dict[str, Any]] = []
    prev_contents: list[str] = []

    for idx, step in enumerate(steps, start=1):
        step_index = int(step.get("step_index") or idx)
        actor = step.get("actor")
        content = str(step.get("content") or "")
        hits, has_correction_ref = _detect_step_signals(content, prev_contents=prev_contents)
        prev_contents.append(content)

        raw_score = sum(float(h["weight"]) for h in hits)
        entry: dict[str, Any] = {
            "step_index": step_index,
            "actor": actor,
            "raw_score": round(raw_score, 4),
            "attribution_score": 0.0,
            "signals": [h["signal"] for h in hits],
            "evidence": [f"{h['signal']}: {h['evidence']}" for h in hits],
        }
        step_scores.append(entry)

        if has_correction_ref and len(step_scores) >= 2:
            prev_entry = step_scores[-2]
            bonus = _SIGNAL_WEIGHTS["downstream_correction_ref"]
            prev_entry["raw_score"] = round(prev_entry["raw_score"] + bonus, 4)
            prev_entry["signals"].append("downstream_correction_ref")
            prev_entry["evidence"].append(f"downstream_correction_ref: referenced_by_step={step_index}")

    for pos, entry in enumerate(step_scores):
        decay = 1.0 / (1.0 + 0.08 * pos)
        entry["attribution_score"] = round(entry["raw_score"] * decay, 4)

    has_signal = any(entry["raw_score"] > 0.0 for entry in step_scores)
    if has_signal:
        best = max(step_scores, key=lambda e: (e["attribution_score"], -e["step_index"]))
        evidence = list(best["evidence"])
        fallback = None
    else:
        best = step_scores[-1]
        evidence = ["fallback: no_error_signal_detected"]
        fallback = "no_error_signal_detected"

    result: dict[str, Any] = {
        "predicted_step": best["step_index"],
        "predicted_agent": best["actor"],
        "signal_score": best["raw_score"],
        "attribution_score": best["attribution_score"],
        "evidence": evidence,
        "step_scores": step_scores,
        "strategy": "deterministic_signal_attribution",
    }
    if fallback:
        result["fallback"] = fallback
    return result


def _norm_agent(value: Any) -> str:
    return str(value or "").strip().lower()


def _summarize_metrics(
    *,
    agent_hits: int,
    step_hits: int,
    within1_hits: int,
    total: int,
) -> dict[str, Any]:
    if total <= 0:
        return {
            "acc_agent": 0.0,
            "acc_agent_ci95": wilson_ci_95(0, 0),
            "acc_step": 0.0,
            "acc_step_ci95": wilson_ci_95(0, 0),
            "acc_step_within_1": 0.0,
            "acc_step_within_1_ci95": wilson_ci_95(0, 0),
            "hits_agent": 0,
            "hits_step": 0,
            "hits_step_within_1": 0,
            "total": 0,
        }
    return {
        "acc_agent": round(agent_hits / total, 4),
        "acc_agent_ci95": wilson_ci_95(agent_hits, total),
        "acc_step": round(step_hits / total, 4),
        "acc_step_ci95": wilson_ci_95(step_hits, total),
        "acc_step_within_1": round(within1_hits / total, 4),
        "acc_step_within_1_ci95": wilson_ci_95(within1_hits, total),
        "hits_agent": agent_hits,
        "hits_step": step_hits,
        "hits_step_within_1": within1_hits,
        "total": total,
    }


def evaluate_whowhen_dataset(
    records: list[dict[str, Any]],
    *,
    predictor: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    evaluation_mode: str = "offline_trajectory_signal_baseline",
) -> dict[str, Any]:
    """Compare last-step baseline against a predictor with honest denominator and Wilson 95% CIs."""
    active_predictor = predictor or predict_signal_attribution

    rows: list[dict[str, Any]] = []
    skipped = 0
    skipped_reasons: dict[str, int] = {}

    b_agent_hits = b_step_hits = b_within1_hits = 0
    p_agent_hits = p_step_hits = p_within1_hits = 0

    for record in records:
        gt_agent = record.get("ground_truth_agent")
        gt_step = record.get("ground_truth_step")
        missing_agent = not (isinstance(gt_agent, str) and gt_agent.strip())
        missing_step = not (isinstance(gt_step, int) and not isinstance(gt_step, bool) and gt_step >= 1)

        if missing_agent or missing_step:
            skipped += 1
            reason = (
                "missing_agent_and_step"
                if (missing_agent and missing_step)
                else ("missing_agent" if missing_agent else "missing_step")
            )
            skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1
            continue

        baseline = predict_last_step_baseline(record)
        pred = active_predictor(record)

        b_agent = baseline.get("predicted_agent")
        b_step = baseline.get("predicted_step")
        p_agent = pred.get("predicted_agent")
        p_step = pred.get("predicted_step")

        b_agent_ok = _norm_agent(b_agent) == _norm_agent(gt_agent)
        b_step_ok = isinstance(b_step, int) and not isinstance(b_step, bool) and b_step == gt_step
        b_w1_ok = isinstance(b_step, int) and not isinstance(b_step, bool) and abs(b_step - gt_step) <= 1

        p_agent_ok = _norm_agent(p_agent) == _norm_agent(gt_agent)
        p_step_ok = isinstance(p_step, int) and not isinstance(p_step, bool) and p_step == gt_step
        p_w1_ok = isinstance(p_step, int) and not isinstance(p_step, bool) and abs(p_step - gt_step) <= 1

        b_agent_hits += int(b_agent_ok)
        b_step_hits += int(b_step_ok)
        b_within1_hits += int(b_w1_ok)

        p_agent_hits += int(p_agent_ok)
        p_step_hits += int(p_step_ok)
        p_within1_hits += int(p_w1_ok)

        rows.append({
            "case_id": record.get("case_id"),
            "ground_truth_agent": gt_agent,
            "ground_truth_step": gt_step,
            "baseline_predicted_agent": b_agent,
            "baseline_predicted_step": b_step,
            "baseline_agent_correct": b_agent_ok,
            "baseline_step_correct": b_step_ok,
            "baseline_step_within_1": b_w1_ok,
            "predicted_agent": p_agent,
            "predicted_step": p_step,
            "agent_correct": p_agent_ok,
            "step_correct": p_step_ok,
            "step_within_1": p_w1_ok,
            "signal_score": pred.get("signal_score"),
            "evidence": pred.get("evidence", []),
            **({k: pred[k] for k in ("status", "candidates", "next_test") if k in pred}
               if pred.get("strategy") == "upstream_v1" else {}),
        })

    n = len(rows)
    baseline_metrics = _summarize_metrics(
        agent_hits=b_agent_hits,
        step_hits=b_step_hits,
        within1_hits=b_within1_hits,
        total=n,
    )
    predictor_metrics = _summarize_metrics(
        agent_hits=p_agent_hits,
        step_hits=p_step_hits,
        within1_hits=p_within1_hits,
        total=n,
    )

    return {
        "evaluation_mode": evaluation_mode,
        "total_cases": len(records),
        "evaluated_cases": n,
        "skipped_missing_label": skipped,
        "skipped_reasons": skipped_reasons,
        "baseline_last_step": baseline_metrics,
        "agentbisect_predictor": predictor_metrics,
        "acc_agent": predictor_metrics["acc_agent"],
        "acc_agent_ci95": predictor_metrics["acc_agent_ci95"],
        "acc_step": predictor_metrics["acc_step"],
        "acc_step_ci95": predictor_metrics["acc_step_ci95"],
        "acc_step_within_1": predictor_metrics["acc_step_within_1"],
        "acc_step_within_1_ci95": predictor_metrics["acc_step_within_1_ci95"],
        "rows": rows,
    }
