# AgentBisect v0.9.0 · 架构总览与实证证据导航

> **一句话定位**：当 Agent 做错一件事，AgentBisect 用**纯 Python 3.12 标准库核心**（`dependencies = []`，`0.0%` 第三方源码）在隔离副本中通过**反事实干预、三态撤销验真与四关补丁对撞**锁定真实根因，并将一次事故同步沉淀为**零依赖 CI 持续回归测试**与**跨版本保护规则**。

- **发布版本**：`v0.9.0`（核心包零必装第三方依赖，可选扩展 `[mcp]`、`[web]`、`[office]`、`[openjiuwen]`、`[all]`）
- **交互入口**：`54` 个 CLI 子命令 · `12` 个通用 MCP 工具（`agentbisect-mcp --universal`）· 双模式本地工作台（安心模式 / 专业模式）· 无框架 Python SDK（`CustomCounterfactualLab`）· `openJiuwen` 3-Rail 插件（`plugins/flight-recorder`）与 5 文件 `SwarmSkill`（`counterfactual-bug-hunt`）

---

## 1. v0.9.0 核心架构亮点

| 能力层 | 核心模块与机制 | 关键特性与安全红线 |
| --- | --- | --- |
| **纯标准库核心** | `snapshot_tree` / `diff_trees` / `snapshot_sqlite` / `diff_sqlite` / `scan_repo` / `RunStore` / `ci_gate` | `pyproject.toml` 保持 `dependencies = []`；零冷启动，不强依赖 `openjiuwen`；导出回归测试零 `agentbisect` 导入 |
| **因果定位与三态验真（L2–L3）** | `step_bisect`、`ddmin`、`resolve_disagreement_by_intervention`、L3 候选修改三态验真、`auto_stub_missing` | `原版失败 → 干预/补丁通过 → 撤销复现失败`；多定位器分歧主动裁决；缺依赖自动补桩**默认关闭、显式开启**，且不对已安装包子模块盲目打桩 |
| **多 Agent 四角色因果分解** | `causal_roles.py`、`swarm_incident.py`、5 文件 `SwarmSkill`（`counterfactual-bug-hunt`） | 区分「引入错误 / 被动传播 / 防线漏检 / 正常」四角色；原生 SQLite span 与 `RunStore` 精确对齐；不足证据返回 `missing_fact` |
| **通用失败最小化器** | `minimizer.py`、`minimizer_replay.py`、`agentbisect minimize` | 支持 `workspace_files` / `text_context` / `step_sequence` 三模态 `1-minimal` 缩减，导出含 `repro_verify.py` 与 in-toto 回执的独立复现 ZIP |
| **四关对撞与持续护航（L4 + CI）** | `patch-compete`、`pass^k`、`advise`、`ci-gate`、行为记忆规则本 | 正常/事故/防偷懒/变体四关过滤；修改代码后自动识别受影响测试与复发告警；`ci-gate` 默认拒绝 `reproduce_bug` 误放行，输出 SARIF 2.1.0 与 PR Markdown |
| **无框架 SDK 与 MCP/安全护栏** | `CustomCounterfactualLab`、`agentbisect-mcp`（12 工具）、`audit-mcp`、`proxy --firewall`、`memory_guard` | 三个同步/异步 Python 回调接入任意项目（`fix`/`break` + 重复稳定性校验）；MCP 防火墙防投毒与 Rug-Pull；Dreaming 睡眠记忆防投毒与遗忘核验 |

---

## 2. 核心实证总表（离线确定性 vs Live 付费严格分离）

### A. 离线零付费确定性实证（可独立离线复现）

