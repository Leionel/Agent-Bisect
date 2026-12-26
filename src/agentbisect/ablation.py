"""Compare a two-factor intervention, its ablations and its withdrawal.

Recalculate all checks from observations. This verifies internal consistency,
not authorship or whether an imported experiment was actually executed.
"""
from __future__ import annotations

import json
import re
from typing import Any

ARMS = ("original", "a_only", "b_only", "combined", "withdrawn")


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def review_ablation(data: dict[str, Any]) -> dict[str, Any]:
    """Require comparable inputs, a failing control, and an actual withdrawal."""
    if not isinstance(data, dict) or data.get("schema") != "agentbisect.ablation.v1":
        raise ValueError("需要 agentbisect.ablation.v1 实验记录")
    expected = data.get("expected")
    trials = data.get("trials")
    if not isinstance(expected, dict) or not expected or not all(
        isinstance(v, dict) and v for v in expected.values()
    ):
        raise ValueError("缺少逐场景的预期结果")
    if not isinstance(trials, list) or len(trials) != len(ARMS) or any(
        not isinstance(t, dict) or t.get("arm") != arm for t, arm in zip(trials, ARMS)
    ):
        raise ValueError("需要原版、两个单项干预、联合干预和撤销五轮记录")
    if len({t.get("run_id") for t in trials if isinstance(t.get("run_id"), str)
            and t["run_id"].strip()}) != len(ARMS):
        raise ValueError("每轮都需要独立的 run_id")
    for trial in trials:
        if type(trial.get("returncode")) is not int or trial["returncode"] != 0:
            raise ValueError("试跑没有正常结束，无法把环境异常计入实验")
        for key in ("input_sha256", "source_sha256"):
            if not isinstance(trial.get(key), str) or not re.fullmatch("[a-f0-9]{64}", trial[key]):
                raise ValueError("缺少输入或源码指纹")
    if len({t["input_sha256"] for t in trials}) != 1:
        raise ValueError("干预前后的输入不同")
    fingerprints = [t["source_sha256"] for t in trials]
    if fingerprints[0] != fingerprints[-1] or len(set(fingerprints[:-1])) != 4:
        raise ValueError("需独立的四种源码状态，撤销后源码须与原版一致")

    rows = []
    for trial in trials:
        seen = trial.get("observed")
        if not isinstance(seen, dict) or seen.keys() != expected.keys():
            raise ValueError("各轮场景不一致")
        failures = {}
        for key, target in expected.items():
            if not isinstance(seen[key], dict) or seen[key].keys() != target.keys():
                raise ValueError("各轮观测字段不一致")
            diff = [k for k, value in target.items() if canonical(value) != canonical(seen[key][k])]
            if diff:
                failures[key] = diff
        rows.append({"arm": trial["arm"], "passed": len(expected) - len(failures), "failures": failures})

    restored = canonical(trials[0]["observed"]) == canonical(trials[-1]["observed"])
    reverse = bool(rows[0]["failures"]) and not rows[3]["failures"] and restored
    # Only count failures repaired on the original cases. Breaking a passing
    # control is a regression, not evidence that a second change is necessary.
    original = set(rows[0]["failures"])
    partial = [sorted(original.intersection(r["failures"])) for r in rows[1:3]]
    gates = [trials[i].get("gate") for i in (0, 3, 4)]
    ci_ok = all(
        isinstance(g, dict) and g.get("dirty") is False
        and isinstance(g.get("tested_commit"), str) and re.fullmatch("(?:[0-9a-f]{40}|[0-9a-f]{64})", g["tested_commit"])
        and g.get("release") == ("block" if code else "allow")
        and type(g.get("exit_code")) is int and g["exit_code"] == code
        and type(g.get("pytest_code")) is int and g["pytest_code"] == code
        for g, code in zip(gates, (1, 0, 1))
    )
    return {"rows": rows, "total": len(expected), "reverse_checked": reverse,
            "single_arm_remaining": partial, "both_needed_in_matrix": reverse and all(partial),
            "ci_verified": bool(ci_ok and reverse and gates[0]["tested_commit"] == gates[2]["tested_commit"]
                                and gates[0]["tested_commit"] != gates[1]["tested_commit"])}
