# 架构与数据流

在一次 [SQLite 复测](V09_FINAL_RECHECK.md)中，候选补丁修正了写入问题，同时删掉了六个工具。AgentBisect 分开回答两个问题。修改能否纠正眼前的错误？应用修改后，原有功能还能否正常工作？

```mermaid
flowchart TD
    I["工作台 · CLI · Python SDK · MCP"] --> A["L1 读取仓库与工具契约"]
    A --> B["L2 在副本中运行并记录变化"]
    O["openJiuwen 运行记录与检查点"] --> B
    B --> C["L3 原版 → 修改 → 撤销"]
    C --> D["L4 比较候选补丁与对照组"]
    D --> E["回归测试与规则"]
    E --> F["检查提交、契约和回归结果"]
    F --> G["放行 · 拦截 · 暂缓"]
    E --> H["改码后提示复验"]
    H --> C
```

## 每一步留下什么

| 阶段 | 输入与操作 | 结果与限制 |
|---|---|---|
| L1 读仓 | [扫描项目](../src/agentbisect/intake.py)，提取入口、依赖、工具和[契约差异](../src/agentbisect/contract_diff.py) | 得到待查清单。未运行代码，无法据此确认故障 |
| L2 记录 | 在副本中试跑，保存[运行记录](../src/agentbisect/runs.py)、文件变化及[检查点](../src/agentbisect/checkpoint.py) | 对比两次运行，找出第一次分叉。历史回放只说明当时发生了什么 |
| L3 验证 | [调查器](../src/agentbisect/investigator.py)固定输入，替换一个因素再撤销，必要时[缩减案例](../src/agentbisect/minimizer.py) | 记录每次输出和运行编号。不可复现或证据不足时保留疑点 |
| L4 验收 | [比较补丁](../src/agentbisect/patch_compete.py)在正常输入、事故、防偷懒和变体上的表现 | 将明确期望导出为保护测试，再由 [CI](../src/agentbisect/ci_gate.py)复查提交、工具契约和测试结果 |

[提交二分](../src/agentbisect/bisect_git.py)和[步骤二分](../src/agentbisect/step_bisect.py)适合判断稳定且存在单一切换点的情况。多个步骤共同触发失败时，可逐组删除候选，检查哪些因素必须同时存在。多智能体场景还要区分首次引入、被动传播和漏检。[订单案例](guides/swarm.md)给出了具体对照。

## 两种测试意图

- `reproduce_bug` 保留历史故障的触发条件。它运行成功时，旧问题可能仍然存在。
- `guard_fix` 使用来自业务规则的独立期望。修复前应失败，修复后应通过，撤销后应再次失败。导出的 pytest 用例仍需 pytest 和目标程序所需的环境。

[调查助手](../src/agentbisect/advisor.py)关联文件变化与历史规则，提示开发者重跑相关用例。开启 `--require-regression` 时，CI 将放行、拦截、暂缓分别映射到退出码 0、1、2。[账单示例](guides/regression.md)说明如何接入。

## 运行与信任边界

核心包使用 Python 3.12 标准库。工作台、MCP 和 [openJiuwen](ECOSYSTEM_CONTRIBUTION.md) 按需安装。运行时可以记录工具调用，在候选 Skill 或记忆写入前做检查。影子预演只覆盖接入拦截流程的动作。

临时副本隔开项目文件，进程仍可能访问本机和网络。外部代码应在权限受控的环境中运行。报告和检查点可能包含业务数据，分享前需复核。文件摘要用于检查内容是否发生变化，不能证明签发者身份。
