"""Local checkpoint experiment. The planner is deterministic, not a billed LLM."""
from __future__ import annotations

import difflib
import hashlib
import json
import statistics
import tempfile
import time
from pathlib import Path

from .shadow_replay import ReplayLLMProxy, hash_messages_prefix

TOOLS = ("read_input", "validate", "aggregate", "read_cache", "price", "authorize", "deliver")


class LocalPlanner:
    async def invoke(self, messages, *, react_iteration):
        return TOOLS[react_iteration - 1]


def _execute(tool, state, root, use_cache, block_all):
    if tool == "read_input":
        state["items"] = json.loads((root / "items.json").read_text())
    elif tool == "validate":
        if not state["items"] or any(type(n) is not int or n < 0 for n in state["items"]):
            raise ValueError("Expected nonempty, nonnegative integer amounts")
        state["valid"] = True
    elif tool == "aggregate":
        state["subtotal"] = sum(state.pop("items"))
    elif tool == "read_cache":
        state["cached"] = int((root / "cache.txt").read_text())
    elif tool == "price":
        state["total"] = state["cached"] if use_cache else state["subtotal"]
    elif tool == "authorize":
        state["allowed"] = state["valid"] and not block_all
    elif tool == "deliver":
        filename = "receipt.json" if state["allowed"] else "rejection.json"
        payload = {"total": state["total"]} if state["allowed"] else {"rejected": True}
        (root / filename).write_text(json.dumps(payload), encoding="utf-8")
        state["artifact"] = filename
    else:
        raise ValueError("Unknown tool")


async def _run(root, inputs, params, checkpoint, original=None):
    root.mkdir()
    (root / "items.json").write_text(json.dumps(inputs))
    (root / "cache.txt").write_text(str(sum(inputs) + 15))
    start = time.perf_counter_ns()
    recorded = original["records"] if original else []
    proxy = ReplayLLMProxy(LocalPlanner(), recorded, diverge_at_iteration=checkpoint + 1)
    state, records, messages, executed = {}, [], [], []
    for step in range(1, len(TOOLS) + 1):
        messages.append({"role": "user", "content": json.dumps([step, state], sort_keys=True)})
        tool = await proxy.invoke(messages, react_iteration=step)
        records.append({"iteration": step, "messages_prefix_sha256": hash_messages_prefix(messages),
                        "response": tool})
        if original and step <= checkpoint:
            if proxy.hits != step:
                raise ValueError("Checkpoint prefix mismatch")
            saved = (original["root"] / f"{step}.json").read_bytes()
            if hashlib.sha256(saved).hexdigest() != recorded[step - 1]["state_hash"]:
                raise ValueError("Changed checkpoint")
            state = json.loads(saved)
        else:
            _execute(tool, state, root, **params)
            executed.append(tool)
        snapshot = json.dumps(state, sort_keys=True).encode()
        records[-1]["state_hash"] = hashlib.sha256(snapshot).hexdigest()
        if not original or step > checkpoint:
            (root / f"{step}.json").write_bytes(snapshot)
    artifact = state["artifact"]
    content = (root / artifact).read_text(encoding="utf-8")
    elapsed = (time.perf_counter_ns() - start) / 1e6
    return {"root": root, "records": records, "artifact": artifact, "content": content,
            "executed": executed, "planner_calls": proxy.live_calls, "prefix_hits": proxy.hits,
            "elapsed_ms": elapsed, "billed_calls": 0, "cost_cny": 0}


async def run_checkpoint_fork(*, checkpoint=4, use_cache=False, block_all=False,
                              items=None, repeats=3):
    """Compare original, full rerun and restored branch using identical local input."""
    if type(checkpoint) is not int or not 1 <= checkpoint <= 4:
        raise ValueError("请选择计价前的检查点 1–4")
    if type(repeats) is not int or not 1 <= repeats <= 10:
        raise ValueError("Invalid repeats")
    if type(use_cache) is not bool or type(block_all) is not bool:
        raise ValueError("Expected boolean intervention")
    items = [70, 32, 59] if items is None else items
    if not isinstance(items, list) or not 1 <= len(items) <= 1000 or any(
        type(n) is not int or not 0 <= n <= 10**9 for n in items
    ):
        raise ValueError("请输入 1–1000 个非负整数金额")
    default = {"use_cache": True, "block_all": False}
    params = {"use_cache": use_cache, "block_all": block_all}
    samples = {key: [] for key in ("original", "full", "fork")}
    with tempfile.TemporaryDirectory(prefix="ab_fork_") as td:
        for i in range(repeats + 1):
            root = Path(td)
            rows = {"original": await _run(root / f"base{i}", items, default, checkpoint)}
            for key in (("full", "fork") if i % 2 else ("fork", "full")):
                rows[key] = await _run(root / f"{key}{i}", items, params, checkpoint,
                                       rows["original"] if key == "fork" else None)
            if any(rows["full"][k] != rows["fork"][k] for k in ("artifact", "content")):
                raise RuntimeError("Restored output differs from full rerun")
            if i:
                for key, row in rows.items():
                    samples[key].append(row["elapsed_ms"])
    for key, row in rows.items():
        del row["root"], row["records"]
        row["elapsed_ms"] = round(statistics.median(samples[key]), 4)
    before, after = rows["original"], rows["fork"]
    diff = list(difflib.unified_diff([before["content"]], [after["content"]],
                                     before["artifact"], after["artifact"], lineterm=""))
    return {"mode": "local_tools", "checkpoint": checkpoint, "intervention": params,
            "runs": rows, "matches_full": True, "diff": diff, "samples_ms": samples,
            "saved_planner_calls": rows["full"]["planner_calls"] - after["planner_calls"],
            "saved_ms": round(rows["full"]["elapsed_ms"] - after["elapsed_ms"], 4),
            "saved_llm_calls": 0, "billed_calls": 0}
