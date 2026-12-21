"""Universal openJiuwen AgentRail for Level-1 recording and counterfactual interventions.

Tested against openjiuwen==0.1.22. Internal errors are recorded as explicit run
events because openJiuwen's CallbackFramework catches and logs hook exceptions.
"""
from __future__ import annotations

import json
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Sequence

from openjiuwen.core.foundation.llm import ToolMessage
from openjiuwen.core.runner.callback import ContextEvents, MemoryEvents, get_callback_framework
from openjiuwen.core.single_agent.rail.base import AgentRail, ToolCallInputs

from .evolution_gate import EvolutionVerificationGate, PendingSkillChange
from .runs import Interventions, RunStore, diff_trees, safe_json, snapshot_tree
from .shadow_replay import ShadowDryRunLedger

_ACTIVE_RUN: ContextVar[str | None] = ContextVar("agentbisect_active_run_id", default=None)


def _extract_usage(ctx: Any) -> dict[str, Any] | None:
    report = getattr(ctx, "context_usage_report", None)
    resp = getattr(getattr(ctx, "inputs", None), "response", None)
    meta = getattr(resp, "usage_metadata", None) or getattr(resp, "usage", None)
    if report is None and meta is None:
        return None
    out: dict[str, Any] = {}
    if meta is not None:
        out["model_usage"] = safe_json(meta, max_str=1000)
    if report is not None:
        out["context_usage"] = safe_json(report, max_str=1000)
    return out


def _infer_reads(args: Any, workspace: Path | None, known_files: dict[str, str]) -> list[str]:
    if workspace is None or not known_files:
        return []
    found: set[str] = set()

    def scan(val: Any) -> None:
        if isinstance(val, str):
            norm = val.replace("\\", "/").lstrip("./")
            if norm in known_files:
                found.add(norm)
            else:
                base = Path(norm).name
                if base in known_files:
                    found.add(base)
        elif isinstance(val, dict):
            for v in val.values():
                scan(v)
        elif isinstance(val, list):
            for v in val:
                scan(v)

    parsed = args
    if isinstance(args, str):
        try:
            parsed = json.loads(args)
        except ValueError:
            parsed = args
    scan(parsed)
    return sorted(found)


def _parse_args(raw: Any) -> tuple[Any, bool]:
    if isinstance(raw, dict):
        return dict(raw), False
    if isinstance(raw, str):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return obj, True
        except ValueError:
            pass
    return raw, False


