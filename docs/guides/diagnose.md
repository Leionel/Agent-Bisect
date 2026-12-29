# 用自己的项目排查故障

[文档索引](../README.md) · [安装与环境](../USAGE.md)

在「项目 → 文件与仓库」添加已在本机的项目，修改代码后点「立即检查」。持续调查助手会列出关联的调查、建议运行的检查、失效规则及耗时估计。也可以开启每五分钟检查。自动检查只读取变更和历史记录，点击「运行」才会在临时副本中执行代码。

## 用自己的项目试一次

1. 在追踪的项目中创建调查，填写实际脚本和可观察的交付要求。确认故障后导出 `guard_fix` 持续回归，或在补丁评测中使用同一来源，导出通过自检的四关测试。历史复现、只为复现错误的测试和缺少摘要的旧导出都不会作为发布保护执行。
2. 修改已关联的文件，点「立即检查」。在「查看影响」里核对来源、文件、历史问题和指纹，可取消不需要的测试。每批最多 12 项。没有测试时仍能查看已关联的调查。
3. 点「运行」执行选中的检查。曾经通过的同一测试再次失败会显示「回归复发」。修复后重新扫描、运行，会显示「已恢复」。环境错误与超时单列为未完成。选择「暂时收起」不会接受改动或更新文件基准。
4. 确认变更符合预期后再点「确认并更新基准」。这只影响文件差异的比较位置，不会清空测试历史。

**实测示例**　将发票脚本的输出从正确金额改成统一多算 15 元。界面把 `invoice.py` 关联到已有调查和一项四关检查。整批多算时，4 个用例全部失败。仅对输入 100 的订单多算时，界面标出「1/4 个用例失败 · 原事故」。再次修复文件，沿用旧建议执行时被拒绝，重新扫描后 4 个用例全部通过。另用缺少依赖的脚本验证「未完成」分支。

### 依据与边界

- 文件路径优先，其次按模块和静态解析到的函数或类名匹配。调查指纹用于归并相似记录，是否真的复发以同一测试的通过和失败结果为准。
- 优先显示曾通过后失败的检查，再按关联文件数排序。耗时采用最近最多五次运行的中位数。旧套件中只有名称的历史仅用于估时。没有样本时显示「暂无耗时记录」。
- 过期记忆按 Dreaming 记录的 `expires_at` 识别。行为规则绑定的变更文件消失或改名时提示复核，不自动删除规则。仅凭文件还存在无法确认同名实现是否变了语义。
- 仅本地目录和已同步到本机的云盘目录能运行。远程 Git 只查分支与提交号。执行前后对照文件指纹，脚本读写限于正常使用约定下的临时副本。隐藏目录、密钥文件、链接和未下载文件不复制。仅运行自己信任的代码，进程隔离不提供操作系统级沙箱。
- 执行器不需要模型，使用环境变量白名单并启用 Python 离线保护。结果存入工作台输出目录的 `advisor_runs.jsonl`，按来源与测试摘要区分，不记录项目脚本的原始输出。工作台不接收客户端指定的测试路径、命令或模型配置。

## 只用 Python SDK

使用 Python 3.12，在仓库根目录执行 `python -m pip install .` 安装基础包。只调用下面的实验室不依赖 openJiuwen。已有工作台记录时，可先读取风险摘要。

```python
from agentbisect.sdk import advise_on_changes

report = advise_on_changes("my-project", ["src/fees.py"], store_root="workbench-output")
print(report["summary"], report["estimated_seconds"])
for check in report["recommended_checks"]:
    print(check["name"], check["matched_files"], check["reemerged"])
```

`store_root` 接受工作台根目录或 InvestigationStore 根目录。可单独传 `memory_root`、`suite_dir`、`ledger_dir`。SDK 对明确提供的独立套件只做静态推荐。工作台仅运行由当前来源的 L3 或 L4 记录绑定、摘要匹配的持续回归。

### 三个回调完成反事实验证

[运费程序](../../examples/external_onboarding/freight.py)按每开始一公斤收取 5 元。1,001 克的费用本应为 10 元。以下示例在仓库根目录运行。

```python
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from agentbisect.sdk import CustomCounterfactualLab, verify_provenance_receipt
from examples.external_onboarding.check_freight import change, read, check

with TemporaryDirectory() as work:
    project = Path(work) / "shipping"
    project.mkdir()
    copyfile("examples/external_onboarding/freight.py", project / "freight.py")
    lab = CustomCounterfactualLab(project, change, read, check)
    report = lab.run({"round_up": True, "language": True})
    assert report["confirmed"] and report["minimal_factors"] == ["round_up"]
    receipt = report.pop("receipt")
    assert verify_provenance_receipt(receipt, report_payload=report)["valid"]
```

[三个回调的完整实现](../../examples/external_onboarding/check_freight.py)分别在副本中应用干预、读取交付物、返回 `(是否满足规则, 说明)`。空字典代表原版。回调只操作传入的工作目录，避免网络、外部写入和不稳定时钟。实验室比较原版、干预和撤销，使用 ddmin 缩减因素集，验证逐一删除后不能继续缩减。回执采用未签名的 in-toto Statement v1，可核对内容完整性。

需要比较补丁时，用 `lab.patch_candidate()` 提取文本改动，向 `lab.compete()` 提供正常、事故、防偷懒和变体四类输入。[可运行的四关示例](../../tests/test_v09_d58_lab.py)还演示了如何拒绝常量输出。导出独立 pytest 可直接使用 `lab.export_pytest(output_dir)` 保留这三个回调。也可同时指定 `script_rel` 和 `assertions` 追加脚本检查。`compete` 会对通过脚本断言的候选再检查业务回调。运行时设置 `AGENTBISECT_TARGET_REPO` 指向当前待测目录，不能靠旧副本获得通过。

### 异步回调、反向致错与重复验证

三个回调都可以是 `async def`。脚本中用 `lab.run(factors, mode="fix", repeats=3)`，异步调用方用 `await lab.run_async(factors, mode="break", repeats=3)`。前者要求失败、通过、原样失败，后者要求通过、失败、原样通过。每个边界和缩减探针都重做三次。结果、规则说明或交付物摘要不一致时，报告 `unstable_repeats`，不确认根因。三组边界试验独立于 `max_trials`，该预算按缩减探针的实际试跑次数分配，`trials_executed` 包含两者。

回调导出会把可读的 Python 函数源码、标准库导入和引用的简单常量写进测试文件。仅使用允许分享的源码和公开常量。对无法取出源码、引用非标准库对象或带装饰器的回调会明确报错。默认用空干预检查当前仓库，不会把候选修复偷偷应用到测试里。一个干净的环境只需装 pytest，并提供业务程序自身依赖。[可运行的异步示例](../../tests/test_day510_callbacks.py)覆盖致错、修复、波动及回调否决。

[安装包与 MCP 调查实测](regression.md) · [三类接入的历史基线](../experiments/installation.md)
