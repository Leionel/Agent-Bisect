# AgentBisect 0.7.0

先在 Python 3.12 环境安装同版本 `agentbisect`（通用 MCP 第一批需要 `pip install "agentbisect[mcp]"`；完整功能使用 `"agentbisect[all]"`）。确保宿主启动环境的 `PATH` 能找到 `agentbisect-mcp`（或改为虚拟环境内的绝对路径）。

## 通用模式（推荐，第一至三批共 7 个通用原子工具）

启动时传入一个或多个白名单目录 `--allow-root <dir>`：

```powershell
agentbisect-mcp --output "$HOME/.agentbisect/runs" --allow-root "D:/Projects/my-agent"
```

- `scan_agent_repo(repo_path)`：静态扫描仓库结构、框架、工具副作用分级、规则条款与 `agentbisect.yaml` 草案（不执行代码、不读取 `.env`）。
- `snapshot_workspace(path, label?, sqlite_files?)`：拍摄目录文件 SHA-256 与 SQLite 只读表快照。
- `diff_snapshots(before_id, after_id)`：对比两次快照的文件增删改及 SQLite 表行增删。
- `compare_runs(left_run_id, right_run_id, store_dir?)`：对比任意两次运行（返回与工作台完全一致的 `first_divergence` 与文件差分）。
- `inspect_container_artifact(file_path, other_path?, forbidden_patterns?)`：递归检查 `.pptx`/`.xlsx`/`.docx`/`.zip` 的嵌套附件、批注、隐藏表与自定义敏感模式，支持双版本对比并忽略 `docProps/core.xml` 时间戳噪声。
- `run_isolated_trial(repo_path, script_rel, confirm=false, ...)`：默认 `confirm=false` 仅回显执行计划；`confirm=true` 时在隔离临时副本上应用 `file_overrides` / `tool_arg_overrides` / `block_tools` 并挂 `AgentBisectRail` 执行，绝不修改原仓库。
- `export_repro_test(name, repo_path, script_rel, assertions, ...)`：生成零 `agentbisect` 导入的独立 `test_<name>.py` 与最小 `fixture/`，默认在临时空目录（清空 `PYTHONPATH`）自跑一次 `pytest` 并返回回执。

*(说明：`pyproject.toml` 拆分后轻量核心无 `openjiuwen` 依赖；`scan_agent_repo`/`snapshot_workspace`/`diff_snapshots`/`inspect_container_artifact` 仅需 `pip install "agentbisect[mcp]"`，零改码挂载 `AgentBisectRail` 执行 `run_isolated_trial` 需 `pip install "agentbisect[mcp,openjiuwen]"` 或 `"agentbisect[all]"`。)*

## 兼容旧版演示工具

不传 `--allow-root` 且不传 `--universal` 时，保持 0.6.0 默认行为（`inspect_receipts` / `replay_ticket` / `export_regression`）；若需同时启用新旧工具，请追加 `--include-demo-tools`。
