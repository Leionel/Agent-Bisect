# AgentBisect

一张可编辑的统计图里，可能装着整张报名表。AgentBisect 记录 openJiuwen 智能体看过的要求和技能、实际调用的工具，以及合作方收到的文件。在同一检查点下换一种出图方式，可以检验哪些明细是随工作簿带出去的。

## 运行

在仓库根目录用 PowerShell、uv 和 Python 3.12 执行。首次安装需要下载依赖。

```powershell
uv venv .venv --python 3.12
$py = ".\.venv\Scripts\python.exe"
uv pip install --python $py --default-index https://pypi.org/simple -r requirements-win-py312.txt
uv pip install --python $py --no-build-isolation --no-deps -e .
& $py -m pytest -q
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

## 在 JiuwenSwarm 复核工单

安装后运行 `Get-Command agentbisect-mcp` 查看入口。将以下配置合并到本地 `config/config.yaml` 的 `mcp.servers` 列表。宿主未激活虚拟环境时，把 command 换成该程序的绝对路径。加载 `src/agentbisect/skills/agentbisect-diagnose` 目录后，试问“通知通过预检后用户撤销了授权。请用本地模拟比较按正文去重与按授权核验，另一张工单的通知是否受影响？”

```yaml
mcp:
  servers:
    - name: agentbisect
      enabled: true
      transport: stdio
      command: agentbisect-mcp
      args: []
      timeout_s: 300
```

| 工具 | 输入和输出 |
| --- | --- |
| inspect_receipts | 每笔独立授权一行，包含 intent、authorized_version、current_version、active 和 committed。写入数不可查时用 null。返回建议，不发起实际写入 |
| replay_ticket | 传入 case，例如 late_revoke。在独立临时库运行四种策略并返回合成事件和写入记录 |
| export_regression | 无参数。在用户目录的 .agentbisect/runs 生成新目录，运行三类合成套件，复跑并返回报告、ZIP 路径和摘要。可用宿主启动参数 --output 另指定父目录 |

连接器与诊断技能可分开分发。连接器压缩包包含 `hub/agentbisect` 整个目录，需要宿主能找到同版本的已安装入口。普通 Skill 单独选择同名目录。连接器不会读取模型配置或执行审批。

### 验证待审经验

以下命令需要已配置的模型服务，会产生真实模型请求。输入仅为合成工单。

```powershell
& $py -m agentbisect stage --provider openai --env-file .env --output runs/staged-01
```

程序先用失去回执的受控分支复现重复记录，再向 SkillEvolutionRail 显式请求审批。对于待审的正文追加，程序只在隔离副本中展示经验，与原有账本技能一起交给模型选择策略。两次选择分别用十个分支复跑。检查 `staged.json`、`paired.json` 和 `report.json`。请求只在运行期间存在于 Rail 内存，存档用于审阅，不能凭存档直接批准。其他变更类型停止自动预览。

## 从安装包复验

```powershell
uv build --wheel --python $py --no-build-isolation
& $py tools/verify_wheel.py --wheel dist/agentbisect-0.6.0-py3-none-any.whl --output runs/clean-01
```

脚本把 wheel、版本清单和测试复制到源码目录外，在新虚拟环境中运行导出的测试及 CLI。支持追加 `--offline` 复用 uv 下载缓存。传入 `--office-run <合成事故目录>` 可额外验证历史事故的定位和改参重跑。同时追加 `--policy-case incident.bisect.json --worktree $drop --worktree $rebuild` 可复核真实 Git 工作树。运行记录保存在指定输出目录。
