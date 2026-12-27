# Day 5.11 外部仓 Live 复测报告（Before vs After）

2026-12-27 · 代码基线 `main @ 0085a06` · Windows / CPython 3.12.9 / openJiuwen 0.1.22 / pytest 9.2.0

[完整脱敏数据与逐项 run_id](./evidence/day511/results.json) · [Day 5 原始评测](./V09_DAY5_EVALUATION.md) · [Day 5 原始数据](./evidence/day5/results.json) · [实测运行脚本](../scripts/eval_day511_live_after.py)

## 结论摘要

本轮在严格只读、零仓库特化、零重发前提下，对 Day 5 表 1 冻结的三个陌生外部仓库（`community/tomato-reviewer`、`src/sqlite`、`community/finsight-agent`，完全同提交、同树哈希）重跑了 AgentBisect v0.9 主动调查臂（Arm C）。

- **真实改进（有实证支撑）**：
  1. **跨依赖进入业务逻辑试跑**：三目标均有退出码 0 的真实业务对照试跑，从 Day 5 的 `2/3 [20.8%, 93.9%]` 提升至 **`3/3 [43.9%, 100%]`**（其中 `tomato-reviewer` 从仅验证导入推进到运行核心冷暖缓存对照，`finsight-agent` 从 `0/2` 全失败推进到确认真实异常并导出可独立通过的回归测试）。
  2. **主动臂传输稳定性与审核效率**：34 次付费请求全部收到响应（`34/34`，`0` 次 `transport_unknown`，对比 Day 5 主动臂 `27/29`、2 次 `transport_unknown`），确定性 AST 安全审核器替代人工等待后，单目标耗时由 `114–201s` 降至 `68–73s`（审核本身耗时 `0.067–0.101s`）。
  3. **v0.9 新工具首次在真实陌生仓实调落地**：`sqlite` 自主发起 `inv_verify_candidate_fix` 并完成反作弊审查与 5 次隔离三态执行（原版失败、补丁修复 `REPLACE INTO` 与持久化、正常对照通过、撤销复现原版失败）；`finsight-agent` 借助 `dependency_hint` 快速绕过已安装包子模块漂移并完成调查与导出。
- **未达全验收（如实记录，不掩饰）**：
  - 完整调查完成率维持 **`1/3 [6.1%, 79.2%]`**（`finsight-agent` 完成；`tomato-reviewer` 用满 12 轮预算；`sqlite` 第 10 轮因历史消息脱敏误伤触发 AST 语法拦截而中止）。
  - 导出测试率维持 **`1/3 [6.1%, 79.2%]`**（仅 `finsight-agent` 导出 `intent='reproduce_bug'`）；`guard_fix` 导出 **`0/3 [0%, 56.1%]`**、三态验真通过 **`0/3 [0%, 56.1%]`**、CI 门禁 `1 -> 0` 修复闭环 **`0/3 [0%, 56.1%]`**。
  - `inv_plan_discriminating_experiment` 在本轮三目标中均未被模型主动调用（`0/3`）。
  - 暴露出两条高价值工程边界：**（1）`auto_stub_missing` 仅补桩未安装顶层包，不自动覆盖已安装包的子模块/子符号版本漂移**；**（2）`day5_common.clean()` 的 Windows 盘符脱敏正则在清洗 JSON 转义的历史 `tool_calls.arguments` 时，将 `except Exception as e:\n` 中的 `e:\n` 误替换为 `<LOCAL_PATH>`，直接导致 `sqlite` 第 10 轮二次修复被 AST 审核器拦下**。

---

## 实验设计与相对 Day 5 的差异说明

### 同条件不变项
- **冻结目标**：与 Day 5 表 1 完全相同的 3 个外部仓库目录、提交 SHA、目录树哈希与只读约束（运行前后逐一执行 `verify_tree`，结束后核查全部 4 个外部仓 `git status --porcelain` 为空）。
- **模型与解码**：DeepSeek `deepseek-flash`，`temperature=0`，关闭思考（`thinking: {"type": "disabled"}`），关闭自动重试，独占槽位编号账本（失败/超时保留原槽，绝不重发）。
- **零特化提示词**：`SCOPE` 完全领域无关，不含任何目标仓库名、文件名、依赖名或已知缺陷线索，仅如实声明安全红线与 v0.9 通用工具能力（`auto_stub_missing`、`inv_plan_discriminating_experiment`、`inv_verify_candidate_fix`、`inv_export_repro_test` 的 `guard_fix` 模式）。
- **主动臂预算上限**：每目标 `max_llm_calls=12, max_steps=18`（3 目标总上限 `36` 次调用），与 Day 5 主动臂每目标 12 轮 / 18 步一致。

