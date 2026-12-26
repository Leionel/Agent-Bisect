# Day 4 工作台和离线体验站验收

2026-12-26 在 Windows 和 Python 3.12 环境完成本地验收。主仓基线 `cf3a958`，体验站基线 `gh-pages@426bce4`。两边均为本地工作区改动。本轮没有调用付费模型、推送分支或提交参赛材料。

## 体验顺序

从仓库根目录启动，使用已安装 web、MCP 和测试依赖的虚拟环境。官方 SwarmSkill 校验使用管理员明确指定的、受信任的 JiuwenSwarm 源码。没有该目录时，界面将校验显示为 `unavailable`，其他入口仍可使用。

```powershell
$env:AGENTBISECT_SWARM_ROOT = (Resolve-Path ../evidence/1223/swarm).Path
.venv/Scripts/python.exe -B -m agentbisect web --port 8765 --output runs/workbench
```

| 入口 | 可以实际完成的任务 | 证据范围 |
| --- | --- | --- |
| 安心模式 → 工具与智能体体检 | 检查内置服务的工具列表，用一处描述突变对比指纹。也能上传 MCP JSON 数组、tools/list 响应或带 name、url 的 A2A 卡片 | 内置服务实际握手 12 个工具，基线绿灯。突变为合成输入，建议隔离。外部卡片仅静态审查，未连接其服务。 |
| 安心模式 → 长期记忆体检 | 可输入一条规则模拟单会话全局写入。隔离摘除使用合成账本，查看来源会话、派生摘要、近义残留、信任与 TTL | 6/6 机制样例通过，`forget_verified`。最小摘除集 3 条，邻近正常记忆保留，反向验证复现。不会删除用户记忆。 |
| 专业模式 → [因果调试](http://127.0.0.1:8765/#t=debug&view=causal) | 单因与双因切换，选择四个步骤中的一步修改布尔返回值，重放后续步骤 | 合成任务中单因定位第 2 步。双因时二分探测 2 次，ddmin 试验 11 次，得到第 2、3 步且满足 1-minimal。图中 CRS 原始分各 0.75，归一化后各 50%。双因示例将第 3 步 unchecked 改为 false 恢复，单因示例改第 3 步仍失败。 |
| 因果调试 → 分析自己的文件 | `.jsonl` 读取 Python/Node 代理录盘摘要，`.json` 读取 OTLP spans 和依赖图，`.py` 进行 DNA 静态扫描并可生成探针 | 不运行上传源码。代理录盘可下载摘要。轨迹与源码可导出独立取证包。按图观察已发生的依赖关系，未为任意导入轨迹自动构造可执行分叉。 |
| 专业模式 → [换代雷达](http://127.0.0.1:8765/#t=verify&view=radar) | 比较配对的 baseline 与 candidate，查看通过率、pass²、调用漂移及三种建议 | 示例每组 3 例，每例 4 次。偶发失败时通过率为 91.67%，pass² 为 83.33%。对 pass² 差值按用例配对重采样 500 次，区间为 [−50%, 0%]。保留平均通过率差值的独立区间。 |
| 专业模式 → [装配与复盘](http://127.0.0.1:8765/#t=project&view=workshop) | 生成 mcp.json 与插件加载代码，运行内置 MCP 和官方 SwarmSkill 校验，展开 ASI01–10 风险映射 | 实测生成配置可启动带指纹和隔离选项的代理。在临时项目执行 scan_agent_repo，录盘 2 条事件、1 次工具调用。官方 validate_swarmskill 返回 0。用 openJiuwen 加载 flight-recorder 清单得到 3 个 Rail、4 个工具、5 个 Skill。 |
| 已有 L3 调查单 → 导出交付物 | 下载 Markdown、HTML 或取证包，查看 ASI09 证据提醒 | 只汇总调查单已有证据，不重跑原项目。工坊提供的示例包使用双因任务和模拟工具突变。 |

### 本机输入约定

所有 `POST /api/forensics/{action}` 请求沿用同源与 `X-AgentBisect` 门禁。请求体最大 2 MiB，单个源文件最多 15 万字符，单次最多导入 200 个 span、1 万条录盘事件或 200 个工具。每次操作的临时目录在返回前清理。探针脚本使用相对路径，需与命名为 `main.py` 的原文件同目录，在人工检查后才可自行运行。

换代雷达支持下列 JSON。两边 case_id 必须唯一且一一对应，每例提供 2–500 个布尔结果。`pass²` 取同一用例中两次无放回抽取均通过的比例，再按用例平均。少量样本只用于说明操作。

```json
{
  "baseline": [{"case_id":"cache","outcomes":[true,true,true,true],"tool_calls":["read","verify"]}],
  "candidate": [{"case_id":"cache","outcomes":[true,false,true,true],"tool_calls":["read","retry"]}]
}
```

## 复盘与交付校验

`POST /api/investigator/{inv_id}/postmortem` 基于 `build_unified_postmortem` 返回 Markdown、HTML 和 ASI09 状态。`POST /api/investigator/{inv_id}/forensics` 只读取对应的调查记录。`POST /api/forensics/export` 支持内置场景、OTLP 或 Python 单文件。

ZIP 只包含 `postmortem.md`、`postmortem.html`、`forensics.sarif.json`、`junit.xml`、`summary.json`、`provenance_receipt.json`。下载前复检文件清单、CRC、额外注释与嵌入内容，从 ZIP 中回读摘要核验回执。回执验证摘要绑定关系，不包含身份签名。SARIF 驱动标记为 0.9.0，仓库其他版本标识统一属于 Day 6。

## 离线站复跑

在单独的 `gh-pages` 工作树执行构建。当前目录布局下使用 `../output/day4-pages`。命令会写入该工作树并保留旧版首页，首次使用已有的 `gh-pages` 分支时可用 `git worktree add ../output/day4-pages gh-pages` 创建。

```powershell
$env:AGENTBISECT_SWARM_ROOT = (Resolve-Path ../evidence/1223/swarm).Path
.venv/Scripts/python.exe -B scripts/build_day4_pages.py --output ../output/day4-pages
.venv/Scripts/python.exe -B scripts/build_day4_pages.py --check-only --output ../output/day4-pages
node --check ../output/day4-pages/lab.js
```

打开 `lab.html` 即可查看新版。`index.html` 的首个按钮链接到新版，历史统计保持原有版本标识。站点使用本地字体与相对资源，新页面以 `connect-src 'none'` 禁用连接。构建时生成 16 个分叉结果、3 个雷达结果、2 个取证包、4 个体检与装配结果，共 25 项。离线站不接收用户文件，所有结果按条件查表。未发布到公网，未验收 GitHub Pages 公网访问。Day 5 的四张实证表尚未生成。

## 验证记录

```powershell
.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --disable-warnings --tb=short -k "v09 or workbench or deepening_wave2"
.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --disable-warnings --tb=short tests/test_workbench_forensics.py tests/test_workbench.py tests/test_deepening_wave2.py::test_wave2_api_routes_and_readonly_evidence_guards
node --test (Get-ChildItem tests/*.test.mjs).FullName
```

- 原版新增路由测试返回 405。第一次扩展回归 152 通过、3 失败，三个失败均指向 `DNA-CONTAINER-006`。补齐成品 ZIP 复检并增加带注释反例后，扩展回归 158/158 通过，0 失败、0 跳过、245 项未选、6 条警告。调查单导出补充后，聚焦回归 16/16 通过。两轮存在重叠。Node 12/12 通过，0 失败、0 跳过。
- 命令行实跑 `postmortem`、`postmortem-card`，生成 Markdown 和 HTML。离线站的 16 幅 SVG 可解析，两个 ZIP 各 6 项，JUnit 可解析，回执匹配，未发现本机绝对路径。
- 使用电脑浏览器检查 1366×820、1440×900 和 390×844 视口，覆盖双模式、分叉未恢复、换代暂缓和阻断、工坊自检、下载、子路径资源及离线回放。空 OTLP 文件返回 400，同页重选合成轨迹后返回 200，显示 2 节点、1 条边、0 错误，导出 ZIP 返回 200。手机宽度下因果图可横向滚动。
