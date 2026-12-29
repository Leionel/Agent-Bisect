# AgentBisect v0.9.0 · 架构总览与实证证据导航

> **一句话定位**：当 Agent 做错一件事，AgentBisect 用**纯 Python 3.12 标准库核心**（`dependencies = []`，`0.0%` 第三方源码）在隔离副本中通过**反事实干预、三态撤销验真与四关补丁对撞**锁定真实根因，并将一次事故同步沉淀为**零依赖 CI 持续回归测试**与**跨版本保护规则**。

- **发布版本**：`v0.9.0`（核心包零必装第三方依赖，可选扩展 `[mcp]`、`[web]`、`[office]`、`[openjiuwen]`、`[all]`）
- **交互入口**：`54` 个 CLI 子命令 · `12` 个通用 MCP 工具（`agentbisect-mcp --universal`）· 双模式本地工作台（安心模式 / 专业模式）· 无框架 Python SDK（`CustomCounterfactualLab`）· `openJiuwen` 3-Rail 插件（`plugins/flight-recorder`）与 原生 `SwarmSkill`（`counterfactual-bug-hunt`）

---

## 1. v0.9.0 核心架构亮点

| 能力层 | 核心模块与机制 | 关键特性与安全红线 |
| --- | --- | --- |
| **纯标准库核心** | `snapshot_tree` / `diff_trees` / `snapshot_sqlite` / `diff_sqlite` / `scan_repo` / `RunStore` / `ci_gate` | `pyproject.toml` 保持 `dependencies = []`；零冷启动，不强依赖 `openjiuwen`；导出回归测试零 `agentbisect` 导入 |
| **因果定位与三态验真（L2–L3）** | `step_bisect`、`ddmin`、`resolve_disagreement_by_intervention`、L3 候选修改三态验真、`auto_stub_missing` | `原版失败 → 干预/补丁通过 → 撤销复现失败`；多定位器分歧主动裁决；缺依赖自动补桩**默认关闭、显式开启**，且不对已安装包子模块盲目打桩 |
| **多 Agent 四角色因果分解** | `causal_roles.py`、`swarm_incident.py`、原生 `SwarmSkill`（`counterfactual-bug-hunt`） | 区分「引入错误 / 被动传播 / 防线漏检 / 正常」四角色；原生 SQLite span 与 `RunStore` 精确对齐；不足证据返回 `missing_fact` |
| **通用失败最小化器** | `minimizer.py`、`minimizer_replay.py`、`agentbisect minimize` | 支持 `workspace_files` / `text_context` / `step_sequence` 三模态 `1-minimal` 缩减，导出含 `repro_verify.py` 与 in-toto 回执的独立复现 ZIP |
| **四关对撞与持续护航（L4 + CI）** | `patch-compete`、`pass^k`、`advise`、`ci-gate`、行为记忆规则本 | 正常/事故/防偷懒/变体四关过滤；修改代码后自动识别受影响测试与复发告警；`ci-gate` 默认拒绝 `reproduce_bug` 误放行，输出 SARIF 2.1.0 与 PR Markdown |
| **无框架 SDK 与 MCP/安全护栏** | `CustomCounterfactualLab`、`agentbisect-mcp`（12 工具）、`audit-mcp`、`proxy --firewall`、`memory_guard` | 三个同步/异步 Python 回调接入任意项目（`fix`/`break` + 重复稳定性校验）；MCP 防火墙防投毒与 Rug-Pull；Dreaming 睡眠记忆防投毒与遗忘核验 |

---

## 2. 核心实证总表（离线确定性 vs Live 付费严格分离）

### A. 离线零付费确定性实证（可独立离线复现）

