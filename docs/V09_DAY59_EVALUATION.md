# Day 5.9 离线实证评测：失败案例最小化、外部只读仓缺失依赖对照与分歧主动裁决

2026-12-26 · 仓库基线 `c17bcaa` · Windows / CPython 3.12.9 · 纯 Python 标准库（0 新增第三方依赖）· **0 次付费模型调用** · 零网络访问

本报告记录 Day 5.9 全部离线实证结果，**不覆盖且不修改 Day 5 原始评测资产**（[V09_DAY5_EVALUATION.md](./V09_DAY5_EVALUATION.md) 与 [docs/evidence/day5/results.json](./evidence/day5/results.json) 保持原样）。所有数字均来自本次实跑并落盘于 [docs/evidence/day59/results.json](./evidence/day59/results.json)，复现脚本见 [scripts/eval_day59_minimizer_and_autonomy.py](../scripts/eval_day59_minimizer_and_autonomy.py)，回归单测见 [tests/test_v09_d59_benchmarks.py](../tests/test_v09_d59_benchmarks.py)。下文方括号为 Wilson 95% 区间（单位 %），仅描述单项比例。

## 摘要结论

- 实验 A 在 **3 类可控合成场景**中缩减失败样本。20 个候选文件、32,511 字符的上下文和 72 步轨迹分别缩减 **90.00%**、**98.89%** 和 **95.83%**，平均 **94.91%**。三组均在搜索阶段通过逐项删除验证。Day 5.9 原始 ZIP 只校验摘要完整性。下文另列 Day 5.10 的独立复跑结果。
- **实验 B1（外部只读仓缺失依赖导入 Before vs After）**：在 `openjiuwen-agent-store`（提交 `b01d9578`）4 个社区仓的隔离副本上运行通用 `intake.scan_repo()` + `trace_script` 对照（零仓名特化补丁）。对 3 个存在未安装第三方依赖的仓（`finsight-agent`、`deepcode`、`deepagent`），模块导入跨过率由 Before（`auto_stub_missing=False`）的 **0/3 [0.0, 56.2]** 提升至 After（`auto_stub_missing=True`）的 **3/3 [43.9, 100.0]**；对当前环境依赖已满足的 `tomato-reviewer`，保持 `isolated_clean` 且 `stubbed_imports = []`（**1/1** 零误打桩）。全部 4 个外部仓执行后 `git status --porcelain` 均为空。
- **实验 B2（多定位器分歧主动裁决消融，6 组多步流水线）**：`resolve_disagreement_by_intervention` 精准裁决率 **6/6 [61.0, 100.0]**、反向撤销验证通过率 **6/6 [61.0, 100.0]**、`who_when_ddmin` 回退恢复率 **3/3 [43.9, 100.0]**；对比纯静态 `signal` 单定位器（0/6）与 `upstream` 单定位器（3/6）无单因误判，且在 3 组单因分歧场景中仅需 **3.0 次干预**（对比无引导全量 `attribute_who_and_when` 平均 19.0 次，评估次数减少 **84.21%**）。

---

## 实验 A · 失败案例最小化的 3 类可控合成场景实测（另见 B1 的 4 个真实外部仓）

原始实验用 ddmin 缩减可控输入，在搜索进程中复验触发条件并逐一反向删除。下表末列保留 Day 5.9 的历史记录。当时 `repro_verify.py` 只校验制品哈希和回执，A1 的 ZIP 还缺少固定入口 `runner.py`。该列退出 0 只能证明完整性检查成功。

| 场景 | 粒度 / 原始规模 | 最小化规模 | 实测压缩比 | Trials / Cache Hits | `verified_1_minimal` | `reverse_drop_verified` | 独立 ZIP `repro_verify` 退出码 |
|---|---|---|---:|---:|:---:|:---:|:---:|
| **A1 多文件工作区** (`workspace_files`) | 20 个候选文件（18 无关配置/数据/模块 + 2 故障交互文件） | 2 个文件 (`configs/tax_rules.json`, `modules/invoice_calc.py`) | **90.00%** | 28 / 33 | True | True | **0**（ZIP 4,689 B，6 项） |
| **A2 大上下文日志/Prompt** (`text_context`) | 52 段落 / **32,511 字符** / **8,127 近似 tokens** | 2 段落 / **361 字符** / **90 近似 tokens** | **98.89%** 字符与近似 token（段落 **96.15%**） | 35 / 41 | True | True | **0**（ZIP 4,434 B，5 项） |
| **A3 多步执行轨迹** (`step_sequence`) | 72 步有序轨迹（69 无关步 + 3 决定性前置状态步） | 3 步（保留原 1-based 步号 `[9, 37, 65]`） | **95.83%** | 59 / 51 | True | True | **0**（ZIP 4,546 B，5 项） |

