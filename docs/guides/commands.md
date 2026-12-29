# 命令、MCP 工具与 Python SDK

[安装与工作台](../USAGE.md) · [文档索引](../README.md)

以下示例从源码根目录运行，沿用安装时的 PowerShell 变量 `$py`。每次运行请选用新的输出目录。

## 常用命令

运行 `& $py -m agentbisect --help` 查看全部子命令。下面各行独立使用。请替换示例路径、提交号和配置文件。首次运行外部代码前先检查项目来源。

```powershell
& $py -m agentbisect doctor                                                   # 检查环境、Git、端口与可选依赖
& $py -m agentbisect quickstart --output runs/qs-demo                         # 一键生成离线演示调查与 HTML 证据页
& $py -m agentbisect advise . --store-root runs/workbench --changed app.py    # 持续调查助手：识别受影响检查与复发风险
& $py -m agentbisect ci-gate . --sarif out.sarif.json --pr-md pr.md           # Fail-Closed 门禁 + SARIF 2.1.0（--markdown 别名等价）
& $py -m agentbisect causal-roles --recorded                                  # 查看 JiuwenSwarm 五 Agent 四角色因果分解（支持实跑）
& $py -m agentbisect minimize --kind workspace_files --input ./sample --entry runner.py --expected-exit 7 --candidate a.txt --out-dir ./min # 通用 3 模态 1-minimal 失败最小化与复现 ZIP
& $py -m agentbisect disagree --help                                          # 多定位器分歧主动干预裁决
& $py -m agentbisect bisect . --good HEAD~3 --bad HEAD --pytest test_repro.py # O(log N) Git 提交二分
& $py -m agentbisect step-bisect --steps 8 --culprit-demo 5                   # O(log K) 步级二分定位（或传入 --spec）
& $py -m agentbisect patch-compete . --spec spec.json --repeat 2              # L4 四关补丁对撞 + pass^k
& $py -m agentbisect audit-mcp --help                                         # MCP 工具清单投毒与 Rug-Pull 审计（另支持 proxy --firewall / mcptox-bench）
& $py -m agentbisect memory list --store runs/workbench                       # 查看/召回跨版本行为记忆规则（--root 别名等价）
& $py -m agentbisect bundle inv.json --output bundle.html                     # 导出单文件离线脱敏 HTML 证据页（--out 别名等价）
& $py -m agentbisect sanitize runs/audit --output runs/clean                  # 脱敏并输出 redaction_receipt.json
& $py -m agentbisect scrub draft.pptx --output clean.pptx                     # 一键洗净批注/隐藏表/内嵌源表并复检
& $py -m agentbisect snapshot create . --store runs/workbench                 # 本地目录安全快照与后悔药（create/list/restore）
& $py -m agentbisect contract-diff . --base HEAD~1 --head HEAD                # 工具契约破坏性与规则变更检测
& $py -m agentbisect ci-init --target github --write .                        # 一键生成 GitHub/GitCode/pre-commit 门禁模板
& $py -m agentbisect chaos --demo --output runs/chaos                         # 3 枪上线前混沌红队打靶
& $py -m agentbisect suite --store runs/workbench                             # 批量复跑已导出的独立 pytest 回归套件
& $py -m agentbisect postmortem inv.json --output postmortem.md               # 生成带复发指纹的标准 Markdown 复盘单
```

## MCP 工具

首次接入时，在已安装 `agentbisect[mcp]` 的环境中运行 `agentbisect-mcp --print-config --allow-root "./my-agent"`（按需替换为实际本地项目目录），把输出合并到 MCP 客户端配置，再调用 `scan_agent_repo` 检查授权目录。仅启用 `--universal` 不授予文件访问权限。

导出时，MCP 默认 `intent="reproduce_bug"` 仅用于复现。守护修复需显式传 `intent="guard_fix"` 与独立期望，例如 `{"kind":"stdout_equals","text":"100"}` 或 `{"kind":"file_json_equals","path":"receipt.json","field":"total","equals":100}`。纯数字的 `stdout_contains` 同样按完整标准输出比较，忽略首尾空白。CI 发布时使用 `agentbisect ci-gate <repo> --require-regression --repro <test.py>`，缺少回归时暂停。只做静态检查无法验证修复。MCP 默认要求回归。

安装后运行 `Get-Command agentbisect-mcp` 查看入口。将以下配置合并到本地 `config/config.yaml` 的 `mcp.servers` 列表（推荐传 `--universal` 并按需添加白名单目录 `--allow-root <dir>`）；宿主未激活虚拟环境时，把 `command` 换成该程序的绝对路径。