| 实证主题 | 实测结果 | 复现与口径说明 | 详细报告 |
| --- | --- | --- | --- |
| **回归与静态检查** | 按测试 ID 去重，Python 644/644，Node 22/22。Python 首轮 642 项，复验 37 项，重叠 35 项。 | 首轮与复验各有 69 条和 1 条警告。 | [12 月 29 日终检](V09_FINAL_RECHECK.md) |
| **SQLite MCP 真实写入故障消融** | 8 场景五轮隔离对照：`原版 3/8` → `只改 A 5/8` → `只改 B 3/8` → `A+B 8/8` → `撤销 3/8`；CI 门禁 **`1 → 0 → 1`** | 固定 `mcp-servers/src/sqlite@6f7c7f06`；0 付费调用，原仓零写入 | [V09_DAY5C_CASE.md](V09_DAY5C_CASE.md) |
| **JiuwenSwarm 五 Agent 四角色事故** | 5 轮 × 5 ReActAgent，`RuntimeSessionCoordinator` 原生 span 与 `RunStore` **`25/25`** 对齐；1 行治本（修采集）**`4/4`** vs 1 行止损（修审核）**`2/4`** vs 偷懒拒答 **`0/4`**；CI 门禁 **`block(1) → allow(0) → block(1)`** | 使用本地确定性模型替身（50 次调用、0 付费）；未测自主路由与 Live 模型质量 | [V09_DAY57_SWARM_INCIDENT.md](V09_DAY57_SWARM_INCIDENT.md) |
| **持续护航（Advisor）与独立 `ci-gate`** | 账单 `115 → 100 → 115` 三态验真（3/6 试跑、0 模型调用）；独立临时 Git 仓 3 提交实跑 L3+L4 双测试：**`602c18c allow/0` → `0f1b57c block/1` → `8ea791f allow/0`** | `advise` 与 `ci-gate` 精准标出同一条测试的复发；JSON/PR/SARIF 提交号与 `HEAD` 一致 | [V09_DAY58_ADVISOR_SDK.md](V09_DAY58_ADVISOR_SDK.md) · [V09_DAY510_ACCEPTANCE.md](V09_DAY510_ACCEPTANCE.md) |
| **0.9.0 独立接入 4/4** | 运费、Time Server、双 Agent 票价、MCP 标准流首次调查及导出分别用时 7.161、38.755、124.995、26.532 秒。 | 离线缓存下每组一次，每组 7/7。计时含建环境与缺依赖恢复，不含构建与首次下载。 | [自动接入回执](evidence/final090/acceptance.json) |
| **通用失败最小化器 & 分歧裁决** | 3 模态合成压缩率：**`90.00%` / `98.89%` / `95.83%`**（平均 **`94.91%`**），Day 5.10 独立 ZIP 空目录复验空白对照 **`3/3`**、反删 **`7/7`**；多定位器分歧裁决 **`6/6`**（单因评估次数降 **`84.21%`**）；缺失依赖导入跨过 **`0/3 → 3/3`**（零误打桩 `1/1`） | 3 组为可控合成输入；B1 仅验证模块导入层，不冒充端到端自主排障 | [V09_DAY59_EVALUATION.md](V09_DAY59_EVALUATION.md) |
| **`mini-mcptox-v2` 双运行时防火墙** | Python 与 Node.js 均实现裸连 `0/31` → 防火墙 **`31/31`**，正常误拦 **`0/8`**；额外延迟中位数 Python **`0.015 ms`**（P95 `0.104 ms`）、Node **`0.110 ms`**（P95 `0.235 ms`） | **同一批 39 条夹具在两套运行时分别复验，不合并宣称为 78 个独立样本** | [V09_DAY5_EVALUATION.md](V09_DAY5_EVALUATION.md) |
| **Co-RSI 行为门禁** | 开发集 `3/6 → 6/6`，独立输入留出集 `4/8 → 8/8`，正常对照退化 **`0/3` / `0/4`**，偷懒候选拦截 **`2/2`** | 本地确定性解释器与固定任务模板，未写回生产 Skill | [V09_DAY5_EVALUATION.md](V09_DAY5_EVALUATION.md) |

### B. 12 月 29 日外仓复测

同一组 3 个仓库中，2 个至少有一次隔离试跑成功，0 个在预算内完整结束调查。SQLite 的候选补丁通过了三态验真和单条回归，但删除了 6 个原有工具，完整 CI 门禁拦截了合入。全流程验收为 0/3。查看[本轮证据与两轮对照](V09_FINAL_RECHECK.md)。

#### Day 5 至 Day 5.11 历史结果

