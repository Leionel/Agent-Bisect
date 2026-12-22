# Bindings & Constraints

## Resource Constraints

- `max_parallel_teammates`: `2`（默认单 Agent 顺序排查；触发独立复核后最多并行 2 个只读/隔离调查角色，`verifier` 串行汇总裁决，避免写竞争）。
- `total_wall_clock_budget`: `300s`（单次完整三角色复核上限；单次隔离试跑超时不超过 `120s`，Git 查询超时不超过 `15s`）。
- `total_token_budget`: `40000`（三角色共享同一调查单的剩余预算；达到 80% 时停止发散假设，直接进入 `verifier` 汇总与缺口披露）。
- `max_isolated_trials`: `8`（默认优先复用已有证据与快照，避免重复空跑）。

## Behavioral Constraints

- **零原仓写入**：所有试跑、补丁对比与回归自检必须在临时隔离副本中完成，严禁直接修改用户原始仓库或提交 Git 变更。
- **凭据与隐私隔离**：禁止读取、回显或导出 `.env`、私钥、Token 文件；任何导出证据须保持仓库相对路径并完成脱敏。
- **禁止外部副作用**：所有试跑默认离线运行，外部写操作必须经影子干跑拦截，确保真实外发次数为 `0`。
- **先独立、后评审**：`skeptic` 必须先读取原始任务与原始轨迹，再审阅 `investigator` 的候选修复，防止从众确认偏误。
- **不凭差额反推规则**：遇到业务约定缺失或文档冲突时，必须停在 `needs_rule` 请用户裁决，禁止擅自编造预期答案。
- **禁止误导性放行**：`reproduce_bug` 探针仅用于复现故障，绝不得作为 `run_ci_gate_check` 的发布放行依据；持续回归测试严禁覆写被测仓库已有实现文件。

## Failure Handling

- **宿主不支持多 Agent 协作**：自动降级为 `sequential_single_agent`，由单个 Agent 严格按 `investigator → skeptic → verifier` 三阶段顺序执行，并在报告头部显式写明 `execution_mode: sequential_single_agent`。
- **预算耗尽（`max_trials` / `total_token_budget` / `total_wall_clock_budget`）**：立即停止新增假设，保留已验证的 `run_id` 与反例清单，诚实标记未决假设为 `pending` 或 `missing_fact`，输出 `release: hold`。
- **运行环境或工具白名单不足**：标记 `missing_tool`，明确列出缺失的依赖或需要授权的 `--allow-root` 目录路径，等待用户补充后再继续。
- **MCP 工具调用异常或子进程超时**：保留错误摘要与最近一次合法快照 ID，清理临时子进程，不得跳过验证步骤直接输出 `allow`。
