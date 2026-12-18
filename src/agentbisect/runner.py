"""Domain-agnostic Runner for Level-2 agentbisect.yaml manifests."""
from __future__ import annotations

import importlib
import inspect
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

import yaml

from .runs import Interventions, RunStore, clone_workspace


@dataclass
class Manifest:
    path: Path
    project: str
    description: str
    entry_kind: str
    entry_target: str
    seed_workspace: Path
    tools: dict[str, dict[str, Any]]
    watches: list[dict[str, Any]]
    protected_columns: tuple[str, ...] = ()
    title: str = ""
    modes: tuple[str,...] = ("stub","live")

    @property
    def root(self) -> Path:
        return self.path.parent

    @classmethod
    def load(cls, path: Path | str) -> "Manifest":
        p = Path(path).resolve(strict=True)
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("schema") != 1:
            raise ValueError(f"Unsupported manifest schema in {p}")
        entry = raw.get("entry") or {}
        state = raw.get("state") or {}
        seed = (p.parent / str(state.get("workspace", "."))).resolve()
        if not seed.is_dir():
            raise ValueError(f"Seed workspace directory not found: {seed}")
        return cls(
            path=p,
            project=str(raw["project"]),
            description=str(raw.get("description", "")),
            entry_kind=str(entry.get("kind", "python_callable")),
            entry_target=str(entry["target"]),
            seed_workspace=seed,
            tools=dict(raw.get("tools") or {}),
            watches=list(raw.get("watches") or []),
            protected_columns=tuple(raw.get("protected_columns") or ()),
            title=str(raw.get("title", raw["project"])),
            modes=tuple(raw.get("modes",["stub","live"])),
        )


def load_callable(manifest: Manifest) -> Callable[..., Any]:
    if manifest.entry_kind != "python_callable":
        raise ValueError(f"Unsupported entry kind: {manifest.entry_kind}")
    mod_name, sep, attr = manifest.entry_target.partition(":")
    if not sep or not mod_name or not attr:
        raise ValueError(f"Invalid python_callable target: {manifest.entry_target!r}")
    # Support projects whose package root is either the manifest dir or its ancestor.
    for candidate in (manifest.root, manifest.root.parent, manifest.root.parent.parent):
        s = str(candidate)
        if s not in sys.path:
            sys.path.insert(0, s)
    mod = importlib.import_module(mod_name)
    fn = getattr(mod, attr)
    if not callable(fn):
        raise ValueError(f"Target is not callable: {manifest.entry_target!r}")
    return fn


class GenericRunner:
    """Executes an arbitrary manifest inside isolated workspaces and records to RunStore."""

    def __init__(self, manifest: Manifest, store: RunStore):
        self.manifest = manifest
        self.store = store
        self.work_root = store.root / "workspaces" / manifest.project
        self.work_root.mkdir(parents=True, exist_ok=True)
        self._callable: Callable[..., Any] | None = None

    def _fn(self) -> Callable[..., Any]:
        if self._callable is None:
            self._callable = load_callable(self.manifest)
        return self._callable

    def allocate_workspace(self, source_workspace: Path | None = None, *, tag: str = "run") -> Path:
        src = (source_workspace or self.manifest.seed_workspace).resolve(strict=True)
        dest = self.work_root / f"{tag}-{uuid4().hex[:8]}"
        clone_workspace(src, dest)
        return dest

    async def execute(
        self,
        *,
        source_workspace: Path | None = None,
        mutator: Callable[[Path], dict[str, Any] | None] | None = None,
        mode: str = "stub",
        query: str | None = None,
        parent_run_id: str | None = None,
        origin: str = "live",
        interventions: Interventions | None = None,
        env_file: Path | None = None,
        provider: str | None = None,
        tag: str = "run",
    ) -> dict[str, Any]:
        if mode not in self.manifest.modes:
            raise ValueError('该项目未接入此运行模式')
        ws = self.allocate_workspace(source_workspace, tag=tag)
        mutation_info = mutator(ws) if mutator is not None else None

        fn = self._fn()
        sig = inspect.signature(fn)
        kwargs: dict[str, Any] = {}
        candidates = {
            "mode": mode,
            "query": query,
            "session_id": f"{self.manifest.project}-{uuid4().hex[:10]}",
            "store": self.store,
            "parent_run_id": parent_run_id,
            "origin": origin,
            "interventions": interventions,
            "env_file": env_file,
            "provider": provider,
        }
        accepts_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        for k, v in candidates.items():
            if v is not None and (accepts_varkw or k in sig.parameters):
                kwargs[k] = v

        for attempt in range(3 if mode == "live" else 1):
            try:
                res = fn(ws, **kwargs)
                if inspect.isawaitable(res):
                    res = await res
                break
            except Exception as exc:
                msg = repr(exc)
                transient = any(k in msg for k in ("APIConnectionError", "Timeout", "ConnectError", "Connection error"))
                if not transient or attempt >= 2 or mode != "live":
                    raise
                ws = self.allocate_workspace(source_workspace, tag=f"{tag}-retry{attempt + 1}")
                if mutator is not None:
                    mutation_info = mutator(ws)
        if not isinstance(res, dict) or not res.get("run_id"):
            raise RuntimeError("Target callable did not return a recorded run_id")
        return {
            "run_id": res["run_id"],
            "meta": res.get("meta") or self.store.load_run(res["run_id"])["meta"],
            "workspace": str(ws),
            "mutation": mutation_info,
        }
