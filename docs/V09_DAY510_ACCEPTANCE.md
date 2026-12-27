# Day 5.10 · 从一次调查到持续回归

**账单应为 100 元，实际却是 115 元。** 工作台在副本里验证修改，撤回后错误再次出现。把调查单和补丁对撞台各自导出的测试拿到三个干净的 Git 提交上，两个测试都在错误版本失败，在修复版本通过。

[逐项实测记录](evidence/day510/acceptance.json) · [三个缩减样本的复跑记录](evidence/day59/replay_day510.json) · [独立接入](#独立安装)

## 从错误账单到发布拦截

1. 在「文件与仓库」接入本地或已同步到本机的目录。这个例子中，`invoice.py` 读取第一个命令行参数，错误版本多加了 15。用参数 `100` 打开调查单。
2. 在「验证候选修改」填入修正后的完整文件和期望标准输出 `100`。三个独立运行编号对应 `115 → 100 → 115`，使用了 3/6 次试跑和 0/10 次模型调用。默认还允许 12 步调查操作。正常对照也占试跑预算，剩余预算不足时不启动这组实验。
3. 在 L3 选择「修复保护测试」并导出 pytest。L4 的另一条路径是让补丁通过正常输入、事故重现、防偷懒和变体四关。这个例子的四个输入是 `8、100、0、200`。原版必须失败，胜出补丁导出的测试要通过自检。
4. 点「一键沉淀为保护规则」。工作台按记录编号查找服务端导出，核对项目、来源和测试摘要。它只保存检查规则，原项目仍需应用修复。历史复现包和用于复现错误的断言不能作为放行依据。
5. 修改文件后返回项目首页。「继续调查」可重新打开本项目最近的 L3 调查单。预检读取本地文件元数据，复用未变更文件的摘要，不主动访问远程 Git。打开来源页并确认复验。**同一来源、同一检查先通过又失败**时，首页提示复发。修好后再次运行该项并通过，才能消除这条复发记录。

下面的命令分别读取历史风险、运行指定测试。`--store-root` 填工作台启动时的输出目录。多个项目共用同一目录时，加 `--project` 或 `--source-id`。在独立 CI 检出目录中，明确提供要运行的测试文件，不能假定另一台机器已有工作台历史。

```sh
agentbisect advise ./billing --store-root ./workbench --changed invoice.py
agentbisect ci-gate ./billing --store-root ./workbench --changed invoice.py --repro ./guards/test_l3.py --repro ./guards/test_l4.py --require-regression --pr-md ./review.md --sarif ./review.sarif
```

**两项独立验证**

- 对已有工作台记录，两条命令都检出 1 项复发并返回 `block`、退出码 1。仅查看历史时没有启动 pytest。此例的来源是同步文件夹，提交号为空。
- 对独立的临时 Git 仓库，使用同一份 wheel 安装的 CLI 分别执行两条真实导出测试。下表中的提交号只属于这个测试仓库。三次的 JSON、PR 摘要和 SARIF 都与各自的 `git rev-parse HEAD` 一致，运行前后工作区干净。

| 受检提交 | 实际输出 | L3 / L4 通过数 | 发布结论 | 退出码 |
| --- | ---: | ---: | --- | ---: |
| `602c18c` | 100 | 2/2 | allow | 0 |
| `0f1b57c` | 115 | 0/2 | block | 1 |
| `8ea791f` | 100 | 2/2 | allow | 0 |

对已验证文件的内容改动会触发 `modified_since_verified`，提示复核。缺少旧摘要的规则依据变更清单提示复核。项目间隔离经验，只有明确标成全局的经验可共享。文件改动本身不会被当成已证实的复发。实现及自动化用例见 [项目归属和复发](../tests/test_day510_protection.py)、[试跑与独立回归](../tests/test_day510_investigation.py)。

## 追查分歧与缩减样本

- 在「因果调试 → 追查 Agent」比较错误信号和输入来源。工作台示例中，错误在第 3 步显现，输入来自第 1 步。建议的干预需要实际执行和撤销，才能据此判断根因。
- 遇到缺失依赖，L2/L3 可显式开启模拟导入，默认关闭。试跑和导出的测试会标出模拟模块。已安装的父包缺少子模块时拒绝模拟。模拟只能证明当前替身下的行为，真实服务仍需独立验收。
- 「因果调试 → 最小复现缩减」支持示例、调查单、追踪文件和粘贴数据。L3 也可点「最小化轨迹并导出 ZIP」。示例从 8 步缩到 2 步，下载后在空目录独立复验通过。另从账单调查单进入，对 8 条事件执行 8 次搜索试验，保留第 7、8 条，分别含 `hypothesis` 和 `export_repro`。把要求改成原始输入中不存在的片段时，工作台拒绝生成 ZIP。
- 文本和调查单只复验指定片段是否同时保留。需要实际执行检查时，选「追踪文件」，指定受限的只读 Python 入口、候选文件、固定文件和预期非零退出码。可选断言消息要求退出码为 1。无法导出判据的 SDK 回调会标记 `integrity_only`。

### 本地文件示例

在 `sample` 中创建 `runner.py`，再放入 `cached.txt`、`extra.txt`、`noise.txt` 三个普通文件和内容恰为 `15` 的 `tax.txt`。本例用两个文件同时出现来模拟触发条件。

```python
from pathlib import Path
stale = Path("cached.txt").is_file() and Path("extra.txt").is_file()
tax = Path("tax.txt").read_text(encoding="utf-8") == "15"
raise SystemExit(7 if stale and tax else 0)
```

```sh
agentbisect minimize --kind workspace_files --input sample --entry runner.py --expected-exit 7 --candidate cached.txt --candidate extra.txt --candidate noise.txt --keep-file tax.txt --out-dir result
python -m zipfile -e result/minimal_repro_bundle.zip unpacked
python -I -S -B unpacked/repro_verify.py
```

只运行自己生成或已核验的包。实测丢弃 `noise.txt`，入口和税额文件保留。两个候选都在时检查脚本退出 7，只有固定文件、缺任一候选时均退出 0。验证器在以上条件全部成立时返回 0。这里的 1-minimal 指不能再单独删除任一保留候选，不保证全局最小。另见 [Day 5.9 三组合成输入和四个外部仓的口径](V09_DAY59_EVALUATION.md)。

## JiuwenSwarm 轨迹

```sh
agentbisect causal-roles --from-archive runs/full-incident
agentbisect causal-roles --from-archive session.trajectory.zip
```

工作台可显示不同节点数和分支。完整宿主样例用五个 Agent 执行五轮，25/25 次运行与原生 span 匹配。检查点中原始结果是错误交付，修复后交付正确，反向撤销通过。运行使用本地模型替身，未调用付费模型。对另一份只有两个完成 span 的轨迹，CLI 返回 `missing_fact`，没有给出已验证的因果结论。

[接入自己的轨迹和业务判据](../examples/swarm_incident_demo/README.md)需要可核对的状态交接与业务回调。目前自动干预支持有序的单工具 JSON 状态交接。分支可视化不等于对任意拓扑都已完成重放。多处缺陷用 `ddmin_factors` 找候选集合，再逐项撤销。修复建议按 `category` 或 `target_role` 选择，允许自定义名称。

## 独立安装

使用 CPython 3.12、uv 和已缓存的依赖。下列命令从源码根目录执行，输出目录须在项目外且尚不存在。B 项使用本机已有的干净 `mcp-servers` 仓库，完整提交号见 [校验脚本](../scripts/verify_external_dev_onboarding.py)。只验 MCP 入口时可以省略外部仓库。

```sh
python scripts/verify_external_dev_onboarding.py --mcp-repo ../mcp-servers --output ../onboarding
python scripts/verify_external_dev_onboarding.py --only D --output ../mcp-stdio
```

同一份 `0.7.0` wheel，Windows / Python 3.12.9 / uv 0.6.6。安装包内 165 个程序与资源文件逐一对照源码。每项各新建一个客户端环境和一个只装 pytest 及其依赖的复验环境，跑一次。计时从创建客户端开始，包含缺依赖探测和恢复，止于首次调查及导出完成。构建 wheel、首次下载依赖和人工操作耗时未计入。这是自动化接入测量，未邀请外部开发者参与。

| 项目 | 实际验证 | 首次调查累计秒 | 七项检查 |
| --- | --- | ---: | ---: |
| A · 运费脚本 | Python 回调锁定舍入因子，撤回后重现 | 6.526 | 7/7 |
| B · Time Server | 第三方 `mcp-servers@6f7c7f0` 的两个工具，识别时区漂移并用 UTC 做正常对照 | 28.174 | 7/7 |
| C · 多文件票价项目 | 两个 ReActAgent 和真实工具交接，补回儿童年龄后 12 元变 6 元 | 151.305 | 7/7 |
| D · MCP 标准输入输出 | 启动安装后的 `agentbisect-mcp`，对 A 的脚本完成预览、干预、撤回、比较及导出 | 24.287 | 7/7 |

A、C 为自建样例，D 复用 A 的输入。C 的四条运行由真实运行时记录，八次模型回复来自确定性替身。D 枚举 12 个工具，共发出 8 次工具调用，其中 1 次仅预览，3 次执行各自生成了进程级 `run_id`。三次输出为 `[0,5,5,10] → [0,5,10,15] → [0,5,5,10]`。四条链路导出的测试都在修复版通过，在错误版因业务断言失败。

前一构建有一次 C 项安装被 Windows 文件占用中断，未得到业务结果。保留该次失败记录。另一次在两次安装重试后通过。表中为最终构建重新执行的四项结果，四项安装均未重试。仅当 Windows 安装器明确报告 `os error 32` 时脚本才会等待重试，最多三次，计入原定 300 秒门槛。每次安装日志单独保存。调查、工具调用和失败的业务检查都不会被这个逻辑重试。

[七项判据与旧基线](V09_EXTERNAL_ONBOARDING_REPORT.md) · [同步和异步回调、fix 和 break 及重复试验](V09_DAY58_ADVISOR_SDK.md) · [独立多文件项目](../examples/external_onboarding/fare_project/) · [MCP 客户端](../examples/external_onboarding/check_mcp.py)

## 回归检查

最终整仓 pytest **607/607** 通过，0 失败、0 跳过、69 条警告，用时 1,046.83 秒。Node 测试 **22/22** 通过，0 失败、0 跳过。Ruff 检查 44 个改动的 Python 文件全部通过。Incident DNA 扫描命中 0 项。宿主的 `validate_swarmskill.py` 对 `counterfactual-bug-hunt` 报告 0 警告、0 错误。全程未请求付费模型。

最终本地包 `agentbisect-0.7.0-py3-none-any.whl` 的 SHA-256 为 `71f091d148b0128c5281151e9c3d9830643d361ef5245b104119fa11201818b1`。同版本号的历史构建可通过摘要区分。

在源码根目录设置 `AGENTBISECT_SWARM_ROOT` 为包含本地宿主仓的目录后，执行 `python -B -m pytest -v --tb=short`。运行 `node --test` 时传入 `tests/` 下全部 `*.test.mjs`。Windows 上如显式指定 `--basetemp`，将它放在本次进程使用的临时目录中，避免越过插件默认允许的路径范围。
