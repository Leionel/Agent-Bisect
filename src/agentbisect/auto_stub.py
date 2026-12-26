"""Automatic isolation stubbing for missing external dependencies (pure stdlib).

Installs a low-priority MetaPathFinder at the tail of ``sys.meta_path`` so that
uninstalled third-party SDK imports inside a traced workspace can be recorded
and transparently stubbed without touching target repositories or swallowing
stdlib, framework, workspace-local, or runtime errors.
"""
from __future__ import annotations

import atexit
import importlib
import importlib.abc
import importlib.machinery
import json
import os
import sys
import threading
import types
from pathlib import Path
from typing import Any, Callable, Iterable

from .security_utils import atomic_write_text

DEFAULT_DENY_MODULES: frozenset[str] = frozenset({
    "agentbisect",
    "openjiuwen",
    "pytest",
    "_pytest",
    "pydantic",
    "sqlalchemy",
    "mcp",
    "starlette",
    "uvicorn",
})

_PROTECTED_PATH_PARTS: frozenset[str] = frozenset({"site-packages", "dist-packages"})
_SELF_FILE: Path = Path(__file__).resolve()
_IMPORTLIB_DIR: Path | None = (
    Path(importlib.__file__).resolve().parent
    if getattr(importlib, "__file__", None)
    else None
)


def _is_path_within(path: Path, root: Path) -> bool:
    """Case-normalized containment check compatible with Windows and POSIX."""
    try:
        p_norm = Path(os.path.normcase(str(path)))
        r_norm = Path(os.path.normcase(str(root)))
        return p_norm.is_relative_to(r_norm)
    except ValueError:
        return False


def _has_site_packages_part(path: Path) -> bool:
    return any(part.lower() in _PROTECTED_PATH_PARTS for part in path.parts)


def _discover_workspace_modules(workspace_root: Path) -> set[str]:
    """Scan workspace_root and workspace_root/src for top-level packages and .py modules."""
    found: set[str] = set()
    for base in (workspace_root, workspace_root / "src"):
        if not base.is_dir():
            continue
        try:
            entries = list(base.iterdir())
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if name.startswith(".") or name == "__pycache__":
                continue
            if entry.is_dir():
                if name.isidentifier():
                    found.add(name)
            elif entry.is_file() and entry.suffix == ".py":
                stem = entry.stem
                if stem.isidentifier():
                    found.add(stem)
    return found


def _is_dynamic_workspace_top_level(workspace_root: Path, top_level: str) -> bool:
    """Check whether top_level currently exists as a directory or .py file in workspace."""
    if not top_level or not top_level.isidentifier():
        return False
    for base in (workspace_root, workspace_root / "src"):
        if (base / top_level).is_dir() or (base / f"{top_level}.py").is_file():
            return True
    return False


