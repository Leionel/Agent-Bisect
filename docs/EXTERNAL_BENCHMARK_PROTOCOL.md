# AgentBisect｜第二阶段外部陌生仓自主发现对照协议

> **目标**：用完全独立于 AgentBisect 团队开发的开源 Python Agent / MCP 项目，验证核心承诺——  
> **「当你的 Agent 做错了一件事，AgentBisect 能找到它为什么做错，验证怎样修好，并让它以后不再犯同样的错。」**

---

## 一、选定的外部目标仓（国内源已冻结 + 海外等价源）

| 优先级 | 仓库与子目标 | 协议 | 语言 / 栈 | 冻结 Commit SHA | 为什么选它 |
| --- | --- | --- | --- | --- | --- |
| **#1 跨框架 MCP 主测** | [`mirrors_docker/mcp-servers`](https://gitee.com/mirrors_docker/mcp-servers.git) → `src/sqlite`（海外等价：`modelcontextprotocol/servers-archived`） | **MIT** | Python + `mcp` + `sqlite3` + `pydantic` | `6f7c7f069e7d44991ab205ea3fad221f746d2dd5` | 与 `.venv` 依赖 100% 重合、纯本地离线可跑；包含 6 个真实 SQLite MCP 工具与 `PRAGMA` / SQL 读写路径，零 `agentbisect` / `openjiuwen` 导入 |
| **#2 openJiuwen 社区主测** | [`openJiuwen/agent-store`](https://gitcode.com/openJiuwen/agent-store.git) → `community/tomato-reviewer` | **Apache 2.0 / 社区** | Python + openJiuwen（19 `.py`） | `b01d95783d6d1cc4776f7ac0957c04379a861bce` | 真实外部 openJiuwen 社区代码审查/修复项目（`reviewer.py` / `fixer.py` / `searcher.py`），零 `agentbisect` 导入，L1 已检出 3 条 `weak_cache_key_drift` 疑点 |
| **#3 离线静态对照（依赖受限）** | [`mirrors_docker/mcp-servers`](https://gitee.com/mirrors_docker/mcp-servers.git) → `src/git` | **MIT** | Python + `mcp` + `GitPython`（4 `.py`） | `6f7c7f069e7d44991ab205ea3fad221f746d2dd5` | 离线 L1 已检出 1 条 `weak_cache_key_drift` 疑点；当前 `.venv` 未安装 `GitPython`（`git` 模块），故仅保留离线预检基线，避免无效真模型调用 |

*(注：原拟海外仓 `GongRzhe/Office-PowerPoint-MCP-Server` 因本机 GitHub 直连频繁中断，已切换为上述 GitCode / Gitee 国内高速源并冻结精确 `git rev-parse HEAD` 提交号。)*

---

## 二、6 条防自欺与合规硬规则（对齐赛题 FAQ Q41）

1. **先冻结再扫描**：开始任何扫描或调查前，先记录 `repo_url`、`license`、`frozen_commit_sha`，**绝不修改目标仓源码**（所有试跑、干预与补丁均在隔离临时副本中执行）。
2. **零特调红线**：严禁在 `src/agentbisect/` 中针对目标仓写死文件名、函数名、规则正则或特调 Prompt。
3. **同模型、同预算公平对照**：Arm B（普通 LLM 读代码/日志）与 Arm C（AgentBisect 自主反事实调查）使用**完全相同的模型与预算上限**（默认 `max_llm_calls=6`、`max_steps=10`、`max_trials=6`）。
4. **“发现真实 Bug”硬门槛**：任何宣称发现真实问题的结论，必须同时具备：
   - 隔离实验的真实 `run_id` 与原始输出；
   - 反向撤销/对照核验（`reverse_checked: true`）；
   - 导出的零 `agentbisect` 导入独立 `pytest`（须明确区分 `historical_repro` 与 `continuous_regression`）；
   - 针对修复前后版本实测 `ci-gate` 阻断回归（exit code `1`）与修复后放行（exit code `0`）。
5. **诚实公开全量分母**：无论结果是检出、漏报、误报、`missing_fact` 还是 `needs_rule`，全部原始计数、耗时与模型调用次数原样落盘。
6. **强制脱敏留档**：所有进入 `evidence/`、技术报告、PPT 与视频的 JSON/Markdown/HTML，必须经 `agentbisect sanitize` 或 `sanitize_payload` 校验零高危残留。

