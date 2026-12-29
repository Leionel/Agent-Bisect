# 工作台示例与检查点恢复

[安装与工作台](../USAGE.md) · [文档索引](../README.md)

以下示例从源码根目录运行，沿用安装时的 PowerShell 变量 `$py`。每次运行请选用新的输出目录。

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

## 验证会话恢复

```powershell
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

第一条返回分支路径。第二条应返回退出码 2 和差异路径。每个分支都有自己的会话日志、工作目录、SQLite 文件和 ready.json。[查看复现步骤](../upstream/3282.md)。

## 验证待审经验

以下命令需要已配置的模型服务，会产生真实模型请求。输入仅为合成工单。

```powershell
& $py -m agentbisect stage --provider openai --env-file .env --output runs/staged-01
```

程序先用失去回执的受控分支复现重复记录，再向 SkillEvolutionRail 显式请求审批。对于待审的正文追加，程序只在隔离副本中展示经验，与原有账本技能一起交给模型选择策略。两次选择分别用十个分支复跑。检查 `staged.json`、`paired.json` 和 `report.json`。请求只在运行期间存在于 Rail 内存，存档用于审阅，不能凭存档直接批准。其他变更类型停止自动预览。
