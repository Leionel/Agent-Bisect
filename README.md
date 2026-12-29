# AgentBisect · 溯源

面向 openJiuwen 和 Python 智能体的故障定位与回归验证工具。AgentBisect 在隔离副本中重放失败、验证修改，再撤销修改，确认故障是否复发。验证过的案例可以导出为 pytest 测试，接入 CI。

[在线体验](https://leionel.github.io/Agent-Bisect/) · [本地工作台](docs/USAGE.md#运行) · [MCP 接入](hub/agentbisect/README.md) · [验证结果](docs/V09_FINAL_RECHECK.md) · [Apache 2.0](LICENSE)

## 快速开始

安装 Git 和 [uv](https://docs.astral.sh/uv/)，使用 Python 3.12。此示例无需模型密钥。

```sh
git clone https://github.com/Leionel/Agent-Bisect.git
cd Agent-Bisect
uvx --python 3.12 --from . agentbisect quickstart --output runs/first
```

打开 `runs/first/quickstart_incident.html` 查看缓存风险。样例预期触发 **BLOCK**，同时生成 Markdown 报告和 SARIF 文件。再次运行请换一个输出目录。

## 一笔少算了 300 元的订单

五个智能体把 1,200 元报成了 900 元。只改审核规则能拦住错单，改采集器的缓存版本检查才能恢复正确金额。下图来自真实 openJiuwen 运行时的预录实验，模型使用本地确定性替身。[查看对照实验](docs/guides/swarm.md)

![工作台标出错误引入、传播与漏检节点，并对比修复方案](docs/assets/swarm-roles.png)

## 深入使用

- [排查自己的项目](docs/guides/diagnose.md) · [导出回归测试并接入 CI](docs/guides/regression.md)
- [文档索引](docs/README.md) · [使用指南与命令参考](docs/USAGE.md) · [openJiuwen 集成与社区资产](docs/ECOSYSTEM_CONTRIBUTION.md)
- [复现实验与评测范围](docs/V09_RELEASE_SUMMARY.md) · [依赖、源码与数据说明](docs/third_party_audit.md)
