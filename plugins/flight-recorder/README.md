# Flight Recorder 插件（最小录制版）

面向 `openJiuwen-ai/agent-plugin` 规范的生命周期录制插件（`package_type: "plugin"`）。

## 前置依赖

```powershell
pip install "agentbisect[openjiuwen]"
```

## 环境变量

- `FLIGHT_RECORDER=0`：一键关闭录制（零副作用）。
- `FLIGHT_RECORDER_DIR=<path>`：自定义 `RunStore` 落盘目录（默认 `~/.agentbisect/flight-recorder`）。

## 内置组件

- **Rail**：`FlightRecorderRail`（继承 `DeepAgentRail`，复用 `AgentBisectRail`）。
- **Tools**：`RecorderDiffRunsTool`、`RecorderCheckDeliveryTool`、`RecorderSqliteReadbackTool`。
- **Skill**：`skills/flight-recorder/SKILL.md`。

## 验证状态

- 已通过本地规范字段检查、3 个工具单测与真实 `ReActAgent` 录制/关闭一致性单测（见 `tests/test_day2_l2_mcp.py`、`tests/test_day3_l3_mcp2.py`）。
- 后续待在克隆后的官方 `openJiuwen-ai/agent-plugin` 仓运行 `scripts/validate.py` 完成最终提交校验。
