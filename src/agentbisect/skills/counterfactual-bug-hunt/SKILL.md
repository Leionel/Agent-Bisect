---
name: counterfactual-bug-hunt
version: "0.8.0"
kind: swarm-skill
teammate_mode: plan_mode
fallback_mode: sequential_single_agent
description: |
  Counterfactual root-cause investigation and independent patch verification for Python or openJiuwen agent repositories via 12 universal MCP tools (including Who&When/ddmin CRS attribution, MCP supply-chain audit, and Dreaming memory forgetting checks).
  Use when single-agent triage hits competing hypotheses, multi-cause interactions, or a candidate fix risks breaking normal behavior; escalates on demand while sharing one ledger and non-LLM verdicts.
  Do not use for trivial syntax edits or unconfirmed live external writes without an isolated workspace.
roles:
  - id: investigator
    kind: ai_agent
    purpose: Scan the repo, form falsifiable hypotheses with predictions, run isolated counterfactual trials, and propose minimal fixes.
    skills: []
    tools:
      - scan_agent_repo
      - snapshot_workspace
      - diff_snapshots
      - compare_runs
      - inspect_container_artifact
      - run_isolated_trial
      - attribute_failure_causes
  - id: skeptic
    kind: ai_agent
    purpose: Independently inspect the original task and traces before reviewing candidates, then design normal-case, multi-cause ddmin, and edge counterexamples while ruling out MCP tool poisoning.
    skills: []
    tools:
      - scan_agent_repo
      - compare_runs
      - inspect_container_artifact
      - audit_mcp_server_manifest
      - attribute_failure_causes
      - run_isolated_trial
  - id: verifier
    kind: ai_agent
    purpose: Freeze assertions, run isolated original vs candidate vs reverse checks, verify memory forgetting hygiene, decide by non-LLM receipts, and export CI-safe pytest guards.
    skills: []
    tools:
      - snapshot_workspace
      - diff_snapshots
      - verify_patch_candidate
      - verify_memory_forgetting
      - export_repro_test
      - run_ci_gate_check
---

# counterfactual-bug-hunt（反事实根因调查与独立复核小队）

默认由**单 Agent**使用 12 个通用 MCP 工具（兼容基础 9 工具宿主）完成初步排查；仅在**两种解释均符合现有证据**、**疑似多因并发交互（`ddmin`）**或**候选修复通过故障样例却可能破坏正常行为**时，按需触发「请独立复核」升级为三角色协作，并沿用已有调查单证据与剩余预算。**LLM 只提出假设与候选，最终裁决一律由非 LLM 隔离执行回执作出。**

## Workflow

1. **启动门禁（`plan_mode`）**：先向用户展示待扫描目录白名单（排除 `.env` 与密钥）、剩余预算（`max_trials` / `max_steps` / `max_llm_calls`）及将调用的 MCP 工具；`run_isolated_trial` 默认以 `confirm=false` 回显计划。缺业务规则时先标 `needs_rule` 请用户裁决，缺运行环境时先标 `missing_tool` 指出缺项。
2. **默认单 Agent → 按需升级三角色**：先由单 Agent 复现异常并记录证据；若出现竞争性解释或候选补丁疑似“偷懒修复”（如一律拦截/一律全量重算），按 `workflow.md` 升级为 `investigator → skeptic → verifier` 三角色独立协作，并突出**哪条反例改变了最终结论**。
3. **非 LLM 六态账本与撤回验证**：`verifier` 仅凭真实 `RunStore` `run_id` 与隔离回执更新六态（`pending` / `confirmed` / `refuted` / `missing_fact` / `needs_rule` / `missing_tool`）；无真实 `run_id` 严禁标为 `confirmed`，未完成反向撤销复现（`reverse_checked=true`）严禁宣称最小根因。
4. **单 Agent 降级与诚实撤回判据**：宿主不支持协作时按 `fallback_mode: sequential_single_agent` 顺序执行三步，并在结果中显式标明实际运行模式（`swarm_3role` 或 `sequential_single_agent`）。同任务、同模型、同总预算对照下，若错误归因率、漏报率与人工介入次数均未下降，且耗时或成本增加 `≥ 30%`，则仅保留手动升级入口并披露原始对照数据。

详细流程图与验收门槛见 `workflow.md`，资源与行为约束见 `bind.md`。

## Roles

- **`investigator`（调查者）**：负责静态扫仓、提出可证伪假设与预测、执行隔离对照试跑并提出最小候选补丁。详见 `roles/investigator.md`。
- **`skeptic`（质疑者）**：先独立阅读原始任务与证据再核对候选方案，专门寻找替代解释与正常场景反例，防止偷懒修复蒙混过关。详见 `roles/skeptic.md`。
- **`verifier`（验证者）**：固定断言并在隔离副本对比原版、候选方案与撤回结果，凭真实 `run_id` 作出非 LLM 裁决，导出零依赖 `guard_fix` `pytest` 回归与进化评测题。详见 `roles/verifier.md`。

## Files

- `SKILL.md`：技能入口、升级时机、角色声明与六态裁决总纲。
- `skill_display.md`：宿主 UI 展示用中英文名称与简介。
- `workflow.md`：单 Agent 到三角色按需升级的 Mermaid 流程图、分步协议与验收标准。
- `bind.md`：并行数、墙钟时间、Token 预算、只读安全边界与失败处理约定。
- `dependencies.yaml`：9 个通用 `agentbisect-mcp` 工具依赖声明。
- `roles/investigator.md`：调查者身份、成功标准、禁用/必做边界与输出模式。
- `roles/skeptic.md`：质疑者独立复核身份、正常场景反例要求与输出模式。
- `roles/verifier.md`：验证者非 LLM 裁决规范、撤回验证与回归导出要求。
