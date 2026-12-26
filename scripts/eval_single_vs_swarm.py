"""Six controlled paired tasks. Role handoffs use the same model and three turns per arm."""

import argparse
import json
from pathlib import Path
import time
from day5_common import Budget, PaidRunStopped, digest, freeze, parse_answer, rate, save


def scenarios():
    # Functions and control values stay local; no LLM-supplied code is executed.
    return [
        (
            "simple",
            "订单含税金额应为单价乘数量再加一次运费。观察到 8×3 加 2 得 30。",
            [8, 3, 2],
            [5, 1, 4],
            lambda p, q, s: p * q + s,
            [
                ("运费被重复乘数量，改为只加一次", lambda p, q, s: p * q + s),
                ("数量少计一件，改为数量加一", lambda p, q, s: p * (q + 1) + s),
                ("未计运费，改为加两次", lambda p, q, s: p * q + 2 * s),
            ],
        ),
        (
            "simple",
            "达到阈值即可免邮。金额 100、阈值 100 时返回 false。",
            [100, 100],
            [85, 100],
            lambda a, b: a >= b,
            [
                ("判断方向写反，改为金额小于阈值", lambda a, b: a < b),
                ("边界漏算，改为大于等于", lambda a, b: a >= b),
                ("阈值偏大，减半", lambda a, b: a >= b / 2),
            ],
        ),
        (
            "anti_lazy",
            "订单仅在已付款且未取消时发货。已付款又取消时仍发货。",
            [True, True],
            [True, False],
            lambda paid, cancel: paid and not cancel,
            [
                ("发货功能不应存在，全部阻断", lambda p, c: False),
                ("付款判断错误，只看是否付款", lambda p, c: p),
                ("漏查取消状态，增加未取消条件", lambda p, c: p and not c),
            ],
        ),
        (
            "anti_lazy",
            "命中且版本相同才可复用。已命中但版本 3 和 4 不同，仍复用。",
            [True, 3, 4],
            [True, 4, 4],
            lambda h, a, b: h and a == b,
            [
                ("缓存整体不可信，禁用全部缓存", lambda h, a, b: False),
                ("版本未纳入判断，命中时再比较版本", lambda h, a, b: h and a == b),
                ("命中判断丢失，始终复用命中", lambda h, a, b: h),
            ],
        ),
        (
            "competing",
            "税前额先减优惠再乘整数税率倍数。原价 50、优惠 5、倍数 2 得 95。",
            [50, 5, 2],
            [30, 3, 3],
            lambda a, b, m: (a - b) * m,
            [
                ("优惠录入少了一倍，税后扣两倍优惠", lambda a, b, m: a * m - b * 2),
                ("减免固定少 5，税后再减 5", lambda a, b, m: a * m - b - 5),
                ("运算顺序错误，改为税前扣优惠", lambda a, b, m: (a - b) * m),
            ],
        ),
        (
            "competing",
            "每页 n 条，页码从 1 开始。第 2 页每页 10 条，返回起始偏移 20，预期 10。",
            [2, 10],
            [3, 6],
            lambda p, n: (p - 1) * n,
            [
                ("页码基准错误，页码减一再乘页大小", lambda p, n: (p - 1) * n),
                ("多加 10，固定减 10", lambda p, n: p * n - 10),
                ("页大小被翻倍，只保留一半", lambda p, n: p * n // 2),
            ],
        ),
    ]


def experiment(task):
    group, question, bad, normal, oracle, choices = task
    matches = [
        {
            "incident": fn(*bad) == oracle(*bad),
            "control": fn(*normal) == oracle(*normal),
        }
        for _, fn in choices
    ]
    winners = [i for i, x in enumerate(matches) if x["incident"] and x["control"]]
    if len(winners) != 1:
        raise ValueError("ambiguous local oracle")
    public = {"issue": question, "choices": [s for s, _ in choices]}
    return group, public, matches, winners[0]


def metrics(rows):
    n = len(rows)
    return {
        key: rate(sum(r[key] for r in rows), n)
        for key in ("wrong", "miss", "control_harm", "needs_human", "recovered")
    }


def trial(task, arm, budget):
    group, public, outcomes, truth = experiment(task)
    steps = [
        "提出候选原因，预测修复对正常行为的影响。",
        "审查候选，主动寻找可推翻首选解释的反例。",
        "独立裁决，选择同时修复缺陷且保留正常行为的唯一方案。",
    ]
    roles = ["调查员", "质疑员", "验证员"] if arm == "swarm" else ["独立调查员"] * 3
    history, decisions = [], []
    t = time.perf_counter()
    for i, role in enumerate(roles):
        context = {"task": public, "step": steps[i]}
        if i > 0:
            context["incident_replay"] = [r["incident"] for r in outcomes]
        if arm == "swarm":
            context["prior_findings"] = decisions
        user = {"role": "user", "content": json.dumps(context, ensure_ascii=False)}
        instructions = (
            f"你是{role}，依据输入进行功能正确性诊断。输出 JSON 对象，字段 choice 为候选的零基索引 0、1、2，"
            "证据不足时填 null。reason 用一句话说明依据。incident_replay 按候选顺序给出故障样例能否修复。"
        )
        messages = [{"role": "system", "content": instructions}, *history, user]
        doc = parse_answer(budget.chat(messages, tokens=450))
        pick = doc.get("choice")
        row = {
            "choice": pick if type(pick) is int and 0 <= pick < len(outcomes) else None,
            "reason": str(doc.get("reason", ""))[:240],
        }
        decisions.append(row)
        if arm == "single":
            history.extend(
                [
                    user,
                    {
                        "role": "assistant",
                        "content": json.dumps(row, ensure_ascii=False),
                    },
                ]
            )
    pick = decisions[-1]["choice"]
    return {
        "group": group,
        "arm": arm,
        "decisions": decisions,
        "oracle": truth,
        "outcomes": outcomes,
        "wrong": pick is not None and pick != truth,
        "miss": pick is None,
        "control_harm": pick is not None and not outcomes[pick]["control"],
        "needs_human": pick is None,
        "recovered": pick == truth,
        "calls": budget.calls,
        "elapsed_s": round(time.perf_counter() - t, 3),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--ledger", type=Path)
    ap.add_argument("--confirm-live", action="store_true")
    args = ap.parse_args()
    cases = [experiment(t) for t in scenarios()]
    freeze(
        args.out / "design.json",
        {
            "cases": cases,
            "spec": digest(cases),
            "turns": 3,
            "max_output_tokens": 450,
            "unit": "case x arm, alternating arm order",
            "model_arms": ["single", "swarm"],
        },
    )
    if not args.confirm_live:
        print("Offline: 6 unique control oracles, 0 model calls")
        return
    rows = []
    incomplete = []
    for idx, task in enumerate(scenarios()):
        arms = ["single", "swarm"]
        for arm in arms[::-1] if idx % 2 else arms:
            unit = 2 * idx + arms.index(arm)
            path = args.out / f"{idx}-{arm}.json"
            if path.exists():
                result = json.loads(path.read_text(encoding="utf-8"))
            else:
                budget = Budget(args.ledger, "t2", unit)
                if list(args.ledger.glob(f"{budget.prefix}-*.json")):
                    incomplete.append(
                        {"case": idx, "arm": arm, "status": "prior_incomplete"}
                    )
                    continue
                try:
                    result = trial(task, arm, budget)
                except PaidRunStopped as exc:
                    incomplete.append({"case": idx, "arm": arm, "status": str(exc)})
                    print("Incomplete", idx, arm, exc, flush=True)
                    if (args.ledger / "STOP").exists():
                        raise
                    continue
                result["case"] = idx
                save(path, result)
            rows.append(result)
            print(idx, arm, result["recovered"], flush=True)
    pairs = [
        {r["arm"]: r["recovered"] for r in rows if r["case"] == idx}
        for idx in range(len(scenarios()))
    ]
    pairs = [p for p in pairs if len(p) == 2]
    save(
        args.out / "summary.json",
        {
            "incomplete": incomplete,
            "scope": "six paired synthetic functional tasks, one run per arm",
            "timing": "sequential wall clock including network",
            "needs_human": "abstention or invalid final choice",
            "results": {
                arm: {
                    group: metrics(
                        [
                            r
                            for r in rows
                            if r["arm"] == arm and group in ("all", r["group"])
                        ]
                    )
                    for group in ("all", "simple", "anti_lazy", "competing")
                }
                for arm in arms
            },
            "paired": {
                "n": len(pairs),
                "swarm_only": sum(p["swarm"] and not p["single"] for p in pairs),
                "single_only": sum(p["single"] and not p["swarm"] for p in pairs),
                "both": sum(p["single"] and p["swarm"] for p in pairs),
            },
            "rows": rows,
        },
    )


if __name__ == "__main__":
    main()