| 实证主题 | 实测结果 | 复现与口径说明 | 详细报告 |
| --- | --- | --- | --- |
| **整仓自动化测试与静态门禁** | Day 5.10 全仓 pytest **`607/607`** + Day 5.11 新增离线测试 **`30/30`** + Node **`22/22`**；Incident DNA **`0`** 命中；`validate_swarmskill.py` **`0 warning / 0 error`** | 全程 0 次付费模型调用；`0.0%` 第三方源码占比 | [V09_DAY510_ACCEPTANCE.md](V09_DAY510_ACCEPTANCE.md) · [V09_DAY511_LIVE_EVAL.md](V09_DAY511_LIVE_EVAL.md) |
| **SQLite MCP 真实写入故障消融** | 8 场景五轮隔离对照：`原版 3/8` → `只改 A 5/8` → `只改 B 3/8` → `A+B 8/8` → `撤销 3/8`；CI 门禁 **`1 → 0 → 1`** | 固定 `mcp-servers/src/sqlite@6f7c7f06`；0 付费调用，原仓零写入 | [V09_DAY5C_CASE.md](V09_DAY5C_CASE.md) |
| **JiuwenSwarm 五 Agent 四角色事故** | 5 轮 × 5 ReActAgent，`RuntimeSessionCoordinator` 原生 span 与 `RunStore` **`25/25`** 对齐；1 行治本（修采集）**`4/4`** vs 1 行止损（修审核）**`2/4`** vs 偷懒拒答 **`0/4`**；CI 门禁 **`block(1) → allow(0) → block(1)`** | 使用本地确定性模型替身（50 次调用、0 付费）；未测自主路由与 Live 模型质量 | [V09_DAY57_SWARM_INCIDENT.md](V09_DAY57_SWARM_INCIDENT.md) |
| **持续护航（Advisor）与独立 `ci-gate`** | 账单 `115 → 100 → 115` 三态验真（3/6 试跑、0 模型调用）；独立临时 Git 仓 3 提交实跑 L3+L4 双测试：**`602c18c allow/0` → `0f1b57c block/1` → `8ea791f allow/0`** | `advise` 与 `ci-gate` 精准标出同一条测试的复发；JSON/PR/SARIF 提交号与 `HEAD` 一致 | [V09_DAY58_ADVISOR_SDK.md](V09_DAY58_ADVISOR_SDK.md) · [V09_DAY510_ACCEPTANCE.md](V09_DAY510_ACCEPTANCE.md) |
| **4/4 独立 Wheel 零改动接入** | A 运费回调（`6.526s`）、B Time Server（`28.174s`）、C 多文件双 Agent（`151.305s`）、D `agentbisect-mcp` 12 工具 stdio（`24.287s`）全部 **`7/7`** 通过 | 全新虚拟环境 + 独立仅装 pytest 的复验环境；自动化接入实测，未招募外部开发者 | [V09_DAY510_ACCEPTANCE.md](V09_DAY510_ACCEPTANCE.md) · [V09_EXTERNAL_ONBOARDING_REPORT.md](V09_EXTERNAL_ONBOARDING_REPORT.md) |
| **通用失败最小化器 & 分歧裁决** | 3 模态合成压缩率：**`90.00%` / `98.89%` / `95.83%`**（平均 **`94.91%`**），Day 5.10 独立 ZIP 空目录复验空白对照 **`3/3`**、反删 **`7/7`**；多定位器分歧裁决 **`6/6`**（单因评估次数降 **`84.21%`**）；缺失依赖导入跨过 **`0/3 → 3/3`**（零误打桩 `1/1`） | 3 组为可控合成输入；B1 仅验证模块导入层，不冒充端到端自主排障 | [V09_DAY59_EVALUATION.md](V09_DAY59_EVALUATION.md) |
| **`mini-mcptox-v2` 双运行时防火墙** | Python 与 Node.js 均实现裸连 `0/31` → 防火墙 **`31/31`**，正常误拦 **`0/8`**；额外延迟中位数 Python **`0.015 ms`**（P95 `0.104 ms`）、Node **`0.110 ms`**（P95 `0.235 ms`） | **同一批 39 条夹具在两套运行时分别复验，不合并宣称为 78 个独立样本** | [V09_DAY5_EVALUATION.md](V09_DAY5_EVALUATION.md) |
| **Co-RSI 行为门禁** | 开发集 `3/6 → 6/6`，独立输入留出集 `4/8 → 8/8`，正常对照退化 **`0/3` / `0/4`**，偷懒候选拦截 **`2/2`** | 本地确定性解释器与固定任务模板，未写回生产 Skill | [V09_DAY5_EVALUATION.md](V09_DAY5_EVALUATION.md) |

### B. Live 付费大模型外部仓实测（Day 5 Before vs Day 5.11 After）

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