class _StubTracker:
    """Thread-safe recorder for stubbed modules, attribute accesses, and calls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: dict[str, dict[str, Any]] = {}

    def record_module(self, module_name: str) -> None:
        with self._lock:
            if module_name not in self._records:
                self._records[module_name] = {
                    "module": module_name,
                    "attributes": [],
                    "_attr_seen": set(),
                    "call_count": 0,
                }

    def record_attribute(self, module_name: str, attr_path: str) -> None:
        with self._lock:
            rec = self._records.get(module_name)
            if rec is None:
                rec = {
                    "module": module_name,
                    "attributes": [],
                    "_attr_seen": set(),
                    "call_count": 0,
                }
                self._records[module_name] = rec
            if attr_path and attr_path not in rec["_attr_seen"]:
                rec["_attr_seen"].add(attr_path)
                rec["attributes"].append(attr_path)

    def record_call(self, module_name: str) -> None:
        with self._lock:
            rec = self._records.get(module_name)
            if rec is None:
                rec = {
                    "module": module_name,
                    "attributes": [],
                    "_attr_seen": set(),
                    "call_count": 0,
                }
                self._records[module_name] = rec
            rec["call_count"] += 1

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "module": rec["module"],
                    "attributes": list(rec["attributes"]),
                    "call_count": int(rec["call_count"]),
                }
                for rec in self._records.values()
            ]


class _AutoStubBase:
    """Safe base class injected via __mro_entries__ when subclassing a stub symbol."""

    _stub_origin: AutoStubObject | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        origin = getattr(type(self), "_stub_origin", None)
        if origin is not None:
            origin._record_call()

    def __init_subclass__(cls, **kwargs: Any) -> None:
        try:
            super().__init_subclass__(**kwargs)
        except TypeError:
            super().__init_subclass__()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        origin = getattr(type(self), "_stub_origin", None)
        if origin is None:
            raise AttributeError(name)
        return origin._get_child(name)


class AutoStubObject:
    """Controllable recursive recording stub with decorator passthrough."""

    def __init__(
        self,
        *,
        module_name: str,
        qualname: str,
        tracker: _StubTracker,
    ) -> None:
        self._module_name = module_name
        self._qualname = qualname
        self._tracker = tracker
        self._children: dict[str, AutoStubObject] = {}
        self._base_class: type | None = None

    def _rel_attr(self, child_qualname: str) -> str:
        prefix = f"{self._module_name}."
        if child_qualname.startswith(prefix):
            return child_qualname[len(prefix):]
        return child_qualname

    def _record_call(self) -> None:
        self._tracker.record_call(self._module_name)

    def _get_child(self, name: str) -> AutoStubObject:
        child_qualname = f"{self._qualname}.{name}"
        self._tracker.record_attribute(self._module_name, self._rel_attr(child_qualname))
        child = self._children.get(name)
        if child is None:
            child = AutoStubObject(
                module_name=self._module_name,
                qualname=child_qualname,
                tracker=self._tracker,
            )
            self._children[name] = child
        return child

    def _as_base_class(self) -> type:
        if self._base_class is None:
            leaf = self._qualname.rsplit(".", 1)[-1]
            safe_name = leaf if leaf.isidentifier() else "AutoStubBaseClass"
            self._base_class = type(
                safe_name,
                (_AutoStubBase,),
                {
                    "__module__": self._module_name,
                    "_stub_origin": self,
                },
            )
        return self._base_class

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        return self._get_child(name)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self._record_call()
        # Decorator transparency: preserve real callables untouched in both
        # @ext.tool and @ext.tool(name="x") patterns.
        if (
            len(args) == 1
            and not kwargs
            and callable(args[0])
            and not isinstance(args[0], AutoStubObject)
        ):
            return args[0]
        return AutoStubObject(
            module_name=self._module_name,
            qualname=f"{self._qualname}()",
            tracker=self._tracker,
        )

    def __mro_entries__(self, bases: tuple[Any, ...]) -> tuple[type, ...]:
        return (self._as_base_class(),)

    def __getitem__(self, key: Any) -> AutoStubObject:
        return AutoStubObject(
            module_name=self._module_name,
            qualname=f"{self._qualname}[{key!r}]",
            tracker=self._tracker,
        )

    def __bool__(self) -> bool:
        return False

    def __len__(self) -> int:
        return 0

    def __iter__(self) -> Any:
        return iter(())

    def __contains__(self, item: Any) -> bool:
        return False

    def __enter__(self) -> AutoStubObject:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        return False

    async def __aenter__(self) -> AutoStubObject:
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        return False

    def __await__(self) -> Any:
        async def _noop() -> AutoStubObject:
            return self

        return _noop().__await__()

    def __or__(self, other: Any) -> AutoStubObject:
        return self

    def __ror__(self, other: Any) -> AutoStubObject:
        return self

    def __repr__(self) -> str:
        return f"<AutoStubObject {self._qualname!r}>"

    def __str__(self) -> str:
        return f"<AutoStubObject {self._qualname!r}>"


class AutoStubModule(types.ModuleType):
    """Stub module recording attribute lookups and serving AutoStubObject values."""

    def __init__(self, fullname: str, tracker: _StubTracker) -> None:
        super().__init__(fullname)
        self.__path__ = []
        self.__package__ = fullname
        self.__file__ = f"<agentbisect-auto-stub:{fullname}>"
        self._stub_tracker = tracker
        self._stub_children: dict[str, AutoStubObject] = {}

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(f"module {self.__name__!r} has no attribute {name!r}")
        self._stub_tracker.record_attribute(self.__name__, name)
        child = self._stub_children.get(name)
        if child is None:
            child = AutoStubObject(
                module_name=self.__name__,
                qualname=f"{self.__name__}.{name}",
                tracker=self._stub_tracker,
            )
            self._stub_children[name] = child
        return child


class MissingDepStubLoader(importlib.abc.Loader):
    """Loader creating AutoStubModule instances for missing external modules."""

    def __init__(self, finder: MissingDepStubFinder) -> None:
        self._finder = finder

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> types.ModuleType:
        return self._finder._create_stub_module(spec.name)

    def exec_module(self, module: types.ModuleType) -> None:
        if isinstance(module, AutoStubModule):
            module.__path__ = []
            module.__package__ = module.__name__


class MissingDepStubFinder(importlib.abc.MetaPathFinder):
    """Tail MetaPathFinder that stubs only missing external imports from workspace code."""

    def __init__(
        self,
        workspace_root: Path,
        *,
        deny_modules: Iterable[str] | None = None,
        local_modules: Iterable[str] | None = None,
        scope_to_workspace: bool = True,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.deny_modules: frozenset[str] = frozenset(
            DEFAULT_DENY_MODULES
            | {str(m).split(".", 1)[0] for m in (deny_modules or ()) if str(m).strip()}
        )
        self.local_modules: frozenset[str] = (
            frozenset(local_modules)
            if local_modules is not None
            else frozenset(_discover_workspace_modules(self.workspace_root))
        )
        self.scope_to_workspace = bool(scope_to_workspace)
        self.tracker = _StubTracker()
        self.created_modules: set[str] = set()
        self._in_find_spec = False

    def _is_protected_module(self, fullname: str, path: Any) -> bool:
        if not fullname:
            return True
        top_level = fullname.split(".", 1)[0]
        if (
            top_level in sys.stdlib_module_names
            or top_level in sys.builtin_module_names
            or top_level in {"builtins", "__main__"}
        ):
            return True
        if top_level in self.deny_modules:
            return True
        if top_level in self.local_modules or _is_dynamic_workspace_top_level(
            self.workspace_root, top_level
        ):
            return True
        # Never stub submodules belonging to an existing workspace package on disk.
        if path is not None:
            for entry in path:
                try:
                    resolved = Path(entry).resolve()
                except (TypeError, OSError, ValueError):
                    continue
                if _is_path_within(resolved, self.workspace_root) and not _has_site_packages_part(
                    resolved
                ):
                    return True
        if "." in fullname:
            parent_name = fullname.rpartition(".")[0]
            parent_mod = sys.modules.get(parent_name)
            if parent_mod is not None and not isinstance(parent_mod, AutoStubModule):
                parent_file = getattr(parent_mod, "__file__", None)
                if isinstance(parent_file, str) and parent_file:
                    try:
                        resolved_parent = Path(parent_file).resolve()
                    except (OSError, ValueError):
                        resolved_parent = None
                    if (
                        resolved_parent is not None
                        and _is_path_within(resolved_parent, self.workspace_root)
                        and not _has_site_packages_part(resolved_parent)
                    ):
                        return True
        return False

    def _is_caller_in_scope(self) -> bool:
        if not self.scope_to_workspace:
            return True
        try:
            frame = sys._getframe(1)
        except (AttributeError, ValueError):
            return False
        while frame is not None:
            filename = frame.f_code.co_filename or ""
            if filename.startswith("<frozen importlib"):
                frame = frame.f_back
                continue
            if filename == "<string>":
                return True
            if filename.startswith("<") and filename.endswith(">"):
                return False
            try:
                resolved = Path(filename).resolve()
            except (OSError, ValueError):
                return False
            if os.path.normcase(str(resolved)) == os.path.normcase(str(_SELF_FILE)):
                frame = frame.f_back
                continue
            if _IMPORTLIB_DIR is not None and _is_path_within(resolved, _IMPORTLIB_DIR):
                frame = frame.f_back
                continue
            if _has_site_packages_part(resolved):
                return False
            return _is_path_within(resolved, self.workspace_root)
        return False

    def _create_stub_module(self, fullname: str) -> AutoStubModule:
        self.tracker.record_module(fullname)
        self.created_modules.add(fullname)
        return AutoStubModule(fullname, self.tracker)

    def find_spec(
        self,
        fullname: str,
        path: Any = None,
        target: Any = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if self._in_find_spec:
            return None
        self._in_find_spec = True
        try:
            if self._is_protected_module(fullname, path):
                return None
            if not self._is_caller_in_scope():
                return None
            return importlib.machinery.ModuleSpec(
                name=fullname,
                loader=MissingDepStubLoader(self),
                is_package=True,
            )
        finally:
            self._in_find_spec = False


_ACTIVE_FINDER: MissingDepStubFinder | None = None
_ACTIVE_LOG_PATH: Path | None = None
_ACTIVE_ATEXIT_CB: Callable[[], None] | None = None


def get_stub_report() -> list[dict[str, Any]]:
    """Return an auditable list of stubbed modules, attributes accessed, and call counts."""
    if _ACTIVE_FINDER is None:
        return []
    return _ACTIVE_FINDER.tracker.snapshot()


def flush_stub_log(log_path: Path | str | None = None) -> Path | None:
    """Atomically write the current stub report JSON to log_path."""
    target_raw = log_path if log_path is not None else _ACTIVE_LOG_PATH
    if target_raw is None:
        return None
    target = Path(target_raw)
    payload = json.dumps(get_stub_report(), ensure_ascii=False, indent=2)
    atomic_write_text(target, payload)
    return target


def install_missing_dep_stubs(
    workspace_root: Path | str,
    *,
    log_path: Path | str | None = None,
    deny_modules: Iterable[str] | None = None,
    scope_to_workspace: bool = True,
) -> MissingDepStubFinder:
    """Install MissingDepStubFinder at the tail of sys.meta_path."""
    global _ACTIVE_FINDER, _ACTIVE_LOG_PATH, _ACTIVE_ATEXIT_CB
    if _ACTIVE_FINDER is not None:
        uninstall_missing_dep_stubs()

    finder = MissingDepStubFinder(
        Path(workspace_root).resolve(),
        deny_modules=deny_modules,
        scope_to_workspace=scope_to_workspace,
    )
    sys.meta_path.append(finder)
    _ACTIVE_FINDER = finder
    _ACTIVE_LOG_PATH = Path(log_path) if log_path is not None else None

    if _ACTIVE_LOG_PATH is not None:
        captured_path = _ACTIVE_LOG_PATH

        def _flush_on_exit() -> None:
            try:
                flush_stub_log(captured_path)
            except Exception as exc:
                print(f"[agentbisect-auto-stub] flush error: {exc}", file=sys.stderr)

        _ACTIVE_ATEXIT_CB = _flush_on_exit
        atexit.register(_flush_on_exit)
    else:
        _ACTIVE_ATEXIT_CB = None

    return finder


def uninstall_missing_dep_stubs(*, purge_stub_modules: bool = True) -> None:
    """Remove the installed MissingDepStubFinder and unregister its atexit hook."""
    global _ACTIVE_FINDER, _ACTIVE_LOG_PATH, _ACTIVE_ATEXIT_CB
    finder = _ACTIVE_FINDER
    cb = _ACTIVE_ATEXIT_CB
    _ACTIVE_FINDER = None
    _ACTIVE_LOG_PATH = None
    _ACTIVE_ATEXIT_CB = None

    if cb is not None:
        try:
            atexit.unregister(cb)
        except Exception:
            pass

    if finder is not None:
        sys.meta_path[:] = [f for f in sys.meta_path if f is not finder]
        if purge_stub_modules:
            for mod_name in list(finder.created_modules):
                mod = sys.modules.get(mod_name)
                if isinstance(mod, AutoStubModule):
                    sys.modules.pop(mod_name, None)