严格只读、零仓库特化、零重发、固定同一批 3 个陌生外部仓（`community/tomato-reviewer@b01d9578`、`src/sqlite@6f7c7f06`、`community/finsight-agent@b01d9578`），DeepSeek `deepseek-flash`（`temperature=0`，独占槽位账本）：

| 指标（分母恒为 3，方括号为 Wilson 95% 区间） | Day 5（Before，Arm C） | Day 5.11（After，Arm C） | 关键观察 |
| --- | ---: | ---: | --- |
| 主动臂请求（收到 / 发出 / 上限 / 未知） | `27 / 29 / 36 / 2` 未知 | **`34 / 34 / 36 / 0`** 未知 | 传输完整率 100%；AST 审核替代人工等待，单目标耗时 `114–201s → 68–73s` |
| 至少 1 次隔离业务试跑退出 0 | `2/3 [20.8%, 93.9%]` | **`3/3 [43.9%, 100.0%]`** | 有效试跑 `3/8 → 10/14`；`tomato` 推进到冷暖缓存对照，`finsight` 脱离全败 |
| 完整调查（`completed` 且无中止） | `1/3 [6.1%, 79.2%]`（`sqlite`） | `1/3 [6.1%, 79.2%]`（`finsight`） | `finsight-agent` 借助 `dependency_hint` 收敛并确认真实 `IndexError`，导出 `reproduce_bug` 测试通过空目录 pytest |
| 自主触发 `inv_verify_candidate_fix` | `0/3`（当时无此工具） | **`1/3 [6.1%, 79.2%]`**（`sqlite`） | 反作弊、原版失败、正常对照与撤销复现均通过，仅因原生 `sqlite3` `WITH...INSERT` 返回 `rowcount=-1` 未一次验真 |
| 全验收（三态验真 / `guard_fix` / CI `1→0`） | `0/3 [0.0%, 56.1%]` | **`0/3 [0.0%, 56.1%]`** | **诚实未达全验收**：暴露了 `day5_common.clean()` 正则误伤历史 JSON 换行转义（`as e:` 后接换行）与已安装包子模块漂移两条真实工程边界 |

详见 [V09_DAY5_EVALUATION.md](V09_DAY5_EVALUATION.md) 与 [V09_DAY511_LIVE_EVAL.md](V09_DAY511_LIVE_EVAL.md)。

---

## 3. 生态资产与开源上游状态（严格诚实口径）