说明：
- A1 实测前后对源工作区全部文件做 SHA-256 树快照校验，`writes_original_repo = False` 且 `original_repo_unchanged = True`。
- A2 近似 token 采用 `minimizer.py` 内置 `chars_div_4_approx`（纯标准库，无外部 tokenizer 依赖）；保留段落索引精确为 `[10, 38]`，且保持原始先后顺序约束。
- 三个复现包的 `provenance_receipt.json` 均通过 `verify_provenance_receipt` 校验，且 `repro_verify.py` 零 `agentbisect` 导入。

### Day 5.10 独立复验

[新增的复跑记录](./evidence/day59/replay_day510.json) 单独保存了三组验证结果。每组均将 ZIP 解压到新目录，执行 `python -I -B repro_verify.py`。三组全部复现所声明的判据，空白对照通过 3/3，逐项反删对照通过 7/7。原始 Day 5.9 数据未被覆盖。

| 场景 | ZIP 中复验的判据 | 删减对照 |
|---|---|---|
| A1 | 固定的合成检查脚本读取税率配置并加载发票计算模块，检测到舍入冲突后退出 17。包内共 7 项，含入口及两个候选文件。 | 仅留入口或删除任一个候选均退出 0 |
| A2 | 缓存策略覆盖标记先于库存超时标记出现 | 任删一段，顺序条件即不成立 |
| A3 | 依次启用旧分词器、关闭归一化、分派多字节结算 | 任删一步，动作序列即不完整 |

A2、A3 只复验声明的文本或动作顺序。工作台的调查单模式只读事件类型、角色与证据引用，按指定片段缩减。两者均不重跑模型。SDK 传入普通 Python 回调且没有另行指定可移植判据时，默认验证器会显示 `scope=integrity_only` 和 `reproduced=null`。

在工作台选择「因果调试 → 最小复现缩减 → 追踪文件」，可从本地或同步目录勾选已追踪的 UTF-8 文件。入口与固定输入始终保留，比例只统计候选文件。以下命令与该模式使用同一个受限 Python 入口。设 `sample/runner.py`、`sample/stale.txt`、`sample/noise.txt` 已存在，入口示例如下。

```python
from pathlib import Path
raise SystemExit(7 if Path("stale.txt").is_file() else 0)
```

```powershell
.venv\Scripts\python.exe -B -m agentbisect minimize --kind workspace_files --input ./sample --entry runner.py --candidate stale.txt --candidate noise.txt --expected-exit 7 --out-dir ./minimal-output
```

可重复传入 `--keep-file`。具名断言使用 `--expected-exit 1 --assertion "wrong amount"`，消息须完全匹配。入口仅支持相对路径只读检查、JSON、条件和退出，异常崩溃、超时或非预期退出码都会中止。A1 使用评测脚本内置的受信任入口，通过 SDK 显式指定，网页和命令行均不接受该扩展权限。下载后应先审阅脚本再运行，哈希回执不验证发送方身份。

---

## 实验 B1 · 诚实 Before vs After：外部只读仓缺失依赖导入对照

本实验针对 `openjiuwen-agent-store`（固定提交 `b01d9578`）中的 2 个 Day 5 参评社区仓（`tomato-reviewer`、`finsight-agent`）及 2 个未参与 Day 5 实跑的新外部社区仓（`deepcode`、`deepagent`），全部在只读隔离副本中离线执行（`offline=True`，`attach_rail=False`）。

目标模块完全由通用静态逻辑（`intake.scan_repo()` + AST 顶层导入检查）自动选出：排除同仓本地模块与 `DEFAULT_DENY_MODULES` 受保护核心框架，优先选择无 `__main__` 阻塞入口且存在未安装外部第三方依赖的模块，**不包含任何按仓库名编写的特化补丁**。

