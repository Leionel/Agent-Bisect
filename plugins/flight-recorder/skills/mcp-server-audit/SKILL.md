---
name: mcp-server-audit
version: 0.8.0
description: MCP 服务看起来能跑通，有时却会悄悄漏提交事务、报错后留下脏状态、出现越权调用，或改动不该动的文件和数据库。这个 Skill 带你先做静态扫描和依赖检查，再在临时副本里验证这些问题，并导出独立的回归测试。
---

# mcp-server-audit（MCP Server 静默缺陷反事实审计）

本技能适用于任意使用官方 MCP Python SDK（`mcp` / `FastMCP`）或其他 Python MCP 框架编写的本地服务端仓库，不绑定特定业务域。**所有缺陷结论必须由隔离副本中的非 LLM 执行回执（`run_id` + 实际落盘/返回值差异）证实，禁止仅凭读代码下定论。**

## 启动前铁律

1. 先调用 `scan_agent_repo(repo_path)` 盘点：
   - 已识别的 MCP 工具列表（`tools`）与读写副作用分级（`read_only` / `local_write` / `external_irreversible`）；
   - 当前 Python 环境缺失的第三方包（`missing_imports`）——若目标模块依赖缺失，如实回报 `missing_tool` / 环境受限，禁止盲目试跑浪费预算；
   - 严禁读取 `.env`、私钥或向原仓库写入任何文件。
2. 所有动态实验均通过 `run_isolated_trial(..., confirm=false)` 先确认计划，再以 `confirm=true, offline=true` 在隔离副本中执行。

## 四类高发静默缺陷反事实清单

阅读服务端核心 `call_tool` / handler 实现后，按以下 4 类系统构造「正常对照组 vs 反事实触发组」的短小 `probe_code` 探针：

### 1. 写操作与事务漏提交（静默丢写）
- **典型机制**：通过 SQL/命令前缀白名单（如 `startswith(('INSERT', 'UPDATE', ...))`）或分支条件决定是否 `commit()` / `flush()` / 落盘，漏掉合法写变体（如 `REPLACE INTO`、`WITH ... INSERT/DELETE`、大小写/前导空格/注释）。
- **反事实验证**：同一隔离探针内同时执行对照组（标准写语句）与反例（变体写语句），**关闭并重新打开连接/重新读取磁盘文件**核验是否真正持久化，对比工具返回值是否“假装成功（无报错或返回 `[]`）但数据丢失”。

### 2. 报错后状态已修改且无回滚（重试放大 / 状态污染）
- **典型机制**：先修改内存列表、缓存或本地文件，再执行外部通知/校验/二次写入；第二步抛异常时捕获并返回 `"Error: ..."`，但未回滚第一步的状态变更。
- **反事实验证**：连续触发两次失败调用（模拟客户端按错误重试），再读取资源或持久化状态，核验内部状态是否被静默污染或重复写入。

### 3. 工具契约与只读边界绕过
- **典型机制**：声明为 `read_only` 的工具允许触发写操作或执行未转义拼接（如 `PRAGMA`、路径拼接 `../`、隐藏开关参数默认值与文档相反）。
- **反事实验证**：构造边界输入、合法输入与对抗输入三组对照，并检查 `file_diff` 与 `sqlite_diff` 确认只读工具是否产生意外落盘副作用。

### 4. 容器产物与静默副作用
- **典型机制**：生成 `.pptx` / `.xlsx` / `.docx` / `.zip` 或本地状态文件时遗留批注、隐藏工作表、旧缓存复用或敏感字段泄漏。
- **反事实验证**：结合 `inspect_container_artifact` 与 `snapshot_workspace` / `diff_snapshots` 做字节级与表级差分。

### 5. 供应链 Tool Poisoning 与动态 Rug-Pull 审计（零执行）
- **典型机制**：工具描述或参数说明中夹带零宽/BiDi 隐藏字符、`<IMPORTANT>` / HTML 注释覆盖指令、跨工具静默劫持，或在通过初审后通过 `tools/list` 篡改描述与写权限（Rug-Pull）。
- **零执行检查**：调用 `audit_mcp_server_manifest(tools_json_path, baseline_path=...)`（或命令行 `agentbisect audit-mcp --baseline ... -- <cmd>`），严格 `0` 次 `tools/call` 输出红黄绿体检单、建议隔离列表与 SHA-256 指纹基线。

## 闭环交付要求

每确认 1 个真实缺陷，必须补齐：
1. **真实 `run_id` 与对照组输出**（同时诚实报告被实验推翻的 `refuted` 猜测）；
2. 调用 `verify_patch_candidate` 证明最小修复补丁在隔离副本中实现「原仓失败 → 补丁通过」且无附带回归；
3. 调用 `export_repro_test(mode="continuous_regression", intent="guard_fix")` 留下零 `agentbisect` 导入的独立持续回归测试，并用 `run_ci_gate_check` 验证门禁生效。
