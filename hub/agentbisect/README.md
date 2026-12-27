# AgentBisect 连接器 0.9.0

先在 Python 3.12 环境安装 `agentbisect >= 0.9.0`（通用 12 工具 MCP 需 `pip install "agentbisect[mcp]"`；完整工作台与 openJiuwen 联调使用 `"agentbisect[all]"`）。确保宿主启动环境的 `PATH` 能找到 `agentbisect-mcp`（或改为虚拟环境内的绝对路径）。

## 通用模式（推荐，共 12 个通用工具）

先安装 `agentbisect[mcp]`。随包的 `mcp.json` 只用于工具发现。运行 `agentbisect-mcp --print-config --allow-root "D:/Projects/my-agent"`，将输出合并到客户端配置并重新连接。请替换成实际项目目录，使用 `scan_agent_repo` 确认能扫描该目录。可重复指定 `--allow-root`。

```powershell
agentbisect-mcp --universal --output "$HOME/.agentbisect/runs" --allow-root "D:/Projects/my-agent"
```

- `scan_agent_repo(repo_path)`：静态扫描仓库结构、框架、标准 MCP `types.Tool` 列表、工具副作用分级、规则条款、环境缺失依赖（`missing_imports`）与 `agentbisect.yaml` 草案（不执行代码、不读取 `.env`）。
- `snapshot_workspace(path, label?, sqlite_files?)`：拍摄目录文件 SHA-256 与 SQLite 只读表快照。
- `diff_snapshots(before_id, after_id)`：对比两次快照的文件增删改及 SQLite 表行增删。
- `compare_runs(left_run_id, right_run_id, store_dir?)`：对比任意两次运行（返回与工作台完全一致的 `first_divergence` 与文件差分）。
- `inspect_container_artifact(file_path, other_path?, forbidden_patterns?)`：递归检查 `.pptx`/`.xlsx`/`.docx`/`.zip` 的嵌套附件、批注、隐藏表与自定义敏感模式，支持双版本对比并忽略 `docProps/core.xml` 时间戳噪声。
- `run_isolated_trial(repo_path, script_rel?, probe_code?, confirm=false, ...)`：默认 `confirm=false` 仅回显执行计划；`confirm=true` 时在隔离临时副本上运行仓库脚本或短小 `probe_code` 反事实探针（自动注入 `ws` 与 `ws/src` 到 `PYTHONPATH`，支持 `file_overrides` / `tool_arg_overrides` / `block_tools`），绝不修改原仓库。
- `verify_patch_candidate(repo_path, patch_overrides, assertions, script_rel?, probe_code?, confirm=false, ...)`：默认 `confirm=false` 回显计划；`confirm=true` 时在两份独立隔离副本上分别执行原仓与补丁副本，按确定性断言返回 `fix_verified` / `already_passing` / `patch_still_failing` / `regression_introduced` 及双边 `run_id` / 文件与 SQLite 差分，绝不修改原仓库。
- `export_repro_test(name, repo_path, script_rel, assertions, mode="continuous_regression", intent="reproduce_bug", ...)`：生成零 `agentbisect` 导入的独立 `test_<name>.py`（支持 `continuous_regression` 持续回归守护与 `historical_repro` 历史复现，明确标注 `intent`），并可在临时空目录自跑一次 `pytest` 验证。
- `run_ci_gate_check(repo_path, repro_tests?, fail_on_high_drift=true)`：对目标仓库执行 fail-closed CI 门禁校验，返回当前 Git Commit SHA、`allow` / `hold` / `block` 发布判定与持续回归结果。

- `audit_mcp_server_manifest` 核对 MCP 清单。
- `verify_memory_forgetting` 检查记忆遗忘。
- `attribute_failure_causes` 评估失败归因。

生成修复保护时显式指定 `intent="guard_fix"` 和独立的业务期望，如 `{"kind":"stdout_equals","text":"100"}`。默认复现测试不能授权放行。执行 CI 的测试文件也必须位于授权目录。

## 兼容旧版演示工具

不传 `--allow-root` 且不传 `--universal` 时，保持默认兼容行为（`inspect_receipts` / `replay_ticket` / `export_regression`）；若需同时启用新旧工具，请追加 `--include-demo-tools`。