```yaml
mcp:
  servers:
    - name: agentbisect
      enabled: true
      transport: stdio
      command: agentbisect-mcp
      args: ["--universal", "--allow-root", "./my-agent"]
      timeout_s: 300
```

| 通用工具（`--universal`，共 12 项） | 输入和输出 |
| --- | --- |
| `scan_agent_repo` | 静态扫描白名单目录的框架、工具副作用分级、缺失依赖、Spec-vs-Code 漂移疑点与 `agentbisect.yaml` 草案（不执行代码、不读 `.env`） |
| `snapshot_workspace` | 拍摄目录文件 SHA-256 与 SQLite 只读表快照 |
| `diff_snapshots` | 对比两次快照的文件增删改与 SQLite 表行差分 |
| `compare_runs` | 对比两次运行记录，返回首次行为分叉步与文件差异 |
| `inspect_container_artifact` | 递归检查 `.pptx`/`.xlsx`/`.docx`/`.zip` 的隐藏表、批注、嵌套附件与敏感模式 |
| `run_isolated_trial` | 默认 `confirm=false` 仅回显计划；`confirm=true` 在隔离副本应用干预并挂 `AgentBisectRail` 运行（支持 `auto_stub_missing` 显式开启） |
| `verify_patch_candidate` | 默认 `confirm=false` 回显计划；`confirm=true` 在双隔离副本分别运行原仓与补丁并按确定性断言判定修复与回归 |
| `export_repro_test` | 导出零 `agentbisect` 导入的独立回归 `pytest`（区分 `reproduce_bug` / `guard_fix`），默认在临时空目录自跑校验 |
| `run_ci_gate_check` | 对目标仓库执行 Fail-Closed CI 门禁校验，返回当前提交 SHA、`allow`/`hold`/`block` 判定与持续回归结果 |
| `audit_mcp_server_manifest` | 核对 MCP 工具清单指纹、隐藏字符投毒与 Rug-Pull 漂移 |
| `verify_memory_forgetting` | 验证 Dreaming 睡眠记忆写入护栏与遗忘/清除的反向复现完整性 |
| `attribute_failure_causes` | 基于 Who&When / ddmin 评估多步失败的责任归因与最小触发因素集 |

*(如需兼容旧版 3 个工单演示工具 `inspect_receipts`、`replay_ticket`、`export_regression`，可不传 `--universal` 或显式追加 `--include-demo-tools`。)*

连接器与诊断技能可分开分发。连接器压缩包包含 `hub/agentbisect` 整个目录（`mcp.json` 已默认启用 `--universal`），需要宿主能找到同版本的已安装入口。普通 Skill 单独选择同名目录。连接器不会读取模型配置或执行审批。

## Python SDK

核心包（`snapshot_tree`、`diff_trees`、`snapshot_sqlite`、`diff_sqlite`、`scan_repo`、`draft_manifest`、`RunStore`、`RuleRef`、`build_verdict`、`advise_on_changes`、`CustomCounterfactualLab`）为纯 Python 3.12 标准库（`dependencies = []`），可直接安装；按需追加可选依赖：`agentbisect[mcp]`、`agentbisect[web]`、`agentbisect[office]`、`agentbisect[openjiuwen]` 或完整版 `agentbisect[all]`。

```python
from pathlib import Path
from agentbisect.sdk import (
    CustomCounterfactualLab,
    advise_on_changes,
    diff_sqlite,
    diff_trees,
    scan_repo,
    snapshot_sqlite,
    snapshot_tree,
)

root = Path("path/to/your-agent")
profile = scan_repo(root)  # 静态扫描框架/工具副作用/疑点（不执行代码、不读 .env）
before_files = snapshot_tree(root)
before_db = snapshot_sqlite(root / "library.db")

# ...照常运行你的 Agent 或脚本...

print(diff_trees(before_files, snapshot_tree(root)))
print(diff_sqlite(before_db, snapshot_sqlite(root / "library.db")))
```

三个同步/异步回调接入任意项目的 `CustomCounterfactualLab`（支持 `fix`/`break` 模式、`repeats` 稳定性校验、四关对撞与独立 `pytest` 导出）详见 [SDK 接入指南](diagnose.md)。

命令行也可直接零冷导入使用：

```powershell
agentbisect scan path/to/your-agent --draft-yaml
agentbisect trace path/to/your-agent main.py --output runs/trace-01 --offline
```