| 外部仓（`openjiuwen-agent-store/community/*`） | 队列 | 自动选出目标模块（通用逻辑） | Before (`auto_stub_missing=False`) | After (`auto_stub_missing=True`) | 真实 `stubbed_imports` | `repo_clean_after` |
|---|---|---|---|---|---|:---:|
| `finsight-agent`（54 `.py`） | Day 5 参评仓 | `src/utils/code_executor_async.py` | `rc=1` · `ModuleNotFoundError: No module named 'dill'` | `rc=0` · `isolated_with_missing_dep_stubs` | `dill`（1 项） | **True** |
| `deepcode`（35 `.py`） | 未参与 Day 5 新仓 | `utils/llm_utils.py` | `rc=1` · `ModuleNotFoundError: No module named 'mcp_agent'` | `rc=0` · `isolated_with_missing_dep_stubs` | `mcp_agent` 及其 5 个子模块（`AnthropicAugmentedLLM`, `OpenAIAugmentedLLM`, `GoogleAugmentedLLM`） | **True** |
| `deepagent`（64 `.py`） | 未参与 Day 5 新仓 | `tool/browser/action_memory.py` | `rc=1` · `ModuleNotFoundError: No module named 'langchain_core'` | `rc=0` · `isolated_with_missing_dep_stubs` | `langchain_core`（4 项：`BaseChatModel`, `HumanMessage`, `SystemMessage`）+ `browser_use`（4 项：`MessageManager`） | **True** |
| `tomato-reviewer`（19 `.py`） | Day 5 参评仓 | `tomato_review/agent/fixer.py` | `rc=0` · `isolated_clean`（当前环境依赖已满足） | `rc=0` · `isolated_clean` | `[]`（零误打桩） | **True** |

**分母分离汇总与诚实边界声明**：
- **缺失外部第三方依赖的 3 个仓**：Before 导入通过 **0/3 [0.0, 56.2]** → After 导入跨过 **3/3 [43.9, 100.0]**，执行环境均显式标记为 `isolated_with_missing_dep_stubs` 并记录完整打桩清单。
- **当前环境依赖已满足的 1 个仓（`tomato-reviewer`）**：该仓声明的 `rich`、`filelock`、`openjiuwen`、`tqdm` 在当前 `.venv` 中均已安装（`scan_repo` 报告的 4 个模块名为同仓 `tomato_review/pep_kb/` 下的相对导入内部模块；Day 5 报告中 Tomato 的 3 次试跑失败源于模型手写模拟 `openjiuwen` 时漏写 `llm_logger`，而非 `.venv` 缺失第三方包）。实测 `auto_stub_missing=True` 对其保持 `isolated_clean` 且 `stubbed_imports = []`（**1/1** 零误触发）。
- **防掩盖边界**：`auto_stub` 刻意将 `openjiuwen`、`pydantic`、`mcp`、`agentbisect` 等列入 `DEFAULT_DENY_MODULES`，不为其自动打桩，以避免掩盖核心框架版本不兼容（例如部分旧社区模块导入已迁移的 `openjiuwen.core.utils` 时会如实抛出 `ModuleNotFoundError`）。
- **只读洁净与边界**：本实验**仅证明离线隔离副本下的模块导入层缺失依赖跨过，不冒充付费模型全自主探索或端到端业务缺陷发现**。全部 4 个外部仓在运行前后均通过 `git status --porcelain` 核验为空。

---

## 实验 B2 · 多定位器分歧主动裁决消融

构造 6 组 6–8 步可执行流水线（3 组单因“上游引入 vs 下游报错”分歧 + 2 组双因合取 AND + 1 组定位器全猜偏），先由 `analyze_locator_disagreement` 识别定位器分歧并生成上游优先候选集，再运行 `resolve_disagreement_by_intervention`，并与纯静态单定位器（`signal`、`upstream`）及无引导全量 `attribute_who_and_when`（`who_when_ddmin`）对比。

