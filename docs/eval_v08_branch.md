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

---

## 四、外部陌生仓真实 Live 对照实测（`exp/v08-eval`）

> **模型与预算**：OpenAI 兼容 DeepSeek 端点（`deepseek-flash`），预算 `max_llm_calls=12 / max_steps=18 / max_trials=18`；零针对测试仓名特化代码，两个目标外部仓库全程保持只读干净。  
> **离线接线回归**：`tests/test_exp_v08_prototypes.py` + `tests/test_investigation.py` → **`19 passed in 57.29s`**。  
> **证据目录**（本地未入库）：`D:\Competition\AgentBisect\evidence\exp_v08_live\`。

| 外部仓库（冻结提交） | Arm A 静态 | Arm B 被动 LLM（1 次调用） | Arm C AgentBisect（`exp/v08-eval`） | 导出 pytest 独立实跑 | 裁决 |
| --- | --- | --- | --- | --- | --- |
| **`tomato-reviewer`**<br>`b01d9578` | `3` 疑点<br>`allow` (`0.51s`) | `0` 确认 / `0` 导出 (`28.55s`)<br>仅称缺运行时证据，无法证实缓存风险 | **`status=budget_exhausted`**<br>`11` LLM / `19` steps / `2` trials (`129.65s`)<br>**`hypotheses_total=6`、`confirmed=2`、`refuted=1`**（证伪 L1 误报 `H1-test-file-cache-drift`）<br>**`exports_count=2`** | **`2/2 passed`**（设 `AGENTBISECT_TARGET_REPO`）<br>· `test_test_pep_kb_stale_cache_reuse.py`：`1 passed (2.78s)`<br>· `test_test_pep_kb_missing_cache_entry.py`：`1 passed (2.51s)` | `fail` / `confirmed_minimal` / **`block`** |
| **`mcp-servers/src/sqlite`**<br>`6f7c7f06` | `0` 疑点<br>`allow` (`0.26s`) | `0` 确认 / `0` 导出 (`33.04s`)<br>猜测 stdio 编码与相对路径，未定位 `server.py:149` 写语句判断缺陷 | **`status=budget_exhausted`**<br>`13` LLM / `15` steps / `5` trials (`154.08s`)<br>实测探针捕获 `WITH ... INSERT` 与 `REPLACE INTO` 静默返回 `[]` 且写入生效，但未在预算耗尽前落盘假设/导出<br>`hypotheses_total=0`、`confirmed=0`、`exports_count=0` | 无导出 | `inconclusive` / `pending_evidence` / **`hold`** |

### 诚实归因与已知边界（不夸大分母）

1. **真实自主导出率**：**`1/2`**（较此前 `0/2` 实现破零；若按“运行期探针实际捕获真实缺陷证据”计为 `2/2`，但 `sqlite` 未完成账本记录与导出，对外口径严格报告 **`1/2`**）。
2. **`tomato-reviewer` 破零的真实来源**：`auto_harness.status` 在 `tomato-reviewer` 上为 `"missing_tool"`（该仓为 OpenJiuwen 应用而非 `@mcp.tool()` MCP Server），因此本次破零主要归因于 **预算从 `8/12` 放宽至 `12/18` + 通用低预算优先导出提示**，而非 `auto_harness` 注入签名。
3. **导出语义微瑕（待后续修复）**：`tomato-reviewer` 导出的两份独立 pytest 虽实现零 `agentbisect` 导入且独立实跑全绿，但标签写成 `EXPORT_INTENT='guard_fix'`、断言实际锁定的是当前缺陷输出（语义等同 `reproduce_bug`），后续应在导出校验处强制区分 `reproduce_bug`（缺陷态必过）与 `guard_fix`（缺陷态必挂、修复态必过）。
4. **`sqlite` 未导出原因**：`auto_harness.status="ready"` 仅提取到 `main(db_path)`，模型虽在 Trial #1 就定位了 `WITH ... INSERT` / `REPLACE INTO` 静默返回缺陷，但继续耗费 4 次 trial 探测边界条件而未触发 `inv_record_hypothesis` / `inv_export_repro_test`；后续可增加“连续 2 次试验后若仍无记录则强提醒写入假设账本”的通用状态机约束。
5. **目标仓零污染验证**：`tomato-reviewer` 与 `mcp-servers/src/sqlite` 工作树均确认干净（无修改、无未跟踪文件）。
