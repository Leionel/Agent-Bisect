"""Use the installed JiuwenSwarm session coordinator and native local tracing.

Only called in a disposable worker, since the trace recorder is process-global.
The business workflow supplies the callables and their order, not the host.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4


def configure_host(root: Path | None, workspace: Path) -> None:
    os.environ["JIUWENSWARM_DATA_DIR"] = str(workspace)
    os.environ["JIUWENSWARM_HOME"] = str(workspace)
    if root is None:
        return
    # Explicitly selected local source bundle, never an arbitrary browser path.
    if (root / "swarm/jiuwenswarm/runtime/session").is_dir():
        paths = [root / sub for sub in ("swarm", "agent-protocol/e2a-python-sdk",
                 "agent-protocol/A4P-python-sdk", "agent-gateway", "extra")]
    elif (root / "jiuwenswarm/runtime/session").is_dir():
        paths = [root]
    else:
        raise ValueError("Expected a JiuwenSwarm checkout or an offline Swarm source bundle")
    sys.path[:0] = [str(p) for p in paths if p.is_dir()]


class Host:
    def __init__(self, workspace: Path):
        from jiuwenswarm.runtime.session.coordinator import RuntimeSessionCoordinator
        from jiuwenswarm.runtime.session.execution_registry import SessionExecutionRegistry
        from jiuwenswarm.common.paths import get_user_workspace_dir
        from jiuwenswarm.runtime_trace import lifecycle
        from jiuwenswarm.runtime_trace.config import RuntimeTraceSettings

        if get_user_workspace_dir().resolve() != workspace.resolve():
            raise RuntimeError("Swarm workspace isolation failed")
        self.workspace = workspace
        self.registry = SessionExecutionRegistry()
        self.coordinator = RuntimeSessionCoordinator(registry=self.registry)
        self.spans = []
        self.lifecycle = lifecycle
        self.recorder = lifecycle.attach_runtime_trace(
            role="worker", settings=RuntimeTraceSettings(enabled=True, slow_task_ms=0,
                                                         retention_days=1, exporter="none"))
        if self.recorder is None:
            raise RuntimeError("JiuwenSwarm native trace is unavailable")
        lifecycle.close_open_startup_root(outcome="success")

    async def dispatch_for(self, variant):
        from jiuwenswarm.runtime.session.model import SessionWorkKind, SessionExecutionState

        session = uuid4().hex
        await self.coordinator.register_session(session, "offline")

        async def dispatch(name, callback):
            request = uuid4().hex
            span = f"incident.{variant}.{name}"

            async def invoke():
                handle = self.recorder.start(span, level="root")
                try:
                    result = await callback()
                except BaseException:
                    self.recorder.end(handle, "error")
                    raise
                self.recorder.end(handle, "success")
                return result

            value = await self.coordinator.run_unary(
                session, request, SessionWorkKind.SESSION_MESSAGE, invoke)
            execution, = self.registry.select(session_id=session, request_id=request)
            if execution.state != SessionExecutionState.SUCCEEDED:
                raise RuntimeError("JiuwenSwarm did not complete the scheduled agent")
            self.spans.append({"name": span, "run_id": value["run_id"], "session_id": session,
                               "execution_id": execution.execution_id})
            return value

        return dispatch

    async def close(self):
        try:
            await self.coordinator.close()
        finally:
            self.lifecycle.start_shutdown_root()
            if not self.lifecycle.shutdown_runtime_trace():
                raise RuntimeError("JiuwenSwarm trace did not drain")

    def evidence(self):
        (path,) = (self.workspace / ".trace/runtime/worker").glob("*.sqlite3")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            rows = conn.execute("SELECT name,span_id,trace_id,outcome FROM span_records "
                                "WHERE name LIKE 'incident.%' ORDER BY start_ns").fetchall()
            conflicts = conn.execute("SELECT count(*) FROM conflicts").fetchone()[0]
        if (conflicts or len(rows) != len(self.spans) or
                len(set(r["execution_id"] for r in self.spans)) != len(rows)):
            raise RuntimeError("Unexpected JiuwenSwarm trace count or conflicts")
        for event, (name, span, trace, outcome) in zip(self.spans, rows, strict=True):
            if name != event["name"] or outcome != "success":
                raise RuntimeError("Host trace and scheduled work disagree")
            event.update(span_id=span, trace_id=trace)
        module = sys.modules[type(self.coordinator).__module__]
        return {"host": "JiuwenSwarm · RuntimeSessionCoordinator", "executions": self.spans,
                "coordinator_sha256": hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest(),
                "conflicts": conflicts, "exporter": "none"}
