# 五个智能体为什么把 1,200 元报成了 900 元

[文档索引](../README.md) · [安装与环境](../USAGE.md)

采购单 PO-41 要求读取第 7 版明细。采集器按订单号复用了第 6 版，分析器正确算出了 500 + 400，审核员只检查明细非空和总额非负，交付器据此生成了一份金额错误的本地回执。

**最小修复是让采集器核对缓存版本。** 它只改一行，恢复了 1,200 元的交付。单独加强审批同样改一行，能拦错单，但没有生成正确账单。两种改动的价值可以分别验证。

## 先看证据，再亲自跑

工作台打开「调试 → 因果调试 → Swarm 四角色事故」。默认显示预录结果，点「本机重跑」才会另起进程执行五轮。展开「查看本轮运行编号」能查实际宿主和各 Agent 的运行 ID。重跑成功后可下载当轮复验包。要保留原生轨迹库和中间文件，请用命令行，网页临时目录会在返回结果后释放。

从已安装 AgentBisect 的 Python 3.12 环境运行。只读预录不需要安装宿主。

```powershell
python -m agentbisect causal-roles --recorded
```

在仓库根目录，实跑需安装项目的 `openjiuwen,test` 可选依赖。以下三种入口任选其一，每次输出到新的空目录。

```powershell
# 自备可信的 JiuwenSwarm 源码及依赖，把下方路径替换为实际目录
python -m agentbisect causal-roles --swarm-root ../JiuwenSwarm --output ../runs/my-swarm
# 环境中已经安装 JiuwenSwarm 及其依赖
python -m agentbisect causal-roles --installed-swarm --output ../runs/my-installed
# 仅运行五个 openJiuwen Agent，应用直接按序调用，不经过 JiuwenSwarm
python -m agentbisect causal-roles --output ../runs/my-local
```

[独立脚本](../../scripts/verify_swarm_incident.py) 接受相同参数。`--swarm-root` 可指向含 `jiuwenswarm/runtime/session` 的源码根目录，也可指向含 `swarm/`、`agent-gateway/`、`agent-protocol/` 与额外依赖的本地快照。显式指定宿主时，加载失败会报错。工作台用启动进程的环境变量指定源码路径，未设置时会检查已安装的 JiuwenSwarm，两者都没有时显示本地顺序调用。

```powershell
$env:AGENTBISECT_SWARM_ROOT = (Resolve-Path ../JiuwenSwarm).Path
python -m agentbisect web --port 18768 --output ../runs/ui
```

## 如何分清引入、传播和漏检

[通用分析器](../../src/agentbisect/causal_roles.py) 接收确定性的步骤、每步的原操作、候选修复和局部检查，以及最终交付判定。它重复原始运行，把干净前缀交给原操作，再分别从原始检查点只修一步，撤销干预并复查正常对照。没有唯一源头、结果不稳定或证据不足时返回 `missing_fact`，不强行分配角色。业务契约由[示例项目](../../examples/swarm_incident_demo/business.py)提供，使用者接自己的流水线时需要提供可安全重放的操作和判据。

| 节点 | 判定 | 本次证据 |
| --- | --- | --- |
| planner | 正常 | 正确传递订单号与要求的版本 |
| collector | 引入错误 | 输入正确，仍选错版本。只修此步恢复交付，撤销后复发 |
| analyzer | 被动传播 | 给第 7 版明细时，原求和操作算出 1,200 元 |
| reviewer | 防线漏检 | 加强审核后拒绝过期记录，明细仍是第 6 版 |
| deliverer | 正常 | 按审批结果生成或停止本地交付 |

## 实测结果

2026-12-26 在 openJiuwen 0.1.22 和 JiuwenSwarm 源码快照 `ae9026e6b7cd58e2aa9f4271efe7179a82a817ab` 上执行。应用指定执行顺序，宿主的 `RuntimeSessionCoordinator` 在进程内调度，五轮分别使用独立会话。每轮五个 ReActAgent 通过本地工具及 JSON 交接，示例的 AgentBisectRail 优先级为 89。原生 SQLite 轨迹与 RunStore 的 **25/25** 个运行编号对齐，冲突 0。50 次模型调用均使用确定性桩，在线请求 0。未验证自主路由、远程网关或 Live 模型质量。

五轮宿主实跑覆盖原版、只修采集、只修审核、联合修复和撤销。补丁评测另加一律拒绝的对照，使用相同业务逻辑对四张订单执行独立检查。除原事故外，还要求正常的 800 元、冲销后的 0 元和另一张过期缓存订单的 1,770 元都得到正确交付。

| 方案 | 相对原版改动行数 | 原事故的本地回执 | 四张订单正确数 |
| --- | ---: | --- | ---: |
| 原版 | 0 | 900 元 | 2/4 |
| 只修采集 | 1 | 1,200 元 | 4/4 |
| 只修审核 | 1 | 拦截，无交付 | 2/4 |
| 联合修复 | 2 | 1,200 元 | 4/4 |
| 一律拒绝（对照） | 1 | 拦截，无交付 | 0/4 |
| 撤销修复 | 0 | 900 元 | 2/4 |

导出的 `guard_fix` 在原版、采集修复版和撤销版目录上依次得到 **block (1) → allow (0) → block (1)**。这些是本地策略目录的门禁结果。保护规则写入输出目录的 `memory/`，已用 `business.py` 变更回查命中。

## 独立复查

解压 `Swarm-Incident-recheck.zip` 后，在解压目录运行以下命令。第一条只用 Python 3.12 标准库核对摘要并复算 6 × 4 个业务结果，第二条额外需要 pytest。两者都不需要 AgentBisect 或宿主。

```powershell
python -I -S -B recheck.py
python -I -B recheck.py --pytest
```

也可单独运行持续回归，目标必须是当前含 `business.py` 的项目目录。可先用包内修复版验证，再将目标换成 `policies/withdrawn` 观察测试失败。

```powershell
$env:AGENTBISECT_TARGET_REPO = (Resolve-Path policies/origin).Path
python -m pytest -q guard/test_swarm_receipt.py
```

包内 `incident.json` 和 `roles.svg` 保存原始五轮的结果。独立复查只重新执行业务逻辑，不启动 Agent 或访问网络。CLI 原始输出还包含 `agents/<方案>/workspace/` 的交接文件、`agents/<方案>/store/` 的运行记录和启用宿主时的 `host/` 轨迹库。仓库内的[预录证据](../../src/agentbisect/recordings/swarm_incident.json)来自这次宿主实跑。后续实跑会生成新的运行编号和包摘要。