---

## 三、同预算三方法对照设计

| 对照组 | 可用能力 | 模型调用预算 | 核心记录指标 |
| --- | --- | --- | --- |
| **Arm A｜固定静态检查** | 仅运行 `scan_repo` + `run_ci_gate` | `0` | 工具数、静态漂移疑点数、推荐算子数、CI 结论、耗时 |
| **Arm B｜普通 LLM 读代码/日志** | 将同一份 L1 静态摘要与源片段/运行日志交给同一模型直接归因；**禁用**隔离执行、文件差分与反事实工具 | `<= 1..6`（同上限） | 原始假设列表、是否含可复现证据、误报/幻觉风险、调用数、耗时 |
| **Arm C｜AgentBisect 自主反事实调查** | L1 静态简报 → `openJiuwen ReActAgent` 自主读仓、提出假设、调用隔离试跑与反事实干预、反向核验 → 导出 `continuous_regression` 回归测试并跑 `ci-gate` | `<= 6`（同上限，`max_steps=10`） | 调查单状态、假设总数/已证实/已证伪/`missing_fact`、真实试跑次数、导出回归数、模型调用数、耗时 |

---

## 四、标准输出目录与复现命令

每次实验统一落盘至 `evidence/phase2/external_benchmark/<slug>/`：

```text
evidence/phase2/external_benchmark/<slug>/
├── manifest.json          # 仓地址、冻结 SHA、零 agentbisect 导入校验、预算配置
├── arm_a_static.json      # Arm A 静态检查原始结果
├── arm_b_passive_llm.json # Arm B 普通 LLM 读代码/日志原始结果
├── arm_c_agentbisect.json # Arm C 自主调查单摘要与假设/试跑计数
├── summary.json           # 三组并列汇总表（已脱敏、零高危残留回执）
├── inv_store/             # Arm C 持久化调查单与 RunStore 原始记录（本地留查）
└── exports/               # 导出的独立回归测试（continuous_regression / historical_repro）
```

### 离线预检（零模型费用，先验证流程与冻结信息）

```powershell
Set-Location D:\Competition\AgentBisect\agentbisect
.\.venv\Scripts\python.exe scripts\run_external_benchmark.py `
  --repo D:\Competition\Agentbisect-expo\mcp-servers\src\sqlite `
  --slug mcp-server-sqlite `
  --output D:\Competition\AgentBisect\evidence\phase2\external_benchmark\mcp-server-sqlite `
  --mode offline
```

### 受控真模型实测（须显式加 `--confirm-live` 并设预算上限）

默认预算上限：单目标 `--max-llm-calls 8 --max-steps 12`（Arm A 0 次、Arm B 1 次、Arm C ≤ 8 次；两主测目标合计 ≤ 18 次轻量模型调用）。

```powershell
.\.venv\Scripts\python.exe scripts\run_external_benchmark.py `
  --repo D:\Competition\Agentbisect-expo\mcp-servers\src\sqlite `
  --slug mcp-server-sqlite-live `
  --output D:\Competition\AgentBisect\evidence\phase2\external_benchmark\mcp-server-sqlite-live `
  --mode live --confirm-live `
  --provider openai --max-llm-calls 8 --max-steps 12

.\.venv\Scripts\python.exe scripts\run_external_benchmark.py `
  --repo D:\Competition\Agentbisect-expo\openjiuwen-agent-store\community\tomato-reviewer `
  --slug tomato-reviewer-live `
  --output D:\Competition\AgentBisect\evidence\phase2\external_benchmark\tomato-reviewer-live `
  --mode live --confirm-live `
  --provider openai --max-llm-calls 8 --max-steps 12
```

---

## 五、外部开发者试用记录模板（配合生态 40 分）

邀请 1–2 位独立开发者按 README 安装 `agentbisect` wheel 后，记录以下 5 项脱敏数据写入技术报告：

1. 环境（OS / Python 版本 / 接入方式：SDK 或 7 工具 MCP）；
2. 从安装到跑出第一份结果耗时（分钟）；
3. 被测项目简介（语言 / 大致行数 / 零 `agentbisect` 导入确认）；
4. 实际发现的问题或行为差分（附独立复现结果）；
5. 遇到的真实问题与我们已完成的修复提交号。
