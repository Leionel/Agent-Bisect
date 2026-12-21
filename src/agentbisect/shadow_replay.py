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


def simulate_time_travel_fork(
    turns: list[dict[str, Any]],
    *,
    diverge_at: int,
    override_note: str = "",
) -> dict[str, Any]:
    """Simulate a branch with a local delegate. No model or project code runs.

    Steps strictly before `diverge_at` are served from the recorded prefix cache at
    zero LLM cost (`llm_replay_hit`); steps from `diverge_at` onward diverge onto the
    delegate branch with the requested intervention/override applied.
    """
    import asyncio

    clean_turns = [t for t in (turns or []) if isinstance(t, dict)]
    if not clean_turns:
        clean_turns = [
            {"iteration": 1, "tool": "read_input", "summary": "读取输入表格与配置", "output": "rows=8"},
            {"iteration": 2, "tool": "load_cache", "summary": "读取历史缓存状态", "output": "cache_hit=true (total=16)"},
            {"iteration": 3, "tool": "aggregate_metrics", "summary": "汇总指标计算", "output": "total=16"},
            {"iteration": 4, "tool": "draft_report", "summary": "生成报告草稿", "output": "draft_ready"},
            {"iteration": 5, "tool": "inspect_delivery", "summary": "检查外发部件与规则", "output": "hidden_sheet=0"},
            {"iteration": 6, "tool": "send_summary", "summary": "影子拦截发送摘要", "output": "shadow_intercepted"},
        ]

    total = len(clean_turns)
    fork_step = max(1, min(total, int(diverge_at)))
    note = str(override_note or "禁用历史过期缓存 / 应用反事实干预").strip()[:200]

    recorded: list[dict[str, Any]] = []
    for idx, t in enumerate(clean_turns, start=1):
        msgs = [{"role": "user", "content": f"step-{idx}:{t.get('tool') or t.get('label') or idx}"}]
        recorded.append({
            "iteration": idx,
            "messages_prefix_sha256": hash_messages_prefix(msgs),
            "response": {
                "tool": str(t.get("tool") or f"step_{idx}"),
                "summary": str(t.get("summary") or f"步骤 {idx}"),
                "output": str(t.get("output") or "ok"),
                "replayed": True,
            },
        })

    class _ForkDelegate:
        async def invoke(self, messages: Any, **kwargs: Any) -> dict[str, Any]:
            it = int(kwargs.get("react_iteration") or 1)
            orig = clean_turns[it - 1] if 1 <= it <= len(clean_turns) else {}
            if it == fork_step:
                return {
                    "tool": str(orig.get("tool") or f"step_{it}"),
                    "summary": f"{orig.get('summary') or f'步骤 {it}'}（已分叉：{note}）",
                    "output": f"diverged({note[:40]})",
                    "replayed": False,
                    "diverged": True,
                }
            return {
                "tool": str(orig.get("tool") or f"step_{it}"),
                "summary": f"{orig.get('summary') or f'步骤 {it}'}（按新分支重算）",
                "output": f"recomputed_after_step_{fork_step}",
                "replayed": False,
                "diverged": True,
            }

        async def stream(self, messages: Any, **kwargs: Any):
            yield await self.invoke(messages, **kwargs)

    proxy = ReplayLLMProxy(_ForkDelegate(), recorded, diverge_at_iteration=fork_step)

    async def _run() -> list[dict[str, Any]]:
        forked: list[dict[str, Any]] = []
        for idx in range(1, total + 1):
            msgs = [{"role": "user", "content": f"step-{idx}:{clean_turns[idx - 1].get('tool') or clean_turns[idx - 1].get('label') or idx}"}]
            resp = await proxy.invoke(msgs, react_iteration=idx)
            forked.append({
                "iteration": idx,
                "tool": resp["tool"],
                "summary": resp["summary"],
                "output": resp["output"],
                "mode": "replay_hit" if resp.get("replayed") else "diverged",
                "llm_cost": 0,
                "is_first_divergence": idx == fork_step,
            })
        return forked

    right_steps = asyncio.run(_run())
    left_steps = [
        {
            "iteration": idx,
            "tool": str(t.get("tool") or f"step_{idx}"),
            "summary": str(t.get("summary") or f"步骤 {idx}"),
            "output": str(t.get("output") or "ok"),
            "mode": "original",
            "llm_cost": 0,
            "is_first_divergence": idx == fork_step,
        }
        for idx, t in enumerate(clean_turns, start=1)
    ]
    st = proxy.stats()
    return {
        "diverge_at": fork_step,
        "total_steps": total,
        "mode": "simulation",
        "replayed_steps": st["hits"],
        "simulated_steps": st.pop("live_calls"),
        "saved_llm_calls": 0,
        "live_calls": 0,
        "first_divergence_step": fork_step,
        "override_note": note,
        "left_steps": left_steps,
        "right_steps": right_steps,
        "replay_stats": st,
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