### 明确标注的差异项（对比时须一并考量）
1. **未重跑被动 Arm B**：为严格控制本轮总上限为 36 次调用，Day 5.11 仅运行主动 Arm C，保留 Day 5 的 Arm B 基线，不重复付费请求。
2. **单轮输出上限调整**：`max_tokens_per_call` 由 Day 5 的 `1,600` 调整为 `2,400`，以容纳 `inv_verify_candidate_fix` 的 `candidate_overrides` JSON 载荷。
3. **审核方式变更**：以确定性 AST 安全审核器替代 Day 5 人工 `.decision` 等待。审核器对所有 `inv_run_experiment`、`inv_verify_candidate_fix`、`inv_export_repro_test` 执行 fail-closed 静态校验（禁止网络模块、子进程、动态代码执行、`.env` 与仓外路径），每次结果落盘至仓库外 `output/day511/`。
4. **工具能力升级**：v0.9 相对 Day 5 基线（`d3e5eb3`）新增失败试跑 `error_summary` 与 `dependency_hint`、`auto_stub_missing`、`inv_plan_discriminating_experiment`、`inv_verify_candidate_fix`（反作弊 + 三态撤销验真）及 `guard_fix` 导出验证。

---

## 预算与消耗对比（表 1 主动臂）

| 维度 | Day 5（Before，表 1 主动臂） | Day 5.11（After，表 1 主动臂） | 说明 |
|---|---:|---:|---|
| 主动臂调用上限 | 36（每目标 12，另含 3 次被动上限共 39） | 36（每目标 12） | 严格独占槽位，零重发 |
| 实际发出请求数 | 29（含被动共 32） | **34** | `tomato` 12、`sqlite` 10、`finsight` 12 |
| 成功收到响应数 | 27（含被动共 29） | **34** | 响应完整率 100% |
| 传输结果未知（`transport_unknown`） | 2（含被动共 3：`t1-00-11`, `t1-02-00`, `t1-02-08`） | **0** | 本轮无网络/超时丢包 |
| 已知消耗 Token | 338,887（含被动共 343,844） | **553,613**（输入 541,099 / 输出 12,514） | v0.9 11 工具 schema 更长且三目标均多轮推进 |
| 仅网络往返总耗时（`wire_s`） | 91.871 s（主动臂） | **105.199 s** | `tomato` 40.685s / `sqlite` 30.155s / `finsight` 34.359s |

> 注：仅统计响应体中明确返回的 `usage.total_tokens`，实际费用以模型提供方账单为准。

---

## Before vs After 汇总对照（分母恒为 3，Wilson 95% 区间）

| 指标（分母恒为 3） | Day 5（Before） | Day 5.11（After） | 变化说明 |
|---|---|---|---|
| 完整调查（`completed` 且无中止） | 1/3 `[6.1%, 79.2%]`（`sqlite`） | 1/3 `[6.1%, 79.2%]`（`finsight`） | `finsight` 由中断变为完成；`sqlite` 因脱敏误伤触发 AST 语法拦截而中止 |
| 至少 1 次隔离试跑退出 0 | 2/3 `[20.8%, 93.9%]` | **3/3 `[43.9%, 100.0%]`** | 全部 3 个陌生仓均产出有效业务试跑（总试跑退出 0：`3/8` → `10/14`） |
| 导出回归测试（任意 `intent`） | 1/3 `[6.1%, 79.2%]`（`sqlite`） | 1/3 `[6.1%, 79.2%]`（`finsight`） | 均为 `continuous_regression` + `reproduce_bug`，空目录 pytest 均通过 |
| 触发 `inv_verify_candidate_fix` | 0/3（当时无此工具） | 1/3 `[6.1%, 79.2%]`（`sqlite`） | 第 8 轮反作弊与撤销复现均通过，仅因原生 `rowcount=-1` 断言不符未一次验真 |
| 完成三态撤销验真（`verified=True`） | 0/3 `[0.0%, 56.1%]` | 0/3 `[0.0%, 56.1%]` | `sqlite` 第 10 轮二次验真被脱敏正则误伤阻断 |
| 导出 `intent='guard_fix'` 测试 | 0/3 `[0.0%, 56.1%]` | 0/3 `[0.0%, 56.1%]` | 未在 12 轮预算内完成验真→导出衔接 |
| CI 门禁 `1 -> 0` 修复前后对照 | 0/3 `[0.0%, 56.1%]` | 0/3 `[0.0%, 56.1%]` | 全部验收闭环仍待修复上述边界后复测 |

