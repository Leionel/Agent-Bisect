# RFC: `OPENJIUWEN_EXTRA_RAILS` — 声明式外部 `AgentRail` 挂载机制

**状态**：本地验证通过、待人工提交（未对外发 Issue/PR）  
**适用版本**：`openjiuwen 0.1.22`（`openjiuwen/harness/factory.py`）

## 1. 背景与源码依据

在 `openjiuwen 0.1.22` 中，我们核对了三个相关入口：

1. `openjiuwen/harness/factory.py:59-89`：`_append_env_online_training_rail()` 已支持通过环境变量免宿主改动挂载 `RLOnlineRail`，但硬编码了 `USE_RL_ONLINE_RAIL=1` 与单一工厂函数。
2. `openjiuwen/harness/manifest/introspect.py`：SDK 已自带标准 `resolve_factory("pkg.mod:factory")` 反射工具，无需重复造轮子。
3. `extension_binder.py`：仅支持热绑定**运行中**的 `DeepAgent`，无法覆盖启动前声明式挂载（例如外部观测、审计、预算护栏与 `FlightRecorderRail`）。

因此，社区中任何非 RL 的观测/调试/护栏 `AgentRail`（包括官方 `OtelRail` 与插件 `FlightRecorderRail`）在宿主不改源码时仍只能依赖 `sitecustomize` / monkey-patch。

## 2. 提议方案

在保持 `_append_env_online_training_rail` **100% 向后兼容**的前提下，新增轻量环境变量 `OPENJIUWEN_EXTRA_RAILS`：

- 格式：逗号分隔的 `module:factory` 列表，例如：
  ```text
  OPENJIUWEN_EXTRA_RAILS=flight_recorder.rail:build_rail,my_obs.rails:make_otel_rail
  ```
- 挂载规则：
  1. 使用 `resolve_factory` 解析每个 `spec`，调用无参（或可选 `trajectory_span_processor`）工厂；
  2. 仅接受 `AgentRail` 实例（允许返回 `None` 表示按配置跳过）；
  3. **按类型去重**：若 `rails` 中已存在同类型实例，跳过不重复挂载；
  4. **容错降级**：单个无效路径或导入异常仅 `logger.warning(...)` 并跳过，绝不阻断宿主启动；
  5. **完全向后兼容**：未设置 `OPENJIUWEN_EXTRA_RAILS` 时零副作用，原有 `USE_RL_ONLINE_RAIL` 行为不变。

## 3. 安全边界

该环境变量与 `PYTHONPATH` / `USE_RL_ONLINE_RAIL` 同属**显式本地启动配置**，仅由宿主进程运维者控制，不从外部用户输入或仓库内容自动读取。

## 4. 参考补丁与本地验证

- 最小统一 diff 补丁：[extra_rails.patch](extra_rails.patch)
- 隔离验证脚本：[verify_extra_rails.py](verify_extra_rails.py)
- 实测证据：`evidence/V5-1222/verify_extra_rails.json`（覆盖多工厂解析、同类去重、无效路径容错、`USE_RL_ONLINE_RAIL` 兼容四项校验）。
