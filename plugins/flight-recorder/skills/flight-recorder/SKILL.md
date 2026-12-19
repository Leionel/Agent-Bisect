---
name: flight-recorder
description: 说明如何使用 FlightRecorderRail 无侵入录制 openJiuwen Agent 执行轨迹、工具定义与文件差分，以及如何排查关闭和定位落盘记录。
---

# 飞行记录与护栏

1. 本插件通过 `FlightRecorderRail`（继承 `DeepAgentRail`，内部复用 `AgentBisectRail`）在每次 `invoke` 期间录制：
   - 模型调用与 `tool_schemas`（包含未显式传参的默认布尔开关）；
   - 工具入参、返回、读写推断与工作区文件差分；
   - 上下文/记忆事件与 Rail 内部异常（避免回调框架静默吞错）。
2. 默认输出目录为 `~/.agentbisect/flight-recorder`，可通过环境变量 `FLIGHT_RECORDER_DIR` 覆盖。
3. 如需临时关闭且保持零副作用，设置环境变量 `FLIGHT_RECORDER=0` 后重跑即可；关闭状态下不会创建运行记录。
4. 内置三个轻量工具（无需额外启动 MCP 进程）：
   - `recorder_diff_runs`：对比两次运行的首次分叉点与输出文件差异；
   - `recorder_check_delivery`：外发前检查任意 `.pptx/.xlsx/.docx/.zip` 批注、隐藏表、嵌套附件与敏感模式；
   - `recorder_sqlite_readback`：写库超时重试前以只读连接核对表行数与摘要。
5. 录制完成后，也可使用 `agentbisect runs --store <目录>` 或 `agentbisect.sdk.diff_runs` 对比任意两次运行。
