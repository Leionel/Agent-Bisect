# AgentBisect 0.6.0

先在 Python 3.12 环境安装同版本 AgentBisect wheel。确保 JiuwenSwarm 启动环境的 PATH 能找到 agentbisect-mcp。若使用独立虚拟环境，可在 JiuwenSwarm 本地配置中将 command 改为该入口的绝对路径。

本地 stdio，无需模型密钥。inspect_receipts 只判断传入的脱敏记录，replay_ticket 在临时目录运行合成工单，export_regression 重新运行三个合成项目并把报告和测试包保存到用户目录下的 .agentbisect/runs。输出根目录只能由宿主启动参数 --output 设置。