- **openJiuwen Agentic Hub（共 8 项公开资产：4 项 `Published` + 4 项 `Under review`，零重复条目）**：
  - **4 项原有资产仍为 `Published / Public`（版本未变）**：
    - Agent 插件：[Agent 运行记录与护栏插件](https://agentichub.openjiuwen.com/assets/f14faa53f6764e45becc8ed534707dad?version=0.1.0)（`0.1.0`，`Published`）
    - Skill：[Python MCP 服务隐藏问题检查](https://agentichub.openjiuwen.com/profile/plugins/2aeeccd4b29942ab8d4a3c8dd8841145)（`0.8.0`，`Published`）
    - Skill：[代码补丁验收与回归检查](https://agentichub.openjiuwen.com/profile/plugins/6e29a379d5f54889881e1f0bc31fc902)（`0.8.0`，`Published`）
    - Skill：[Agent 运行记录与故障排查指南](https://agentichub.openjiuwen.com/profile/plugins/f613bdae63894686a3cc0ebeb1906a22)（`0.1.0`，`Published`）
  - **2 项已有资产发新版（原版已发布，新版 `Under review / Public` 审核中，无重复项）**：
    - 连接器：[AgentBisect 调试与验证工具集](https://agentichub.openjiuwen.com/assets/2d34497d24ea4367b63f72e1e7c9ffab?version=0.9.0)（`0.8.0` Published → **`0.9.0` Under review**，含 12 工具通用 MCP）
    - Swarm Skill：[疑难 Bug 排查与复核小队](https://agentichub.openjiuwen.com/profile/plugins/67c972a8aa284f70b2854d9136f69e78)（`0.7.0` Published → **`0.8.0` Under review**）
  - **2 项新建 Skill（`Under review / Public` 审核中，尚未上线 marketplace）**：
    - Skill：[睡眠记忆防投毒与遗忘验证](https://agentichub.openjiuwen.com/profile/plugins/8edd7f6adda648a39c841b5a74cbd970)（`dreaming-memory-guard`，**`0.9.0` Under review**）
    - Skill：[MCP 工具链防投毒与 Rug-Pull 防火墙](https://agentichub.openjiuwen.com/profile/plugins/030d7197d2584c43bfc6a235f6c83274)（`mcp-supply-chain-guard`，**`0.9.0` Under review**）
- **上游开源 PR / RFC（全部如实标注为 `open`，均未合并）**：
  - [openJiuwen-ai/agent-plugin#26](https://github.com/openJiuwen-ai/agent-plugin/pull/26)（`flight-recorder` 插件，`open`）
  - [openJiuwen-ai/agent-core#4210](https://github.com/openJiuwen-ai/agent-core/pull/4210)（修复 `#3282`，`open`；已在 [PR_REVIEW_RESPONSE_NOTES.md](upstream/PR_REVIEW_RESPONSE_NOTES.md) 中通过 Git 对象树只读核实审稿意见并完成 1 行最小修复的内存验证）
  - [openJiuwen-ai/agent-core#4211](https://github.com/openJiuwen-ai/agent-core/issues/4211)（同步至 GitCode `#2880`，`extra_rails` RFC，`open`）

---

## 4. 评委 3 分钟快速核验路线（全程零密钥、零付费、可离线）

### 第 1 分钟：环境、零依赖与门禁快检
```powershell
# 在仓库根目录使用 Python 3.12 虚拟环境执行（零模型密钥、零外发）
$py = ".\.venv\Scripts\python.exe"
& $py -m agentbisect doctor
& $py -c "from pathlib import Path; from agentbisect.incident_dna import scan_repo_with_dna; print(scan_repo_with_dna(Path('.'))['matched_count'])"
```

### 第 2 分钟：核心反事实能力直验（Swarm 四角色 + 最小化器 + 离线实证）
```powershell
# 1. 只读复查 JiuwenSwarm 五 Agent 四角色事故（25/25 原生 span 对齐，无需安装宿主）
& $py -m agentbisect causal-roles --recorded

# 2. 复跑 Day 5.9 离线基准（3 模态最小化 + 分歧裁决；未配外部仓时 B1 自动标 skipped）
& $py scripts/eval_day59_minimizer_and_autonomy.py --out "$env:TEMP\ab-day59-check.json"

# 3. 查看 Day 5.11 Live 报告脱敏与安全审核器 30 项离线单测
& $py -B -m pytest -q tests/test_v09_d511_live_eval.py
```

### 第 3 分钟：本地工作台与洁净 Wheel 验包
```powershell
# 启动纯本地工作台（仅监听 127.0.0.1，打开后可切换安心模式 / 专业模式与因果调试）
& $py -m agentbisect web --port 8765

# 离线验包：在仓库外独立虚拟环境验证 v0.9.0 wheel（支持追加 --offline）
& $py tools/verify_wheel.py --wheel dist/agentbisect-0.9.0-py3-none-any.whl --output "$env:TEMP\ab-wheel-090"
```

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
