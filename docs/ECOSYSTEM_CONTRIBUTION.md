# 接入 openJiuwen

| 需求 | 接入方式 |
|---|---|
| 在已有宿主里扫描项目、比较运行或导出测试 | [MCP 连接器](../hub/agentbisect/README.md)提供 12 个通用工具。先授权一个目录，调用 `scan_agent_repo` 验证范围 |
| 在智能体运行时自动记录和检查写入 | [flight-recorder 插件](../plugins/flight-recorder/README.md)注册 3 条 Rail、4 个工具和 5 个 Skill |
| 让调查、质疑和验证分开进行 | [counterfactual-bug-hunt](../src/agentbisect/skills/counterfactual-bug-hunt/SKILL.md)定义三角色工作流 |

## 运行时检查

[插件清单](../plugins/flight-recorder/manifest.json)列出了可加载组件。下面是插件的三个挂载点。宿主只会调用已启用且执行路径能够到达的钩子。

| Rail | 优先级 | 行为 |
|---|---:|---|
| `FlightRecorderRail` | 100 | 记录运行、事件、工具定义及文件差分 |
| `FlightEvolutionGateRail` | 88 | 在官方 `EvolutionInterruptRail`（89）之后检查候选 Skill 的敏感内容和回归表现 |
| `DreamingMemoryGuardRail` | 87 | 记忆持久化前检查投毒风险及敏感内容 |

[五智能体案例](guides/swarm.md)使用 openJiuwen 0.1.22 与 JiuwenSwarm 的 `RuntimeSessionCoordinator`。五次会话共 25 个运行编号与原生轨迹全部对齐，模型由本地确定性替身提供。该案例演示的是跨节点定位，与三角色复核的[对照实验](experiments/baselines.md)分开统计。

## Agentic Hub

截至 2026 年 12 月 29 日，以下 8 项资产均已通过审核。插件和同名使用指南分别分发，每个资产只列一个版本。

| 类型 | 名称 | 版本 | 用途 |
|---|---|---|---|
| MCP 连接器 | [agentbisect](https://agentichub.openjiuwen.com/assets/2d34497d24ea4367b63f72e1e7c9ffab?version=0.9.0) | 0.9.0 | AgentBisect 调试与验证工具集 |
| 插件 | [flight-recorder](https://agentichub.openjiuwen.com/assets/f14faa53f6764e45becc8ed534707dad?version=0.1.0) | 0.1.0 | Agent 运行记录与护栏插件 |
| Swarm Skill | [counterfactual-bug-hunt](https://agentichub.openjiuwen.com/profile/plugins/67c972a8aa284f70b2854d9136f69e78) | 0.8.0 | 疑难 Bug 排查与复核小队 |
| Skill | [mcp-server-audit](https://agentichub.openjiuwen.com/profile/plugins/2aeeccd4b29942ab8d4a3c8dd8841145) | 0.8.0 | Python MCP 服务隐藏问题检查 |
| Skill | [patch-verify-and-guard](https://agentichub.openjiuwen.com/profile/plugins/6e29a379d5f54889881e1f0bc31fc902) | 0.8.0 | 代码补丁验收与回归检查 |
| Skill | [flight-recorder](https://agentichub.openjiuwen.com/profile/plugins/f613bdae63894686a3cc0ebeb1906a22) | 0.1.0 | Agent 运行记录与故障排查指南 |
| Skill | [dreaming-memory-guard](https://agentichub.openjiuwen.com/profile/plugins/8edd7f6adda648a39c841b5a74cbd970) | 0.9.0 | 睡眠记忆防投毒与遗忘验证 |
| Skill | [mcp-supply-chain-guard](https://agentichub.openjiuwen.com/profile/plugins/030d7197d2584c43bfc6a235f6c83274) | 0.9.0 | MCP 工具链防投毒与 Rug-Pull 防火墙 |

## 上游协作

以下记录截至 2026 年 12 月 29 日。两个 PR 均为 open，RFC 已受理，代码尚未合入。

- [agent-plugin #26](https://github.com/openJiuwen-ai/agent-plugin/pull/26) 提供运行记录与护栏插件。
- [agent-core #4210](https://github.com/openJiuwen-ai/agent-core/pull/4210) 修复恢复会话时已删除上下文重新出现的问题。[本地复现](upstream/3282.md)
- [agent-core RFC #4211](https://github.com/openJiuwen-ai/agent-core/issues/4211) 提议让宿主通过配置加载外部 Rail。
