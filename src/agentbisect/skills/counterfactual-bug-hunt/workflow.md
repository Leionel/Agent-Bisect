# Workflow

## Overview

本流程遵循「默认单 Agent 排查、复杂分歧或多因并发按需升级三角色」原则。单 Agent 与三角色小队共用同一组 12 个通用 MCP 工具（向下兼容基础 9 工具宿主）、同一份持久化调查单与同一套非 LLM 裁决规则：

```mermaid
flowchart TD
    S0[单 Agent 初步排查与扫仓] --> G1{规则或环境缺失?}
    G1 -- 缺规则 --> NR[标记 needs_rule 并请用户裁决]
    G1 -- 缺环境 --> MT[标记 missing_tool 并指明缺项]
    G1 -- 证据充分 --> G2{是否需独立复核?}
    G2 -- 单一清晰根因 --> V1[sequential_single_agent 顺序验证]
    G2 -- 竞争解释或疑似误伤正常场景 --> ESC[触发「请独立复核」沿用已有证据与剩余预算]
    ESC --> R1[investigator: 假设 + 最小干预 + 候选补丁]
    R1 --> R2[skeptic: 先独立查原始记录再审候选 + 构造正常场景反例]
    R2 --> R3[verifier: 隔离副本对比原版/候选/撤回 + 固定断言裁决]
    R3 --> OUT[标注改变结论的关键反例 + 导出 guard_fix pytest 与评测题]
    V1 --> OUT
```

## Detailed Steps

1. **阶段 0｜权限与预算确认（`plan_mode`）**
   - 明确待检仓库路径白名单、禁止访问的凭据文件以及剩余调用/试跑预算。
   - 若用户要求先只读排查，则仅调用 `scan_agent_repo`、`snapshot_workspace`、`compare_runs`、`inspect_container_artifact`。
2. **阶段 1｜调查者提出可证伪假设与候选方案（`investigator`）**
   - 扫描仓库结构、AST 故障基因（`dna_matches`）、状态路径与工具副作用等级，必要时调用 `attribute_failure_causes` 获取 Who&When 与 CRS 锚点，记录基线复现与至少一个可证伪预测。
   - 通过 `run_isolated_trial`（隔离副本，不改原仓）施加单因素干预；若结果推翻预测，必须立即标记 `refuted` 并转向新假设。
   - 形成候选修复方案并提交失败样例、干预预测与修改摘要。
3. **阶段 2｜质疑者独立复核与正常场景反例（`skeptic`）**
   - **先独立查看原始任务说明与基础运行记录**，避免锚定在调查者的单一解释上，再核对候选方案；遇到外部 MCP 依赖时调用 `audit_mcp_server_manifest` 排除工具投毒干扰，怀疑多因并发时调用 `attribute_failure_causes` 核验 `ddmin` 1-minimal 最小集。
   - 至少构造 1 条竞争解释/边界条件反例与 1 条**正常合法场景对照**（例如健康状态下的正常请求不得被误拦、不得平白触发多余外部调用或丢失合法输出）。
   - 将能够区分“粗糙偷懒修复”与“精准最小修复”的对照样例移交给验证者。
4. **阶段 3｜验证者隔离裁决与双产物导出（`verifier`）**
   - 冻结断言集合，调用 `verify_patch_candidate` 在隔离副本中同场比较：**原版未修**、**候选方案**与**撤回干预/恢复原状**后的表现，核对真实执行回执、副作用计数与 `run_id`。
   - 明确记录**哪一条反例改变了最终结论**（例如某粗糙补丁修通了故障样例，却破坏了正常场景对照而被淘汰）。
   - 对通过正反全部检查的方案，若涉及持久化/Dreaming 记忆则调用 `verify_memory_forgetting` 确认无脏记忆残留；调用 `export_repro_test`（`mode="continuous_regression"`, `intent="guard_fix"`）导出零依赖独立回归测试，并调用 `run_ci_gate_check` 核验当前提交与修复后提交的 `block -> allow` 门禁闭环。
   - 输出明确标注实际运行模式（`execution_mode: swarm_3role` 或 `sequential_single_agent`）。

## Acceptance Criteria

- **非 LLM 裁决铁律**：每条标为 `confirmed` 的假设必须附带真实 `RunStore` `run_id` 及隔离执行输出；无执行证据只能标 `pending` / `missing_fact` / `needs_rule` / `missing_tool`。
- **正反双验**：候选方案必须同时满足「故障反例转绿 + 正常合法对照不退化 + 撤回补丁后故障复发」。
- **CI 门禁卫生**：导出的持续回归测试必须采用 `intent="guard_fix"`，禁止在测试中覆写被测项目的源代码实现文件，且 `run_ci_gate_check` 必须精准报告当前 `tested_commit`。
- **降级与撤回透明**：若退回单 Agent 顺序执行必须显式披露；多 Agent 收益需以同预算对照实验（错误归因、漏报、正常场景误伤、人工介入、耗时与成本）验证，不满足收益阈值且成本增加 `≥ 30%` 时不默认开启。
