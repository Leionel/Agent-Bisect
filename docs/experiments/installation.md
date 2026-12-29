# 从独立安装到首次调查

[文档索引](../README.md) · [安装与环境](../USAGE.md)

以下为 0.7.0 的三个场景和历史计时。[查看 0.9.0 复测结果](../V09_FINAL_RECHECK.md)。当前脚本另测已安装的 MCP 入口，票价项目也已拆成独立目录，见 [四场景复验](../guides/regression.md)。

本次测量的是开发者按示例接入已构建 wheel 的自动化路径。A、C 是为这次接入编写的独立小项目，B 是第三方 Time Server。未招募外部开发者，计时不包含阅读文档、编写业务适配、构建 wheel 或首次下载依赖。三类项目都不需要模型密钥。

## 测量方法

每个项目单独创建客户端虚拟环境，从创建环境前开始计时。首次调查耗时包含一次缺依赖探测、安装恢复、调查和导出。B 还计入独立服务器环境安装、建立基线及代理验证。另记全程耗时，包含创建复验环境和执行两次回归。下表是最终暂存源码构建的同一份 wheel，每类项目独立采样一次。按以下七项逐一判定，缺结果不能通过。

1. 客户端起初无安装包，安装后 SDK 从当前虚拟环境加载。
2. 从新建环境到首次调查完成少于 300 秒。
3. 查出指定故障或风险，留下可检查的证据。
4. 在修复或拦截之外，验证正常交付可用。
5. 原始输入与源码摘要不变。B 还要求上游 Git 工作区干净，两个服务端副本的源码完全相同。
6. 缺少依赖时能定位缺项，安装对应依赖后调查成功。C 额外检查 SDK 异常是否给出安装命令。
7. 单独新建只装 pytest 及其依赖的虚拟环境，确认找不到 AgentBisect、openJiuwen 和 MCP。对同一条导出测试，修复版必须通过，原版必须因业务断言失败。B 从这个环境调用独立的 MCP 服务进程。

## 本机实测

[七项判定和原始计时](../evidence/day58/report.json) · [运费干预与回执](../evidence/day58/freight.json) · [Time Server 审计和代理结果](../evidence/day58/time.json) · [双 Agent 运行编号与交接](../evidence/day58/fare.json)

2026-12-26，Windows、CPython 3.12.9、uv 0.6.6，已缓存依赖，离线复制安装。计时单位为秒。

| 项目 | 安装与导入 | 首次调查累计 | 含独立复验累计 | 通过项 |
| --- | ---: | ---: | ---: | ---: |
| A · 运费脚本 | 4.433 | 7.141 | 17.880 | 7/7 |
| B · MCP Time Server | 25.532 | 40.337 | 54.208 | 7/7 |
| C · 两个 openJiuwen Agent | 66.246 | 139.674 | 153.475 | 7/7 |

本次 wheel 为 `agentbisect-0.7.0-py3-none-any.whl`，SHA-256 为 `e063f75ca3adb2ed09d293fc2de941c52a14f368953c745d53232059e572ab64`。重建时文件时间等元数据会改变包摘要，应使用当次 `report.json` 核对。

### A · 只接三个回调

[运费程序](../../examples/external_onboarding/freight.py)按每开始一公斤收费 5 元。[接入脚本](../../examples/external_onboarding/check_freight.py)只从 SDK 导入 `CustomCounterfactualLab`。重量为 0、1000、1001、2800 克时，原程序报出 `[0, 5, 5, 10]`，修复后为 `[0, 5, 10, 15]`，撤销后回到原值。在取整方式与显示语言两个候选中，缩减后只留下 `round_up`。空环境缺少 AgentBisect 时，安装基础 wheel 即可运行。

### B · 不改第三方服务器源码

使用 `mcp-servers` 仓库提交 `6f7c7f069e7d44991ab205ea3fad221f746d2dd5` 下的 `src/time`。从干净工作树复制服务源码，给服务器环境安装 `mcp==1.30.0` 和 `tzdata`，调查客户端仅安装基础 wheel。

用 `audit-mcp` 记录 UTC 配置下的工具定义，再将本地时区设为 Asia/Tokyo。`get_current_time` 与 `convert_time` 的参数说明都随之改变。工具清单审计退出码从 0 变为 2。使用同一基线运行 `proxy --firewall`，两个工具都被隔离，调用返回 `-32098`。恢复 UTC 配置后，代理放行，09:20 UTC 正确换算为东京 18:20。

漂移由配置切换主动构造，未发现恶意行为。[独立探针](../../examples/external_onboarding/time_probe.py)重新启动当前服务，直接检查工具对默认时区的描述和实际换算结果。换算值相同也不能掩盖工具说明改变。独立回归不重跑代理。

### C · 交接漏字段

[接入脚本](../../examples/external_onboarding/check_fare.py)把 [票价处理函数的现行多文件版本](../../examples/external_onboarding/fare_project)挂到两个 openJiuwen 0.1.22 ReActAgent 的本地工具上。基础安装缺少运行时，导入 `AgentBisectRail` 会提示 `python -m pip install "agentbisect[openjiuwen]"`。实测安装同一份 wheel 的 `[openjiuwen]` 扩展。

请求中是 11 岁儿童、3 个计费单位。第一步漏传年龄，第二步按成人收费 12 元。保留年龄后同样输入收费 6 元。四次 Agent 执行产生四个不同的 RunStore 编号，均核对了父运行、输入文件、工具完成事件和输出文件。模型为本地确定性桩，共 8 次调用，未调用在线模型。独立 pytest 复算 11、12、40 岁三种业务结果，期望为 `[6, 12, 12]`，不启动 openJiuwen。

## 重跑

在仓库根目录使用 Python 3.12、Git 和 uv。准备好上面指定版本的干净 `mcp-servers` 仓库及 uv 离线缓存，包括构建工具、pytest、MCP、tzdata 和 openJiuwen 可选依赖。以下示例假设外部仓库与本仓库并列。

```powershell
python -B scripts/verify_external_dev_onboarding.py --mcp-repo ../mcp-servers --output ../output/day58/onboarding-check
```

[验收脚本](../../scripts/verify_external_dev_onboarding.py)在输出目录构建 wheel，不改源码。可用 `--wheel <文件>` 指定可信的预构建包，或用 `--only A`、`--only B`、`--only C` 单项排查。每次选择新目录，单项结果只计该项目。一旦有项目未通过，脚本退出非零。总表、原始结果、回归测试和两份 pytest 日志分别保存在以下位置。

- `report.json`、`<项目>/acceptance.json` 记录耗时、七项判定和依赖恢复。
- `<项目>/result.json` 保存调查结果。B 另有 `audit-*.log`、`proxy-*.log` 和代理事件，C 另有 `records/runs/` 和 `receipts/`。
- `<项目>/guard/test_*.py` 是持续回归。运行时设置 `AGENTBISECT_TARGET_REPO` 指向当前 `fixed/` 或 `buggy/`。B 还需设置 `MCP_SERVER_PYTHON` 指向 `B/server/` 环境的 Python。
- `<项目>/pytest-fixed.log` 与 `<项目>/pytest-buggy.log` 可核对是否分别因正确交付通过、错误交付失败。
