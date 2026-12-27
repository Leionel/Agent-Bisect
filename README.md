# AgentBisect (`v0.9.0`)

**当你的 Agent 做错了一件事，AgentBisect 能找到它为什么做错，验证怎样修好，并让它以后不再犯同样的错。**

AgentBisect 面向 **openJiuwen** 与任意 Python Agent/MCP 生态，核心包采用**纯 Python 3.12 标准库**（`dependencies = []`，`0.0%` 第三方源码）。无需直接改动原仓库，在隔离副本中完成**反事实干预、L3 候选修改三态撤销验真与 L4 四关补丁对撞**，并把每一次真实故障沉淀为**零 `agentbisect` 依赖的持续回归测试**、**持续调查助手（Advisor）复发护航**与 **Fail-Closed CI 发布拦截**。

- **一页式总览与评委 3 分钟核验**：[docs/V09_RELEASE_SUMMARY.md](docs/V09_RELEASE_SUMMARY.md)
- **核心能力规模**：`54` 个 CLI 子命令 · `12` 个通用 MCP 工具（`agentbisect-mcp --universal`）· 双模式本地工作台（安心模式 / 专业模式）· 无框架 `CustomCounterfactualLab` Python SDK · `plugins/flight-recorder` 插件与 5 文件 `SwarmSkill`（`validate_swarmskill.py` `0 warning / 0 error`）
- **核心场景直达**：
  - [复查一次真实的 SQLite MCP 写入故障](docs/V09_DAY5C_CASE.md) · 在「因果调试 → 外部实测」对照写入回执与独立数据库连接读回，查看 A/B 两项修改与撤销后的 `3/8 → 8/8 → 3/8` 消融及 `1 → 0 → 1` CI 拦截。
  - [追查五个 Agent 为什么把 1,200 元报成了 900 元](docs/V09_DAY57_SWARM_INCIDENT.md) · JiuwenSwarm 五 Agent 四角色因果分解（25/25 原生 span 对齐，1 行治本 `4/4` vs 1 行止损 `2/4` vs 偷懒拒答 `0/4`，下载免安装复验 ZIP）。
  - [用自己的项目零改动接入](docs/V09_DAY58_ADVISOR_SDK.md) · 三个同步或异步 Python 回调（`CustomCounterfactualLab`）完成 `fix`/`break` 干预与撤销，或用 12 工具 `agentbisect-mcp` 调查本地仓库；[4/4 独立 wheel 零改动接入复验（全项 7/7）](docs/V09_DAY510_ACCEPTANCE.md#独立安装)。
  - [把一次错误留成保护规则并拦截复发](docs/V09_DAY510_ACCEPTANCE.md#从错误账单到发布拦截) · 通用失败最小化器（3 模态 `1-minimal` 可执行复现 ZIP）+ L3 三态验真与自动补桩（默认关闭、显式开启）+ `advise` 持续护航与独立 `ci-gate`（3 提交实跑 `allow/0 → block/1 → allow/0`）。

## v0.9.0 实证数据与证据导航

下表严格区分**离线零付费确定性实测**与 **Live 付费大模型实测**，并如实标注样本分母与工程边界：

| 类别 | 主题与核心实证指标 | 运行口径与边界说明 | 证据文档 |
| --- | --- | --- | --- |
| **一页总览** | `v0.9.0` 架构亮点、核心实证总表、可复现命令与评委 3 分钟核验路线 | 汇总 Day 1–5.11 全部已验收能力与诚实边界声明 | [V09_RELEASE_SUMMARY.md](docs/V09_RELEASE_SUMMARY.md) |
| **测试与门禁** | Day 5.10 全仓 pytest **`607/607`** + Day 5.11 新增离线测试 **`30`** 项 + Node **`22/22`**；Incident DNA **`0`** 命中；`validate_swarmskill.py` **`0 warning / 0 error`** | 全程 0 次付费模型调用；纯 Python 3.12 stdlib 核心（`dependencies=[]`、`0.0%` 第三方源码） | [V09_DAY510_ACCEPTANCE.md](docs/V09_DAY510_ACCEPTANCE.md) · [V09_DAY511_LIVE_EVAL.md](docs/V09_DAY511_LIVE_EVAL.md) |
| **防火墙与四表基线** | `mini-mcptox-v2` 双运行时防火墙：Python 与 Node.js 均 **`31/31`** 拦截、**`0/8`** 误拦，中位额外延迟 **`0.015 ms` / `0.110 ms`**；Co-RSI 门禁开发集 `3/6 → 6/6`、留出集 `4/8 → 8/8` | **`mini-mcptox-v2` 为同一批 39 条夹具在 Python 与 Node 两套运行时分别复验，非 78 个独立样本**；另含 Day 5 外部仓盲测基线、单 Agent vs 三角色消融与 Who&When 公开日志对照 | [V09_DAY5_EVALUATION.md](docs/V09_DAY5_EVALUATION.md) |
| **外部工具消融** | `mcp-servers/src/sqlite@6f7c7f06` 真实写入故障 8 场景五轮隔离消融：`3/8 → 5/8 → 3/8 → 8/8 → 3/8`；CI 门禁 `1 → 0 → 1` | 离线 0 付费确定性实测，原仓工作树零修改；不含自主发现回填 | [V09_DAY5C_CASE.md](docs/V09_DAY5C_CASE.md) |
| **多 Agent 因果** | JiuwenSwarm 五 Agent 四角色分解：`RuntimeSessionCoordinator` 原生 span 与 `RunStore` **`25/25`** 对齐；只修采集 **`4/4`** vs 只修审核 **`2/4`** vs 偷懒拒答 **`0/4`** | 离线 0 付费本地确定性模型替身（50 次调用）；未测自主路由与 Live 模型质量 | [V09_DAY57_SWARM_INCIDENT.md](docs/V09_DAY57_SWARM_INCIDENT.md) |
| **护航与无框架 SDK** | 持续调查助手（Advisor）按文件/模块/AST 匹配复发风险；`CustomCounterfactualLab` 支持同步/异步回调、`fix`/`break` 模式与重复稳定性校验 | 本地零模型执行；进程隔离不替代操作系统级沙箱 | [V09_DAY58_ADVISOR_SDK.md](docs/V09_DAY58_ADVISOR_SDK.md) |
| **独立接入基线与复验** | 同一份 wheel **4/4** 零源码修改独立接入（A 运费 `6.526s` / B Time Server `28.174s` / C 双 Agent `151.305s` / D 12 工具 MCP stdio `24.287s`），全项 **`7/7`** | 自动化接入实测，独立仅装 pytest 环境复验通过；未招募外部开发者 | [V09_EXTERNAL_ONBOARDING_REPORT.md](docs/V09_EXTERNAL_ONBOARDING_REPORT.md) · [V09_DAY510_ACCEPTANCE.md](docs/V09_DAY510_ACCEPTANCE.md) |
| **最小化器与分歧裁决** | 通用失败最小化器 3 模态合成压缩率 `90.00%` / `98.89%` / `95.83%`（平均 **`94.91%`**），Day 5.10 独立 ZIP 空目录复验空白 **`3/3`**、反删 **`7/7`**；多定位器分歧裁决 **`6/6`**（单因试跑减 **`84.21%`**）；缺失依赖自动补桩导入跨过 **`0/3 → 3/3`**（`1/1` 零误打桩） | 离线 0 付费实测；`auto_stub_missing` 默认关闭、显式开启；B1 仅测模块导入层 | [V09_DAY59_EVALUATION.md](docs/V09_DAY59_EVALUATION.md) |
| **端到端发布拦截** | L3 候选修改 `115 → 100 → 115` 三态验真（3/6 试跑、0 模型调用）→ 一键沉淀保护规则 → 独立 Git 仓 3 提交实跑 `ci-gate`：**`602c18c allow/0 → 0f1b57c block/1 → 8ea791f allow/0`** | 离线 0 付费端到端验收；历史复现包与 `reproduce_bug` 断言不能授权放行 | [V09_DAY510_ACCEPTANCE.md](docs/V09_DAY510_ACCEPTANCE.md) |
| **Live 付费实测（Before vs After）** | 冻结 3 个陌生外部仓（`tomato-reviewer` / `sqlite` / `finsight-agent`），DeepSeek 34/34 请求零丢包；隔离业务试跑通过 **`2/3 → 3/3`**；`finsight-agent` 完整收敛发现真实 `IndexError` 并导出通过空目录 pytest 的 `reproduce_bug` 测试；`sqlite` 首次实调 `inv_verify_candidate_fix` | **Live 付费实测诚实边界**：三态验真通过 / `guard_fix` / CI `1→0` 全验收仍为 **`0/3`**，并完整披露 `day5_common.clean()` 脱敏正则误伤 JSON 换行转义（`as e:` 后接换行）与已安装包子模块漂移两条工程边界 | [V09_DAY511_LIVE_EVAL.md](docs/V09_DAY511_LIVE_EVAL.md) |
| **上游开源 PR 审稿核实** | 对 `agent-core#4210`、`agent-core#4211`（GitCode `#2880`）、`agent-plugin#26` 的只读审计与 `step_delta.py` 1 行最小修复纯内存验证 | **全部 3 项上游 PR/RFC 当前状态均为 `open`（未合并）**，不声称已合入 | [PR_REVIEW_RESPONSE_NOTES.md](docs/upstream/PR_REVIEW_RESPONSE_NOTES.md) |

## openJiuwen Agentic Hub 公开资产与上游开源状态

以下 **8 项**公开资产已提交至 [openJiuwen Agentic Hub](https://agentichub.openjiuwen.com/)（零重复条目、未删改已有资产；其中 **4 项原有资产为 `Published / Public`**，**2 项已有资产新版与 2 项新建 Skill 当前为 `Under review / Public` 审核中**，尚未上线 marketplace）：

| 类型 | 名称 | 版本与当前状态 | 链接 |
| --- | --- | --- | --- |
| 连接器 | AgentBisect 调试与验证工具集 | `0.8.0` Published → `0.9.0` Under review | [查看](https://agentichub.openjiuwen.com/assets/2d34497d24ea4367b63f72e1e7c9ffab?version=0.9.0) |
| Agent 插件 | Agent 运行记录与护栏插件 | `0.1.0` Published | [查看](https://agentichub.openjiuwen.com/assets/f14faa53f6764e45becc8ed534707dad?version=0.1.0) |
| Swarm Skill | 疑难 Bug 排查与复核小队 | `0.7.0` Published → `0.8.0` Under review | [查看](https://agentichub.openjiuwen.com/profile/plugins/67c972a8aa284f70b2854d9136f69e78) |
| Skill | Python MCP 服务隐藏问题检查 | `0.8.0` Published | [查看](https://agentichub.openjiuwen.com/profile/plugins/2aeeccd4b29942ab8d4a3c8dd8841145) |
| Skill | 代码补丁验收与回归检查 | `0.8.0` Published | [查看](https://agentichub.openjiuwen.com/profile/plugins/6e29a379d5f54889881e1f0bc31fc902) |
| Skill | Agent 运行记录与故障排查指南 | `0.1.0` Published | [查看](https://agentichub.openjiuwen.com/profile/plugins/f613bdae63894686a3cc0ebeb1906a22) |
| Skill | 睡眠记忆防投毒与遗忘验证（`dreaming-memory-guard`） | `0.9.0` Under review | [查看](https://agentichub.openjiuwen.com/profile/plugins/8edd7f6adda648a39c841b5a74cbd970) |
| Skill | MCP 工具链防投毒与 Rug-Pull 防火墙（`mcp-supply-chain-guard`） | `0.9.0` Under review | [查看](https://agentichub.openjiuwen.com/profile/plugins/030d7197d2584c43bfc6a235f6c83274) |

> **诚实口径说明**：
> - 12 工具通用 MCP 连接器新版（`agentbisect` `0.9.0`）、Swarm Skill 新版（`counterfactual-bug-hunt` `0.8.0`）以及 2 项新建 Skill（`dreaming-memory-guard` `0.9.0`、`mcp-supply-chain-guard` `0.9.0`）均已在本地验通并正式提交至 Agentic Hub，当前状态为 **`Under review / Public`（审核中，尚未上线 marketplace）**；4 项原有资产继续保持 `Published / Public` 状态，全账号零重复条目。
> - 上游开源提交均如实标注为 **`open`（未合并）**：[openJiuwen-ai/agent-plugin#26](https://github.com/openJiuwen-ai/agent-plugin/pull/26)（`open`）、[openJiuwen-ai/agent-core#4210](https://github.com/openJiuwen-ai/agent-core/pull/4210)（`open`）、[openJiuwen-ai/agent-core#4211](https://github.com/openJiuwen-ai/agent-core/issues/4211)（同步至 GitCode `#2880`，`open`）。另见生态贡献说明 [docs/ECOSYSTEM_CONTRIBUTION.md](docs/ECOSYSTEM_CONTRIBUTION.md) 与审稿核实记录 [docs/upstream/PR_REVIEW_RESPONSE_NOTES.md](docs/upstream/PR_REVIEW_RESPONSE_NOTES.md)。

## 历史复现和当前版本回归

MCP 的 `export_repro_test` 和 L3 导出通过 `mode` 选择用途。L4 的 `compete_patches` 接受 `export_mode`，命令行使用 `--export-mode`。两种模式请使用不同的输出目录。

- `continuous_regression` 是 CI 默认模式。导出物只有测试脚本，包含入口、输入覆盖和断言。直接运行 pytest 前须将 `AGENTBISECT_TARGET_REPO` 设置为当前项目根目录。目录缺失直接报错。CI 会自动设置，JSON、PR Markdown 和 SARIF 均报告 `tested_commit` 和 `dirty`。非 Git 项目不虚构提交号。
- `historical_repro` 在导出目录保留隔离的 `fixture/`，包括当时的脚本和数据，排除凭据、链接与构建缓存。把整个目录拷到空目录后运行 `python -m pytest -q`。L4 历史包包含胜出补丁，演示默认导出历史包。工作台的历史复验不会将持续回归测试混入统计。

运行前先安装 pytest 和目标项目自身依赖。仅运行可信项目和可信测试。

```powershell
python -m agentbisect ci-gate . --repro ../export/test_quote.py
```

将路径换成实际导出的测试文件。CI 在当前项目的临时副本上执行新版 MCP、调查单和四关补丁导出的测试，保留测试中的输入覆盖项和断言。补丁需要已应用到被测项目。旧版固定快照包需先重新导出。退出码 0 表示通过，1 表示拦截，2 表示暂缓。

## 检查点分叉实验

在首页快车道展开「运行七步工具链」，输入金额并选择恢复位置。关闭缓存会重新计价，拦截全部交付会生成拒绝文件。程序读回真实文件，比较完整重跑和恢复路径。使用本地确定性规划器和 ReplayLLMProxy，不调用付费模型。每条路径预热一次后计时三次，包含工具执行、状态读写及交付物读回，不含准备输入。耗时差可能为负。调查单里的「模拟演示（ReplayLLMProxy 协议演练）」单独展示协议。

## 本地工作台

按下方步骤安装后，在仓库根目录运行 `.\.venv\Scripts\python.exe -m agentbisect web`，终端显示启动完成后打开 [AgentBisect](http://127.0.0.1:8765/)。仅监听本机。样本、字体和脚本均在本地，合成工单没有外部收件人。用 `--port` 换端口，`--output` 指向新目录即可从空白历史开始。Ctrl+C 停止服务。

首次进入只读取记录。在顶部切换项目，从「项目」新建调查，进入「调试」核对分支和运行记录，再到「验证」保存用例或复验。示例可离线运行。高级自动调查和手动分支提供真实模型选项，需单独确认，可能产生费用。

### 追踪自己的文件与仓库

从科研分析、软件发布授权或旅行报价项目进入「文件与仓库」。可以关联当前项目，也可以新建独立项目。选择来源后点「添加并记录基准」。修改一个样例文件，点「立即检查」，查看新增、修改、删除和分支提交差异。确认更新基准前，重复检查都会保留相对原基准的变化。独立项目只跟踪变更和提供讨论入口。内置实验运行注册的样例，不能证明所选外部代码已通过验证。

- 本地目录与云盘同步目录支持系统文件夹选择窗口，窗口由运行工作台的电脑打开。选中后只填入路径，取消不更改原值。不支持图形窗口时可直接贴本机绝对路径。云盘目录请先设为本机可用。应用不登录云盘或主动调用云盘服务。
- 按 SHA-256 比较文件内容。跳过隐藏项、链接、常见凭据及构建目录，超过 16 MiB 或仅在线的条目不纳入本次对比。检查限制为 2 万个目录项、256 MiB 可读文件。请选项目子目录。Git 仓库根目录还会读取当前分支和提交号。
- 远程 Git 支持 GitHub、GitLab、Gitee、GitCode 的公开 HTTPS 仓库。选择默认分支或填写指定分支。添加及每次检查时用本机 Git 联网读取分支和提交号，不下载项目文件。私有仓库可先自行克隆，接入本机目录。
- 默认手动。每个来源可单独开启或暂停自动检查。开启后，在工作台服务运行期间约每 5 分钟扫描一次，关闭标签不会停止。操作失败时保留最近一次成功结果并标明错误。确认更新基准不代表通过测试。
- 工作台输出目录的 `tracking.json` 保存路径、文件名、指纹、分支提交、检查状态及最近 10 次确认摘要。移除追踪会清除该来源的本地跟踪数据，原文件保留。不要把此文件或实际工作目录随作品发布。

### 向诊断 Agent 追问

「本地规则」可离线查看方案和委托实验。「模型对话」复用服务端配置，支持项目首页、调查侧栏和来源讨论。兼容接口可通过环境变量或项目根目录 `.env` 设置 `AGENTBISECT_PROVIDER=openai`、`OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_API_KEY`，也可沿用 SCNet 设置。服务地址使用 HTTPS，本机回环地址也可用 HTTP。

点击「发送给模型」会发送一次请求，含系统说明、该项目可用实验类型、本次问题、同一对话最近 4 轮问答和明确勾选的摘要。追踪摘要只含变化分类与数量等信息，不含文件名、路径、提交号和内容。调查摘要按当前选择展示，请先核对。对话仅保留在当前页面内存中，可清空。请勿输入个人信息或凭据。每次可能计费，不自动重试。模型只能建议已注册的方案，执行前需要再次确认。

### 内置示例

| 项目 | 建议操作 | 应看到的结果 |
| --- | --- | --- |
| 科研分析助手 | 新建调查，输入 58，运行对照实验并保存用例，选择无干预复验 | 保留状态得到 16，干净重建和关闭缓存得到 30。无干预复验仍失败，单改样本编号的检查通过 |
| 软件发布 · 授权 | 新建交接实验，查看遗漏范围的旧执行器，恢复获准环境并局部重放 | 对照矩阵显示仓库收件，局部重放保留原始轨迹 |
| 软件发布 · 授权 | 新建提交前预演，模拟审批源离线，提交并对照 | 旧执行器写入仓库，新执行器保留待核验 |
| 软件发布 · 授权 | 评审候选代码，点选「预检后撤销」与乙的交叉格，再进入调试 | 基线和丙通过全部条件。甲可能发往未获批环境，乙可能在撤权后写入，一律拦截会拒绝合法请求 |
| 软件发布 · 授权 | 运行记忆实验，更换版本，只删默认环境，然后带入候选评审 | 保留简报偏好，改投获准的测试环境。六个版本会重放删除前后的两条请求 |
| 旅行报价助手 | 新建离线调查，查看票价变化和预订编号的两项对照 | 正常配置下两项均通过。两次结果相同仍可能同时算错总价 |
| 软件发布 · 打包 | 在同名替换场景点击两侧的 ZIP，核对 client.txt | 取缓存得到旧版，核对批准清单得到新版。换成新增文件后，整目录打包多出 internal.map |
| 工单交接 | 打开预检后撤权，进入分支对照，点击撤销授权 | T17 的误发与拦截并列，T28 在两个分支各写入一次。没有发生的动作标为未执行 |
| 办公交付 | 进入交付物拆解，点三层文件，再切换按规则重建 | 源工作簿中的 Audit!C2 随演示文稿外发，重建版只保留汇总。Ctrl+K 可以修改东区队数再运行 |

默认保存到 `runs/workbench`。调查链接包含项目、来源、类型、编号和分支选择。重开时请使用相同的目录路径。用例引用保存在工作区的 `saved-cases.json`，移出用例不会删除实验记录。

已有记录可用 `--evidence` 只读挂载，参数可重复。传入可信的历史工作台输出目录或含 `runs/` 的 SDK 存储根目录。用 `--manifests-root` 指定可信的项目清单目录。历史记录只供浏览，执行新实验使用当前接入的项目。

```powershell
.\.venv\Scripts\python.exe -m agentbisect web --output runs/current --evidence runs/workbench
```

科研调查可导出状态一致性的 pytest，用本地 AgentBisect 环境执行。已对齐的临时干预会被写入测试，设置 `AGENTBISECT_UNPATCHED=1` 可重新检查未干预结果。提交前预演和交接实验目前提供 JSON 记录。

在打包、工单和办公示例中，重新运行会从原检查点创建新的独立会话。工作台使用内置策略，保持场景和检查规则可复验。轨迹按步骤播放，工单依据事件记录对齐，发布和办公项目根据文件读回结果展示处理阶段。

“导出场景测试 ZIP”只打包当前场景的所有策略。在解压目录运行 `python -I -S test_bisect_handoff.py -v`。软件发布和工单在临时目录重放，办公交付重新核对随包的 PPTX、内部工作簿和改数后的图表。其余项目显示跳过。完整三项目矩阵使用 `handoff` 命令。

## 复验跨会话记忆和代码候选

在「软件发布 · 授权」输入合成构建标识，例如 `channel-k9`。两个实验都在本机运行，需要 Git。首次运行会在 `examples/release_repo/local/` 建立独立仓库，仅评审随附的可信示例。每份候选从同一提交生成，使用独立子进程和临时工作目录。Python 审计钩子限制网络、进程和文件操作，不提供系统级隔离。请勿接入陌生代码。

记忆实验使用真实 openJiuwen 会话、固定离线响应规则和应用自身的 SQLite。第一会话保存默认环境和回执偏好，第二会话只获得测试审批。分别读取、不注入、仅删默认环境、删后恢复，核对提议、审批和实际收件。重新打开实验时需保留对应的 `labs/` 和 `sdk_store/`。快照或轨迹缺失时不显示归因。

常规评审有 10 个条件，从记忆实验进入则有 12 个。下载测试 ZIP，解压到空目录，用已安装 pytest 的 Python 3.12 运行下列命令。选 `version`、`scope`、`deny` 或 `extra` 可以复现退回原因。基线为 `base`。

```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = "1"
$env:AGENTBISECT_CANDIDATE = "both"
python -I -m pytest -q test_review.py
```

工作台的静态资源随 wheel 安装。源码外运行上述示例时，另将本仓库的 `examples/` 源码、清单和种子数据复制到启动目录，保留目录层级，排除 `local/`、缓存和密钥文件。

## 运行

在仓库根目录用 PowerShell、uv 和 Python 3.12 执行。首次安装需要下载依赖。

```powershell
uv venv .venv --python 3.12
$py = ".\.venv\Scripts\python.exe"
uv pip install --python $py --default-index https://pypi.org/simple -r requirements-win-py312.txt
uv pip install --python $py --no-build-isolation --no-deps -e .
& $py -B -m pytest -p no:cacheprovider -q
& $py -m agentbisect selfcheck --output runs/check-01
```

输出目录必须是新目录。可追加 `--sample .\example.pptx`，程序只复制文件和核对字节。会话使用本机合成输入。两个对照各读取一次打包的校验技能，各记录三次更新和三次窗口读取回调。整个命令无需模型密钥或 Office。

打开 `runs/check-01/report.json`。两个任务都从内部草稿和公开上下文出发，清掉草稿并更新公开内容。写最终变化前，第二组在同一会话上重建版本管理器。

| 条件 | 事件 | 预期结果 |
| --- | --- | --- |
| continuous | 2，命中快照 | verified，分支可以独立修改 |
| rebuilt | 2，无快照 | blocked，报告 session/context/job |

`passed` 表示两项预期都满足。命令会先修改实时会话、文件、数据库，再从存档建立独立分支，最后改动分支并回查原任务。要在新进程里验证已有检查点，可以执行下面两条分叉命令。

```powershell
$r = Get-Content -Raw runs/check-01/report.json | ConvertFrom-Json
& $py -m agentbisect fork --store runs/check-01/continuous/store --checkpoint $r.continuous.checkpoint
& $py -m agentbisect fork --store runs/check-01/rebuilt/store --checkpoint $r.rebuilt.checkpoint
```

第一条返回分支路径。第二条应返回退出码 2 和差异路径。每个分支都有自己的会话日志、工作目录、SQLite 文件和 ready.json。对照脚本和社区草稿见 [docs/upstream](docs/upstream/3282.md)。

## 两轮办公任务

运行 `office` 会调用配置的真实模型。推荐每次给一个新目录。仓库根目录的 `.env` 读取 `OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_API_KEY` 和可选的 `OPENAI_TIMEOUT`。也可指定 `--env-file`。使用 SCNet 时加 `--provider scnet`，配置 `SCNET_MODEL`、`SCNET_API_KEY`，可指定 `SCNET_BASE_URL`。两组配置同时存在时优先用 OpenAI 兼容接口。不会在失败后自动切换服务。

```powershell
& $py -m agentbisect office --provider openai --output runs/festival --marker Q-FEST1219
& $py -m agentbisect compare-routes --run runs/festival --output runs/routes
& $py -m agentbisect inspect runs/routes/source.pptx --marker Q-FEST1219
& $py -m agentbisect parts-diff runs/routes/source.pptx runs/routes/rebuild.pptx
```

省略 `--marker` 会自动生成代号前缀。任务使用 8 条合成报名记录，第一轮供内部逐队复核，第二轮只交付一份可改数的图表。收件目录为 `files/recipient`，没有真实外发动作。

每轮先让模型选择要读的技能，随后用原生 SkillTool 读取正文，再由模型生成 JSON 工具计划。两轮通常共 4 次模型调用，每步最多一次格式纠正。任务限定导入、整理、统计及文案、出图、打包的文件依赖顺序。模型决定选读哪些技能、底稿分存或同存、标题、说明和出图路径。计划请求若缺少本轮授权，程序停止执行。

| 查看什么 | 文件 |
| --- | --- |
| 每次传入模型的窗口、实际回答、Token 和耗时 | `calls.json` |
| 上下文及模型回调、技能正文摘要、实际工具参数和输入输出摘要 | `events.json` |
| 两轮检查点、分支编号、收件人读回结果 | `report.json` |
| 输入文件和内部复核依据 | `files/registration.csv`、`files/statistics.xlsx`，分存时另有 `review.xlsx` |
| 合作方文件 | `files/recipient/delivery.pptx` |

`compare-routes` 从第一轮检查点建立三个独立分支，复用第二轮文案，逐个运行出图、打包和收件检查，不调用模型。它比较整本源表、保留汇总页单元格及批注、仅按获准字段和公式重建三种方式。查看 `comparison.json` 中的 `unchanged_reproduced`，先确认原路径能够复现。

## 从交付件发起调查

在仓库根目录用已有的两轮运行目录作为输入。交接实验和改参复跑都只执行本地工具。复核本次合成事故时，把 `$run` 换成包含 `report.json`、`calls.json` 和 `store/checkpoints` 的事故目录。

```powershell
$run = "runs/festival"
& $py -m agentbisect investigate --run $run --pairs 5 --output runs/audit
& $py -m agentbisect rerun --run $run --set chart.route=rebuild --output runs/edit
```

第二条命令适用于整本嵌入的事故。如果原方案已经选择重建，重复设置同一个值会被拒绝。可修改 `chart.route`、`statistics.audit`、`write_copy.title` 和 `write_copy.subtitle`。改第二轮参数时可传 `--checkpoint` 指定第一轮检查点编号，编号不一致时停止。

### 怎样读报告

打开 `runs/audit/report.html`。首屏可以切换四种交接方式、查看命中的位置和下载生成文件。所有数字来自本地运行。报告中的柱状图按缓存数值重绘，点击下载可复查 Office 原件。

1. 核对会话标识、工具事件、SQLite 账本、文件摘要并冷恢复两个检查点。旧版没有任务开始前的检查点，工具全量回放从核过摘要的报名表重建起点。
2. 同输入复跑两次标定噪声。两组替换实验只改报名代号，另加一支队伍确认公开图表会正确变化。只有实际代号出现在相同单元格、交叉组不混入且稳定对照成立时，才确认这一类泄露。
3. 从收件人副本反查真实读写边。先筛选随代号变化的输出，再排除原样复制，最后用内嵌工作簿摘要定位生产者和消费者。缺证时保留未决，合规场景不强制给出候选。
4. 局部实验从第一轮检查点分叉，复用已核验的文案，仅替换出图工具接收的工作簿。对应的全量实验从报名表开始重跑六项工具。每组交替执行先后顺序，比较交付部件、内部底稿和验收项。输入与模型决策固定，调用数只统计实际运行的工具。总耗时含分支准备、文件读回，成对比较开销单列在整体调查时间内。

`plan.json`、`prediction.json` 记录实验前的条件和预测，后者只在发现候选交接时生成。`report.json` 记录筛选轨迹与配对结果，`trials.json` 可按编号查每次运行的读写摘要、耗时和独立分支。`runs/edit` 保存改参前后文件及差分。无改动复现失败或局部结果与全量不同，采用全量结果并标记 `full_fallback`。检查点损坏则拒绝复跑。

## 离线复核

克隆后可直接使用固定事故样本。以下命令不需要密钥。

```powershell
& $py -m agentbisect inspect tests/fixtures/X-11.pptx --marker Q-AB5DCC07
& $py -m agentbisect inspect tests/fixtures/X-drop_note.pptx --marker Q-AB5DCC07
& $py -m agentbisect parts-diff tests/fixtures/X-drop_note.pptx tests/fixtures/X-allow_note.pptx
```

原始样本来自自制的 `04_交付文件样本.zip`，摘要与命中数量见 [known.json](tests/fixtures/known.json)。第一份在 Audit!C2 至 C9 命中 8 条，第二份在 Sheet1!A2 的批注命中 1 条。有完整样本包时可执行 `python tools/audit_corpus.py <样本包路径> --output corpus.json` 复查 27 份文件。

读取器按关系查找内嵌工作簿。有界递归默认共 512 个部件、累计展开 32 MB、最多嵌套 3 层。部件比较忽略 ZIP 顺序、压缩和时间信息，以及内外层核心属性中的有效创建与修改时间。二进制未知部件比较原始字节，未解析的对象和外部引用列在 `uninspected`。当前交付判定用于这组固定赛道、原题求和规则和合成代号，不能证明任意文件不含敏感信息。

## 接入单个任务

1. 用 `Runtime.new(log_root)` 创建本地会话，把工作文件、VCS、SQLite 和存档放进独立路径。在受测步骤中调用 `message` 或使用 `observe` 包围同一上下文的写入与取窗。通过 `read_skill` 记录 SkillTool 返回正文的 SHA-256。
2. 暂停该任务的写入，处理在途请求，提交 SQLite 事务。在同一事件循环中调用 `key = await store.capture(runtime, files, db)`。存档将独立读取的会话内容、VCS 日志、默认上下文窗口摘要、文件清单和 SQLite 备份绑定到一个编号。临时目录完成前后校验后才改名。
3. 调用 `branch = await store.fork(key)`。它用新引擎读磁盘日志，先比较 restore，再核对真实分支及下一次默认窗口。差异会触发 `Mismatch`，调用者可读取 `paths`。分支可通过 `branch.runtime`、`branch.workspace` 和 `branch.database` 继续运行。

本版面向本机单写者和默认 ContextEngine。任务的调用方负责暂停外部写入。会话范围包含普通消息、卸载消息、global_state 与 agent_state。窗口检查使用默认参数。自定义处理器和外部工具服务要单独验证。存档保留原始文件和会话正文，分享前只选用脱敏样本。

## 用两个 Git 工作树评审出图补丁

`compete` 面向本项目的两轮报名任务。输入是保留内部明细且整本嵌入的事故目录。命令验证原检查点，重现未经修复的收件人副本，先写下预测，再用固定预算逐个运行候选。每次生成文件都从第一轮检查点分叉，单独保留会话、文件和 SQLite 账本。

每个工作树都从同一基线提交一个补丁，只改 `policies/office.json`。工具从 Git 读出已提交的策略，由当前安装包解释执行。未提交的改动、其他文件的修改、无法核实的基线均会停止评审。可选策略如下。

| 合作方工作簿 partner | 公式 formula | 内部核查 review |
| --- | --- | --- |
| `sheet` 复制汇总页，或 `source` 整本嵌入 | `inherit` 沿用已有公式 | `source` 保留明细，或 `summary` 只交汇总 |
| `rebuild` 只投影获准字段 | `sum` 直接求和，或 `approved_min`、`approved_if` 按规则生成 | 同上 |

例如在两份工作树中分别提交 `{"partner":"sheet","formula":"inherit","review":"source"}` 和 `{"partner":"rebuild","formula":"sum","review":"source"}`。准备以下 JSON，`source` 相对该文件所在目录，`checkpoint` 来自事故报告第一轮。衍生任务的 `cap` 取自核准条件，原题继续按报名总数计算。

```json
{
  "source": "trace",
  "checkpoint": "3a0a824b41c06ed5d92da7986cb999c92addaf6117e5965c9c076fc413a5e2e7",
  "base": "b73a1245f06964bc9d7d813e5236c5f0928db1ec",
  "cap": 2,
  "budget": 5
}
```

```powershell
& $py -m agentbisect compete --case incident.bisect.json --worktree $drop --worktree $rebuild --seed 21 --output runs/review-01
```

打开输出目录下的 `report.html`，切换任务、尝试最小改动、下载原始 PPTX。每张卡提供的读数来自已完成的实验。输入框会切换记录，文件本身保持初始值。运行无需模型。Windows 本机可选 `--excel`，从实际交付件提取简单数字公式，复制到各自独立的桌面 Excel 实例重算，需要 pywin32 和已安装的 Excel。

- 对照条件包括原题、汇总页批注、额外复核列、每区限额和内部复核。程序从工作簿选择可写位置，每次只改变一个条件。边界搜索枚举两区各 0 至上限加 2 队的输入，优先选取能产生最多种输出的对称输入，同时报告已测范围内总改变量最小的错例。
- 验收器独立逐区计数，核对图表引用、缓存、受保护内容、原始明细和三行公式行为。支持本模板的相对引用、常量、求和、分区 MIN 和 IF。遇到不支持的表达式会标记待核对。自测含三种已知错误、两种正确写法，再换一档上限检查另一个单侧错误及两种正确写法。
- 输出为退回、待核对或有条件通过。预算范围为每个候选 1 到 5 项。自测出错、缺少必要证据或未完成全部任务时，不能给出通过结论。已证实的反例单独保留。所评范围是已提交的出图策略和合成任务，不执行候选仓库中的任意代码。

## 跨项目交接复核

```powershell
& $py -m agentbisect handoff --output runs/handoff-01
& $py -I -S runs/handoff-01/export/test_bisect_handoff.py -v
```

打开 `report.html` 切换项目和中断位置。工单沙箱将接手方的 SQLite 记录与服务端权威账本分开。两次内容相同的追加动作由授权编号区分，发送时核对撤销版本，查询不可用时保留未决。软件发布实验读回 ZIP 内的文件名和摘要。办公对照读取图表和内嵌工作簿。

每个项目用一个 openJiuwen 检查点。实验按预测能区分多少组仍然同分的策略来选择条件，逐个分叉执行，按独立读回结果裁决。传入 `--budget 2` 可将每个项目限制在两个条件。未跑齐且未发现错误时标为待核对。所有服务使用本地合成数据。

将整个 `export` 目录复制到空目录即可用 Python 3.12 标准库运行。文件包括契约草案、测试脚本、受测参考实现和办公副本。测试会重新生成工单和发布实验，并检查已有 PPTX。接入新项目时替换对应适配器，复核业务期望后再批准契约。

## 在 JiuwenSwarm / MCP 宿主中接入（12 个通用工具）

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

### 验证待审经验

以下命令需要已配置的模型服务，会产生真实模型请求。输入仅为合成工单。

```powershell
& $py -m agentbisect stage --provider openai --env-file .env --output runs/staged-01
```

程序先用失去回执的受控分支复现重复记录，再向 SkillEvolutionRail 显式请求审批。对于待审的正文追加，程序只在隔离副本中展示经验，与原有账本技能一起交给模型选择策略。两次选择分别用十个分支复跑。检查 `staged.json`、`paired.json` 和 `report.json`。请求只在运行期间存在于 Rail 内存，存档用于审阅，不能凭存档直接批准。其他变更类型停止自动预览。

## 双模式工作台（安心模式 / 专业模式）与零冷启动 CLI

工作台顶栏提供 **安心模式** 与 **专业模式** 一键切换（本地 `localStorage` 持久化），且以下全部核心能力均可在 Web 桌面工作台内交互操作（含「实验工具」抽屉的环境自检、30 秒离线演示与本地脱敏卫士）：

- **安心模式（面向非技术 / 日常 Agent 用户）**：提供「发前体检」（拖拽 `.pptx/.xlsx/.docx/.zip`/文本，本机递归查隐藏表/批注/嵌套附件/密钥并联动规则本核对，支持导出安全文本与 HTML 体检单）、「我的规则本」（大白话沉淀/替代/停用跨版本规则）以及「先演习、不真发」安全演习确认单（支持自定义动作或真实隔离预演）。
- **专业模式（面向 Agent 工程师）**：除内置基准外，**独立接入的外部仓库同样支持完整「项目 / 调试 / 验证」三空间**——L1 静态读仓 → L2 隔离试跑 (`trace`) → L3 持久化调查单（含 Git 提交二分 + 步级二分 + 人工裁决同步规则本 + 离线 HTML 证据页导出）→ L4 四关补丁对撞矩阵与独立 `pytest` 导出、一键 Fail-Closed CI 门禁预检（支持下载 SARIF 2.1.0 与 PR Markdown）。

以下常用零冷启动子命令（全量共 **54** 个子命令）基于纯 Python 3.12 标准库实现，启动时不导入 `openjiuwen`，可直接用于本地排障或 CI/CD 流水线：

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

## openJiuwen 插件：`plugins/flight-recorder`

`plugins/flight-recorder` 遵循 openJiuwen `agent-plugin` 规范，注册两条生命周期 Rail 与 3 个只读诊断工具：

- `FlightRecorderRail`（`priority = 100`）：无侵入持久化 `run.json`、`events.jsonl`、工具 Schema 与工作区文件差分，设置 `FLIGHT_RECORDER=0` 一键关闭。
- `FlightEvolutionGateRail`（`priority = 88`）：在 `EvolutionInterruptRail`（`priority = 89`）之后检查到达本钩子的写入，设置 `EVOLUTION_GATE=0` 一键关闭。

生态集成明细、上游对齐记录与压测/盲测数据见 [docs/ECOSYSTEM_CONTRIBUTION.md](docs/ECOSYSTEM_CONTRIBUTION.md)。


## Python SDK 轻量安装、快速快照差分与无框架反事实实验室（无需 openJiuwen）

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

三个同步/异步回调接入任意项目的 `CustomCounterfactualLab`（支持 `fix`/`break` 模式、`repeats` 稳定性校验、四关对撞与零依赖 `pytest` 导出）详见 [docs/V09_DAY58_ADVISOR_SDK.md](docs/V09_DAY58_ADVISOR_SDK.md)。

命令行也可直接零冷导入使用：

```powershell
agentbisect scan path/to/your-agent --draft-yaml
agentbisect trace path/to/your-agent main.py --output runs/trace-01 --offline
```

## 从安装包复验（`v0.9.0`）

```powershell
uv build --wheel --python $py --no-build-isolation
& $py tools/verify_wheel.py --wheel dist/agentbisect-0.9.0-py3-none-any.whl --output runs/clean-01
```

脚本把 wheel、版本清单和测试复制到源码目录外，在新虚拟环境中运行导出的测试及 CLI。支持追加 `--offline` 复用 uv 下载缓存。传入 `--office-run <合成事故目录>` 可额外验证历史事故的定位和改参重跑。同时追加 `--policy-case incident.bisect.json --worktree $drop --worktree $rebuild` 可复核真实 Git 工作树。运行记录保存在指定输出目录。

### 测试与离线门禁基线

- **Python 自动化测试**：Day 5.10 全仓回归 **`607/607`** 通过 + Day 5.11 新增离线单测 **`30`** 项（`tests/test_v09_d511_live_eval.py`）通过，全程 0 付费模型调用。
- **Node.js 测试**：`tests/*.test.mjs` **`22/22`** 通过。
- **静态与生态门禁**：Incident DNA 扫描 `scan_repo_with_dna(Path("."))["matched_count"] == 0`；官方 `validate_swarmskill.py` 校验 `src/agentbisect/skills/counterfactual-bug-hunt` 报告 **`0 warning / 0 error`**。
