# AgentBisect 文档

第一次使用可以先跑[缓存风险示例](../README.md#快速开始)，无需模型密钥。想在自己的项目里找问题，从本地工作台或 Python SDK 开始。

## 使用

| 想完成的任务 | 从这里开始 |
|---|---|
| 安装工作台，检查本地文件和仓库 | [安装与基本操作](USAGE.md) |
| 让自己的 Python 函数参加对照实验 | [调查助手与 SDK](guides/diagnose.md) |
| 区分错误的源头、传播和漏检 | [五个智能体的订单案例](guides/swarm.md) |
| 导出 pytest，在提交时拦截复发 | [从错误账单到 CI](guides/regression.md) |
| 在宿主中使用工具和护栏 | [MCP 连接器](../hub/agentbisect/README.md) · [openJiuwen 集成](ECOSYSTEM_CONTRIBUTION.md) |

## 原理与验证

- [架构与数据流](architecture.md)说明每一步需要的证据，以及结论的适用范围。
- [复现指南](V09_RELEASE_SUMMARY.md)提供离线命令、安装包检查和各项实验的原始记录入口。
- [0.9.0 验证结果](V09_FINAL_RECHECK.md)解释为什么一份修正了业务错误的补丁仍未获准合入。
- [第三方依赖与数据处理](third_party_audit.md)列出源码统计方法、字体许可和联网条件。