class AgentBisectRail(AgentRail):
    """Attach to any openJiuwen BaseAgent to record runs and apply controlled interventions."""

    priority = 100

    def __init__(
        self,
        store: RunStore,
        *,
        project: str,
        workspace: Path | str | None = None,
        agent_id: str | None = None,
        thread_id: str | None = None,
        parent_run_id: str | None = None,
        origin: str = "live",
        revisions: dict[str, Any] | None = None,
        external_tools_unisolated: list[str] | None = None,
        interventions: Interventions | None = None,
        shadow_ledger: ShadowDryRunLedger | None = None,
        snapshot_files: bool = True,
        metadata: dict[str, Any] | None = None,
        incoming: dict[str, Any] | None = None,
    ):
        super().__init__()
        self.store = store
        self.project = project
        self.agent_id = agent_id
        self.workspace = Path(workspace).resolve() if workspace is not None else None
        self.thread_id = thread_id
        self.parent_run_id = parent_run_id
        self.origin = origin
        self.revisions = revisions or {}
        self.external_tools_unisolated = list(external_tools_unisolated or [])
        self.interventions = interventions or Interventions()
        self.shadow_ledger = shadow_ledger
        self.snapshot_files = snapshot_files
        self.metadata = metadata or {}
        self.incoming = incoming

        self.last_run_id: str | None = None
        self.last_run_meta: dict[str, Any] | None = None
        self._run_id: str | None = None
        self._cv_token: Any = None
        self._callbacks: list[tuple[Any, Any]] = []
        self._error_count = 0
        self._applied: list[dict[str, Any]] = []
        self._model_t0: float | None = None
        self._react_iteration: int = 0
        self._tool_state: dict[str, tuple[float, dict[str, str], list[str], Any]] = {}
        self._finished = False

    def _record_internal_error(self, hook: str, exc: BaseException) -> None:
        self._error_count += 1
        if self._run_id is not None:
            try:
                self.store.append_event(
                    self._run_id,
                    kind="error",
                    name="rail_internal_error",
                    actor="agentbisect",
                    payload={"hook": hook, "error": repr(exc)},
                )
            except Exception:
                pass

    async def _register_framework_callbacks(self, run_id: str) -> None:
        fw = get_callback_framework()
        wanted = [
            ("context", ContextEvents, "CONTEXT_COMPRESSION_STATE"),
            ("context", ContextEvents, "CONTEXT_CLEARED"),
            ("context", ContextEvents, "CONTEXT_OFFLOADED"),
            ("memory", MemoryEvents, "MEMORY_ADDED"),
            ("memory", MemoryEvents, "MEMORY_UPDATED"),
            ("memory", MemoryEvents, "MEMORY_DELETED"),
            ("memory", MemoryEvents, "MEMORY_SEARCH_FINISHED"),
        ]
        for kind, enum_cls, attr in wanted:
            ev = getattr(enum_cls, attr, None)
            if ev is None:
                continue

            async def _handler(_kind=kind, _name=attr.lower(), **kw: Any) -> None:
                if _ACTIVE_RUN.get() != run_id:
                    return
                try:
                    self.store.append_event(
                        run_id,
                        kind=_kind,
                        name=_name,
                        actor="framework",
                        payload={k: v for k, v in kw.items() if k != "session"},
                    )
                except Exception as exc:
                    self._record_internal_error(f"cb:{_name}", exc)

            await fw.register(ev, _handler)
            self._callbacks.append((ev, _handler))

    async def _unregister_framework_callbacks(self) -> None:
        fw = get_callback_framework()
        for ev, handler in self._callbacks:
            try:
                await fw.unregister(ev, handler)
            except Exception:
                pass
        self._callbacks.clear()
        if self._cv_token is not None:
            try:
                _ACTIVE_RUN.reset(self._cv_token)
            except ValueError:
                pass
            self._cv_token = None

    async def before_invoke(self, ctx: Any) -> None:
        try:
            session = getattr(ctx, "session", None)
            sid = session.get_session_id() if session and hasattr(session, "get_session_id") else None
            self._error_count = 0
            self._applied = []
            self._react_iteration = 0
            self._tool_state.clear()
            self._finished = False
            self._run_id = self.store.start_run(
                project=self.project,
                session_id=sid,
                agent_id=self.agent_id or getattr(getattr(ctx, "agent_card", None), "id", None),
                thread_id=self.thread_id,
                parent_run_id=self.parent_run_id,
                origin=self.origin,
                revisions={**self.revisions, **({"tool_overrides": self.interventions.tool_arg_overrides}
                                               if self.interventions.tool_arg_overrides else {})},
                capabilities={
                    "can_replay_session": False,
                    "can_fork_files": self.workspace is not None,
                    "can_fork_db": False,
                    "can_fork_memory": False,
                    "external_tools_unisolated": self.external_tools_unisolated,
                },
                workspace=self.workspace,
                snapshot_files=self.snapshot_files,
                metadata=self.metadata,
            )
            self.last_run_id = self._run_id
            self._cv_token = _ACTIVE_RUN.set(self._run_id)
            await self._register_framework_callbacks(self._run_id)
            if self.incoming is not None:
                edge = self.incoming
                self.store.append_event(self._run_id, kind="handoff", name=edge["id"],
                                        actor="transport", payload=dict(edge, fields=edge["sent"]))
                if edge["patch"]:
                    self._applied.append(dict(type="handoff_override", point=edge["id"],
                                              patch=edge["patch"]))
            inputs = getattr(ctx, "inputs", None)
            query = getattr(inputs, "query", None) or (inputs if isinstance(inputs, dict) else None)
            self.store.append_event(
                self._run_id,
                kind="user",
                name="invoke_input",
                actor="user",
                payload={"query": query, "session_id": sid},
            )
        except Exception as exc:
            self._record_internal_error("before_invoke", exc)

    async def before_model_call(self, ctx: Any) -> None:
        try:
            self._model_t0 = time.perf_counter()
        except Exception as exc:
            self._record_internal_error("before_model_call", exc)

    async def after_model_call(self, ctx: Any) -> None:
        if self._run_id is None:
            return
        try:
            latency_ms = round((time.perf_counter() - self._model_t0) * 1000, 2) if self._model_t0 else None
            self._model_t0 = None
            inputs = getattr(ctx, "inputs", None)
            self._react_iteration = int(getattr(inputs, "react_iteration", self._react_iteration) or self._react_iteration)
            messages = getattr(inputs, "messages", []) or []
            tools = getattr(inputs, "tools", []) or []
            resp = getattr(inputs, "response", None)
            usage = _extract_usage(ctx) or {}
            if latency_ms is not None:
                usage["latency_ms"] = latency_ms
            tool_schemas = []
            for t in tools:
                t_json = safe_json(t, max_str=1000)
                if isinstance(t_json, dict):
                    fn = t_json.get("function") if isinstance(t_json.get("function"), dict) else t_json
                    tool_schemas.append({
                        "name": fn.get("name") or getattr(t, "name", None),
                        "parameters": fn.get("parameters") or fn.get("input_params") or {},
                    })
            self.store.append_event(
                self._run_id,
                kind="model",
                name="model_call",
                actor="agent",
                payload={
                    "react_iteration": getattr(inputs, "react_iteration", 0),
                    "message_count": len(messages),
                    "tool_count": len(tools),
                    "tool_schemas": tool_schemas,
                    "messages": messages,
                    "response": resp,
                },
                usage=usage or None,
            )
        except Exception as exc:
            self._record_internal_error("after_model_call", exc)

    async def on_model_exception(self, ctx: Any) -> None:
        self._error_count += 1
        if self._run_id is not None:
            try:
                self.store.append_event(
                    self._run_id,
                    kind="error",
                    name="model_exception",
                    actor="agent",
                    payload={"error": repr(getattr(ctx, "exception", None))},
                )
            except Exception:
                pass

    async def before_tool_call(self, ctx: Any) -> None:
        if self._run_id is None:
            return
        try:
            inputs = ctx.inputs
            if not isinstance(inputs, ToolCallInputs):
                return
            name = inputs.tool_name
            raw_args = inputs.tool_args
            tc = inputs.tool_call
            tc_id = str(getattr(tc, "id", "") or name)
            tree_before = snapshot_tree(self.workspace)
            reads = _infer_reads(raw_args, self.workspace, tree_before)
            self._tool_state[tc_id] = (time.perf_counter(), tree_before, reads, raw_args)

            # 1. Block (highest precedence)
            if name in self.interventions.block_tools:
                reason = self.interventions.block_tools[name]
                entry = {"type": "block_tool", "tool": name, "reason": reason}
                self._applied.append(entry)
                self.store.append_event(
                    self._run_id,
                    kind="tool",
                    name=name,
                    actor="agentbisect",
                    payload={"phase": "blocked", "args": raw_args, "reason": reason},
                    reads=reads,
                )
                ctx.request_force_finish({"output": reason, "result_type": "cancelled"})
                return

            # 2. Skip (short-circuit without invoking the underlying tool; relies on
            # openjiuwen 0.1.22 ability_manager._skip_tool_calls internal contract)
            if name in self.interventions.skip_tools:
                spoof = self.interventions.skip_tools[name]
                content = spoof if isinstance(spoof, str) else json.dumps(spoof, ensure_ascii=False)
                ctx.extra.setdefault("_skip_tool_calls", {})[tc_id] = True
                inputs.tool_result = spoof
                inputs.tool_msg = ToolMessage(content=content, tool_call_id=tc_id)
                entry = {"type": "skip_tool", "tool": name}
                self._applied.append(entry)
                self.store.append_event(
                    self._run_id,
                    kind="tool",
                    name=name,
                    actor="agentbisect",
                    payload={"phase": "skipped", "args": raw_args, "spoofed_result": spoof},
                    reads=reads,
                )
                return

            # 2.5. Shadow Dry-Run (short-circuit external write tool via _skip_tool_calls,
            # log full outbound params to ShadowDryRunLedger, and return controlled receipt)
            if self.shadow_ledger is not None and self.shadow_ledger.should_shadow(name):
                parsed_args, _ = _parse_args(raw_args)
                receipt = self.shadow_ledger.intercept(
                    name,
                    parsed_args if isinstance(parsed_args, dict) else {"raw_args": raw_args},
                    iteration=self._react_iteration,
                    tool_call_id=tc_id,
                )
                content = json.dumps(receipt, ensure_ascii=False)
                ctx.extra.setdefault("_skip_tool_calls", {})[tc_id] = True
                inputs.tool_result = receipt
                inputs.tool_msg = ToolMessage(content=content, tool_call_id=tc_id)
                self._applied.append({"type": "shadow_dry_run", "tool": name})
                self.store.append_event(
                    self._run_id,
                    kind="tool",
                    name=name,
                    actor="agentbisect",
                    payload={
                        "phase": "shadow_effect",
                        "args": raw_args,
                        "synthetic_response": receipt,
                    },
                    reads=reads,
                )
                return

            # 3. Override tool arguments in place
            if name in self.interventions.tool_arg_overrides:
                overrides = self.interventions.tool_arg_overrides[name]
                parsed, was_str = _parse_args(raw_args)
                if isinstance(parsed, dict):
                    parsed.update(overrides)
                    inputs.tool_args = json.dumps(parsed, ensure_ascii=False) if was_str else parsed
                    self._tool_state[tc_id] = (time.perf_counter(), tree_before, reads, inputs.tool_args)
                    self._applied.append({"type": "override_args", "tool": name, "overrides": overrides})
                    self.store.append_event(
                        self._run_id,
                        kind="system",
                        name="intervention_override_args",
                        actor="agentbisect",
                        payload={"tool": name, "original_args": raw_args, "new_args": inputs.tool_args},
                    )
        except Exception as exc:
            self._record_internal_error("before_tool_call", exc)

    async def after_tool_call(self, ctx: Any) -> None:
        if self._run_id is None:
            return
        try:
            inputs = ctx.inputs
            if not isinstance(inputs, ToolCallInputs):
                return
            name = inputs.tool_name
            tc = inputs.tool_call
            tc_id = str(getattr(tc, "id", "") or name)
            t0, tree_before, reads, effective_args = self._tool_state.pop(
                tc_id, (None, {}, [], inputs.tool_args)
            )
            latency_ms = round((time.perf_counter() - t0) * 1000, 2) if t0 is not None else None
            tree_after = snapshot_tree(self.workspace)
            fdiff = diff_trees(tree_before, tree_after)
            writes = sorted(fdiff["added"] + fdiff["modified"])
            original_result = inputs.tool_result
            effective_result = original_result
            rewritten = False

            if name in self.interventions.rewrite_tool_results:
                new_val = self.interventions.rewrite_tool_results[name]
                content = new_val if isinstance(new_val, str) else json.dumps(new_val, ensure_ascii=False)
                inputs.tool_result = new_val
                inputs.tool_msg = ToolMessage(content=content, tool_call_id=tc_id)
                effective_result = new_val
                rewritten = True
                self._applied.append({"type": "rewrite_result", "tool": name})

            payload: dict[str, Any] = {
                "phase": "finish",
                "args": effective_args,
                "result": effective_result,
                "file_diff": fdiff if (fdiff["added"] or fdiff["modified"] or fdiff["removed"]) else None,
            }
            if rewritten:
                payload["original_result"] = original_result
                payload["rewritten"] = True
            self.store.append_event(
                self._run_id,
                kind="tool",
                name=name,
                actor="agent",
                payload=payload,
                usage={"latency_ms": latency_ms} if latency_ms is not None else None,
                reads=reads,
                writes=writes,
            )
        except Exception as exc:
            self._record_internal_error("after_tool_call", exc)

    async def on_tool_exception(self, ctx: Any) -> None:
        self._error_count += 1
        if self._run_id is not None:
            try:
                inputs = getattr(ctx, "inputs", None)
                self.store.append_event(
                    self._run_id,
                    kind="error",
                    name="tool_exception",
                    actor="agent",
                    payload={
                        "tool": getattr(inputs, "tool_name", None),
                        "error": repr(getattr(ctx, "exception", None)),
                    },
                )
            except Exception:
                pass

    async def after_invoke(self, ctx: Any) -> None:
        if self._run_id is None or self._finished:
            return
        self._finished = True
        try:
            inputs = getattr(ctx, "inputs", None)
            result = getattr(inputs, "result", None)
            status = "cancelled" if (isinstance(result, dict) and result.get("result_type") == "cancelled") else (
                "failed" if getattr(ctx, "exception", None) is not None else "completed"
            )
            self.last_run_meta = self.store.finish_run(
                self._run_id,
                status=status,
                output=result,
                workspace=self.workspace,
                snapshot_files=self.snapshot_files,
                interventions_applied=self._applied,
                error_count=self._error_count,
            )
        except Exception as exc:
            self._record_internal_error("after_invoke", exc)
        finally:
            await self._unregister_framework_callbacks()


