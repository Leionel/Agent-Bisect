# 外部项目调查方法

三个目标目录来自两个公开上游。以下为实际运行的样本，按[冻结清单](../evidence/day511/results.json)列出。完整提交和目录树摘要保留在清单的 `targets` 中。

| 目录 | 上游 | 提交 | 目录树 | 许可 |
|---|---|---|---|---|
| `community/tomato-reviewer` | [openjiuwen-agent-store](https://gitcode.com/openJiuwen/agent-store) | `b01d95783d6d` | `f3d73b2efa4c` | Apache-2.0 |
| `src/sqlite` | [mcp-servers](https://gitee.com/mirrors_docker/mcp-servers) | `6f7c7f069e7d` | `3d3e78f91290` | MIT |
| `community/finsight-agent` | [openjiuwen-agent-store](https://gitcode.com/openJiuwen/agent-store) | `b01d95783d6d` | `a58455101acc` | Apache-2.0 |

## 如何比较

1. 固定仓库、提交、子目录和目录树，记录工作区状态。项目副本与输出分开保存。
2. [基线](baselines.md)包含静态扫描、单轮阅读摘要和主动调查。后两者预算不同。后续两次复测只运行主动调查，每个项目各一次。
3. 每项目最多请求 12 次，最多执行 18 步。基线每次最多输出 1,600 token，后续两次为 2,400。工具、审批方式和错误摘要也有变化，无法把差异归因于单一改动。
4. 单列预算耗尽、连接中断和未执行的操作。未知结果计入已发请求，未从分母剔除。

## 如何读结果

试跑退出 0 说明脚本执行成功。确认修复还要看原版、候选、撤销三次结果及业务期望。最后，在干净提交上运行完整发布检查，核对工具契约和回归结果。缺少其中任何一步都不能记为完整放行。

[12 月 27 日的逐项目结果](external-repos.md) · [12 月 29 日复测与 CI 回放](../V09_FINAL_RECHECK.md)
