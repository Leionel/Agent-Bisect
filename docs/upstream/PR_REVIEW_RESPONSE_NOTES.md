# 上游开源 PR / RFC 审稿核实记录与回应材料（Day 5.9 只读审计）

> **诚实状态声明（Honest Disclosure）**
> - 本文档基于 Day 5 留档的 GitHub API 快照（`output/day5/`、`evidence/day5/upstream.json`）及对本机 4 个上游只读副本（`../external-projects\*`）的核查整理而成。
> - 截至核查时点：**`openJiuwen-ai/agent-core` PR #4210、RFC #4211 与 `openJiuwen-ai/agent-plugin` PR #26 均为 `open`（`merged: false`）**；本文档**不声称任何 PR 已合并，也未自动向 GitHub 发帖**。
> - 严守只读审计红线：本轮核查**未修改**任何上游本地仓库文件与主仓业务源码，4 个上游本地仓 `git status --porcelain` 复核全空（见文末第 5 节）。

---

## 1. 上游 PR / RFC 状态与基线 Commit 总览

| 开源事项 | 上游仓库 | 状态 | 本地分支 & `HEAD` SHA | 目标基线（`base`） | 关键本地参考文档 |
| --- | --- | --- | --- | --- | --- |
| [PR #4210](https://github.com/openJiuwen-ai/agent-core/pull/4210)（修复 [#3282](https://github.com/openJiuwen-ai/agent-core/issues/3282)） | `openJiuwen-ai/agent-core` | **`open`**（未合并） | `fix/vcs-diff-context-delete` @ `7977c53c592b2ac24cb6e64479b80c851bb43cb5` | `develop` @ `66d288902fbe1ab8efa252830ea83a732feedf1f` | `docs/upstream/patch_3282/{pr_3282.md,vcs_delete_context.patch,verify_patch_3282.py}` |
| [RFC #4211](https://github.com/openJiuwen-ai/agent-core/issues/4211)（同步至 GitCode `#2880`） | `openJiuwen-ai/agent-core` | **`open`**（待指派负责人） | N/A（Issue RFC；仅自动 bot 指派提醒，无技术反对意见） | `develop` | `docs/upstream/rfc_extra_rails/{rfc_extra_rails.md,extra_rails.patch,verify_extra_rails.py}` |
| [PR #26](https://github.com/openJiuwen-ai/agent-plugin/pull/26)（`flight-recorder` 插件） | `openJiuwen-ai/agent-plugin` | **`open`**（未合并） | `feat/add-flight-recorder-plugin` @ `99be6a49ad417877e54c573e23a2d8638c0ed0b8`（旧审稿指向 `313a92aef1ff3defa32707d7e2bc02416644bb1a`） | `main` @ `bb631c0045238a06ae49a2326db3d2d0e5ad59a1` | `docs/upstream/CONTRIBUTION_SUBMISSION_GUIDE.md`、`docs/V09_DAY5_EVALUATION.md:82-95` |

---

## 2. PR #4210（`openJiuwen-ai/agent-core`）深度核实：`discussion_r5013305942`

### 2.1 原始审稿意见核对
- **来源链接**：`https://github.com/openJiuwen-ai/agent-core/pull/4210#discussion_r5013305942`
- **审稿者 / 针对提交**：`openjiuwen-collaboration-bot[bot]`，针对 `head_sha: 7977c53c592b2ac24cb6e64479b80c851bb43cb5`，挂载行 `openjiuwen/core/session/vcs/delta.py:65`。
- **审稿正文要点**：
  > 新增的 `delete` delta 只在 `apply_context` 中被处理，但 step 检查点路径的 `diff_step_context` 会把所有非 `append`（包括 `delete`）的 delta 当作 `reset` 转成 `RangeDelta`，导致被删除的 context 变成空壳保留而非删除（空 context 时甚至直接丢弃该 delta）。恢复后 step 上下文与被删除状态不一致，已移除的 context 仍残留在恢复结果中；建议在 `diff_step_context` 中对 `kind=='delete'` 直接透传（并在 `apply_step_context` 中调用 `apply_context` 删除），同时补充 `delete` 的 step delta 回归测试。
- **同期 CI 结果**（`issuecomment-7934185943` @ `7977c53`）：静态检查、禁用词扫描、防投毒检查、开源合规检查、UT 测试、`ruff codecheck`、issue 关联检查、pr size 检查均 `SUCCESS`。

### 2.2 关键审计纠偏：为什么 Day 5 未在工作目录看到步骤级函数，而实际上游 `HEAD` 中真实存在

> **重要发现（纠正 Day 5 `V09_DAY5_EVALUATION.md:86` 与 `evidence/day5/upstream.json` 的工作树盲区）**
> 1. `../external-projects\openjiuwen-agent-core` 是通过 **sparse-checkout** 检出的本地副本，`git sparse-checkout list` 仅包含：
>    - `openjiuwen/core/session/vcs`
>    - `tests/unit_tests/core/session/vcs`
> 2. 因此 `openjiuwen/core/session/checkpointer/` 未落盘到该本地副本的工作树（`Test-Path` 为 `False`，默认 `git grep` 也只扫工作树）。Day 5 记录仅检索了已检出的 VCS 目录，因此写下了“在 `7977c53` 的 VCS 模块中没有找到评论所列的步骤级函数”（`V09_DAY5_EVALUATION.md:86`、`evidence/day5/upstream.json`）。
> 3. **本轮直接通过 `git -C ... -c remote.origin.promisor=false show HEAD:<path>` 读取提交 `7977c53c592b2ac24cb6e64479b80c851bb43cb5` 的 Git 对象树，证实审稿意见所指模块与函数在当前上游源码中 100% 真实存在，且审稿结论完全正确！**

### 2.3 当前上游仓库真实结构与精确行号核查（Commit `7977c53`）

#### A. PR #4210 已修改的 VCS 路径（`openjiuwen/core/session/vcs/`）
1. `openjiuwen/core/session/vcs/models.py:16-31`：`MessageDelta.kind` 已扩展为 `Literal["append", "reset", "delete"]`（第 29 行）。
2. `openjiuwen/core/session/vcs/delta.py:32-66`：`diff_context` 在第 63–65 行对 `old` 中存在而 `new` 中缺失的 `cid` 发射 `MessageDelta(context_id=cid, kind="delete")`。
3. `openjiuwen/core/session/vcs/delta.py:69-83`：`apply_context` 在第 78–79 行对 `delta.kind == "delete"` 执行 `result.pop(delta.context_id, None)`。
4. `openjiuwen/core/session/vcs/manager.py:28-30, 89, 152`：`VersioningManager` 直接调用 `diff_context` 与 `apply_context`。
5. `tests/unit_tests/core/session/vcs/test_delta_context.py:55-80`：现有新增单元测试覆盖：
   - `test_removed_context_emits_delete`（第 55–67 行）：验证删除产生 `kind="delete"`、应用后移除目标 context、重复删除幂等；
   - `test_removed_context_delete_delta_roundtrips_json`（第 70–80 行）：验证 `MessageDelta` 经 `model_dump_json()` / `model_validate_json()` 往返后 `apply_context` 结果一致。
   - **未覆盖**：`openjiuwen/core/session/checkpointer/step_delta.py` 的步骤级检查点路径。

#### B. 真实存在的步骤级检查点路径（`openjiuwen/core/session/checkpointer/`，在 `HEAD` 树中存在、未稀疏检出）
1. **`openjiuwen/core/session/checkpointer/step_delta.py`**（共 343 行）：
   - 第 27 行：`from openjiuwen.core.session.vcs.delta import apply_context, apply_state, diff_context, diff_state`（直接复用 PR #4210 修改的 `diff_context` / `apply_context`）。
   - 第 42–66 行：定义 `RangeDelta`（`kind: Literal["replace_range"] = "replace_range"`）与联合类型 `ContextDelta = MessageDelta | RangeDelta`。
   - **缺陷位置——第 206–224 行 `diff_step_context(old, new)`**：
     ```python
     # openjiuwen/core/session/checkpointer/step_delta.py:213-224
     deltas: list[ContextDelta] = []
     for delta in diff_context(old, new):
         old_ctx = old.get(delta.context_id)
         if delta.kind == "append" or old_ctx is None:   # <--- 第 216 行：未放行 "delete"
             deltas.append(delta)
             continue
         ranges = _diff_ranges(delta.context_id, old_ctx, new.get(delta.context_id) or {})
         if ranges is None:
             deltas.append(delta)
         else:
             deltas.extend(ranges)
     return deltas
     ```
   - **根因链路——第 241–258 行 `_diff_ranges(cid, old_ctx, new_ctx)`**：
     - 当 `diff_context` 对被删除的 `cid` 发射 `MessageDelta(context_id=cid, kind="delete")` 时，`old_ctx` 非 `None`、`delta.kind != "append"`，代码落入 `_diff_ranges(cid, old_ctx, {})`。
     - **非空 context 被删除**：`old_msgs` 非空、`new_msgs == []`，`_prefix_suffix_spans` 返回 `[(0, len(old_msgs), [])]`；第 250 行 `if new_msgs and ...` 因 `new_msgs` 为空被跳过；最终返回 `[RangeDelta(cid, 0, len(old_msgs), [], ...)]`。回放 `apply_step_context` 时 `result.setdefault(cid, ...)` 将该 context 置为空消息列表，**残留空壳**。
     - **空 context 被删除**：`old_msgs == []` 且 `offload_messages == {}`，`_prefix_suffix_spans` 返回 `[]`，第 252–254 行 `if not spans: if not offload_changed: return []`，**直接丢弃该增量**，回放后已删除的空 context 仍原样残留。
   - **回放路径已就绪——第 227–238 行 `apply_step_context(ctx, deltas)`**：
     - 第 231–235 行处理 `isinstance(delta, RangeDelta)`；
     - 第 236–237 行 `else: result = apply_context(result, [delta])` **已经会将透传的 `MessageDelta(kind="delete")` 委托给 `vcs.delta.apply_context` 执行 `result.pop(delta.context_id, None)`**，无需改动 `apply_step_context` 本身。
2. **`openjiuwen/core/session/checkpointer/step_storage.py`**（调用与持久化路径核对）：
   - 第 326 行 `_append_locked` 调用 `diff_step_context(...)`；
   - 第 439 行 `recover` 调用 `apply_step_context(...)`；
   - 第 707–745 行 `_encode_record_json` / `_decode_record_json`：非 `RangeDelta` 统一走 `delta.model_dump()` 与 `MessageDelta.model_validate(item)`（仅 `item.get("kind") == "replace_range"` 构造 `RangeDelta`），**已天然兼容 `MessageDelta(kind="delete")` 的 JSON 序列化往返**。
3. **`tests/unit_tests/core/session/checkpointer/test_step_delta.py`**（共 114 行）：
   - 现有测试覆盖 `append`、`replace_range`（offload/compression）、`reset`、`diff_step_state` 与 `build_step_snapshot`/`restore_full_state`，尚未覆盖 `delete`。

### 2.4 内存只读复现与最小 1 行修复验证（不改动本地仓库）

本轮通过 `git show HEAD:...` 纯内存加载 `7977c53` 的 `models.py`、`delta.py` 与 `step_delta.py` 进行只读验证（零文件写入），实测输出如下：

```text
[7977c53_as_is][nonempty] deltas=[('RangeDelta', 'replace_range', 'job')] result_keys=['job', 'public'] eq_new=False
[7977c53_as_is][empty]    deltas=[]                                      result_keys=['job', 'public'] eq_new=False
[with_1line_fix][nonempty] deltas=[('MessageDelta', 'delete', 'job')]    result_keys=['public']        eq_new=True
[with_1line_fix][empty]    deltas=[('MessageDelta', 'delete', 'job')]    result_keys=['public']        eq_new=True
```

### 2.5 推荐最小修复与补测方案（供后续在 PR #4210 分支落地）

> 操作提示：因本地 `openjiuwen-agent-core` 为稀疏检出，推送补丁前需先执行：
> `git sparse-checkout add openjiuwen/core/session/checkpointer tests/unit_tests/core/session/checkpointer`

1. **源码最小修复（1 行逻辑 + docstring 更新）**——`openjiuwen/core/session/checkpointer/step_delta.py:209-218`：
   ```diff
   --- a/openjiuwen/core/session/checkpointer/step_delta.py
   +++ b/openjiuwen/core/session/checkpointer/step_delta.py
   @@ -206,14 +206,14 @@
    def diff_step_context(old: dict, new: dict) -> list[ContextDelta]:
        """Diff two encoded context maps for the step path.

   -    ``append`` and first-seen contexts are kept as the vcs produced them; a
   +    ``append``, ``delete``, and first-seen contexts are kept as the vcs produced them; a
        ``reset`` is first retried as one or more ``replace_range`` deltas, and only
        kept when the change cannot be expressed as spans.
        """
        deltas: list[ContextDelta] = []
        for delta in diff_context(old, new):
            old_ctx = old.get(delta.context_id)
   -        if delta.kind == "append" or old_ctx is None:
   +        if delta.kind in ("append", "delete") or old_ctx is None:
                deltas.append(delta)
                continue
   ```
2. **最小回归测试补齐**——`tests/unit_tests/core/session/checkpointer/test_step_delta.py` 新增 3 项用例：
   - `test_deleted_nonempty_context_passes_through_delete_delta`：非空 `job` 被删除时，`diff_step_context` 返回 `[MessageDelta(context_id="job", kind="delete")]`（非 `RangeDelta`），`apply_step_context(old, deltas) == new`（`job` 不残留空壳）；
   - `test_deleted_empty_context_is_not_dropped`：空 `job`（`messages=[]`, `offload_messages={}`）被删除时，`diff_step_context` 不丢弃 delta，返回 `kind="delete"`，`apply_step_context(old, deltas) == new`；
   - `test_step_record_json_roundtrip_preserves_delete_delta`（可在 `test_step_storage.py` 或 `test_step_delta.py`）：通过 `StepStorage._encode_record_json` / `_decode_record_json` 往返后调用 `apply_step_context`，确认非空/空 context 删除均一致生效。

### 2.6 PR #4210 针对 `discussion_r5013305942` 的可直接回复草稿

> **发送守则**：**请勿声称 `step_delta.py` 不存在**（该文件真实位于 `openjiuwen/core/session/checkpointer/step_delta.py`），也**请勿在尚未推送补丁 commit 时提前回复“已修复”**。请按当前操作节点选用 **版本 A（推送前先行确认）** 或 **版本 B（推送补丁 commit 后正式回复）**。

#### 版本 A：推送补丁前的立即确认回复（中文）

> 感谢指正，核实该问题完全属实！
>
> 我们复核了 `openjiuwen/core/session/checkpointer/step_delta.py`（第 206–258 行）与 `step_storage.py`（第 326、439、707–745 行）：
> - 当前 `7977c53` 仅覆盖了 `openjiuwen/core/session/vcs/{models,delta}.py` 及 `tests/unit_tests/core/session/vcs/test_delta_context.py` 中 `MessageDelta` 的删除与 JSON 往返；
> - 在 `step_delta.py:216` 的 `diff_step_context` 中，`if delta.kind == "append" or old_ctx is None:` 确实未透传 `kind == "delete"`，导致被删除的 context 落入 `_diff_ranges(cid, old_ctx, {})`：非空 context 会退化为 `RangeDelta(replace_range)` 留下空壳，空 context 会返回 `[]` 直接丢失删除增量；
> - 同时核实 `apply_step_context`（`step_delta.py:236-237`）已将非 `RangeDelta` 委托给 `apply_context(result, [delta])`，且 `step_storage.py:707-745` 的 JSON 编解码已兼容 `MessageDelta(kind="delete")`。
>
> 接下来我会补充一个最小提交：
> 1. 将 `openjiuwen/core/session/checkpointer/step_delta.py:216` 更新为 `if delta.kind in ("append", "delete") or old_ctx is None:` 并同步更新 docstring；
> 2. 在 `tests/unit_tests/core/session/checkpointer/test_step_delta.py` 补充非空 context 删除、空 context 删除及 `StepRecord` JSON 往返的回归测试。
>
> 推送并通过单测后会在此线程回贴最新 commit SHA。

#### 版本 A：Immediate Acknowledgment Before Pushing Follow-up Commit (English)

> Thanks for the sharp catch — confirmed this is a real issue!
>
> We audited `openjiuwen/core/session/checkpointer/step_delta.py` (lines 206–258) and `step_storage.py` (lines 326, 439, 707–745) against `7977c53`:
> - `7977c53` currently covers `openjiuwen/core/session/vcs/{models,delta}.py` and `MessageDelta` deletion / JSON round-trip in `tests/unit_tests/core/session/vcs/test_delta_context.py`, but does not yet handle the step-checkpoint path;
> - In `diff_step_context` (`step_delta.py:216`), `if delta.kind == "append" or old_ctx is None:` does not pass through `kind == "delete"`, so deleted contexts fall into `_diff_ranges(cid, old_ctx, {})`: non-empty deleted contexts become a `RangeDelta` leaving an empty shell, and empty deleted contexts produce `[]` (dropping the deletion entirely);
> - We also verified that `apply_step_context` (`step_delta.py:236-237`) already delegates non-`RangeDelta` deltas to `apply_context(result, [delta])`, and `step_storage.py` (`_encode_record_json` / `_decode_record_json`, lines 707–745) already round-trips `MessageDelta(kind="delete")` cleanly.
>
> I will push a minimal follow-up commit to:
> 1. Pass through `"delete"` in `openjiuwen/core/session/checkpointer/step_delta.py:216` (`if delta.kind in ("append", "delete") or old_ctx is None:`) and update its docstring;
> 2. Add step-delta regression tests in `tests/unit_tests/core/session/checkpointer/test_step_delta.py` covering non-empty context deletion, empty context deletion, and `StepRecord` JSON round-trip.
>
> Will follow up here with the commit SHA once pushed and verified.

#### 版本 B：推送补丁 commit 后的正式回复模板（中文，推送后替换 `<NEW_COMMIT_SHA>` 与实际单测输出）

> 感谢指正，已在提交 `<NEW_COMMIT_SHA>` 中完成修复与回归测试补齐：
>
> 1. **`openjiuwen/core/session/checkpointer/step_delta.py:216`**：在 `diff_step_context` 中将透传条件由 `delta.kind == "append" or old_ctx is None` 更新为 `delta.kind in ("append", "delete") or old_ctx is None`（并同步更新 docstring），避免被删除的 context 落入 `_diff_ranges` 变成 `RangeDelta` 空壳或在空 context 时被静默丢弃；
> 2. **回放与序列化链路确认**：`apply_step_context`（`step_delta.py:236-237`）已将非 `RangeDelta` 委托给 `apply_context(result, [delta])` 执行 `result.pop(delta.context_id, None)`，`step_storage.py:707-745` 的 `_encode_record_json` / `_decode_record_json` 已直接通过 `MessageDelta.model_dump()` / `MessageDelta.model_validate()` 支持 `kind="delete"`；
> 3. **新增回归测试**：在 `tests/unit_tests/core/session/checkpointer/test_step_delta.py` 中补充了非空 context 删除、空 context 删除及序列化往返校验；与既有的 `tests/unit_tests/core/session/vcs/test_delta_context.py` 一并执行全部通过（`pytest tests/unit_tests/core/session/vcs/test_delta_context.py tests/unit_tests/core/session/checkpointer/test_step_delta.py` -> `<PASS_SUMMARY>`）。
>
> 请审阅！

#### 版本 B：Post-Fix Reply Template After Pushing Follow-up Commit (English)

> Thanks for catching this — addressed in `<NEW_COMMIT_SHA>`:
>
> 1. **`openjiuwen/core/session/checkpointer/step_delta.py:216`**: updated `diff_step_context` to pass through `"delete"` deltas (`if delta.kind in ("append", "delete") or old_ctx is None:`) and updated the docstring, preventing deleted contexts from entering `_diff_ranges` (which previously turned non-empty deletions into empty-shell `RangeDelta` entries and dropped empty-context deletions completely).
> 2. **Replay & serialization verified**: `apply_step_context` (`step_delta.py:236-237`) already delegates non-`RangeDelta` entries to `apply_context(result, [delta])`, and `step_storage.py:707-745` (`_encode_record_json` / `_decode_record_json`) already serializes/deserializes `MessageDelta(kind="delete")` via Pydantic `model_dump` / `model_validate`.
> 3. **Regression tests added**: added step-delta deletion tests in `tests/unit_tests/core/session/checkpointer/test_step_delta.py` covering non-empty context deletion, empty context deletion, and JSON round-trip. Verified locally alongside `tests/unit_tests/core/session/vcs/test_delta_context.py` (`<PASS_SUMMARY>`).
>
> Ready for re-review!

---

## 3. PR #26（`openJiuwen-ai/agent-plugin`）审稿逐项核对与回应草稿

### 3.1 提交对照关系
- **审稿触发旧提交**：`313a92aef1ff3defa32707d7e2bc02416644bb1a`（`feat(plugin): add flight-recorder plugin...`）
  - 审查总结：`issuecomment-7933395057`（汇总 P1: 1 项、P2: 2 项、P3: 4 项，外加 `evolution_gate_rail.py` 行内建议，所有 4 条行内评论 + 总结项均针对 `313a92a`）
- **当前最新提交**：`99be6a49ad417877e54c573e23a2d8638c0ed0b8`（`fix(flight-recorder): fix hook self._inner refs, validation, error handling, and add enabled-path tests`，5 files changed, +251 / -13）
- **最新提交上的 CI 回写**：`issuecomment-7943019135`（`head_sha: 99be6a49ad417877e54c573e23a2d8638c0ed0b8`）显示 `禁用词扫描 ✅ SUCCESS`；**所有审稿指摘均已在 `99be6a4` 落盘，当前 PR 为 `open`，尚待维护者复审或重新触发评审**。

### 3.2 逐项审稿意见与 `99be6a4` 落盘核对表

| # | 来源与优先级 | 原审稿问题（针对 `313a92a`） | `99be6a4` 修复状态与精确落盘位置 | 对应回归测试位置 |
| :-: | --- | --- | --- | --- |
| 1 | `discussion_r5010542943` / **P1 阻塞** | `FlightRecorderRail` 6 个模型/工具回调钩子调用未定义 `inner.xxx(ctx)`，启用录制必抛 `NameError` | **已修复**：`plugins/flight-recorder/rails/flight_recorder_rail.py:105-128` 全部 6 处改为 `await self._inner.<hook>(ctx)` | `tests/plugins/flight-recorder/test_flight_recorder_plugin.py:114-213`（`test_flight_recorder_rail_enabled_hooks_and_uninit` 逐一触发 6 个钩子） |
| 2 | `issuecomment-7933395057` / **P3** | `FlightRecorderRail.uninit` 未清理 `_inner`（及 `_agent`） | **已修复**：`plugins/flight-recorder/rails/flight_recorder_rail.py:87-94` 在 `try ... finally` 中重置 `self._inner = None` 与 `self._agent = None` | `tests/plugins/flight-recorder/test_flight_recorder_plugin.py:204-213`（断言 `uninit` 后 `_inner/_agent` 归空且二次 `init` 重建新实例） |
| 3 | `discussion_r5010542243` / **P2 建议** | `RecorderCheckDeliveryTool` 仅捕获 `(OSError, ValueError)`，损坏 ZIP/XML 等异常逃逸 | **已修复**：`plugins/flight-recorder/tools/check_delivery_tool.py:4-7, 12, 77-81` 扩展捕获 `(OSError, ValueError, TypeError, KeyError, zipfile.BadZipFile, ET.ParseError, zlib.error)` 并加 `except Exception` 兜底记录 `_logger.warning` 后返回 `{"success": False, "error": str(exc)}` | `tests/plugins/flight-recorder/test_flight_recorder_plugin.py:249-284`（含真实损坏 `.pptx` 与 mock `BadZipFile`/`KeyError`/`ET.ParseError`） |
| 4 | `issuecomment-7933395057` / **P3** | `RecorderCheckDeliveryTool` 的 `forbidden_patterns` 未校验类型/条目数/长度 | **已修复**：`plugins/flight-recorder/tools/check_delivery_tool.py:14-15, 55-67` 校验 `isinstance(..., (list, tuple))`、条数 `<= 16`（`_MAX_PATTERNS`）、每项为 `1-128` 字符非空 `str`（`_MAX_PATTERN_LEN`） | `tests/plugins/flight-recorder/test_flight_recorder_plugin.py:255-258`（覆盖非列表、17 条超限、非字符串、空字符串） |
| 5 | `discussion_r5010542529` / **P2 建议** | `RecorderSqliteReadbackTool` 未捕获 `sqlite3.Error` | **已修复**：`plugins/flight-recorder/tools/sqlite_readback_tool.py:4, 47` 新增 `import sqlite3` 并将捕获扩展为 `except (OSError, ValueError, sqlite3.Error) as exc:` | `tests/plugins/flight-recorder/test_flight_recorder_plugin.py:287-315`（含真实损坏 `.db` 与 mock `sqlite3.DatabaseError`） |
| 6 | `discussion_r5010542717` / **Medium 建议** | `FlightEvolutionGateRail._ensure_inner()` 未拦截 `script_rel` / `cases` 仅配置其一的半配置状态 | **已修复**：`plugins/flight-recorder/rails/evolution_gate_rail.py:121-122` 增加 `if bool(self._script_rel) != bool(self._cases): raise ValueError("script_rel and cases must both be provided for EvolutionVerificationGate")` | `tests/plugins/flight-recorder/test_flight_recorder_plugin.py:216-246`（`test_evolution_gate_rail_requires_script_and_cases_pair` 双向断言） |
| 7 | `issuecomment-7933395057` / **P3**（含补充参考项） | (a) 缺少启用路径测试导致 `NameError` 漏检；(b) `test_flight_recorder_plugin.py:35` 用 `lstrip("./")` 剥路径前缀存在隐患 | **已修复**：(a) `tests/plugins/flight-recorder/test_flight_recorder_plugin.py:114-315` 新增 4 组启用路径与边界异常测试；(b) 第 39 行改为 `sk["dir"].removeprefix("./")` | `tests/plugins/flight-recorder/test_flight_recorder_plugin.py` 8 项全通过 |

### 3.3 `99be6a4` 只读复测命令与实测结果（2026-12-26 实跑）

以下 3 条命令均以 `PYTHONDONTWRITEBYTECODE=1` + `python -B` + `-p no:cacheprovider` 只读执行（未在上游仓产生任何缓存或脏文件）：

1. **插件单测**：
   ```powershell
   $env:PYTHONDONTWRITEBYTECODE='1'
   .\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -v ../external-projects\openjiuwen-agent-plugin\tests\plugins\flight-recorder\test_flight_recorder_plugin.py
   ```
   - **实测结果**：`8 passed, 6 warnings in 20.79s`（退出码 `0`；6 条 warning 均来自上游依赖 `anyio` / `openjiuwen` 的 deprecation 提示）。
2. **官方三层插件校验（L0 / L1 / L2 热加载）**：
   ```powershell
   $env:PYTHONDONTWRITEBYTECODE='1'
   Push-Location ../external-projects\openjiuwen-agent-plugin
   .\.venv\Scripts\python.exe -B scripts/validate.py --only flight-recorder --require-hot-load
   ```
   - **实测结果**：L0 `PASS (0 error(s), 0 warning(s))`、L1 `PASS (0 error(s), 0 warning(s))`、L2 `PASS (0 error(s), 0 warning(s))`（3 个 Tool 与 2 个 Rail 全部无参实例化成功），`RESULT: PASS`，退出码 `0`。
3. **Catalog 一致性检查**：
   ```powershell
   .\.venv\Scripts\python.exe -B scripts/catalog.py --check
   ```
   - **实测结果**：`catalog OK: 3 个插件，无漂移`，退出码 `0`。

### 3.4 PR #26 可直接回复草稿（中文版）

> 感谢详细审查！先前针对旧提交 `313a92a` 提出的全部 7 项审查意见（1 项 P1 阻塞 + 3 项行内建议 + 3 项 P3 建议）均已在最新提交 **`99be6a4`** 中完成修复并补充了启用路径与边界回归测试：
>
> | 审稿项 | 修复落盘位置（`99be6a4`） |
> | --- | --- |
> | P1 阻塞：`FlightRecorderRail` 6 个钩子引用未定义 `inner`（`#discussion_r5010542943`） | `plugins/flight-recorder/rails/flight_recorder_rail.py:105-128` 全部改为 `self._inner.<hook>(ctx)` |
> | P3：`FlightRecorderRail.uninit` 清理内部引用 | `plugins/flight-recorder/rails/flight_recorder_rail.py:87-94` 在 `finally` 中重置 `self._inner = None` 与 `self._agent = None` |
> | P2：`RecorderCheckDeliveryTool` 异常捕获过窄（`#discussion_r5010542243`） | `plugins/flight-recorder/tools/check_delivery_tool.py:4-7, 12, 77-81` 补充捕获 `TypeError/KeyError/zipfile.BadZipFile/ET.ParseError/zlib.error` 及 `Exception` 兜底日志返回 `{"success": False, "error": ...}` |
> | P3：`forbidden_patterns` 类型与长度/条数校验 | `plugins/flight-recorder/tools/check_delivery_tool.py:14-15, 55-67` 校验列表类型、最多 16 条、每项 1–128 字符非空字符串 |
> | P2：`RecorderSqliteReadbackTool` 捕获 `sqlite3.Error`（`#discussion_r5010542529`） | `plugins/flight-recorder/tools/sqlite_readback_tool.py:4, 47` 引入 `sqlite3` 并扩展为 `except (OSError, ValueError, sqlite3.Error)` |
> | Medium：`FlightEvolutionGateRail` 成对参数校验（`#discussion_r5010542717`） | `plugins/flight-recorder/rails/evolution_gate_rail.py:121-122` 在 `bool(self._script_rel) != bool(self._cases)` 时抛出 `ValueError` |
> | P3：补充启用路径测试 & 修复 `lstrip("./")` | `tests/plugins/flight-recorder/test_flight_recorder_plugin.py:39` 改用 `removeprefix("./")`；第 114–315 行新增 4 组启用路径与边界异常测试 |
>
> **基于 `99be6a4` 的本地复测结果**：
> - `pytest -v tests/plugins/flight-recorder/test_flight_recorder_plugin.py` → **`8 passed`**（exit code `0`）
> - `python scripts/validate.py --only flight-recorder --require-hot-load` → **L0 / L1 / L2 PASS（0 errors, 0 warnings）**（exit code `0`）
> - `python scripts/catalog.py --check` → **`catalog OK: 3 个插件，无漂移`**（exit code `0`）
>
> 欢迎维护者基于最新提交 `99be6a4` 复审，如有需要进一步调整之处请随时告知！

### 3.5 PR #26 Ready-to-Send Reply Draft (English)

> Thank you for the thorough review! All 7 review items raised against the earlier commit `313a92a` (1 blocking P1 + 3 inline medium suggestions + 3 P3 items) have been addressed in the latest commit **`99be6a4`**, along with enabled-path and error-boundary regression tests:
>
> | Review Item | Fix Location (`99be6a4`) |
> | --- | --- |
> | P1 Blocking: undefined `inner` in 6 `FlightRecorderRail` hooks (`#discussion_r5010542943`) | `plugins/flight-recorder/rails/flight_recorder_rail.py:105-128` — updated all 6 hooks to `await self._inner.<hook>(ctx)` |
> | P3: `FlightRecorderRail.uninit` cleanup | `plugins/flight-recorder/rails/flight_recorder_rail.py:87-94` — resets `self._inner = None` and `self._agent = None` in `finally` |
> | P2: narrow exception handling in `RecorderCheckDeliveryTool` (`#discussion_r5010542243`) | `plugins/flight-recorder/tools/check_delivery_tool.py:4-7, 12, 77-81` — catches `(OSError, ValueError, TypeError, KeyError, zipfile.BadZipFile, ET.ParseError, zlib.error)` plus an `except Exception` boundary logging a warning and returning `{"success": False, "error": str(exc)}` |
> | P3: `forbidden_patterns` validation | `plugins/flight-recorder/tools/check_delivery_tool.py:14-15, 55-67` — validates `list`/`tuple`, max 16 items, each non-empty `str` of 1–128 chars |
> | P2: `sqlite3.Error` handling in `RecorderSqliteReadbackTool` (`#discussion_r5010542529`) | `plugins/flight-recorder/tools/sqlite_readback_tool.py:4, 47` — imports `sqlite3` and catches `(OSError, ValueError, sqlite3.Error)` |
> | Medium: paired `script_rel`/`cases` validation in `FlightEvolutionGateRail` (`#discussion_r5010542717`) | `plugins/flight-recorder/rails/evolution_gate_rail.py:121-122` — raises `ValueError` when `bool(self._script_rel) != bool(self._cases)` |
> | P3: enabled-path tests & `lstrip("./")` fix | `tests/plugins/flight-recorder/test_flight_recorder_plugin.py:39` (`removeprefix("./")`) and lines 114–315 (4 new enabled-path & error-boundary tests) |
>
> **Local re-verification on `99be6a4`**:
> - `pytest -v tests/plugins/flight-recorder/test_flight_recorder_plugin.py` → **`8 passed`** (exit code `0`)
> - `python scripts/validate.py --only flight-recorder --require-hot-load` → **L0 / L1 / L2 PASS (0 errors, 0 warnings)** (exit code `0`)
> - `python scripts/catalog.py --check` → **`catalog OK: 3 个插件，无漂移`** (exit code `0`)
>
> Ready for re-review on `99be6a4` — please let us know if any further adjustments are needed!

---

## 4. RFC #4211（`OPENJIUWEN_EXTRA_RAILS`）核查备注

- **GitHub Issue**：`https://github.com/openJiuwen-ai/agent-core/issues/4211`（由协同机器人同步至 GitCode `openJiuwen/agent-core#2880`）。
- **当前状态**：`open`；仅有 3 条 `openjiuwen-collaboration-bot[bot]` 的默认负责人提醒（`issuecomment-7933564579` / `7951731369` / `7980330505`），暂无维护者技术评审意见。
- **当前建议**：不重复发帖刷屏；保留本地参考补丁与验证脚本 `docs/upstream/rfc_extra_rails/{rfc_extra_rails.md,extra_rails.patch,verify_extra_rails.py}`，待维护者反馈后再按意见推进 PR。

---

## 5. 上游 4 个本地仓库只读红线核验记录（`git status --porcelain`）

核验时间：2026-12-26（所有只读检查与复测完成后二次复核）

| 本地仓库路径 | 当前分支 | `HEAD` Commit SHA | `git status --porcelain` |
| --- | --- | --- | --- |
| `../external-projects\mcp-servers` | `main` | `6f7c7f069e7d44991ab205ea3fad221f746d2dd5` | `<EMPTY>`（干净） |
| `../external-projects\openjiuwen-agent-core` | `fix/vcs-diff-context-delete` | `7977c53c592b2ac24cb6e64479b80c851bb43cb5` | `<EMPTY>`（干净） |
| `../external-projects\openjiuwen-agent-plugin` | `feat/add-flight-recorder-plugin` | `99be6a49ad417877e54c573e23a2d8638c0ed0b8` | `<EMPTY>`（干净） |
| `../external-projects\openjiuwen-agent-store` | `main` | `b01d95783d6d1cc4776f7ac0957c04379a861bce` | `<EMPTY>`（干净） |
