# 复现指南 · 0.9.0

[验证结果](V09_FINAL_RECHECK.md) · [实验记录](#实验记录) · [命令参考](guides/commands.md)

## 快速检查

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

需要交互式工作台或完整验包时，先按 [完整安装步骤](USAGE.md#运行)安装完整环境。在第一窗口运行工作台，浏览器打开 http://127.0.0.1:8765/ 。按 Ctrl+C 可停止。

```powershell
& .\.venv\Scripts\python.exe -m agentbisect web --port 8765
```

在第二窗口进入源码根目录。先构建本机 wheel，再执行独立安装和验包。全程无模型调用。安装所需包已缓存后，可给两条命令追加 `--offline`。在本机三次 Windows 离线复验中，含构建分别约 325 秒、281 秒和 212 秒。实际用时取决于设备与缓存。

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

## 实验记录

| 问题 | 方法与数据 |
|---|---|
| 修好一项功能就能合入吗？ | [SQLite 候选补丁与完整 CI](V09_FINAL_RECHECK.md) · [独立回归用例](../tests/test_day511_release_gate.py) |
| 补丁是否修正了写入行为？ | [SQLite 八个场景](experiments/sqlite.md) · [实验数据](../src/agentbisect/recordings/ablation.json) |
| 五个智能体中谁引入了错误？ | [逐步干预与撤销](guides/swarm.md) · [预录结果](../src/agentbisect/recordings/swarm_incident.json) |
| 怎样缩减输入并验证分歧？ | [离线对照](V09_DAY59_EVALUATION.md) · [独立复验](evidence/day59/replay_day510.json) |
| 三角色、Skill 验收和 MCP 检查表现如何？ | [分组评测](experiments/baselines.md) · [原始汇总](evidence/day5/results.json) |
| 外部仓库的调查能走到哪一步？ | [12 月 27 日](experiments/external-repos.md) · [12 月 29 日](V09_FINAL_RECHECK.md) · [冻结范围](experiments/protocol.md) |
| 独立安装后能否工作？ | [接入方法](experiments/installation.md) · [四场景检查](evidence/final090/acceptance.json) |

实验中的开发快照编号保留原始值。各项结果只适用于记录中的样本、环境和执行方式。试跑成功、通过业务测试和获准合入分别统计。
