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

## 从安装包复验

```powershell
uv build --wheel --python $py --no-build-isolation
& $py tools/verify_wheel.py --wheel dist/agentbisect-0.2.0-py3-none-any.whl --output runs/clean-01
```

脚本把 wheel、版本清单和测试复制到源码目录外，在新虚拟环境中运行导出的测试及 CLI。支持追加 `--offline` 复用 uv 下载缓存。运行记录保存在指定输出目录。
