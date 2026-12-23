---
name: patch-verify-and-guard
version: 0.8.0
description: Coding Agent 说修好了，不代表真的修好了。这个 Skill 引导它在临时副本里先复现故障，再分别跑原代码和补丁做对比验收；确认修复有效后，导出独立的回归测试并配合 CI 检查，防止同类问题再出现。
---

# patch-verify-and-guard（补丁反事实对撞与持续回归守护）

本技能适用于任何即将提交 Bug 修复补丁的 Coding Agent，不绑定特定框架或业务领域。**在没有拿到非 LLM 的双副本对撞回执前，严禁向用户宣称“问题已修复”。**

## 强制三步验真闭环

### 第一步：隔离复现并固定失败基线
1. 调用 `scan_agent_repo(repo_path)` 确认项目结构、依赖完整性（`missing_imports`）与状态文件路径。
2. 编写最小复现脚本或 `probe_code`，通过 `run_isolated_trial(repo_path, ..., confirm=true, offline=true)` 在原仓隔离副本上运行，拿到真实 `run_id` 与明确的失败现象（包含对照组正常输入与故障触发输入，杜绝靠“一刀切拦截”蒙混过关）。

### 第二步：双副本补丁对撞（`verify_patch_candidate`）
1. 将候选修改组织为 `patch_overrides`（仅包含改动文件的相对路径与新内容，**绝不直接污染原仓**），并编写确定性 `assertions`（`returncode`、`stdout_contains` / `stdout_not_contains`、`file_exists` / `file_contains` / `file_changed`）。
2. 先以 `confirm=false` 核对验证计划，再以 `confirm=true` 调用 `verify_patch_candidate`：
   - **唯一放行判定**：`verdict == "fix_verified"`（即 `unpatched.passed == false` 且 `patched.passed == true`）；
   - 若返回 `already_passing`：说明断言太弱，未真正复现原 Bug，必须先加严复现断言；
   - 若返回 `patch_still_failing` 或 `regression_introduced`：说明补丁未生效或引入新破坏，必须继续修正；
   - 同时检查 `patched.file_diff` 与 `patched.sqlite_diff`，确认补丁没有带来意外的附带文件或数据库写入漂移。

### 第三步：留下零依赖持续回归防线
1. 调用 `export_repro_test` 导出独立 `pytest` 测试：
   - `mode="continuous_regression"`（面向未来每次提交持续生效，而非仅测历史冻结快照）；
   - `intent="guard_fix"`（明确用于守护修复后的不变量）；
   - 验证 `zero_agentbisect_import == true`（未来 CI 无需安装 `agentbisect` 也能独立运行）。
2. 将补丁合入工作区后，调用 `run_ci_gate_check(repo_path, repro_tests=[test_file])` 验证当前 Commit SHA 下门禁判定为 `allow`（且在未修复提交上能可靠阻断）。

## 诚实汇报清单

向用户交付修复结论时，必须附带 4 项可核验事实：
1. 原仓失败 `run_id` 与失败断言详情；
2. 补丁副本通过 `run_id` 与 `verdict: "fix_verified"`；
3. 导出的独立 `test_<name>.py` 路径与零依赖确认；
4. `run_ci_gate_check` 返回的 `tested_commit` 与 `release` 结论。
