"""Zero-code-edit openJiuwen AgentBisectRail injector loaded via PYTHONPATH.

Activates only when AGENTBISECT_TRACE_DIR is set. Optionally blocks non-loopback
socket.connect calls when AGENTBISECT_OFFLINE=1, and installs missing external
dependency isolation stubs when AGENTBISECT_AUTO_STUB=1.
"""
from __future__ import annotations

from contextlib import redirect_stdout
import json
import os
import sys
from pathlib import Path

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", ""})


def _install_offline_guard() -> None:
    if os.environ.get("AGENTBISECT_OFFLINE", "").strip() != "1":
        return

    def _audit(event: str, args: tuple) -> None:
        if event == "socket.connect" and len(args) >= 2:
            addr = args[1]
            if isinstance(addr, tuple) and addr:
                host = str(addr[0]).lower()
                if host not in _LOOPBACK_HOSTS:
                    raise PermissionError(f"agentbisect offline mode blocked outbound connect to {host}")

    sys.addaudithook(_audit)


def _install_rail_shim() -> None:
    trace_dir = os.environ.get("AGENTBISECT_TRACE_DIR")
    if not trace_dir:
        return
    try:
        from openjiuwen.core.runner.runner import Runner
        from openjiuwen.core.single_agent.agents.react_agent import ReActAgent
        from openjiuwen.core.single_agent.base import BaseAgent

        from agentbisect.rail import AgentBisectRail
        from agentbisect.runs import Interventions, RunStore
    except Exception as exc:
        print(f"[agentbisect-shim] import error: {exc}", file=sys.stderr)
        return

    store = RunStore(Path(trace_dir))
    project = os.environ.get("AGENTBISECT_PROJECT", "external")

    def _build_interventions() -> Interventions | None:
        raw = os.environ.get("AGENTBISECT_INTERVENTIONS_JSON")
        if not raw:
            return None
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        return Interventions(**data)

    async def _ensure_rail(agent):
        if agent is None:
            return None
        existing = getattr(agent, "_agentbisect_rail", None)
        if existing is not None:
            return existing
        if not hasattr(agent, "register_rail"):
            return None
        ws_env = os.environ.get("AGENTBISECT_WORKSPACE")
        ws = Path(ws_env).resolve() if ws_env else Path.cwd().resolve()
        agent_id = getattr(getattr(agent, "card", None), "id", None) or agent.__class__.__name__
        rail = AgentBisectRail(
            store,
            project=project,
            agent_id=agent_id,
            workspace=ws,
            origin="external_shim",
            interventions=_build_interventions(),
            metadata={"shim_entry": os.environ.get("AGENTBISECT_SHIM_TAG", ""),
                      "investigation_id": os.environ.get("AGENTBISECT_INVESTIGATION_ID")},
        )
        await agent.register_rail(rail)
        setattr(agent, "_agentbisect_rail", rail)
        return rail

    def _wrap_invoke(cls) -> None:
        orig = cls.__dict__.get("invoke")
        if orig is None or getattr(orig, "_agentbisect_wrapped", False):
            return

        async def wrapped(self, inputs, session=None, **kwargs):
            await _ensure_rail(self)
            return await orig(self, inputs, session=session, **kwargs)

        wrapped._agentbisect_wrapped = True
        cls.invoke = wrapped

    def _wrap_stream(cls) -> None:
        orig = cls.__dict__.get("stream")
        if orig is None or getattr(orig, "_agentbisect_wrapped", False):
            return

        async def wrapped(self, inputs, session=None, **kwargs):
            await _ensure_rail(self)
            async for item in orig(self, inputs, session=session, **kwargs):
                yield item

        wrapped._agentbisect_wrapped = True
        cls.stream = wrapped

    _wrap_invoke(BaseAgent)
    _wrap_invoke(ReActAgent)
    _wrap_stream(BaseAgent)
    _wrap_stream(ReActAgent)

    orig_run_agent = Runner.__dict__.get("run_agent")
    if orig_run_agent is not None:
        orig_fn = orig_run_agent.__func__ if isinstance(orig_run_agent, classmethod) else orig_run_agent
        if not getattr(orig_fn, "_agentbisect_wrapped", False):
            async def wrapped_run_agent(cls, agent, inputs, **kwargs):
                if hasattr(agent, "register_rail"):
                    await _ensure_rail(agent)
                return await orig_fn(cls, agent, inputs, **kwargs)

            wrapped_run_agent._agentbisect_wrapped = True
            Runner.run_agent = classmethod(wrapped_run_agent)

    orig_run_stream = Runner.__dict__.get("run_agent_streaming")
    if orig_run_stream is not None:
        orig_stream_fn = orig_run_stream.__func__ if isinstance(orig_run_stream, classmethod) else orig_run_stream
        if not getattr(orig_stream_fn, "_agentbisect_wrapped", False):
            async def wrapped_run_stream(cls, agent, inputs, **kwargs):
                if hasattr(agent, "register_rail"):
                    await _ensure_rail(agent)
                async for item in orig_stream_fn(cls, agent, inputs, **kwargs):
                    yield item

            wrapped_run_stream._agentbisect_wrapped = True
            Runner.run_agent_streaming = classmethod(wrapped_run_stream)


def _install_auto_stub() -> None:
    if os.environ.get("AGENTBISECT_AUTO_STUB", "").strip() != "1":
        return
    try:
        from agentbisect.auto_stub import install_missing_dep_stubs

        ws_env = os.environ.get("AGENTBISECT_WORKSPACE", "").strip()
        ws = Path(ws_env).resolve() if ws_env else Path.cwd().resolve()
        log_env = os.environ.get("AGENTBISECT_AUTO_STUB_LOG", "").strip()
        log_path = Path(log_env) if log_env else None
        install_missing_dep_stubs(ws, log_path=log_path)
    except Exception as exc:
        print(f"[agentbisect-auto-stub] install error: {exc}", file=sys.stderr)


def _defer_rail():
    """Hook the actual import, including dynamic imports, without booting the SDK for plain scripts."""
    if not os.environ.get("AGENTBISECT_TRACE_DIR"):
        return
    if "openjiuwen" in sys.modules:
        with redirect_stdout(sys.stderr):
            _install_rail_shim()
        return
    from importlib.machinery import PathFinder

    class OnFrameworkImport:
        @staticmethod
        def find_spec(fullname, path=None, target=None):
            if fullname != "openjiuwen":
                return None
            spec = PathFinder.find_spec(fullname, path, target)
            if spec is None or spec.loader is None:
                return spec
            original = spec.loader

            class Loader:
                def create_module(self, spec):
                    return original.create_module(spec)

                def exec_module(self, module):
                    # Preserve subsequent reloads and the original loader's resource APIs.
                    module.__loader__ = spec.loader = original
                    with redirect_stdout(sys.stderr):
                        original.exec_module(module)
                        _install_rail_shim()

            spec.loader = Loader()
            return spec

    sys.meta_path.insert(sys.meta_path.index(PathFinder), OnFrameworkImport)


_install_offline_guard()
_defer_rail()
_install_auto_stub()
