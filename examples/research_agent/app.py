"""Independent minimal research-analysis openJiuwen agent.

This module intentionally lives outside src/agentbisect/ and contains ordinary
user code. AgentBisect integration is purely via AgentBisectRail + RunStore.
"""
from __future__ import annotations

import ast
import asyncio
import csv
import json
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from openjiuwen.core.foundation.llm import (
    AssistantMessage,
    ModelClientConfig,
    ModelRequestConfig,
    ToolCall,
)
from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent import (
    AgentCard,
    ReActAgent,
    ReActAgentConfig,
    create_agent_session,
)

from agentbisect.sdk import AgentBisectRail, Interventions, RunStore

_WORKSPACE: ContextVar[Path | None] = ContextVar("research_agent_workspace", default=None)


def _resolve_in_workspace(rel: str) -> Path:
    ws = _WORKSPACE.get()
    if ws is None:
        raise RuntimeError("No active workspace bound")
    target = (ws / rel).resolve()
    if not target.is_relative_to(ws.resolve()):
        raise ValueError(f"Path escapes workspace: {rel}")
    return target


def compute_stats(csv_path: str, use_cache: bool = True) -> dict[str, Any]:
    """Compute group means from CSV.

    Deliberate realistic bug: when use_cache=True, stats_cache.json is keyed
    only by filename rather than file contents/digest, so updating the CSV in
    place leaves stale stats behind.
    """
    ws = _WORKSPACE.get()
    assert ws is not None
    cache_file = ws / "stats_cache.json"
    cache_key = Path(csv_path).name
    if use_cache and cache_file.is_file():
        cache = json.loads(cache_file.read_text(encoding="utf-8"))
        if cache_key in cache:
            cached = dict(cache[cache_key])
            cached["from_cache"] = True
            return cached

    src = _resolve_in_workspace(csv_path)
    groups: dict[str, list[float]] = {}
    with src.open(encoding="utf-8", newline="") as fp:
        for row in csv.DictReader(fp):
            groups.setdefault(row["group"], []).append(float(row["value"]))
    control_mean = round(sum(groups["control"]) / len(groups["control"]), 4)
    treatment_mean = round(sum(groups["treatment"]) / len(groups["treatment"]), 4)
    result = {
        "file": cache_key,
        "n_control": len(groups["control"]),
        "n_treatment": len(groups["treatment"]),
        "control_mean": control_mean,
        "treatment_mean": treatment_mean,
        "diff": round(treatment_mean - control_mean, 4),
        "from_cache": False,
    }
    cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.is_file() else {}
    cache[cache_key] = {k: v for k, v in result.items() if k != "from_cache"}
    cache_file.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def write_report(report_path: str, title: str, body: str) -> dict[str, Any]:
    """Write a Markdown summary report inside the workspace."""
    dest = _resolve_in_workspace(report_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    text = f"# {title}\n\n{body}\n"
    dest.write_text(text, encoding="utf-8")
    return {"written": report_path, "bytes": len(text.encode("utf-8"))}


_REGISTERED_TOOLS: dict[str, LocalFunction] = {}


def _ensure_tools() -> list[ToolCard]:
    stats_card = ToolCard(
        id="research.compute_stats",
        name="compute_stats",
        description="Read a CSV file with columns sample_id,group,value and compute control/treatment means.",
        input_params={
            "type": "object",
            "properties": {
                "csv_path": {"type": "string"},
                "use_cache": {"type": "boolean", "default": True},
            },
            "required": ["csv_path"],
        },
    )
    report_card = ToolCard(
        id="research.write_report",
        name="write_report",
        description="Write a Markdown report summarizing the statistical findings.",
        input_params={
            "type": "object",
            "properties": {
                "report_path": {"type": "string"},
                "title": {"type": "string"},
                "body": {"type": "string"},
            },
            "required": ["report_path", "title", "body"],
        },
    )
    # The resource manager survives module reloads. The old callable would
    # read another module's ContextVar, even if its tool ID is identical.
    for card, func in ((stats_card, compute_stats), (report_card, write_report)):
        current = Runner.resource_mgr.get_tool(card.id)
        if current is not None and current is _REGISTERED_TOOLS.get(card.id):
            continue
        if current is not None:
            Runner.resource_mgr.remove_tool(card.id)
        tool = LocalFunction(card=card, func=func)
        Runner.resource_mgr.add_tool(tool)
        _REGISTERED_TOOLS[card.id] = tool
    return [stats_card, report_card]


def _parse_tool_payload(content: str) -> dict[str, Any] | None:
    try:
        obj = json.loads(content)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    try:
        obj = ast.literal_eval(content)
        if isinstance(obj, dict):
            return obj
    except (ValueError, SyntaxError):
        pass
    return None


class _DeterministicResearchModel:
    """Offline stub LLM that reads real tool outputs before writing report.md."""

    def __init__(self):
        self.step = 0
        self.last_tool_messages: list[str] = []
        self.model_client_config = ModelClientConfig(
            client_provider="OpenAI", api_key="sk-stub", api_base="http://127.0.0.1:9/v1"
        )
        self.model_config = ModelRequestConfig(model="research-stub-v1")

    async def invoke(self, messages: list[Any], tools: Any = None, **kwargs: Any) -> AssistantMessage:
        tool_msgs = [
            str(getattr(m, "content", m.get("content") if isinstance(m, dict) else ""))
            for m in messages
            if getattr(m, "role", m.get("role") if isinstance(m, dict) else None) == "tool"
        ]
        self.last_tool_messages = tool_msgs
        self.step += 1
        if self.step == 1:
            return AssistantMessage(
                content="",
                tool_calls=[
                    ToolCall(
                        id="call_stats",
                        type="function",
                        name="compute_stats",
                        arguments=json.dumps({"csv_path": "experiment.csv", "use_cache": True}),
                    )
                ],
            )
        if self.step == 2:
            stats = _parse_tool_payload(tool_msgs[-1]) if tool_msgs else None
            if not stats or "control_mean" not in stats:
                return AssistantMessage(content=f"Stats unavailable: {tool_msgs[-1] if tool_msgs else 'none'}")
            body = (
                f"- Control mean: {stats['control_mean']}\n"
                f"- Treatment mean: {stats['treatment_mean']}\n"
                f"- Difference: {stats['diff']}\n"
                f"- From cache: {stats.get('from_cache')}\n"
            )
            return AssistantMessage(
                content="",
                tool_calls=[
                    ToolCall(
                        id="call_report",
                        type="function",
                        name="write_report",
                        arguments=json.dumps(
                            {"report_path": "report.md", "title": "Experiment Summary", "body": body}
                        ),
                    )
                ],
            )
        return AssistantMessage(content="Report written to report.md.")

    async def stream(self, messages: list[Any], tools: Any = None, **kwargs: Any):
        yield await self.invoke(messages, tools=tools, **kwargs)


async def run_turn(
    workspace: Path | str,
    *,
    query: str = "请分析 experiment.csv 的对照组与实验组均值，并将结果写入 report.md。",
    mode: str = "stub",
    session_id: str = "research-session-1",
    store: RunStore | None = None,
    parent_run_id: str | None = None,
    origin: str = "live",
    interventions: Interventions | None = None,
    env_file: Path | None = None,
    provider: str | None = None,
) -> dict[str, Any]:
    """Run one turn of the independent research agent inside the given workspace."""
    ws = Path(workspace).resolve()
    cards = _ensure_tools()
    agent = ReActAgent(AgentCard(id="research-analyst", name="research-analyst", description="CSV stats agent"))
    agent.configure(
        ReActAgentConfig()
        .configure_prompt_template(
            [{"role": "system", "content": "你是科研数据分析助手。先调用 compute_stats 计算，再调用 write_report 写 report.md。"}]
        )
        .configure_max_iterations(6)
    )
    for card in cards:
        agent.ability_manager.add(card)

    model_label = "research-stub-v1"
    if mode == "stub":
        stub = _DeterministicResearchModel()
        agent._llm = stub
        agent._get_llm = lambda: stub
    elif mode == "live":
        from agentbisect.agent import configured_model
        model, info = configured_model(env_file or Path(".env"), provider)
        agent._llm = model
        agent._get_llm = lambda: model
        model_label = info["model"]
    else:
        raise ValueError(f"Unsupported mode: {mode}")

    rail = None
    if store is not None:
        rail = AgentBisectRail(
            store,
            project="research-analyst",
            agent_id=agent.card.id,
            workspace=ws,
            parent_run_id=parent_run_id,
            origin=origin,
            revisions={"model": model_label},
            interventions=interventions,
        )
        await agent.register_rail(rail)

    token = _WORKSPACE.set(ws)
    try:
        session = create_agent_session(session_id=session_id)
        result = await agent.invoke({"query": query}, session=session)
    finally:
        _WORKSPACE.reset(token)

    return {
        "result": result,
        "run_id": rail.last_run_id if rail else None,
        "meta": rail.last_run_meta if rail else None,
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--store", type=Path, default=Path(".agentbisect"))
    parser.add_argument("--mode", choices=("stub", "live"), default="stub")
    parser.add_argument("--session-id", default="research-cli-1")
    args = parser.parse_args()
    out = asyncio.run(
        run_turn(args.workspace, mode=args.mode, session_id=args.session_id, store=RunStore(args.store))
    )
    print(json.dumps({"run_id": out["run_id"], "status": (out["meta"] or {}).get("status")}, indent=2))
