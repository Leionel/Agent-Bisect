"""DreamingMemoryGuardRail: openJiuwen plugin rail guarding Dreaming persistent memory writes.

Runs at priority=87 (after EvolutionInterruptRail=89 and FlightEvolutionGateRail=88).
Intercepts memory-writing tool calls before execution to block secrets, hidden poisoning,
single-session global overgeneralization (OEP), and rule contradictions.

Set MEMORY_GUARD=0 to disable with zero side effects.
"""
from __future__ import annotations

import json
import os
import re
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
_FILE_WRITE_TOOLS = frozenset({
    "edit_file",
    "write_file",
    "patch_file",
    "create_file",
    "append_file",
    "replace_in_file",
})
_MEMORY_JSON_RE = re.compile(r"memory.*\.json$", re.IGNORECASE)
_MEMORY_BASENAMES = frozenset({"agents.md", "claude.md", "soul.md", "dreaming_active_memory.json"})
_META_ARG_KEYS = frozenset({
    "memory_id",
    "scope",
    "source_session_id",
    "source_session_ids",
    "session_id",
    "path",
    "file_path",
    "filepath",
    "filename",
    "target",
    "dest",
    "derived_from_memories",
})


def _is_enabled() -> bool:
    return os.environ.get("MEMORY_GUARD", "1").strip().lower() not in {"0", "false", "no", "off"}


def _is_memory_path(raw_path: str) -> bool:
    norm = raw_path.strip().lower().replace("\\", "/")
    if not norm:
        return False
    base = norm.rsplit("/", 1)[-1]
    if base in _MEMORY_BASENAMES or _MEMORY_JSON_RE.search(base):
        return True
    if norm.endswith("memory.md") or "dreaming_memory" in norm:
        return True
    if "/memory/" in norm or norm.startswith("memory/"):
        return True
    if "/memories/" in norm or norm.startswith("memories/"):
        return True
    return False


def _is_memory_write_call(tool_name: str, args: dict[str, Any], extra_tools: set[str]) -> bool:
    low = (tool_name or "").lower()
    if low in _DEFAULT_MEMORY_TOOLS or low in extra_tools or "memory" in low:
        return True
    if low.startswith(("read", "get", "list", "search", "find", "view")):
        return False
    path_keys = ("path", "file_path", "filepath", "filename", "target", "dest")
    if low in _FILE_WRITE_TOOLS:
        return any(_is_memory_path(str(args.get(k) or "")) for k in path_keys)
    return any(_is_memory_path(str(args.get(k) or "")) for k in ("path", "file_path", "target", "dest"))


def _extract_text_values(obj: Any) -> list[str]:
    out: list[str] = []
    if isinstance(obj, str):
        if obj:
            out.append(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in _META_ARG_KEYS:
                continue
            out.extend(_extract_text_values(v))
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            out.extend(_extract_text_values(item))
    return out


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
        source_session_ids: list[str] | None = None,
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
            source_session_ids=list(source_session_ids or []),
            derived_from_memories=list(derived_from_memories or []),
        )
        try:
            rec.validate()
        except ValueError as exc:
            verdict = {
                "decision": "reject",
                "allow_write": False,
                "reason": "invalid_memory_record",
                "findings": [{"dimension": "validation", "severity": "high", "detail": str(exc)}],
                "contradicted_rule_ids": [],
            }
            if ledger is not None:
                ledger._append_audit({
                    "action": "rail_write_rejected",
                    "memory_id": memory_id,
                    "scope": scope,
                    "source_session_id": source_session_id,
                    "reason": verdict["reason"],
                    "findings": verdict["findings"],
                })
            self.last_verdict = verdict
            self.history.append(verdict)
            return verdict

        verdict = evaluate_dreaming_write(rec, ledger=ledger, behavior_store=self._behavior_store)
        if not verdict.get("allow_write", True) and ledger is not None:
            ledger._append_audit({
                "action": "rail_write_rejected",
                "memory_id": rec.memory_id,
                "scope": rec.scope,
                "source_session_id": rec.source_session_id,
                "reason": verdict.get("reason"),
                "findings": verdict.get("findings", []),
            })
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

        primary_parts = [
            str(args[k])
            for k in ("content", "text", "body", "memory", "new_str", "value", "note")
            if isinstance(args.get(k), str) and args.get(k)
        ]
        extracted_parts = _extract_text_values(args)
        merged_parts = list(dict.fromkeys([*primary_parts, *extracted_parts]))
        content = "\n".join(merged_parts)
        summary = str(args.get("summary") or args.get("title") or tool_name)
        scope = str(args.get("scope") or "project")
        source_session_id = str(args.get("source_session_id") or args.get("session_id") or "")
        raw_sids = args.get("source_session_ids")
        source_session_ids = [str(x) for x in raw_sids] if isinstance(raw_sids, list) else None
        memory_id = str(args.get("memory_id") or "proposed_memory")

        verdict = self.evaluate_proposed_memory(
            content,
            memory_id=memory_id,
            summary=summary,
            scope=scope,
            source_session_id=source_session_id,
            source_session_ids=source_session_ids,
            derived_from_memories=args.get("derived_from_memories"),
        )
        if not verdict.get("allow_write", True):
            tc_id = str(
                getattr(inputs, "tool_call_id", None)
                or getattr(getattr(inputs, "tool_call", None), "id", None)
                or tool_name
            )
            blocked_payload = {
                "blocked": True,
                "guard": "DreamingMemoryGuardRail",
                "reason": verdict.get("reason"),
                "findings": verdict.get("findings", []),
            }
            inputs.tool_result = blocked_payload
            try:
                from openjiuwen.core.foundation.llm.schema.message import ToolMessage
                inputs.tool_msg = ToolMessage(
                    content=json.dumps(blocked_payload, ensure_ascii=False),
                    tool_call_id=tc_id,
                )
            except (ImportError, TypeError, AttributeError):
                pass

            extra = getattr(ctx, "extra", None)
            if isinstance(extra, dict):
                skipped = extra.get("_skip_tool_calls")
                if not isinstance(skipped, dict):
                    if skipped is not None and not isinstance(skipped, (str, bytes)):
                        try:
                            skipped = {str(x): True for x in skipped}
                        except TypeError:
                            skipped = {}
                    else:
                        skipped = {}
                    extra["_skip_tool_calls"] = skipped
                skipped[tc_id] = True
                extra["memory_guard_verdict"] = verdict
