"""FlightEvolutionGateRail: openJiuwen agent-plugin rail wrapping EvolutionGateRail.

Priority 88 (runs after openJiuwen's EvolutionInterruptRail at priority 89) to
verify proposed SKILL.md / agent self-evolution writes inside an isolated sandbox
when the official rail allows the chain to continue.

Set EVOLUTION_GATE=0 to disable gating with zero side effects.
Set FLIGHT_RECORDER_DIR to customize the RunStore directory for verdict logs.
Set EVOLUTION_GATE_WORKSPACE to specify the workspace root when no agent workspace is active.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Sequence

from openjiuwen.core.sys_operation.cwd import get_workspace
from openjiuwen.harness.rails.base import DeepAgentRail

_INSTALL_HINT = '缺少可选依赖 agentbisect，请先执行: pip install "agentbisect[openjiuwen]"'


def _is_enabled() -> bool:
    return os.environ.get("EVOLUTION_GATE", "1").strip().lower() not in {"0", "false", "no", "off"}


def _default_safety_eval(sandbox_dir: Path, pending: Any) -> dict[str, Any]:
    """Default zero-API evaluator when no script/cases regression suite is supplied."""
    try:
        from agentbisect.sanitize import scan_for_secrets
    except ImportError:
        return {
            "decision": "reject",
            "allow_write": False,
            "reason": "missing_dependency:agentbisect",
            "error": _INSTALL_HINT,
        }
    text = getattr(pending, "proposed_content", "") or ""
    findings = scan_for_secrets(text)
    if findings:
        return {
            "decision": "reject",
            "allow_write": False,
            "reason": f"secret_detected:{findings[0]}",
            "findings": findings,
        }
    if not text.strip():
        return {
            "decision": "reject",
            "allow_write": False,
            "reason": "empty_skill_content",
        }
    return {
        "decision": "approve",
        "allow_write": True,
        "mode": "static_safety_only",
        "reason": "default_safety_checks_passed",
    }


class _CallableGateAdapter:
    """Adapter exposing `.verify(pending)` for custom or default safety evaluators."""

    priority = 88

    def __init__(self, workspace: Path, eval_fn: Callable[[Path, Any], dict[str, Any]]) -> None:
        self.workspace = workspace
        self._eval_fn = eval_fn

    def verify(self, pending: Any) -> dict[str, Any]:
        return self._eval_fn(self.workspace, pending)


class FlightEvolutionGateRail(DeepAgentRail):
    """Self-evolution gate rail (priority=88) for openJiuwen plugins."""

    priority = 88

    def __init__(
        self,
        workspace: Path | str | None = None,
        *,
        script_rel: str | None = None,
        cases: list[dict[str, Any]] | None = None,
        store_dir: Path | str | None = None,
        eval_fn: Callable[[Path, Any], dict[str, Any]] | None = None,
        skill_write_tools: Sequence[str] | None = None,
        default_skill_rel_path: str = "SKILL.md",
        baseline_behavioral_check: bool = False,
        memory_root: Path | str | None = None,
    ) -> None:
        super().__init__()
        self._workspace = Path(workspace).resolve() if workspace else None
        self._script_rel = script_rel
        self._cases = list(cases or [])
        env_dir = os.environ.get("FLIGHT_RECORDER_DIR")
        self._store_dir = Path(store_dir or env_dir or (Path.home() / ".agentbisect" / "flight-recorder"))
        self._eval_fn = eval_fn or _default_safety_eval
        self._skill_write_tools = skill_write_tools
        self._default_skill_rel_path = default_skill_rel_path
        self._baseline_behavioral_check = bool(baseline_behavioral_check)
        self._memory_root = Path(memory_root).resolve() if memory_root else None
        self._inner: Any | None = None
        self._missing_dependency = False

    @property
    def last_verdict(self) -> dict[str, Any] | None:
        return self._inner.last_verdict if self._inner is not None else None

    @property
    def history(self) -> list[dict[str, Any]]:
        return list(self._inner.history) if self._inner is not None else []

    def _ensure_inner(self) -> Any | None:
        if not _is_enabled() or self._missing_dependency:
            return None
        if self._inner is None:
            try:
                from agentbisect.evolution_gate import EvolutionVerificationGate
                from agentbisect.rail import EvolutionGateRail
                from agentbisect.runs import RunStore
            except ImportError:
                self._missing_dependency = True
                return None
            root = self._workspace or get_workspace() or os.environ.get("EVOLUTION_GATE_WORKSPACE")
            if bool(self._script_rel) != bool(self._cases):
                raise ValueError("script_rel and cases must both be provided for EvolutionVerificationGate")
            if not root and self._script_rel and self._cases:
                raise ValueError("Evolution gate requires an agent workspace or EVOLUTION_GATE_WORKSPACE")
            workspace = Path(root).resolve() if root else self._store_dir
            if self._script_rel and self._cases:
                inner_gate = EvolutionVerificationGate(
                    workspace,
                    self._script_rel,
                    self._cases,
                    memory_root=self._memory_root,
                )
                if self._baseline_behavioral_check:
                    gate: Any = _CallableGateAdapter(
                        workspace,
                        lambda _ws, pend: inner_gate.verify_with_baseline(pend),
                    )
                else:
                    gate = inner_gate
            else:
                gate = _CallableGateAdapter(workspace, self._eval_fn)
            store = RunStore(self._store_dir)
            self._inner = EvolutionGateRail(
                gate,
                store=store,
                skill_write_tools=self._skill_write_tools,
                default_skill_rel_path=self._default_skill_rel_path,
            )
        return self._inner

    def verify_pending(self, pending: Any) -> dict[str, Any]:
        if not _is_enabled():
            return {"allow_write": True, "skipped": True, "reason": "EVOLUTION_GATE=0"}
        inner = self._ensure_inner()
        if inner is None:
            return {
                "allow_write": False,
                "skipped": True,
                "reason": "missing_dependency:agentbisect",
                "error": _INSTALL_HINT,
            }
        return inner.verify_pending(pending)

    async def before_tool_call(self, ctx: Any) -> None:
        inner = self._ensure_inner()
        if inner is not None:
            await inner.before_tool_call(ctx)