- **openJiuwen Agentic Hub 的 8 项公开资产已全部通过审核**（2026-12-29，按资产去重）。
  - **4 项原有资产已发布**
    - Agent 插件：[Agent 运行记录与护栏插件](https://agentichub.openjiuwen.com/assets/f14faa53f6764e45becc8ed534707dad?version=0.1.0)（`0.1.0`，`Published`）
    - Skill：[Python MCP 服务隐藏问题检查](https://agentichub.openjiuwen.com/profile/plugins/2aeeccd4b29942ab8d4a3c8dd8841145)（`0.8.0`，`Published`）
    - Skill：[代码补丁验收与回归检查](https://agentichub.openjiuwen.com/profile/plugins/6e29a379d5f54889881e1f0bc31fc902)（`0.8.0`，`Published`）
    - Skill：[Agent 运行记录与故障排查指南](https://agentichub.openjiuwen.com/profile/plugins/f613bdae63894686a3cc0ebeb1906a22)（`0.1.0`，`Published`）
  - **2 项已有资产的新版已过审**
    - 连接器：[AgentBisect 调试与验证工具集](https://agentichub.openjiuwen.com/assets/2d34497d24ea4367b63f72e1e7c9ffab?version=0.9.0)（`0.8.0` Published → **`0.9.0` 已通过审核**，含 12 工具通用 MCP）
    - Swarm Skill：[疑难 Bug 排查与复核小队](https://agentichub.openjiuwen.com/profile/plugins/67c972a8aa284f70b2854d9136f69e78)（`0.7.0` Published → **`0.8.0` 已通过审核**）
  - **2 项新增安全 Skill 已过审**
    - Skill：[睡眠记忆防投毒与遗忘验证](https://agentichub.openjiuwen.com/profile/plugins/8edd7f6adda648a39c841b5a74cbd970)（`dreaming-memory-guard`，**`0.9.0` 已通过审核**）
    - Skill：[MCP 工具链防投毒与 Rug-Pull 防火墙](https://agentichub.openjiuwen.com/profile/plugins/030d7197d2584c43bfc6a235f6c83274)（`mcp-supply-chain-guard`，**`0.9.0` 已通过审核**）
- **上游开源 PR / RFC（全部如实标注为 `open`，均未合并）**：
  - [openJiuwen-ai/agent-plugin#26](https://github.com/openJiuwen-ai/agent-plugin/pull/26)（`flight-recorder` 插件，`open`）
  - [openJiuwen-ai/agent-core#4210](https://github.com/openJiuwen-ai/agent-core/pull/4210)（修复 `#3282`，`open`；已在 [PR_REVIEW_RESPONSE_NOTES.md](upstream/PR_REVIEW_RESPONSE_NOTES.md) 中通过 Git 对象树只读核实审稿意见并完成 1 行最小修复的内存验证）
  - [openJiuwen-ai/agent-core#4211](https://github.com/openJiuwen-ai/agent-core/issues/4211)（同步至 GitCode `#2880`，`extra_rails` RFC，`open`）

---

## 4. 评委快速核验

**先看样例。** [静态工作台](https://leionel.github.io/Agent-Bisect/lab.html#v09)可直接查看 1,200 元被报成 900 元的订单。页面使用留档数据，不接入本机文件或模型。

**在本机跑一次。** 准备 Windows、Git、uv 和 Python 3.12。在源码根目录使用 PowerShell。下面单独建立只含标准库核心的环境，执行静态诊断、查看历史样例、生成一次本地门禁报告。安装构建工具需要下载或已有缓存。

```powershell
$fast = Join-Path $env:TEMP ("ab-fast-" + [guid]::NewGuid().ToString("N"))
uv venv $fast --python 3.12
$py = Join-Path $fast "Scripts\python.exe"
uv pip install --python $py --no-deps .
& $py -m agentbisect doctor
& $py -m agentbisect causal-roles --recorded
$out = Join-Path $env:TEMP ("agentbisect-" + [guid]::NewGuid().ToString("N"))
& $py -m agentbisect quickstart --output $out
Get-Content (Join-Path $out "quickstart_pr.md") -Encoding utf8
```

`doctor` 的可选依赖缺失是核心环境下的预期结果。`causal-roles --recorded` 读取五 Agent 的历史结果。`quickstart` 在独立样例中发现缓存风险，报告为 `BLOCK`。命令成功生成报告与发布放行分别判定。

### 扩展核验

需要交互式工作台或完整验包时，先按 [README 的运行说明](../README.md#运行)安装完整环境。在第一窗口运行工作台，浏览器打开 http://127.0.0.1:8765/ 。按 Ctrl+C 可停止。

```powershell
& .\.venv\Scripts\python.exe -m agentbisect web --port 8765
```

在第二窗口进入源码根目录。先构建本机 wheel，再执行独立安装和验包。全程无模型调用。安装所需包已缓存后，可给两条命令追加 `--offline`。耗时取决于设备和缓存。两次 Windows 离线复验含构建分别约 325 秒和 281 秒。

```powershell
$py = ".\.venv\Scripts\python.exe"
uv build --wheel --python $py --no-build-isolation
$verify = Join-Path $env:TEMP ("ab-wheel-" + [guid]::NewGuid().ToString("N"))
& $py tools/verify_wheel.py --wheel dist/agentbisect-0.9.0-py3-none-any.whl --output $verify
Get-Content (Join-Path $verify "validation.json") -Encoding utf8
```

完整验包检查安装隔离、Office 样例、会话恢复和独立分叉。`passed=true` 表示全部预期满足，其中重建后的对照分支应拒绝恢复并返回 2。另可在完整环境中运行以下离线实验。

```powershell
& $py scripts/eval_day59_minimizer_and_autonomy.py --out "$env:TEMP\ab-day59-check.json"
& $py -B -m pytest -q tests/test_v09_d511_live_eval.py tests/test_day511_release_gate.py tests/test_day5_history_redaction.py
```

未准备外仓时，B1 跳过，不能将跳过项计为通过。

---

## 5. 可复现命令速查

| 场景 | 命令示例 |
| --- | --- |
| 静态扫仓与清单草案 | `agentbisect scan ./your-agent --draft-yaml` |
| 隔离试跑与追踪 | `agentbisect trace ./your-agent main.py --output runs/trace-01 --offline` |
| 持续调查助手推荐 | `agentbisect advise ./billing --store-root ./workbench --changed invoice.py` |
| Fail-Closed 发布门禁 | `agentbisect ci-gate ./billing --repro ./guards/test_l3.py --require-regression --sarif review.sarif --pr-md review.md` |
| 通用失败最小化 | `agentbisect minimize --kind workspace_files --input ./sample --entry runner.py --expected-exit 7 --candidate cached.txt --candidate noise.txt --out-dir ./result` |
| 打印 12 工具 MCP 配置 | `agentbisect-mcp --print-config --allow-root ./my-agent` |
| 独立接入 4 项验证 | `python scripts/verify_external_dev_onboarding.py --only D --output ../onboarding-mcp` |

---

## 6. 完整实证文档导航

| 文档 | 内容摘要 |
| --- | --- |
| [README.md](../README.md) | 项目主页、安装指南、双模式工作台、12 工具 MCP 与 54 子命令使用说明 |
| [V09_DAY5_EVALUATION.md](V09_DAY5_EVALUATION.md) | Day 5 四表实测：外部仓盲测基线、单 Agent vs 三角色消融、Co-RSI 门禁、Who&When 与 `mini-mcptox-v2` 双运行时防火墙 |
| [V09_DAY5C_CASE.md](V09_DAY5C_CASE.md) | `mcp-servers/src/sqlite` 真实写入故障 8 场景五轮消融与 `1 → 0 → 1` 独立复验 |
| [V09_DAY57_SWARM_INCIDENT.md](V09_DAY57_SWARM_INCIDENT.md) | JiuwenSwarm 五 Agent 四角色事故（PO-41 1,200 报 900）、25/25 span 对齐与免安装复验包 |
| [V09_DAY58_ADVISOR_SDK.md](V09_DAY58_ADVISOR_SDK.md) | 持续调查助手（Advisor）与无框架 `CustomCounterfactualLab` Python SDK（同步/异步、`fix`/`break`、重复稳定性） |
| [V09_EXTERNAL_ONBOARDING_REPORT.md](V09_EXTERNAL_ONBOARDING_REPORT.md) | 外部开发者独立 wheel 接入七项判据与 Day 5.8 三类项目历史基线 |
| [V09_DAY59_EVALUATION.md](V09_DAY59_EVALUATION.md) | 3 模态失败最小化（平均 94.91%）、4 外部仓缺失依赖对照（`0/3 → 3/3`）与多定位器分歧裁决（`6/6`） |
| [V09_DAY510_ACCEPTANCE.md](V09_DAY510_ACCEPTANCE.md) | 从账单故障到 3 提交 `ci-gate` 拦截闭环、4/4 独立接入（含 12 工具 MCP stdio）与全仓 `607/607` 回归验收 |
| [V09_DAY511_LIVE_EVAL.md](V09_DAY511_LIVE_EVAL.md) | 陌生外部仓 Live Before vs After 复测（`2/3 → 3/3` 隔离试跑、`finsight-agent` 真实 `IndexError`、`0/3` 全验收诚实边界） |
| [PR_REVIEW_RESPONSE_NOTES.md](upstream/PR_REVIEW_RESPONSE_NOTES.md) | 上游 `agent-core#4210`、`#4211`、`agent-plugin#26` 只读审稿核实与步骤检查点 `delete` delta 1 行最小修复验证 |
| [ECOSYSTEM_CONTRIBUTION.md](ECOSYSTEM_CONTRIBUTION.md) | openJiuwen 生态插件、Hub 资产与上游贡献说明 |