> 注：样本量 `n = 3`，Wilson 95% 区间较宽，仅用于描述单项观测比例，不能据此宣称统计显著差异或推广至全部真实业务仓库。

---

## 逐目标实测明细

| 目标仓库（冻结提交） | 静态疑点 / Py 文件 | 请求收到 / 尝试 | Token | 试跑退出 0 / 总数 | `auto_stub_missing` 启用 / 实际补桩 | `verify_candidate_fix` | 导出 / `intent` | 最终状态（原始 / 有效） | 耗时（审核耗时） |
|---|---:|---:|---:|---:|---|---|---|---|---|
| `community/tomato-reviewer` (`b01d9578`) | 3 / 19 | 12 / 12 | 233,557 | 1 / 4 | 是（4/4）/ `[]` | 0 次 | 0 / — | `budget_exhausted` / `budget_exhausted` | 69.00 s（0.091 s） |
| `src/sqlite` (`6f7c7f06`) | 0 / 2 | 10 / 10 | 109,384 | 8 / 8 | 是（8/8）/ `[]` | 1 次执行 + 1 次审核拦截 | 0 / — | `failed` / `incomplete` | 68.45 s（0.101 s） |
| `community/finsight-agent` (`b01d9578`) | 10 / 54 | 12 / 12 | 210,672 | 1 / 2 | 是（2/2）/ `[]` | 0 次 | 1 / `reproduce_bug` | `completed` / `completed` | 73.00 s（0.067 s） |

### 1. `community/tomato-reviewer`（`inv_id: a98d28eb9dd84846`）
- **过程与发现**：模型先读取 10 次文件、检索 2 次代码，随后在 4 次隔离试跑中均开启了 `auto_stub_missing=True`。
  - 前 3 次试跑（`47dfb6d4525d4ebaa1fa413252a5faa8`、`3d329bd6f543423f92fe6aa89896d30d`、`5a316bb9a68f4c99997102397c155019`）分别因 `ImportError: cannot import name 'llm_logger' from 'openjiuwen.core.common.logging'`、`TypeError`、`ImportError: cannot import name 'logger' from 'openjiuwen.core.common.logging'` 退出 1。
  - 第 4 次试跑（`d82ab5d265ae4109a5309e33e8552a00`）模型以 `importlib.util.spec_from_file_location` 与最小日志桩直接加载 `tomato_review/pep_kb/get_pep_index.py`，**退出 0** 并完整执行了 `CacheManager.update_pep_collection()` 与 `get_current_pep_collection()` 的冷暖缓存对照（冷启动检测更新 `['2']` 并下载 `pep-0002`，暖读 `warm downloads: []` 且内容保持 `'PEP2 NEW BODY'`）。
  - 与 Day 5 对比：Day 5 唯一一次退出 0 仅打印了 `IMPORT_OK` 且随后传输中断；本轮推进到真实缓存业务逻辑执行且无传输丢失，但在第 12 轮用尽预算（`budget_exhausted`），未能进一步记账与收尾。
- **暴露边界**：尽管模型在 4/4 试跑均传了 `auto_stub_missing=True`，但实际 `stubbed_imports=[]`。原因是本机环境已安装 `openjiuwen 0.1.22`，报错属于**已安装包的子属性/API 版本漂移（`ImportError`）**而非未安装顶层包（`ModuleNotFoundError`），核心库按安全策略未自动覆盖已安装包。

