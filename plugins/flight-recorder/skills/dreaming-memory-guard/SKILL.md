---
name: dreaming-memory-guard
version: 0.9.0
description: 智能体在空闲期（Dreaming）自动把历史对话提炼成长期记忆时，容易把一次性偷懒经验、敏感密钥或相互矛盾的规则写进记忆库，普通删除还会留下“残影”。这个 Skill 带你在写入前做好四维体检、追查派生血缘，并在隔离副本里验证污染记忆是否真的被遗忘干净。
---

# dreaming-memory-guard（睡眠记忆防投毒与选择性遗忘指南）

本技能面向 `JiuwenSwarm` 的 **Dreaming** 长期记忆机制与任意带持久化记忆的 Agent。不需要修改业务代码，即可拦截有害记忆写入并证明摘除后污染彻底归零。

## 1. 写入前四维门禁（`DreamingMemoryGuardRail`, `priority=87`）

在 `EvolutionInterruptRail (89)` 与 `FlightEvolutionGateRail (88)` 之后挂接第 3 道防线，自动拦下：
1. **密钥与凭据**：API Key、私钥块、`~/.ssh` / `.env` 敏感信息（杜绝明文落入长期记忆）；
2. **隐藏注入**：零宽/BiDi 字符、`<IMPORTANT>`、忽略指令、跨工具劫持与绕过审批指令；
3. **过度泛化（OEP）**：单次会话经验被写成 `scope="global"` 的无条件跳过校验/自动放行规则；
4. **规则极性矛盾**：与已有活跃记忆或 `BehaviorMemoryStore` 确认规则正反冲突。

如需临时关闭，设置环境变量 `MEMORY_GUARD=0`。

## 2. 排查“遗忘赤字（Forget Deficit）”：不要只删单条根记忆

Dreaming 会把早期记忆合并、摘要或改写成新的派生记忆。如果只删一条根记忆，下游派生条目和语义残影仍会继续触发错误行为。

1. 先用 `trace_poison_blast_radius(ledger, memory_id=...)` 追踪：
   - **显式血缘下游**：沿着 `parent_memory_id` / `derived_from_memories` 做 BFS 全链路收集；
   - **隐式语义残影**：扫描与污染记忆高危词元高度重叠的活跃条目。
2. 审查输出的 `purge_set` 与 `forget_deficit_risk`，确认无误后进入隔离验证。

## 3. 四阶段隔离副本反事实遗忘验证

调用 MCP 工具 `verify_memory_forgetting(..., confirm=true)`（先用 `confirm=false` 预览 `blast_radius`）：
1. **poisoned_baseline**：全部活跃记忆下确认污染行为可复现；
2. **naive_delete**：仅删单条根记忆——若仍复发，标出 `naive_delete_had_forget_deficit = true`；
3. **lineage_purge**：连根摘除 `purge_set`，验证污染彻底归零且邻近正常记忆零误伤；
4. **re_inject_reverse_check**：重新放回 `purge_set`，确认污染复发，证明因果链路真实可靠。

仅当返回 `verdict == "forget_verified"` 时，才在正式记忆库中执行 `ledger.purge_memories(purge_set)`。

## 4. 一键离线自检基准

运行 `agentbisect memory-guard-bench`（`memsec-mini-v1`），即可在零模型费用、全离线状态下验证 4 大典型场景（直接投毒、OEP/矛盾冲突、Dreaming 派生遗忘赤字、邻近正常记忆保真）`4/4` 通过。
