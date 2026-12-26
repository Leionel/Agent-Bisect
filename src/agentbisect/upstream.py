"""Rank where to test a failed handoff. No model, ground truth or execution."""
from __future__ import annotations

import json
import re
from typing import Any

from .whowhen_adapter import _detect_step_signals, _is_near_duplicate

_FAILURE = re.compile(r"\b(?:incorrect|invalid|wrong|mismatch|unable to|failed|did not provide|"
                      r"does not (?:provide|contain)|could not|cannot|no progress)\b|失败|不一致|错误|无法", re.I)
_ACTION = re.compile(r"\x60{3}|(?:^|\n)Address:|I (?:typed|clicked|visited|searched)\b|"
                     r"tool_calls?:|function_call:|\b(?:execute|call|search)\(|执行了|调用了", re.I)
_ACCEPT = re.compile(r"\b(?:verified|carefully reviewed|confirmed|validation passed|looks correct)\b|"
                     r"核验通过|验证通过|确认无误", re.I)
_END = re.compile(r"^\s*(?:terminate|request satisfied|done|完成)[.!。]?\s*$", re.I)
_ARTIFACT = re.compile(r"\b[\w-]+\.(?:csv|xlsx?|docx?|json|py|pdf|parquet|txt)\b", re.I)


def _decision(text):
    """Read structured coordination decisions, ignoring their free-form rationale."""
    if '"is_request_satisfied"' not in text or "{" not in text:
        return None
    try:
        ledger, _ = json.JSONDecoder().raw_decode(text[text.index("{"):])
        answers = {k: v.get("answer") for k, v in ledger.items() if isinstance(v, dict)}
    except (ValueError, AttributeError, RecursionError):
        return None
    if answers.get("is_request_satisfied") is True:
        return "accepted"
    if answers.get("is_in_loop") is True or answers.get("is_progress_being_made") is False:
        return "stalled"
    if answers.get("is_request_satisfied") is False:
        return "open"
    return None


def predict_upstream_attribution(record: dict[str, Any]) -> dict[str, Any]:
    """Trace failures to input producers. Scores order tests, not probabilities."""
    steps = record.get("steps") or []
    ranks, producers, artifacts, last_by_actor = {}, {}, {}, {}
    last_action = None

    def add(i, weight, reason, symptom, action):
        row = {"step": i + 1, "actor": steps[i]["actor"], "score": weight,
               "reason": reason, "observed_at": symptom + 1, "next_test": action}
        if i not in ranks or ranks[i]["score"] < weight:
            ranks[i] = row

    for i, step in enumerate(steps):
        text = str(step.get("content") or "")
        actor = step["actor"]
        decision = _decision(text)
        targets = {producers[k] for k in step.get("consumes", []) if k in producers}
        files = set(_ARTIFACT.findall(text.lower()))
        hits, correction = _detect_step_signals(text, prev_contents=[])
        hard = any(h["signal"] in {"traceback_exception", "tool_failure_empty", "policy_param_violation"}
                   for h in hits)
        negative = hard or correction or _FAILURE.search(text) or decision == "stalled"
        if negative:
            for source in sorted(targets):
                add(source, 12, "失败步骤明确引用了这里生成的输入", i, "只替换这份输入，重放消费步骤，再撤销替换。")
            for name in files:
                if name in artifacts:
                    add(artifacts[name], 8, "失败前另一步操作过同名文件", i, "比对两步间的文件版本，换回上一版复测。")
            if last_action is not None and i - last_action <= 3 and steps[last_action]["actor"] != actor:
                if hard or decision == "stalled" or (decision is None and correction):
                    add(last_action, 9 if hard else 6, "下游执行失败或要求修正", i,
                        "固定执行环境，只替换上游操作，检查错误是否随之消失。")
            if hard and decision is None:
                add(i, 5, "执行端报告异常或空结果", i, "固定参数单独重放调用，检查环境与依赖。")
        if decision == "open" and last_action == i - 1:
            add(last_action, 2, "操作后任务仍未解决", i, "核对操作结果是否覆盖任务的关键约束。")
        if decision == "accepted" or (i + 1 < len(steps) and _END.match(steps[i + 1]["content"])
                                      and _ACCEPT.search(text)):
            add(i, 7, "任务失败记录中出现通过判断", i, "用独立验收规则核实交付物，再重放放行决定。")
        prev = last_by_actor.get(actor)
        if prev is not None and decision is None and _is_near_duplicate(text, [steps[prev]["content"]]):
            add(prev, 4, "同一参与者重复了相似操作", i, "改变一个检索或调用参数，比较是否仍然重复。")
        if _ACTION.search(text) and decision is None:
            last_action = i
            for name in files:
                artifacts[name] = i
        for key in step.get("produces", []):
            producers[key] = i
        last_by_actor[actor] = i

    candidates = sorted(ranks.values(), key=lambda row: (-row["score"], row["step"]))[:3]
    top = candidates[0] if candidates else {}
    return {"strategy": "upstream_v1", "status": "candidate" if top else "insufficient_evidence",
            "predicted_step": top.get("step"), "predicted_agent": top.get("actor"),
            "signal_score": top.get("score"), "candidates": candidates,
            "evidence": [top["reason"]] if top else [], "step_count": len(steps),
            "next_test": top.get("next_test", "请补充出错步骤和上下游的 produces / consumes 标识。")}
