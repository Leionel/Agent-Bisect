# AgentBisect 0.9.0 · 第三方源码、依赖与数据说明

2026 年 12 月 29 日复核。项目许可证见 [Apache License 2.0](../LICENSE)。[逐文件统计与摘要](evidence/final090/source-inventory.json)和[复核脚本](../tools/audit_sources.py)随源码发布。

## 一、随仓源码

按项目源码清单、文件来源标记及本地依赖整文件比对，本次未识别出随仓复制或改写的第三方源码。按已识别的第三方有效行计，**0 / 75,687，约为 0.0%**。该结果是项目自查。哈希相同比对能发现整文件一致，不能排除未标注的片段复用或改写。

| 目录 | 文件数 | 物理行 | 有效行 |
|---|---:|---:|---:|
| `src/` | 127 | 50,095 | 45,854 |
| `plugins/` | 7 | 867 | 755 |
| `tests/` | 100 | 21,830 | 18,464 |
| `tools/` | 6 | 1,701 | 1,523 |
| `scripts/` | 22 | 7,744 | 6,990 |
| `examples/` | 32 | 2,439 | 2,101 |
| `hub/` | 0 | 0 | 0 |
| 合计 | 294 | 84,676 | 75,687 |

统计 .py、.js、.mjs、.html、.css 文件。包含源码、工具、测试、演示和静态站模板，排除虚拟环境、缓存、外部依赖和构建输出。hub 目录中的配置与说明文件没有以上后缀。有效行按去空行和纯注释行统计，保留文档字符串和代码与注释混排行。该规则为近似统计，不进行语言级解析。

在干净检出中，按 [使用指南](USAGE.md#运行) 安装完整依赖后可复核。

```powershell
& .\.venv\Scripts\python.exe -B tools/audit_sources.py --site-packages .\.venv\Lib\site-packages --out "$env:TEMP\agentbisect-sources.json"
```

- 清单记录逐文件行数和统一换行后的 SHA-256。与本地 183 个分发包 RECORD 中的 22,022 个同类源码条目比对，非空整文件相同数为 0。4 个空的 Python 包标记文件分别与 519 个空条目相同，均为 0 有效行。安装环境不同会改变依赖条目数。
- 署名和来源标记的文本扫描只命中核验脚本本身的规则。外仓使用公开仓库冻结样本开展测量，完整外仓代码及其依赖环境不随仓库分发。模型由服务方提供，项目未打包模型权重。

## 二、随仓静态资源

以下均为字体子集，单列为非源码资源。字体与授权文本保存在 [web/fonts](../src/agentbisect/web/fonts/) 下，体验站随实际使用的字体发布相应许可。

| 文件 | 字节 | 许可文件 |
|---|---:|---|
| NotoSansSC.woff2 | 138,452 | OFL-Noto.txt |
| NotoSerifSC.woff2 | 175,592 | OFL-Noto.txt |
| plex.woff2 | 14,904 | OFL-Plex.txt |
| space.woff2 | 22,288 | OFL-Space.txt |

## 三、通过包管理器安装的依赖

核心包的 `dependencies=[]`。工作台、原生运行时、MCP、Office 和测试需要相应扩展。下表取自本机分发元数据和包内许可文件。完整选择与依赖清单见 [pyproject.toml](../pyproject.toml) 和 [Windows 锁定清单](../requirements-win-py312.txt)。

| 分发包 | 本次版本 | 许可标记 | 用途 |
|---|---|---|---|
| openjiuwen | 0.1.22 | Apache-2.0 | 执行、会话、Rail 与检查点 |
| mcp | 1.30.0 | MIT | 12 工具 stdio 连接器 |
| starlette / uvicorn | 1.10.0 / 0.58.0 | BSD-3-Clause | 本地工作台 |
| PyYAML / python-dotenv | 6.0.5 / 1.2.4 | MIT / BSD-3-Clause | 配置与环境变量 |
| python-pptx / openpyxl | 1.0.2 / 3.1.5 | MIT / MIT | Office 样本生成和核验 |
| XlsxWriter / lxml | 3.3.6 / 6.2.1 | BSD-2-Clause / BSD-3-Clause | 工作簿和 XML 处理 |
| pytest | 9.2.0 | MIT | 独立测试和回归验证 |

## 四、数据与外传边界

本地工作台默认只监听回环地址。检查点、文件差分和导出的报告可能包含用户业务内容，应在分享前检查和脱敏。示例使用合成输入。静态体验站只回放内置样例，不需要模型凭据。

安装依赖、访问外链及读取远程仓库需要网络。启用真实模型调查时，所选任务的脱敏上下文会发给配置的模型服务，可能产生费用。12 月 29 日外仓复测使用 DeepSeek，未把模型请求计入离线测试。录制、补丁验证与外仓试跑使用本地副本，无法替代操作系统级沙箱。运行外部代码前应检查来源和权限。
