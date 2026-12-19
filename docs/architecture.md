# AgentBisect 系统架构说明

## 1. 设计目标与定位

AgentBisect 是面向 **openJiuwen** 生态的智能体反事实定位、隔离验证与发布门禁平台，解决智能体在“单测全绿、被动看日志难归因”场景下的静默故障，同时为普通用户提供零门槛的发前体检与规矩护栏。

核心工程原则：
- **零侵入与纯标准库底座**：核心定位、快照、差分、统计门禁与脱敏模块全部基于 Python 3.12 标准库，不要求目标仓库 `import agentbisect`，也不在核心模块顶层强依赖 `openjiuwen`。
- **非 LLM 确定性裁决**：大模型只负责提出假设与局部候选补丁；真伪判定、反例复现、`pass^k` 噪声标定、四关门禁与 CI 阻断全部由确定性代码完成。
- **一套引擎、双重视角**：同一套底层引擎向上同时服务**安心模式（普通用户）**与**专业模式（开发者）**，无重复后端逻辑。

## 2. 分层架构与五大核心原语

```
┌──────────────────────────────────────────────────────────────────────┐
│  用户入口层：Web 双视角工作台（安心 / 专业） · CLI 矩阵 · 7 工具 MCP │
├──────────────────────────────────────────────────────────────────────┤
│  门禁与治理层：Fail-Closed CI Gate (SARIF/PR) · 脱敏卫士 · 离线证据包 │
├──────────────────────────────────────────────────────────────────────┤
│  L1–L4 引擎层：                                                      │
│   L1 静态读仓 & Spec-vs-Code 漂移   │ L2 隔离探针 & Shadow 干跑护栏  │
│   L3 反事实算子 + O(log N) 双层二分 │ L4 四关补丁对撞 + 行为记忆演进 │
├──────────────────────────────────────────────────────────────────────┤
│  openJiuwen 生态适配层：                                             │
│   FlightRecorderRail · ShadowDryRunLedger · EvolutionGateRail (P=88) │
└──────────────────────────────────────────────────────────────────────┘
```

五大确定性原语：
1. **隔离副本与结构差分（`runs.py` / `artifacts.py`）**：对文件树、SQLite 数据库及 `.pptx/.xlsx/.docx/.zip` 容器部件做哈希与结构化差分，精准捕获隐藏工作表、内部批注与静默状态残留。
2. **显式反事实算子（`operators.py`）**：提供 `op_cold_vs_warm_state`、`op_bool_param_flip`、`op_non_interference`、`op_metamorphic_scale`、`op_artifact_deep_scan` 5 个可组合算子，由 L1 扫描结果确定性规划初始验证队列。
3. **双层二分与受控复放（`bisect_git.py` / `step_bisect.py` / `shadow_replay.py`）**：跨 Git 提交与单次多步链路分别执行 $O(\log N)$ 二分定位；配合 `ShadowDryRunLedger` 与 `ReplayLLMProxy` 实现真实外发 0 次的隔离干跑。
4. **四关补丁对撞与 `pass^k` 统计门禁（`patch_compete.py` / `checks.py`）**：对候选补丁依次执行“原测试 / 反例转绿 / 合法对照放行 / 边界变异”四关考核，叠加成本与死循环回归检测；并用无偏组合概率 $\text{pass}^k = \binom{c}{k}/\binom{n}{k}$ 与 Wilson 95% 置信区间标定波动，检测到 `flaky` 时强制将发布结论降级为 `hold`。
5. **跨版本行为记忆与自演进门禁（`behavior_memory.py` / `evolution_gate.py`）**：将已证实缺陷沉淀为可检索规则（含 CJK 回退检索与 `superseded` 失效边）；通过 `FlightEvolutionGateRail (priority=88)` 在 `openjiuwen` 官方 `EvolutionInterruptRail (priority=89)` 之前对自演进写入做隔离验真。

## 3. 安全边界与隐私合规

- **Fail-Closed 门禁**：`ci_gate.py` 强制校验 `executed_probes > 0`，零探针严禁输出 `allow`；SARIF 2.1.0 全部使用仓库相对路径与稳定 `partialFingerprints`，绝不写入工具实参原值。
- **自动脱敏回执**：`sanitize.py` 在导出离线 HTML 证据包、独立 `pytest` 复现脚本与 CI 报告前自动替换 API Key、Token、邮箱/手机号与本机绝对路径，并生成 `redaction_receipt.json`。
- **本地边界**：Web 工作台仅监听本机回环地址，所有写操作校验同源 `X-AgentBisect` 头，只读 `--evidence` 归档挂载禁止任何写入。