| 场景 | 类别（步数） | 真实根因 | `signal` / `upstream` 候选 | 裁决状态 | 裁决结果 | 反向撤销 | 本方法干预数 vs 无引导全量评估数 |
|---|---|---:|---|---|---:|:---:|---:|
| `B2_01_single_upstream_ledger_poison` | 单因分歧（6） | `[2]` | `5` / `2` | `resolved_by_intervention` | `[2]` (`fetcher`) | True | **3** vs 18 |
| `B2_02_single_upstream_schema_drift` | 单因分歧（7） | `[2]` | `6` / `2` | `resolved_by_intervention` | `[2]` (`schema_loader`) | True | **3** vs 19 |
| `B2_03_single_upstream_auth_scope_drop` | 单因分歧（8） | `[3]` | `7` / `3` | `resolved_by_intervention` | `[3]` (`policy_compiler`) | True | **3** vs 20 |
| `B2_04_conjunctive_and_cache_and_ttl` | 双因合取 AND（6） | `[2, 5]` | `5` / `2` | `resolved_by_ddmin_fallback` | `[2, 5]` (`cache_reader`, `ttl_guard`) | True | 38 (3+35) vs 35 |
| `B2_05_conjunctive_and_retry_and_dedup` | 双因合取 AND（7） | `[2, 6]` | `6` / `2` | `resolved_by_ddmin_fallback` | `[2, 6]` (`retry_emitter`, `dedup_store`) | True | 41 (3+38) vs 38 |
| `B2_06_all_locators_wrong_hidden_root` | 全猜偏（7） | `[4]` | `7` / `2` | `resolved_by_ddmin_fallback` | `[4]` (`normalizer`) | True | 22 (3+19) vs 19 |

**量化汇总**：

| 指标 | 静态 `signal` 单定位器 | 静态 `upstream` 单定位器 | 无引导全量 `who_when_ddmin` | `resolve_disagreement_by_intervention` |
|---|---:|---:|---:|---:|
| 精准裁决率（全部 6 组） | 0/6 [0.0, 39.0] | 3/6 [18.8, 81.2] | 6/6 [61.0, 100.0] | **6/6 [61.0, 100.0]** |
| 反向撤销通过率 | 不适用 | 不适用 | 6/6 [61.0, 100.0] | **6/6 [61.0, 100.0]** |
| `who_when_ddmin` 回退恢复率（3 组非单因/全猜偏） | 不适用 | 不适用 | 不适用 | **3/3 [43.9, 100.0]** |
| 平均评估次数（3 组单因分歧） | — | — | 19.00 | **3.00（节省 84.21%）** |
| 平均评估次数（全部 6 组） | — | — | 24.83 | **18.33（节省 26.18%）** |

说明：
- 在 2 组合取 AND 场景中，单独修复上游候选步可使流水线恢复，但反向撤销（仅留该步未修）未能复现故障（`reverse_undo_failed_conjunctive_or_masking`），裁决器立即拒绝单因定罪并无缝回退至 `who_when_ddmin` 找回完整双因；在全猜偏场景中，直接试探 2 个错误候选未恢复（`no_candidate_single_step_recovery`）后自动回退定位隐藏根因第 4 步，仅增加 3 次前置定向试探成本。

---

## 离线一键复跑与核验命令

在 `agentbisect` 仓库根目录执行（零网络、零付费模型调用；未安装本地外部仓时实验 B1 自动标为 `skipped` 而不伪造数据）：

```powershell
# 1. 复跑全部离线实证（若本地存在 ../Agentbisect-expo 将自动探测，也可通过 --expo-root 指定）
.venv\Scripts\python.exe scripts/eval_day59_minimizer_and_autonomy.py --out "$env:TEMP\agentbisect-day59-rerun.json"

# 2. 运行 Day 5.9 实证资产校验与无外部仓依赖的快速离线回归单测
.venv\Scripts\python.exe -B -m pytest -q tests/test_v09_d59_benchmarks.py tests/test_day510_minimizer.py

# 3. 核验仓库 Incident DNA 零命中
.venv\Scripts\python.exe -c "from pathlib import Path; from agentbisect.incident_dna import scan_repo_with_dna; assert scan_repo_with_dna(Path('.'))['matched_count'] == 0; print('DNA_MATCHED_COUNT=0')"
```
