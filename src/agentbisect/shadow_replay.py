"""L2 Shadow Dry-Run side-effect guardrail, lightweight ReplayLLMProxy, and -m entry builder.

Pure Python standard library: zero top-level openJiuwen imports, zero domain hardcoding.
Designed to plug directly into AgentBisectRail (rail.py) and trace_script (trace.py).
"""
from __future__ import annotations

import hashlib
import inspect
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_MODULE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _canonical_sha256(obj: Any) -> str:
    try:
        raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        raw = repr(obj)
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()


def hash_messages_prefix(messages: Any) -> str:
    """Compute a stable SHA-256 fingerprint for a sequence of LLM message objects/dicts."""
    normalized: list[dict[str, Any]] = []
    if isinstance(messages, (list, tuple)):
        for msg in messages:
            if isinstance(msg, dict):
                role = str(msg.get("role") or "")
                content = msg.get("content")
                tc = msg.get("tool_calls")
            else:
                role = str(getattr(msg, "role", "") or type(msg).__name__)
                content = getattr(msg, "content", None)
                tc = getattr(msg, "tool_calls", None)
            normalized.append({"role": role, "content": content, "tool_calls": tc})
    else:
        normalized.append({"raw": str(messages)})
    return _canonical_sha256(normalized)


class ShadowDryRunLedger:
    """Intercept external write tools, log full outbound payloads, and return controlled receipts."""

    def __init__(
        self,
        shadow_tools: dict[str, dict[str, Any]] | None = None,
        *,
        ledger_path: Path | str | None = None,
    ) -> None:
        self.shadow_tools: dict[str, dict[str, Any]] = {
            str(k): (dict(v) if isinstance(v, dict) else {"status": "shadow_accepted", "value": v})
            for k, v in (shadow_tools or {}).items()
        }
        self.ledger_path: Path | None = Path(ledger_path).resolve() if ledger_path is not None else None
        self.entries: list[dict[str, Any]] = []

    def should_shadow(self, tool_name: str) -> bool:
        return str(tool_name) in self.shadow_tools

    def intercept(
        self,
        tool_name: str,
        tool_args: dict[str, Any] | None = None,
        *,
        iteration: int | None = None,
        tool_call_id: str = "",
    ) -> dict[str, Any]:
        """Record an intercepted external tool call and return its synthetic receipt."""
        name = str(tool_name)
        if name not in self.shadow_tools:
            raise KeyError(f"Tool {name!r} is not configured for Shadow Dry-Run")
        args_copy = dict(tool_args) if isinstance(tool_args, dict) else {"raw_args": tool_args}
        receipt = dict(self.shadow_tools[name])
        entry = {
            "seq": len(self.entries) + 1,
            "utc": _utc_now(),
            "kind": "shadow_effect",
            "tool_name": name,
            "tool_call_id": str(tool_call_id or ""),
            "iteration": iteration,
            "tool_args": args_copy,
            "args_sha256": _canonical_sha256(args_copy),
            "synthetic_response": receipt,
        }
        self.entries.append(entry)
        if self.ledger_path is not None:
            self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
            with self.ledger_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        return receipt

    def summary(self) -> dict[str, Any]:
        tools_hit: list[str] = []
        for e in self.entries:
            if e["tool_name"] not in tools_hit:
                tools_hit.append(e["tool_name"])
        return {
            "intercepted_count": len(self.entries),
            "tools_intercepted": tools_hit,
            "ledger_path": str(self.ledger_path) if self.ledger_path is not None else None,
        }

    @staticmethod
    def read_ledger(ledger_path: Path | str) -> list[dict[str, Any]]:
        p = Path(ledger_path)
        if not p.is_file():
            return []
        rows: list[dict[str, Any]] = []
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
        return rows


class ReplayLLMProxy:
    """Lightweight non-streaming LLM replay proxy with strict prefix-hash verification.

    For `iteration < diverge_at_iteration`, returns recorded responses with zero latency
    and zero token cost ONLY when `(iteration, messages_prefix_sha256)` matches exactly.
    Any mismatch logs `replay_cache_miss` and falls back to the real delegate LLM.
    Streaming calls are forwarded directly to `delegate.stream`.
    """

    def __init__(
        self,
        delegate: Any,
        recorded_turns: list[dict[str, Any]],
        *,
        diverge_at_iteration: int | None = None,
    ) -> None:
        self._delegate = delegate
        self._diverge_at = int(diverge_at_iteration) if diverge_at_iteration is not None else None
        self._by_iter: dict[int, dict[str, Any]] = {}
        for row in recorded_turns or []:
            it = int(row["iteration"])
            self._by_iter[it] = dict(row)
        self._call_index = 0
        self.hits = 0
        self.misses = 0
        self.live_calls = 0
        self.events: list[dict[str, Any]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._delegate, name)

    async def invoke(self, messages: Any, **kwargs: Any) -> Any:
        self._call_index += 1
        iteration = int(kwargs.get("react_iteration") or self._call_index)
        prefix_sha = hash_messages_prefix(messages)

        can_replay = self._diverge_at is None or iteration < self._diverge_at
        if can_replay and iteration in self._by_iter:
            rec = self._by_iter[iteration]
            if rec.get("messages_prefix_sha256") == prefix_sha:
                self.hits += 1
                self.events.append({
                    "kind": "llm_replay_hit",
                    "iteration": iteration,
                    "messages_prefix_sha256": prefix_sha,
                })
                return rec["response"]
            self.misses += 1
            self.events.append({
                "kind": "replay_cache_miss",
                "iteration": iteration,
                "expected_sha": rec.get("messages_prefix_sha256"),
                "actual_sha": prefix_sha,
            })
        elif not can_replay:
            self.events.append({
                "kind": "replay_diverged",
                "iteration": iteration,
                "diverge_at_iteration": self._diverge_at,
            })

        self.live_calls += 1
        res = self._delegate.invoke(messages, **kwargs)
        if inspect.isawaitable(res):
            return await res
        return res

    async def stream(self, messages: Any, **kwargs: Any):
        """Pass streaming calls directly to the real delegate without buffering."""
        self.live_calls += 1
        async for chunk in self._delegate.stream(messages, **kwargs):
            yield chunk

    def stats(self) -> dict[str, Any]:
        return {
            "hits": self.hits,
            "misses": self.misses,
            "live_calls": self.live_calls,
            "events": list(self.events),
        }


def build_trace_command(
    python_exe: str,
    work_dir: Path | str,
    *,
    script_rel: str | None = None,
    module_name: str | None = None,
    script_args: list[str] | None = None,
) -> list[str]:
    """Build a safe subprocess command supporting either a script path or `-m module` entry."""
    has_script = bool(script_rel and str(script_rel).strip())
    has_module = bool(module_name and str(module_name).strip())
    if has_script == has_module:
        raise ValueError("Specify exactly one of script_rel or module_name")

    args = [str(a) for a in (script_args or [])]
    if has_module:
        mod = str(module_name).strip()
        if not _MODULE_NAME_RE.fullmatch(mod):
            raise ValueError(f"Invalid Python module name: {mod!r}")
        return [str(python_exe), "-X", "utf8", "-m", mod, *args]

    raw = Path(str(script_rel).strip())
    if raw.is_absolute() or ".." in raw.parts:
        raise ValueError(f"Invalid script_rel: {script_rel!r}")
    ws = Path(work_dir).resolve()
    target = (ws / raw).resolve()
    if not target.is_relative_to(ws) or not target.is_file():
        raise ValueError(f"Script not found inside workspace: {script_rel!r}")
    return [str(python_exe), "-X", "utf8", str(target), *args]
