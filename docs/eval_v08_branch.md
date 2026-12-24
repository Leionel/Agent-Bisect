# `exp/v08-eval` 独立分支实测评估报告（冻结后三项演进方向）

> **分支**：`exp/v08-eval`（基于 `main @ 23d7942` 分叉，不污染决赛主线 `main`）  
> **实测验证**：`pytest -v tests/test_exp_v08_prototypes.py` → **`3 passed in 1.62s`**（纯 Python 3.12 标准库，零外部依赖）

---

## 一、三项方向实测原型与工程评估结论

| 方向 | 原型模块 | 实测结果 | 真实工程边界与风险 | 是否建议决赛前合入 `main` |
| --- | --- | --- | --- | --- |
| **1. MCP Stdio 透明中间人代理 (`proxy`)** | `src/agentbisect/mcp_proxy.py` | Windows 真实子进程端到端实测通过：读工具透明转发、写工具 `--shadow` 拦截且上游实收 `0` 次、`--chaos error` 精准注错、JSONL 完整落盘。 | 当前覆盖标准 NDJSON 帧；若要兼容所有 Node/Rust 客户端，还需补 LSP-style `Content-Length` 帧解析、非缓冲子进程句柄关闭边界与 CLI 接线。 | **适合作为 v0.8 首选合入项**（已有可跑原型，决赛前保持在 `exp/v08-eval` 避免动主线 CLI 契约） |
| **2. MCP Tool Poisoning & Rug-Pull 审计 (`audit-mcp`)** | `src/agentbisect/mcp_audit.py` | 零执行实测通过：检出零宽字符 (`\u200b`)、`<IMPORTANT>` 覆写、`.env` 凭据外泄诱导，以及跨版本 SHA-256 指纹漂移与权限升级 Rug-Pull，输出红黄绿与阻断清单。 | 静态/握手级审计对显式模式准确率极高，但要接真实外部 MCP `tools/list` 仍需加超时与进程清理护栏；定位偏供应链安全，会分散当前答辩主线。 | **适合 v0.8 挂入安心模式**，作为独立安全扩展发布 |
| **3. L1 Auto-Harness 合成桥 (`auto-harness`)** | `src/agentbisect/auto_harness.py` | 在合成仓库上实测通过：读 `intake.scan_repo()` 自动生成可执行隔离脚手架并通过真实子进程运行输出目标可调用符号列表；缺包时提前报 `missing_tool`。 | 能显著消除“导入路径与临时夹具搭建”的冷启动预算浪费，但**无法自动生成业务语义断言**（仍需用户规则或受控模型填写反事实扰动）；不应为刷外部仓 `0/2` 定制特化脚手架。 | **作为 v0.8 调查官前置加速器**，避免在冻结前用付费模型赌随机性 |

---

## 二、复现命令

```powershell
git checkout exp/v08-eval
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -v tests/test_exp_v08_prototypes.py
```
