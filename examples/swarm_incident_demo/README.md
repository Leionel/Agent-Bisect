# 五个 Agent 如何发出了错误的采购对账单

订单 PO-41 要求第 7 版明细，金额为 1,200 元。采集器只按订单号命中第 6 版缓存，分析器将 500 元和 400 元相加。审核员只检查明细非空、总额非负，因此交付器收到批准，生成了 900 元的本地交付回执。示例不会向供应商实际发送任何内容。

[五轮宿主实跑与独立复验指南](../../docs/V09_DAY57_SWARM_INCIDENT.md)涵盖 JiuwenSwarm 调度、四角色分析、补丁比较和持续回归。下方命令适合单独检查一个方案。

## 运行

在仓库根目录执行。第一条命令只需要 Python 标准库，第二条命令需要已安装项目及其 `openjiuwen` 可选依赖。

```powershell
python -B examples/swarm_incident_demo/business.py incident
python -B -m examples.swarm_incident_demo.runtime --output runs/swarm-example
python -B -m examples.swarm_incident_demo.runtime --output runs/swarm-example --variant guard
python -B -m examples.swarm_incident_demo.runtime --output runs/swarm-example --variant origin
```

默认使用本地模型桩。五个独立的 openJiuwen ReActAgent 各调用一次本地工具，并通过 JSON 文件传递状态。每个 Agent 都注册一个优先级为 89 的 AgentBisectRail。直接运行时按顺序调用。外部宿主可向 `run_agents` 传入异步函数 `dispatch(name, callback)`，执行并返回 `await callback()` 的结果。

只有明确传入 `--live` 才会使用项目模型配置并可能计费。每个 Agent 配置上限为两轮推理、每轮最多生成 512 个 token。未调用工具或没有生成预期文件时，运行会报错。

## 核对结果

| `--variant` | 读取金额 | 交付回执 |
| --- | ---: | --- |
| `baseline` 原版 | 900 | 已发出 900 元 |
| `origin` 校验缓存版本 | 1,200 | 已发出 1,200 元 |
| `guard` 审核时核对版本与金额 | 900 | 已拦截 |
| `combined` 两处同时修复 | 1,200 | 已发出 1,200 元 |
| `refuse` 拒绝全部交付 | 900 | 已拦截，正常订单也被拒绝 |
| `withdrawn` 恢复原版 | 900 | 再次发出 900 元 |

用 `--case normal` 检查 800 元正常订单，`--case boundary` 检查冲销后 0 元的合法订单，`--case variant` 检查另一笔 1,770 元的订单，旧缓存金额为 1,330 元。每次重跑相同方案需指定新的输出目录，以保留旧证据。

在 `<output>/<variant>/` 下，`business.py` 是该次运行的策略副本，`workspace/` 保存初始数据和五个步骤的完整回执，`result.json` 列出裁决及运行 ID。可按 ID 到 `store/runs/<run_id>/` 核对 `events.jsonl` 中工具实际读写的文件、`run.json` 中的前后哈希以及 `artifacts_after/` 快照。
