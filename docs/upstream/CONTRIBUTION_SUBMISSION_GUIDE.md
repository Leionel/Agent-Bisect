# AgentBisect｜openJiuwen 社区贡献与官方提交流程指南

> 本文档严格对齐 `openJiuwen` 官方各仓库的 `CONTRIBUTING.md`、`AGENT_GUIDELINES.md` 与 `scripts/validate.py` 规范，提供**开箱即用的 4 条生态贡献提交路径与 PR/Issue 文案模板**。

---

## 一、官方 4 条生态贡献渠道总览

| 优先级 | 贡献渠道 | 官方仓库（GitHub / GitCode） | 目标分支 | 提交物（本地路径） | 本地预检状态 |
| :---: | --- | --- | --- | --- | --- |
| **P0** | **渠道 1：官方插件包 PR** | `openJiuwen-ai/agent-plugin`（GitHub） | `main` | `plugins/flight-recorder/`（含 3 Skill + 3 Tool + 2 Rail） | **已实测通过官方 `validate.py --require-hot-load`（SHA `ce2694630ab4306f92b986638796e82ec3cc6ded`）L0/L1/L2 全绿（0 error, 0 warning）+ `catalog.py --check` exit code 0** |
| **P0** | **渠道 2：核心框架修复 PR + RFC** | `openJiuwen-ai/agent-core`（GitHub / GitCode） | **`develop`** | `docs/upstream/patch_3282/`（对应 Issue `#3282`）+ `docs/upstream/rfc_extra_rails/` | 修复前 2/4 复现、修复后 4/4 全绿；须遵循 Conventional Commits + CLA/DCO |
| **P1** | **渠道 3：社区 Agent / Skill PR** | `openJiuwen/agent-store`（GitCode & GitHub） | `main` | `community/agentbisect/`（须含 `metadata.json` + `README.md`） | 遵循 `AGENT_GUIDELINES.md`，零硬编码密钥 |
| **P1** | **渠道 4：SkillHub / MCP Hub 分发** | `openJiuwen/skillhub`（GitCode）& 独立 PyPI / GitHub Release | Release / Hub | `hub/agentbisect/`（9 工具通用 MCP `0.8.0`）+ `src/agentbisect/skills/`（3 个通用 Skill） | 独立 wheel 在全新 venv 通过；9 工具 stdio 客户端实测通过 |

---

## 二、渠道 1：`openJiuwen-ai/agent-plugin` 提交 `flight-recorder` 插件 PR（最推荐优先提）

### 1. 官方硬性门禁（来自 `openJiuwen-ai/agent-plugin/CONTRIBUTING.md`）
- `plugins/<name>/` 仅放分发给用户的内容（1:1 不变量），目录名 = `manifest.id`（kebab-case）。
- 展示字段 `display_name` / `display_description` / `tags`（3 项）/ `quick_inputs`（3 项）须 `{en, zh}` 双语，`default_init_input` 与 `quick_inputs[0]` 逐字一致。
- PR 会触发 `.github/workflows/pr-quality.yml`：自动跑 `validate.py`（L0/L1/L2）、`scripts/catalog.py --check`、密钥扫描与 `pytest`。
- 合并到 `main` 后由维护者执行 `python scripts/publish.py flight-recorder` 发布到 Hub。

### 2. 本地校验已留档证据
- 官方校验器仓库：`https://github.com/openJiuwen-ai/agent-plugin.git` @ `ce2694630ab4306f92b986638796e82ec3cc6ded`
- 汇总回执：`D:\Competition\AgentBisect\evidence\phase2\plugin_validation\flight_recorder_validate_summary.json`
- 原始日志：`D:\Competition\AgentBisect\evidence\phase2\plugin_validation\flight_recorder_validate_l0_l2.txt`
- 结论：`validate_exit_code = 0`、`l0_l1_l2_all_passed = true`、`catalog_generate_exit_code = 0`、`catalog_check_exit_code = 0`。

### 3. 一键准备与提交流程

```powershell
# 1) 在 GitHub Fork openJiuwen-ai/agent-plugin 后克隆你的 Fork
git clone https://github.com/<你的用户名>/agent-plugin.git
cd agent-plugin
git checkout -b feat/add-flight-recorder-plugin

# 2) 复制插件目录（不带 __pycache__）
robocopy D:\Competition\AgentBisect\agentbisect\plugins\flight-recorder plugins\flight-recorder /E /XD __pycache__

# 3) 跑官方三层校验与目录锁文件生成
python scripts/validate.py --only flight-recorder --require-hot-load
python scripts/catalog.py
python scripts/catalog.py --check
pytest

# 4) 提交并推送创建 PR
git add plugins/flight-recorder catalog/ README.md
git commit -m "feat(plugin): add flight-recorder plugin with diff/delivery/sqlite tools, evolution gate rail, and audit skills"
git push -u origin feat/add-flight-recorder-plugin
```

### 4. PR 标题与正文模板（可直接复制）

