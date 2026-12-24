# `exp/v08-eval` 独立分支实测评估报告（双帧代理 · 零执行审计 · Auto-Harness）

> **分支**：`exp/v08-eval`（基于 `main @ 23d7942` 分叉，完全不污染决赛主线 `main`）  
> **实测验证**：`pytest -B -p no:cacheprovider -v tests/test_exp_v08_prototypes.py tests/test_ddmin_multi_cause.py tests/test_security_hardening_stitch.py tests/test_swarm_bridge_and_rsi.py` → **`22 passed in 59.93s`**（纯 Python 3.12 标准库，零新增依赖，零付费模型调用）

---

## 一、三项演进能力升级与端到端实测结论

| 方向 | 核心模块与 CLI 入口 | 本轮新增验证与实测结果 | 剩余边界与风险 | 决赛前是否建议合入 `main` |
| --- | --- | --- | --- | --- |
| **1. MCP Stdio 透明中间人代理** | `src/agentbisect/mcp_proxy.py`<br>`agentbisect proxy` | ✅ **NDJSON + LSP `Content-Length` 双帧自动识别与对称回写**<br>✅ `--workspace` 逐调用 SHA-256 文件差分（实测捕获 `added: ["cached_note.txt"]`）<br>✅ `--shadow` 写工具拦截且上游实收 `0` 次<br>✅ `--chaos-mode error`（`-32099`）/`drop_field`/`delay` 注错与 Windows 句柄干净退出 | 未接入 Web 工作台前端展示；需在 Linux/Node/Rust 真实第三方 MCP 客户端上再跑一轮跨语言兼容性验真。 | **可低风险候选合入（推荐仅在决赛后 v0.8 合入）**：代码独立纯 stdlib，但目前无视频/PPT 镜头，冻结前合入需重算审计行数。 |
| **2. MCP 防投毒 & Rug-Pull 审计** | `src/agentbisect/mcp_audit.py`<br>`agentbisect audit-mcp` | ✅ **真实 stdio 零执行握手**（`initialize` → `notifications/initialized` → `tools/list`，实测 `tools/call` 次数为 `0`）<br>✅ **自举狗粮测试通过**：实连自家 `agentbisect-mcp --universal` → **`tools_audited=9`、`zero_tool_execution=True`、`light="green"`**<br>✅ 恶意 mock 服务检出 `\u200b` 零宽字符、`<IMPORTANT>`、`.env` 外泄诱导与 Rug-Pull 指纹突变（`light="red"`，CLI 退出码 `2`） | 静态/握手模式无法捕获运行时动态返回的提示词注入（仍需配合 `scrub` 与运行时门禁）；定位偏供应链安全，容易分散主线评审焦点。 | **建议留在 `exp/v08-eval`，作为 v0.8 安心模式重磅扩展**。 |
| **3. L1 Auto-Harness 合成桥** | `src/agentbisect/auto_harness.py`<br>`agentbisect auto-harness` | ✅ AST 静态提取公开函数签名与**布尔默认参数开关（`boolean_toggles`）**<br>✅ 真实 `examples/trip_agent` 与 `examples/research_agent` 扫描通过；CLI `--run` 隔离执行返回 `returncode=0` 与 `harness_ready` | 仅消除“找入口、猜开关、搭临时夹具”的冷启动开销，不自动合成业务语义断言；不应在冻结前针对外部测试仓特化刷分。 | **建议留在 `exp/v08-eval`，作为 v0.8 调查官前置加速器**。 |

---

## 二、CLI 使用速查（仅 `exp/v08-eval` 分支）

```powershell
# 1. 透明代理任意 stdio MCP（双帧自适应 + 录盘 + 文件差分 + 影子防火墙）
.\.venv\Scripts\python.exe -m agentbisect proxy --record runs/mcp_flight.jsonl --workspace . --shadow -- python server.py

# 2. 零执行握手审计任意 stdio MCP 或导出的 tools.json（红灯返回退出码 2）
.\.venv\Scripts\python.exe -m agentbisect audit-mcp --baseline runs/mcp_base.json -- agentbisect-mcp --universal --allow-root .
.\.venv\Scripts\python.exe -m agentbisect audit-mcp --tools-json tools.json

# 3. 从 L1 AST 扫描确定性合成可执行探针脚手架（含 boolean_toggles）
.\.venv\Scripts\python.exe -m agentbisect auto-harness examples/trip_agent --run --out runs/probe.py
```

---

## 三、完整测试明细（`22 / 22 passed`）

- `tests/test_exp_v08_prototypes.py`（`7/7`）：NDJSON 录盘/差分/影子/混沌、Content-Length 双帧、`audit-mcp` 离线投毒与 Rug-Pull、恶意 stdio 零执行握手、**`agentbisect-mcp` 9 工具自举狗粮审计**、`auto-harness` 布尔开关与真实示例仓、CLI 冒烟。
- `tests/test_ddmin_multi_cause.py`（`5/5`）：单因快路径、合取并发 AND、析取冗余 OR、三因组合与记忆化、边界 Fail-Closed。
- `tests/test_security_hardening_stitch.py`（`5/5`）：密钥剥离、`confirm=true`、路径穿越/选项注入/流式 ZIP 预算防护。
- `tests/test_swarm_bridge_and_rsi.py`（`5/5`）：官方 v3 归档桥接、跨会话拒绝、完整性降级、工作台与 RSI 导出回归。