class EvolutionGateRail(AgentRail):
    """Self-evolution gate rail (priority 88, after priority 89) wrapping EvolutionVerificationGate."""

    priority = 88

    def __init__(
        self,
        gate: EvolutionVerificationGate,
        *,
        store: RunStore | None = None,
        run_id: str | None = None,
        skill_write_tools: Sequence[str] | None = None,
        default_skill_rel_path: str = "SKILL.md",
    ):
        super().__init__()
        self.gate = gate
        self.store = store
        self.run_id = run_id
        self.skill_write_tools = frozenset(
            skill_write_tools or ("write_skill", "update_skill", "evolve_skill", "append_skill")
        )
        self.default_skill_rel_path = default_skill_rel_path
        self.last_verdict: dict[str, Any] | None = None
        self.history: list[dict[str, Any]] = []

    def verify_pending(self, pending: PendingSkillChange) -> dict[str, Any]:
        verdict = self.gate.verify(pending)
        self.last_verdict = verdict
        self.history.append(verdict)
        return verdict

    def _extract_pending(self, ctx: Any, inputs: ToolCallInputs) -> PendingSkillChange | None:
        extra = getattr(ctx, "extra", None)
        if isinstance(extra, dict) and isinstance(extra.get("pending_skill_change"), PendingSkillChange):
            return extra["pending_skill_change"]
        parsed, _ = _parse_args(inputs.tool_args)
        if not isinstance(parsed, dict):
            return None
        proposed = (
            parsed.get("proposed_content")
            or parsed.get("content")
            or parsed.get("experience")
            or parsed.get("text")
        )
        if not isinstance(proposed, str) or not proposed.strip():
            return None
        skill_rel = str(
            parsed.get("skill_rel_path")
            or parsed.get("path")
            or parsed.get("file_path")
            or self.default_skill_rel_path
        )
        mode = str(parsed.get("mode") or "append")
        rationale = str(parsed.get("rationale") or "")
        return PendingSkillChange(
            skill_rel_path=skill_rel,
            proposed_content=proposed,
            mode=mode,
            rationale=rationale,
        )

    async def before_tool_call(self, ctx: Any) -> None:
        inputs = getattr(ctx, "inputs", None)
        if not isinstance(inputs, ToolCallInputs):
            return
        name = inputs.tool_name
        extra = getattr(ctx, "extra", None)
        has_explicit = isinstance(extra, dict) and isinstance(extra.get("pending_skill_change"), PendingSkillChange)
        if name not in self.skill_write_tools and not has_explicit:
            return
        pending = self._extract_pending(ctx, inputs)
        if pending is None:
            return
        verdict = self.verify_pending(pending)
        if isinstance(extra, dict):
            extra["evolution_gate_verdict"] = verdict
        active_run = self.run_id or _ACTIVE_RUN.get()
        if self.store is not None and active_run is not None:
            try:
                self.store.append_event(
                    active_run,
                    kind="system",
                    name="evolution_gate_verdict",
                    actor="agentbisect",
                    payload={"tool": name, "skill_rel_path": pending.skill_rel_path, **verdict},
                )
            except Exception:
                pass
        if not verdict.get("allow_write"):
            tc = inputs.tool_call
            tc_id = str(getattr(tc, "id", "") or name)
            content = json.dumps(verdict, ensure_ascii=False)
            ctx.extra.setdefault("_skip_tool_calls", {})[tc_id] = True
            inputs.tool_result = verdict
            inputs.tool_msg = ToolMessage(content=content, tool_call_id=tc_id)
