# AgentBisect 第三方代码占比与开源合规声明（FAQ Q40）

**审计日期**：2026-12-23  
**原始统计证据**：`evidence/Swarm-1225/code_audit.json`  
**仓库许可协议**：Apache License 2.0（见根目录 [LICENSE](../LICENSE)）

---

## 1. 有效代码量与第三方代码占比结论

按非空、非注释有效代码行口径统计仓库内 `src/`、`plugins/`、`tests/`、`tools/`、`scripts/`、`examples/`、`hub/` 全部源码文件（`.py` / `.js` / `.mjs` / `.css` / `.html`，排除 `.git`、`.venv`、`__pycache__`、`runs/` 等生成物）：

| 统计维度 | 文件数 | 总行数 | 有效代码行 | 其中第三方抄入/改写代码行 | 第三方代码占比 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `src/agentbisect/`（核心与 Web 前端） | 91 | 27,853 | 25,797 | 0 | 0.0% |
| `plugins/flight-recorder/`（原生插件） | 5 | 497 | 422 | 0 | 0.0% |
| `tests/`（自动化测试） | 50 | 8,112 | 6,827 | 0 | 0.0% |
| `tools/`（验包与宿主联调脚本） | 5 | 1,546 | 1,379 | 0 | 0.0% |
| `scripts/`（压测与外部基准脚本） | 3 | 974 | 869 | 0 | 0.0% |
| `examples/`（合成演示靶场） | 16 | 1,361 | 1,195 | 0 | 0.0% |
| **合计** | **170** | **40,343** | **36,489** | **0** | **0.0%** |

按语言有效行分布：Python `.py` `29,276` 行 · JavaScript `.js/.mjs` `5,219` 行 · CSS `.css` `1,745` 行 · HTML `.html` `249` 行。

**合规结论**：本作品仓库中**无任何复制/内嵌（vendored）的第三方源码文件**，第三方代码占有效代码量比例为 **`0.0%`**，远低于大赛 FAQ Q40 规定的 **`≤ 30%`** 上限；且前端采用零构建原生 ES Modules + 手写 CSS，未打包任何第三方 JS/CSS 框架源码。

---

## 2. 随仓库分发的第三方非代码静态资源（离线字体）

为支持离线工作台在无外网环境下正常排版，仓库内置了 4 个开源字体子集文件，并完整保留对应的原始许可文件：

| 资源文件 | 大小 | 来源与用途 | 开源协议 | 随附许可文件 |
| --- | ---: | --- | --- | --- |
| `src/agentbisect/web/fonts/NotoSansSC.woff2` | 138,452 B | Google Noto Sans SC 离线中文字体 | SIL OFL 1.1 | `OFL-Noto.txt` |
| `src/agentbisect/web/fonts/NotoSerifSC.woff2` | 175,592 B | Google Noto Serif SC 离线衬线字体 | SIL OFL 1.1 | `OFL-Noto.txt` |
| `src/agentbisect/web/fonts/plex.woff2` | 14,904 B | IBM Plex Mono 等宽字体 | SIL OFL 1.1 | `OFL-Plex.txt` |
| `src/agentbisect/web/fonts/space.woff2` | 22,288 B | Space Grotesk 标题字体 | SIL OFL 1.1 | `OFL-Space.txt` |

---

## 3. 声明式第三方运行时依赖（通过包管理器安装，不内嵌源码）

`pyproject.toml` 核心包 `dependencies = []`（纯 Python 3.12 标准库即可运行核心诊断、快照、二分、脱敏、CI 门禁、v3 轨迹解析与 RSI 导出）；可选功能按需声明以下直接依赖（详见 `pyproject.toml` 与锁定清单 `requirements-win-py312.txt`）：

| 直接依赖 | 锁定版本 | 常见开源协议 | 所属 Optional Extra | 用途说明 |
| --- | --- | --- | --- | --- |
| `openjiuwen[observability]` | `0.1.22` | Apache-2.0 | `openjiuwen`, `all` | 官方 Agent 运行时、DeepAgentRail、检查点与可观测轨迹集成 |
| `mcp` | `1.30.0` | MIT | `mcp`, `all` | Model Context Protocol 本地 stdio 服务端（9 通用工具） |
| `starlette` | `1.10.0` | BSD-3-Clause | `web`, `all` | 本地工作台轻量 HTTP 路由与安全中间件 |
| `uvicorn` | `0.58.0` | BSD-3-Clause | `web`, `all` | 本机回环 ASGI 服务 |
| `pyyaml` | `6.0.5` | MIT | `mcp`, `web`, `openjiuwen`, `all` | YAML 配置与 Skill Frontmatter 解析 |
| `python-dotenv` | `1.2.4` | BSD-3-Clause | `web`, `openjiuwen`, `all` | 读取本地 `.env` 模型配置（绝不写入日志或证据包） |
| `python-pptx` / `openpyxl` / `xlsxwriter` / `lxml` | `1.0.2` / `3.1.5` / `3.3.6` / `6.2.1` | MIT / BSD-2-Clause / BSD-3-Clause | `office`, `all` | 办公交付场景合成演示文档生成与 XML 校验 |
| `pytest` | `>=8,<10` | MIT | `test` | 运行自动化回归与导出的零依赖独立测试 |

## 4. 数据隐私与外传边界声明（FAQ Q41）

- 工作台默认仅监听 `127.0.0.1`，所有文件追踪、快照与实验默认本地离线执行，**不主动联网外传任何用户文件、路径或凭据**。
- 仅在用户主动勾选确认「使用真实模型（live）」或手动添加公开远程 Git 仓库（只读分支/提交号，不下载源码）时发生明确可控的网络请求。
- 所有导出证据页（`bundle.html`）与轨迹导入默认开启敏感信息脱敏扫描，禁止将 `.env`、密钥、`tracking.json` 或未审查运行目录打入提交包。