- **标题**：`feat(plugin): add flight-recorder plugin for non-intrusive run tracing, delivery/SQLite checks, and counterfactual auditing`
- **正文**：
```markdown
## Summary
新增面向 openJiuwen Agent 开发者的无侵入可观测与验真插件 **`flight-recorder`**：
- **2 Rails**：`FlightRecorderRail`（全生命周期无侵入轨迹与工作区差分录制，支持 `FLIGHT_RECORDER=0` 一键熔断）与 `FlightEvolutionGateRail`（自演进 Skill 变更门禁）。
- **3 Tools**：`RecorderDiffRunsTool`（首次行为分叉与文件差分）、`RecorderCheckDeliveryTool`（`.pptx/.xlsx/.docx/.zip` 容器嵌套附件/批注/隐藏表查漏）、`RecorderSqliteReadbackTool`（SQLite 只读回读与状态差分）。
- **3 Skills**：`flight-recorder`（录制使用指南）、`mcp-server-audit`（任意 Python MCP Server 静默缺陷反事实审计 SOP）、`patch-verify-and-guard`（补丁双副本对撞与持续回归守护 SOP）。

## Local Validation Checklist
- [x] `python scripts/validate.py --only flight-recorder --require-hot-load` → **L0 / L1 / L2 PASS (0 errors, 0 warnings)**
- [x] `python scripts/catalog.py` & `python scripts/catalog.py --check` → **PASS**
- [x] Security review self-check:
  - Import-time side-effect free (no network, no subprocess, no file write on import)
  - No `Path.cwd()` in rails/tools; workspace paths derived strictly from arguments / session workspace
  - Zero secrets / tokens in repository
```

---

## 三、渠道 2：`openJiuwen/agent-core` 提交 `#3282` 修复 PR 与 `OPENJIUWEN_EXTRA_RAILS` RFC

### 1. 官方规范要点
- 目标分支为 **`develop`**（不是 `main`）。
- 遵循 Conventional Commits（`fix(...)` / `feat(...)`），提交 commit 建议带 `-s`（`git commit -s`），提交 PR 后按仓库机器人提示签署 **CLA / DCO**。

### 2. Issue `#3282` 修复 PR 模板
- 参考本地补丁与验证证据：`docs/upstream/patch_3282/verify_patch_3282.py`（4/4 组对照：修复前 2/4 复现，修复后 4/4 通过）。
- **分支名**：`fix/issue-3282-session-state-isolation`
- **PR 标题**：`fix(core): fix #3282 <按本地 patch_3282 说明填入具体根因>`
- **PR 正文要点**：附 `Closes #3282`、最小复现脚本、修复前后 4/4 对照表，以及既有单测无回归说明。

### 3. `OPENJIUWEN_EXTRA_RAILS` RFC Issue 模板
- 参考本地文档：`docs/upstream/rfc_extra_rails/`。
- **Issue 标题**：`[RFC] Support OPENJIUWEN_EXTRA_RAILS env hook for zero-code external Rail injection`
- **Issue 正文要点**：说明外部诊断/审计/观测工具零改码挂载 `AgentRail` 的生态需求、环境变量白名单与安全开关设计、参考实现与零开销降级验证脚本。

---

## 四、渠道 3：`openJiuwen/agent-store` 提交 `community/agentbisect`

### 1. 官方规范要点（来自 `agent-store/CONTRIBUTING.md` & `AGENT_GUIDELINES.md`）
- 放置路径：`community/agentbisect/`（文件夹名必须与 `metadata.json` 中的 `id` 完全一致）。
- 根目录必须包含 **`metadata.json`**（`schema_version: "1.0.0"`）与 **`README.md`**（含安装、配置、使用示例、`.env.example` 说明），严禁任何真实 API Key。
- PR 标题格式：`Add agentbisect agent`

### 2. 可直接使用的 `metadata.json` 模板

```json
{
  "schema_version": "1.0.0",
  "id": "agentbisect",
  "version": "0.8.0",
  "updated_at": "2026-12-21T17:00:00Z",
  "description": "Zero-code counterfactual debugging, patch verification, and continuous regression guard agent for Python and openJiuwen Agents/MCP servers.",
  "author": {
    "name": "<你的姓名或团队名>",
    "email": "<你的联系邮箱>",
    "github": "https://github.com/<你的用户名>"
  },
  "licence": "Apache 2.0",
  "tags": ["debugging", "mcp", "verification", "counterfactual", "regression"],
  "category": "code"
}
```

### 3. 一键提交流程

```powershell
git clone https://gitcode.com/<你的用户名>/agent-store.git
cd agent-store
git checkout -b feature/agentbisect
# 在 community/agentbisect/ 放入 metadata.json、README.md 与精简源码/示例
git add community/agentbisect/
git commit -m "Add agentbisect agent"
git push -u origin feature/agentbisect
# 在 GitCode / GitHub 发起 PR，标题：Add agentbisect agent
```

---

## 五、渠道 4：`openJiuwen/skillhub`（Agentic Hub）与独立 MCP 分发

`openJiuwen/skillhub` 支持 6 类资产：**`Skill`、`SwarmSkill`、`plugin`、`connector`（MCP）、`expert`、`expert group`**。我们以下资产均已就绪，可直接打包登记：
1. **Connector（MCP）**：`hub/agentbisect/`（`manifest.json` + `mcp.json` + `README.md` + `icon.png`，9 工具完整闭环，版本 `0.8.0`）。
2. **SwarmSkill**：`src/agentbisect/skills/counterfactual-bug-hunt/SKILL.md`（三角色对抗式反事实调查小队，含单 Agent 降级与 30% 撤回判据）。
3. **独立 Skills**：`src/agentbisect/skills/mcp-server-audit/SKILL.md` 与 `src/agentbisect/skills/patch-verify-and-guard/SKILL.md`。
4. **独立 Python SDK / Wheel**：将仓库设为公开后，在 Release 页挂载 `dist/agentbisect-*.whl`，即可邀请其他参赛开发者按 `pip install "agentbisect[mcp]"` 1 分钟接入并回收真实外部试用记录。
