"""FlightEvolutionGateRail: openJiuwen agent-plugin rail wrapping EvolutionGateRail.

Priority 88 (runs ahead of openJiuwen's EvolutionInterruptRail at priority 89) to
verify proposed SKILL.md / agent self-evolution writes inside an isolated sandbox
before approval or persistence.

Set EVOLUTION_GATE=0 to disable gating with zero side effects.
Set FLIGHT_RECORDER_DIR to customize the RunStore directory for verdict logs.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Sequence

from openjiuwen.harness.rails.base import DeepAgentRail

from agentbisect.evolution_gate import EvolutionVerificationGate, PendingSkillChange
from agentbisect.rail import EvolutionGateRail
from agentbisect.runs import RunStore
from agentbisect.sanitize import scan_for_secrets


def _is_enabled() -> bool:
    return os.environ.get("EVOLUTION_GATE", "1").strip().lower() not in {"0", "false", "no", "off"}


def _default_safety_eval(sandbox_dir: Path, pending: PendingSkillChange) -> dict[str, Any]:
    """Default zero-API evaluator when no domain eval_fn is supplied.

    Checks that the proposed skill write is non-empty and contains no secret/PII
    leaks. Returns a conservative baseline/candidate score pair so callers with
    real regression suites can override ``eval_fn``.
    """
    text = pending.proposed_content or ""
    findings = scan_for_secrets(text)
    if findings:
        return {
            "passed": False,
            "score": 0.0,
            "reason": f"secret_detected:{findings[0]}",
            "findings": findings,
        }
    return {
        "passed": bool(text.strip()),
        "score": 1.0 if text.strip() else 0.0,
        "reason": "ok" if text.strip() else "empty_skill_content",
    }


class FlightEvolutionGateRail(DeepAgentRail):
    """Pre-approval self-evolution gate rail (priority=88) for openJiuwen plugins."""

    priority = 88

    def __init__(
        self,
        workspace: Path | str | None = None,
        *,
        store_dir: Path | str | None = None,
        eval_fn: Callable[[Path, PendingSkillChange], dict[str, Any]] | None = None,
        min_gain: float = 0.0,
        skill_write_tools: Sequence[str] | None = None,
        default_skill_rel_path: str = "SKILL.md",
    ) -> None:
        super().__init__()
        env_ws = os.environ.get("EVOLUTION_GATE_WORKSPACE")
        self._workspace = Path(workspace or env_ws or Path.cwd()).resolve()
        env_dir = os.environ.get("FLIGHT_RECORDER_DIR")
        self._store_dir = Path(store_dir or env_dir or (Path.home() / ".agentbisect" / "flight-recorder"))
        self._eval_fn = eval_fn or _default_safety_eval
        self._min_gain = min_gain
        self._skill_write_tools = skill_write_tools
        self._default_skill_rel_path = default_skill_rel_path
        self._inner: EvolutionGateRail | None = None

    @property
    def last_verdict(self) -> dict[str, Any] | None:
        return self._inner.last_verdict if self._inner is not None else None

    @property
    def history(self) -> list[dict[str, Any]]:
        return list(self._inner.history) if self._inner is not None else []

    def _ensure_inner(self) -> EvolutionGateRail | None:
        if not _is_enabled():
            return None
        if self._inner is None:
            gate = EvolutionVerificationGate(
                self._workspace,
                eval_fn=self._eval_fn,
                min_gain=self._min_gain,
            )
            store = RunStore(self._store_dir)
            self._inner = EvolutionGateRail(
                gate,
                store=store,
                skill_write_tools=self._skill_write_tools,
                default_skill_rel_path=self._default_skill_rel_path,
            )
        return self._inner

    def verify_pending(self, pending: PendingSkillChange) -> dict[str, Any]:
        if not _is_enabled():
            return {"allow_write": True, "skipped": True, "reason": "EVOLUTION_GATE=0"}
        inner = self._ensure_inner()
        assert inner is not None
        return inner.verify_pending(pending)

    async def before_tool_call(self, ctx: Any) -> None:
        inner = self._ensure_inner()
        if inner is not None:
            await inner.before_tool_call(ctx)
