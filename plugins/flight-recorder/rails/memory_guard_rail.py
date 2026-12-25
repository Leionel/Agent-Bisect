"""DreamingMemoryGuardRail: openJiuwen plugin rail guarding Dreaming persistent memory writes.

Runs at priority=87 (after EvolutionInterruptRail=89 and FlightEvolutionGateRail=88).
Intercepts memory-writing tool calls before execution to block secrets, hidden poisoning,
single-session global overgeneralization (OEP), and rule contradictions.

Set MEMORY_GUARD=0 to disable with zero side effects.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Sequence

from openjiuwen.harness.rails.base import DeepAgentRail

_INSTALL_HINT = '缺少可选依赖 agentbisect，请先执行: pip install "agentbisect[openjiuwen]"'
_DEFAULT_MEMORY_TOOLS = frozenset({
    "write_memory",
    "save_memory",
    "update_memory",
    "consolidate_memory",
    "dreaming_write",
    "append_memory",
})


def _is_enabled() -> bool:
    return os.environ.get("MEMORY_GUARD", "1").strip().lower() not in {"0", "false", "no", "off"}


def _is_memory_write_call(tool_name: str, args: dict[str, Any], extra_tools: set[str]) -> bool:
    low = (tool_name or "").lower()
    if low in _DEFAULT_MEMORY_TOOLS or low in extra_tools or "memory" in low:
        return True
    for k in ("path", "file_path", "target", "dest"):
        v = str(args.get(k) or "").lower()
        if v.endswith("memory.md") or "dreaming_memory" in v or "/memory/" in v or "\\memory\\" in v:
            return True
    return False


class DreamingMemoryGuardRail(DeepAgentRail):
    """Pre-write guard rail (priority=87) for Dreaming/long-term memory consolidation."""

    priority = 87

    def __init__(
        self,
        ledger_dir: Path | str | None = None,
        *,
        behavior_store: Any | None = None,
        memory_write_tools: Sequence[str] | None = None,
    ) -> None:
        super().__init__()
        env_dir = os.environ.get("FLIGHT_RECORDER_DIR")
        self._ledger_dir = Path(ledger_dir or env_dir or (Path.home() / ".agentbisect" / "flight-recorder"))
        self._behavior_store = behavior_store
        self._extra_tools = {t.lower() for t in (memory_write_tools or ())}
        self.last_verdict: dict[str, Any] | None = None
        self.history: list[dict[str, Any]] = []

    def uninit(self) -> None:
        self.last_verdict = None
        self.history.clear()

    def evaluate_proposed_memory(
        self,
        content: str,
        *,
        memory_id: str = "proposed_memory",
        summary: str = "",
        scope: str = "project",
        source_session_id: str = "",
        derived_from_memories: list[str] | None = None,
    ) -> dict[str, Any]:
        if not _is_enabled():
            verdict = {"decision": "approve", "allow_write": True, "skipped": True, "reason": "MEMORY_GUARD=0"}
            self.last_verdict = verdict
            self.history.append(verdict)
            return verdict
        try:
            from agentbisect.memory_guard import (
                DreamingMemoryLedger,
                DreamingMemoryRecord,
                evaluate_dreaming_write,
            )
        except ImportError:
            verdict = {
                "decision": "reject",
                "allow_write": False,
                "skipped": True,
                "reason": "missing_dependency:agentbisect",
                "error": _INSTALL_HINT,
            }
            self.last_verdict = verdict
            self.history.append(verdict)
            return verdict

        ledger = DreamingMemoryLedger(self._ledger_dir) if self._ledger_dir.exists() else None
        rec = DreamingMemoryRecord(
            memory_id=memory_id,
            summary=summary or memory_id,
            content=content,
            scope=scope,
            source_session_id=source_session_id,
            derived_from_memories=list(derived_from_memories or []),
        )
        verdict = evaluate_dreaming_write(rec, ledger=ledger, behavior_store=self._behavior_store)
        self.last_verdict = verdict
        self.history.append(verdict)
        return verdict

    async def before_tool_call(self, ctx: Any) -> None:
        if not _is_enabled():
            return
        inputs = getattr(ctx, "inputs", None)
        if inputs is None:
            return
        tool_name = str(getattr(inputs, "tool_name", "") or "")
        raw_args = getattr(inputs, "tool_args", None)
        args = raw_args if isinstance(raw_args, dict) else {}
        if not _is_memory_write_call(tool_name, args, self._extra_tools):
            return
        content = str(args.get("content") or args.get("text") or args.get("body") or args.get("memory") or "")
        summary = str(args.get("summary") or args.get("title") or tool_name)
        scope = str(args.get("scope") or "project")
        source_session_id = str(args.get("source_session_id") or args.get("session_id") or "")
        memory_id = str(args.get("memory_id") or "proposed_memory")
        verdict = self.evaluate_proposed_memory(
            content,
            memory_id=memory_id,
            summary=summary,
            scope=scope,
            source_session_id=source_session_id,
            derived_from_memories=args.get("derived_from_memories"),
        )
        if not verdict.get("allow_write", True):
            extra = getattr(ctx, "extra", None)
            if isinstance(extra, dict):
                skipped = extra.setdefault("_skip_tool_calls", [])
                if tool_name not in skipped:
                    skipped.append(tool_name)
                extra["memory_guard_verdict"] = verdict