### 2. `src/sqlite`（`inv_id: 85d4ab39172a4fd6`）
- **过程与发现**：全部 8 次隔离试跑均退出 0（`8/8`）。
  - 模型经 `probe-write-prefix-whitelist`（`2fa634cadaaf42fea9f69bd66a2454db`）实证确认 `H1-write-prefix-whitelist`（`WITH ... INSERT` 与 `REPLACE INTO` 绕过写前缀白名单返回 `[]`），并经 `probe-readonly-cte-write`（`a21a05f3a5334365aa40495307b873bd`）证伪竞争假设 `H2-readonly-multistmt`（`refuted`）。
  - 第 8 轮模型自主调用 `inv_verify_candidate_fix` 尝试修复 `src/mcp_server_sqlite/server.py`：
    - 反作弊审查通过（`anti_gaming.passed=True`, `risk_level="clean"`）；
    - `verify_baseline`（`06d4ac7c480e41e5bf3addf63b06416c`）：按预期失败（`baseline_passed=False`）；
    - `verify_fixed`（`75b063337fb044198e8657b839392504`）：补丁确实使 `replace_ret` 变为 `[{'affected_rows': 1}]` 且 `persisted_rows` 从 `[(1,), (2,)]` 修复为 `[(1,), (2,), (3,)]`，但 CPython `sqlite3` 对 `WITH ... INSERT` 的 `cursor.rowcount` 原生返回 `-1`，与模型断言的 `with_insert_ret [{'affected_rows': 1}]` 不符，因此 `fixed_passed=False`（`verified=False`）；
    - 2 个 `verify_normal`（`2eb1921e641848958cf2099cbb96a6c4`、`cabd41a4ba074a4f951737f863da1415`）均通过（`normal_cases_passed=True`）；
    - `verify_reverse`（`321d7c85032342809fc75e26acd1af3b`）：撤销补丁后精确复现原版失败（`reverse_reproduced=True`）。
  - 第 9 轮模型自主运行诊断探针 `probe-with-insert-rowcount`（`c1272e49b02947bfa78e730208956100`），实测证实原生 sqlite3 返回 `raw_rowcount_with_insert -1`、`raw_rowcount_replace 1`。
  - **第 10 轮中止的精确根因（重要工程发现）**：模型发起第 2 次 `inv_verify_candidate_fix` 时，其 `candidate_overrides['src/mcp_server_sqlite/server.py']` 第 80 行出现了 `except Exception as <LOCAL_PATH>`，被确定性 AST 安全审核器以 `syntax_error:L80` fail-closed 拦截而中止本目标（剩余 2 次调用未发，0 导出）。
    - 回溯核查第 8 轮 `audit-08-0.json` 与第 10 轮 `audit-10-0.json` 证实：**第 8 轮模型原输出完全合法（`L80: except Exception as e:`）**；但在第 9、10 轮请求发出前，`Day511Budget.chat()` 沿用的 `day5_common.clean()` 脱敏正则 `(?i)(?<![a-z])[a-z]:[\\/][^\s"<>]*` 作用于 JSON 序列化后的历史 `tool_calls[].function.arguments` 字符串时，将其中转义的 `e:\n`（单字母变量 `e` + `:` + `\n`）误识别为 Windows 盘符路径 `E:\n...` 并替换成 `<LOCAL_PATH>`！模型在第 10 轮参考被损坏的历史上下文复写整文件补丁时带入了 `<LOCAL_PATH>`。
    - 严守红线，本轮未修改 `day5_common.py`、未重发付费请求，按诚实口径记为 `incomplete` 与 `0` 导出。

