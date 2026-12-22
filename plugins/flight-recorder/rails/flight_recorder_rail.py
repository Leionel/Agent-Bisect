"""FlightRecorderRail: openJiuwen agent-plugin rail wrapping AgentBisectRail.

Set FLIGHT_RECORDER=0 to disable recording with zero side effects.
Set FLIGHT_RECORDER_DIR to customize the output RunStore directory.
Set FLIGHT_RECORDER_WORKSPACE to specify the workspace root when no agent workspace is active.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from openjiuwen.core.sys_operation.cwd import get_workspace
from openjiuwen.harness.rails.base import DeepAgentRail


def _is_enabled() -> bool:
    return os.environ.get("FLIGHT_RECORDER", "1").strip().lower() not in {"0", "false", "no", "off"}


class FlightRecorderRail(DeepAgentRail):
    """Persist run.json, events.jsonl, tool schemas, and workspace diffs per invoke."""

    priority = 100

    def __init__(
        self,
        store_dir: Path | str | None = None,
        *,
        project: str = "flight-recorder",
        workspace: Path | str | None = None,
    ) -> None:
        super().__init__()
        env_dir = os.environ.get("FLIGHT_RECORDER_DIR")
        resolved_dir = Path(store_dir or env_dir or (Path.home() / ".agentbisect" / "flight-recorder"))
        self._store_dir = resolved_dir
        self._project = project
        self._workspace = Path(workspace).resolve() if workspace is not None else None
        self._agent: Any | None = None
        self._inner: Any | None = None
        self._missing_dependency = False

    @property
    def last_run_id(self) -> str | None:
        return self._inner.last_run_id if self._inner is not None else None

    @property
    def last_run_meta(self) -> dict[str, Any] | None:
        return self._inner.last_run_meta if self._inner is not None else None

    def _ensure_inner(self, agent: Any | None = None) -> Any | None:
        if not _is_enabled() or self._missing_dependency:
            return None
        if self._inner is None:
            try:
                from agentbisect.rail import AgentBisectRail
                from agentbisect.runs import RunStore
            except ImportError:
                self._missing_dependency = True
                return None
            target_agent = agent or self._agent
            agent_id = getattr(getattr(target_agent, "card", None), "id", None) or (
                target_agent.__class__.__name__ if target_agent is not None else self._project
            )
            store = RunStore(self._store_dir)
            root = (
                self._workspace
                or getattr(target_agent, "workspace", None)
                or get_workspace()
                or os.environ.get("FLIGHT_RECORDER_WORKSPACE")
            )
            ws = Path(root).resolve() if root else None
            self._inner = AgentBisectRail(
                store,
                project=self._project,
                agent_id=agent_id,
                workspace=ws,
                origin="plugin_flight_recorder",
            )
        return self._inner

    def init(self, agent: Any) -> None:
        self._agent = agent
        inner = self._ensure_inner(agent)
        if inner is not None and hasattr(inner, "init"):
            inner.init(agent)

    def uninit(self, agent: Any) -> None:
        inner = self._inner
        try:
            if inner is not None and hasattr(inner, "uninit"):
                inner.uninit(agent)
        finally:
            self._inner = None
            self._agent = None

    async def before_invoke(self, ctx: Any) -> None:
        inner = self._ensure_inner()
        if inner is not None:
            await inner.before_invoke(ctx)

    async def after_invoke(self, ctx: Any) -> None:
        if self._inner is not None and _is_enabled():
            await self._inner.after_invoke(ctx)

    async def before_model_call(self, ctx: Any) -> None:
        if self._inner is not None and _is_enabled():
            await self._inner.before_model_call(ctx)

    async def after_model_call(self, ctx: Any) -> None:
        if self._inner is not None and _is_enabled():
            await self._inner.after_model_call(ctx)

    async def on_model_exception(self, ctx: Any) -> None:
        if self._inner is not None and _is_enabled():
            await self._inner.on_model_exception(ctx)

    async def before_tool_call(self, ctx: Any) -> None:
        if self._inner is not None and _is_enabled():
            await self._inner.before_tool_call(ctx)

    async def after_tool_call(self, ctx: Any) -> None:
        if self._inner is not None and _is_enabled():
            await self._inner.after_tool_call(ctx)

    async def on_tool_exception(self, ctx: Any) -> None:
        if self._inner is not None and _is_enabled():
            await self._inner.on_tool_exception(ctx)
