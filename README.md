# AgentBisect

在比较智能体补丁前，先确认恢复出来的任务和原来一样。当前版本在 Windows 本机验证 openJiuwen 会话、文件树和 SQLite。它能拦截一种很容易误判的故障，已删除的上下文在恢复时又出现了。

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

## 接入单个任务

1. 用 `Runtime.new(log_root)` 创建本地会话，把工作文件、VCS、SQLite 和存档放进独立路径。在受测步骤中调用 `message` 或使用 `observe` 包围同一上下文的写入与取窗。通过 `read_skill` 记录 SkillTool 返回正文的 SHA-256。
2. 暂停该任务的写入，处理在途请求，提交 SQLite 事务。在同一事件循环中调用 `key = await store.capture(runtime, files, db)`。存档将独立读取的会话内容、VCS 日志、默认上下文窗口摘要、文件清单和 SQLite 备份绑定到一个编号。临时目录完成前后校验后才改名。
3. 调用 `branch = await store.fork(key)`。它用新引擎读磁盘日志，先比较 restore，再核对真实分支及下一次默认窗口。差异会触发 `Mismatch`，调用者可读取 `paths`。分支可通过 `branch.runtime`、`branch.workspace` 和 `branch.database` 继续运行。

本版面向本机单写者和默认 ContextEngine。任务的调用方负责暂停外部写入。会话范围包含普通消息、卸载消息、global_state 与 agent_state。窗口检查使用默认参数。自定义处理器、外部工具服务和模型路由要单独验证。技能读取由测试驱动，后续再测自主选择。存档保留原始文件和会话正文，分享前只选用脱敏样本。

## 从安装包复验

```powershell
uv build --wheel --python $py --no-build-isolation
& $py tools/verify_wheel.py --wheel dist/agentbisect-0.1.0-py3-none-any.whl --output runs/clean-01
```

脚本把 wheel、版本清单和测试复制到源码目录外，在新虚拟环境中运行导出的测试及 CLI。支持追加 `--offline` 复用 uv 下载缓存。运行记录保存在指定输出目录。