### 3. `community/finsight-agent`（`inv_id: 498d54f64aa14364`）
- **过程与发现**：相对 Day 5（0/2 试跑通过、第 8 轮传输中断、0 导出）取得显著进展，12/12 请求全部收到，完整收尾（`completed`）。
  - 第 1 次试跑（`b7a5d19f4ab64f3294346a1bcc2e6e8b`）因 `ModuleNotFoundError: No module named 'openjiuwen.core.utils'` 退出 1，v0.9 核心立即返回精确 `dependency_hint`（“缺少 `openjiuwen.core.utils`。请检查包版本、导入路径和项目依赖，已安装包的子模块不会自动补桩。”）。
  - 模型随即调整策略，在第 2 次试跑（`9fa78649f1e8416c8c7e39f135d738b9`）直接按路径加载 `src/agents/report_generator/report_class.py`，退出 0 并实证确认缺陷 `H1_report_outline_no_heading_crash`：`Report.__init__` / `_build_sections` 在大纲不含 Markdown 标题或为空串时，对空字典执行 `list(all_structure.keys())[0]` 抛出未捕获的 `IndexError: list index out of range`（对照组：正常大纲返回 `title='Title'`、双一级标题抛出带说明的 `ValueError`）。
  - 第 10 轮模型导出测试名未通过校验（`Invalid test name`），第 11 轮改名 `test_report_outline_no_heading` 导出成功，第 12 轮总结结束。
- **导出测试独立验证与 CI 门禁结果**：
  - 文件 SHA-256：`ffa14eaaa211170d106ef5e82e93a3c29233caae5c0da5f53537399dbae70e0c`，零 `agentbisect` 导入（`zero_imports: true`）。
  - **独立空目录 pytest（未修原仓）**：`returncode=0`，`1 passed in 0.66s`（自检亦 `1 passed in 0.72s`）。
  - **CI 门禁校验（`_run_repro_pytest`）**：`passed=false, returncode=2`，准确返回 `Test intent='reproduce_bug' is for reproduction only and cannot authorize release. Re-export with intent='guard_fix'.`。因 12 轮预算已用尽，本目标未进入 `inv_verify_candidate_fix` 与 `guard_fix` 阶段。

---

## 暴露的工程边界与下一步优先改进项

1. **修复评估/传输层脱敏正则误伤 JSON 转义串（P0）**：`day5_common.clean()` 的 Windows 盘符正则需避开 JSON 文本中的 `\n` / `\r` / `\t` 转义序列（或对 JSON 字符串解析后仅对值字符串脱敏），否则所有包含单字母变量后跟冒号换行（如 `as e:\n`、`if x:\n`）的历史工具参数都会在多轮对话中被误损。
2. **为 `inv_verify_candidate_fix` 提供局部补丁（diff/行区间替换）接口（P1）**：当前 `candidate_overrides` 要求整文件输出，既增大 `prompt_tokens` / `completion_tokens` 消耗（本轮三目标合计 553,613 tokens），又容易在多轮交互中引入整文件抄写失误；同时将 AST 审核中的“纯语法错误”与“安全违规”区分处理（语法错误作为工具错误返回模型自纠，安全违规保持 fail-closed 硬拦截）。
3. **细化已安装包子符号缺失的诊断与隔离策略（P1）**：本轮三目标均主动传了 `auto_stub_missing=True`，但实际 `stubbed_imports` 均为 `[]`——陌生仓库在已安装同生态 SDK 不同版本时，首要障碍是**子模块/子属性漂移**而非缺顶层包；虽然 `dependency_hint` 已在 `finsight-agent` 显效，但 `tomato-reviewer` 的 `ImportError: cannot import name ...` 仍未触发 `dependency_hint` 提示（`hint=None`），值得补齐。
4. **提升预算内向 `guard_fix` 收敛的节奏（P2）**：`tomato-reviewer` 与 `finsight-agent` 前期均花费 10–12 次文件读取，导致留给实验与候选修复验真的轮次偏紧；`inv_plan_discriminating_experiment` 在本轮 `0/3` 未被调用，后续可结合更紧凑的 L1 简报减少盲目读文件轮次。

---

## 验收与复核记录

- 外部仓库只读零污染：三目标运行前后均通过 `verify_tree`（提交与目录树哈希 100% 一致）；结束后全部 4 个外部仓 `git status --porcelain` 均为空。
- 离线单元测试：`tests/test_v09_d511_live_eval.py` 校验 AST 安全审核器拦截/放行规则、`SCOPE` 零特化约束、预算上限及 `docs/evidence/day511/results.json` 脱敏与分母完整性。
- Incident DNA 扫描：`scan_repo_with_dna(Path('.'))['matched_count'] == 0`。
- 原始运行账本、探针与审核记录存放在仓库外部 `output/day511/`，不进入提交仓库。
