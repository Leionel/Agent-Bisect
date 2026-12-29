# 离线实验 · 缩减失败输入与验证定位分歧

2026 年 12 月 26 日在 Windows 和 Python 3.12.9 上运行。[汇总数据](evidence/day59/results.json) · [复跑脚本](../scripts/eval_day59_minimizer_and_autonomy.py) · [独立复验](evidence/day59/replay_day510.json)

## 最小复现

三个可控合成样本分别按文件、字符、步骤计量。压缩比例的算术平均值为 94.91%。每个结果都能重现原失败，单独去掉任一保留因素后原失败消失。该条件称为 1-minimal，不保证全局最短。

| 场景 | 粒度 / 原始规模 | 最小化规模 | 实测压缩比 | Trials / Cache Hits | `verified_1_minimal` | `reverse_drop_verified` | 独立 ZIP `repro_verify` 退出码 |
|---|---|---|---:|---:|:---:|:---:|:---:|
| **A1 多文件工作区** (`workspace_files`) | 20 个候选文件（18 无关配置/数据/模块 + 2 故障交互文件） | 2 个文件 (`configs/tax_rules.json`, `modules/invoice_calc.py`) | **90.00%** | 28 / 33 | True | True | **0**（ZIP 4,689 B，6 项） |
| **A2 大上下文日志/Prompt** (`text_context`) | 52 段落 / **32,511 字符** / **8,127 近似 tokens** | 2 段落 / **361 字符** / **90 近似 tokens** | **98.89%** 字符与近似 token（段落 **96.15%**） | 35 / 41 | True | True | **0**（ZIP 4,434 B，5 项） |
| **A3 多步执行轨迹** (`step_sequence`) | 72 步有序轨迹（69 无关步 + 3 决定性前置状态步） | 3 步（保留原 1-based 步号 `[9, 37, 65]`） | **95.83%** | 59 / 51 | True | True | **0**（ZIP 4,546 B，5 项） |

三个压缩包分别在干净目录复验。判定条件如下。

| 场景 | ZIP 中复验的判据 | 删减对照 |
|---|---|---|
| A1 | 固定的合成检查脚本读取税率配置并加载发票计算模块，检测到舍入冲突后退出 17。包内共 7 项，含入口及两个候选文件。 | 仅留入口或删除任一个候选均退出 0 |
| A2 | 缓存策略覆盖标记先于库存超时标记出现 | 任删一段，顺序条件即不成立 |
| A3 | 依次启用旧分词器、关闭归一化、分派多字节结算 | 任删一步，动作序列即不完整 |

## 缺失依赖

四个外部目录只测试模块能否导入。三处缺依赖的模块启用替身后从 0/3 变为 3/3，另一个可直接导入的模块无需替身。此处没有验证真实依赖的业务语义。

| 外部仓（`openjiuwen-agent-store/community/*`） | 队列 | 自动选出目标模块（通用逻辑） | Before (`auto_stub_missing=False`) | After (`auto_stub_missing=True`) | 真实 `stubbed_imports` | `repo_clean_after` |
|---|---|---|---|---|---|:---:|
| `finsight-agent`（54 `.py`） | 基线样本 | `src/utils/code_executor_async.py` | `rc=1` · `ModuleNotFoundError: No module named 'dill'` | `rc=0` · `isolated_with_missing_dep_stubs` | `dill`（1 项） | **True** |
| `deepcode`（35 `.py`） | 追加样本 | `utils/llm_utils.py` | `rc=1` · `ModuleNotFoundError: No module named 'mcp_agent'` | `rc=0` · `isolated_with_missing_dep_stubs` | `mcp_agent` 及其 5 个子模块（`AnthropicAugmentedLLM`, `OpenAIAugmentedLLM`, `GoogleAugmentedLLM`） | **True** |
| `deepagent`（64 `.py`） | 追加样本 | `tool/browser/action_memory.py` | `rc=1` · `ModuleNotFoundError: No module named 'langchain_core'` | `rc=0` · `isolated_with_missing_dep_stubs` | `langchain_core`（4 项：`BaseChatModel`, `HumanMessage`, `SystemMessage`）+ `browser_use`（4 项：`MessageManager`） | **True** |
| `tomato-reviewer`（19 `.py`） | 基线样本 | `tomato_review/agent/fixer.py` | `rc=0` · `isolated_clean`（当前环境依赖已满足） | `rc=0` · `isolated_clean` | `[]`（零误打桩） | **True** |

## 定位器给出不同答案时

先按定位器给出的候选顺序干预，并撤销干预检查故障是否回来。如果单一候选不足以解释现象，再用分组删除检查组合因素。下表列出六个合成任务，包含三个单因案例、两个双因案例和一个所有定位器都猜错的案例。

| 场景 | 类别（步数） | 真实根因 | `signal` / `upstream` 候选 | 裁决状态 | 裁决结果 | 反向撤销 | 本方法干预数 vs 无引导全量评估数 |
|---|---|---:|---|---|---:|:---:|---:|
| `B2_01_single_upstream_ledger_poison` | 单因分歧（6） | `[2]` | `5` / `2` | `resolved_by_intervention` | `[2]` (`fetcher`) | True | **3** vs 18 |
| `B2_02_single_upstream_schema_drift` | 单因分歧（7） | `[2]` | `6` / `2` | `resolved_by_intervention` | `[2]` (`schema_loader`) | True | **3** vs 19 |
| `B2_03_single_upstream_auth_scope_drop` | 单因分歧（8） | `[3]` | `7` / `3` | `resolved_by_intervention` | `[3]` (`policy_compiler`) | True | **3** vs 20 |
| `B2_04_conjunctive_and_cache_and_ttl` | 双因合取 AND（6） | `[2, 5]` | `5` / `2` | `resolved_by_ddmin_fallback` | `[2, 5]` (`cache_reader`, `ttl_guard`) | True | 38 (3+35) vs 35 |
| `B2_05_conjunctive_and_retry_and_dedup` | 双因合取 AND（7） | `[2, 6]` | `6` / `2` | `resolved_by_ddmin_fallback` | `[2, 6]` (`retry_emitter`, `dedup_store`) | True | 41 (3+38) vs 38 |
| `B2_06_all_locators_wrong_hidden_root` | 全猜偏（7） | `[4]` | `7` / `2` | `resolved_by_ddmin_fallback` | `[4]` (`normalizer`) | True | 22 (3+19) vs 19 |

六组最终都找到了预设因素。三个单因案例的平均求值次数由 19 次降至 3 次。其余案例需要回退，不能把这一节省比例用于全部场景。

## 复验

在[完整环境](USAGE.md#运行)的源码根目录运行。外部仓库可用 `--expo-root` 指定，缺少输入时相应实验会跳过。

```powershell
& .\.venv\Scripts\python.exe scripts/eval_day59_minimizer_and_autonomy.py --out "$env:TEMP\agentbisect-replay.json"
& .\.venv\Scripts\python.exe -B -m pytest -q tests/test_v09_d59_benchmarks.py tests/test_day510_minimizer.py
```
