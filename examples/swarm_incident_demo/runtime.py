"""Run the procurement pipeline through five openJiuwen ReAct agents."""

import argparse
import asyncio
import hashlib
import json
from functools import partial
from pathlib import Path
from types import ModuleType
from uuid import uuid4

from openjiuwen.core.foundation.llm import AssistantMessage, ModelClientConfig, ModelRequestConfig, ToolCall
from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent import AgentCard, ReActAgent, ReActAgentConfig, create_agent_session

from agentbisect.rail import AgentBisectRail
from agentbisect.runs import RunStore

from . import business
from .patches import VARIANTS, patch_source


_TASKS = {
    "planner": "Extract the order number, revision and reconciliation amount.",
    "collector": "Obtain the order lines from the cache or ERP.",
    "analyzer": "Sum the collected line amounts including any credits.",
    "reviewer": "Check the amount and revision against the purchase order.",
    "deliverer": "Prepare a local delivery receipt only as authorized by review.",
}


def _write(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")


class _ToolPlanner:
    """Offline model. Only the framework's LocalFunction can produce the handoff."""

    def __init__(self, tool_name, filename):
        self.tool_name = tool_name
        self.filename = filename
        self.model_client_config = ModelClientConfig(
            client_provider="OpenAI", api_key="unused", api_base="http://127.0.0.1:9/v1")
        self.model_config = ModelRequestConfig(model="procurement-stub-v1")
        self.called = False

    async def invoke(self, messages, **kwargs):
        if not self.called:
            self.called = True
            return AssistantMessage(content="", tool_calls=[
                ToolCall(id=f"call_{self.tool_name}", type="function", name=self.tool_name,
                         arguments=json.dumps({"source": self.filename}))
            ])
        return AssistantMessage(content=str(messages[-1].content))

    async def stream(self, messages, **kwargs):
        yield await self.invoke(messages, **kwargs)


async def _run_step(step, index, ws, source, parent, store, thread, revision, variant, live):
    name = step["name"]
    dest = f"{index:02}_{name}.json"
    session_id = uuid4().hex
    card = ToolCard(
        id=f"procurement.{name}.{session_id}", name=f"procurement_{name}", description=_TASKS[name],
        input_params={"type": "object", "properties": {"source": {"type": "string", "description": source}},
                      "required": ["source"]})
    input_path = ws / source

    def process(source: str):
        if source != input_path.name:
            raise ValueError("Unexpected handoff file")
        state = step["run"](json.loads(input_path.read_bytes()))
        _write(ws / dest, state)
        return json.dumps({"artifact": dest, "state": state}, sort_keys=True)

    prompt = f"{_TASKS[name]} Call {card.name} once with the given source. Return the tool receipt."
    if live:
        from agentbisect.agent import configured_model
        model, info = configured_model(Path(".env"), max_tokens=512)
        model_label = info["model"]
    else:
        model = _ToolPlanner(card.name, source)
        model_label = model.model_config.model_name
    agent = ReActAgent(AgentCard(id=name, name=name, description=_TASKS[name]))
    agent.configure(ReActAgentConfig(
        model_name=model_label, max_iterations=2, max_iterations_hard_limit=2, on_max_iterations="error",
        prompt_template=[{"role": "system", "content": prompt}]))
    agent.ability_manager.add(card)
    agent._llm = model
    agent._get_llm = lambda: model

    incoming = None
    if parent:
        incoming = {
            "id": f"{parent['agent_id']}_to_{name}", "source_run_id": parent["run_id"],
            "target_agent_id": name, "patch": {},
            "sent": {"artifact": source, "sha256": hashlib.sha256(input_path.read_bytes()).hexdigest()},
        }
    rail = AgentBisectRail(
        store, project="swarm-incident", workspace=ws, agent_id=name, thread_id=thread,
        parent_run_id=parent["run_id"] if parent else None, incoming=incoming,
        revisions={"model": model_label, "prompt": prompt, "tool": revision},
        origin="live" if live else "replay", metadata={"variant": variant, "rail_priority": 89})
    rail.priority = 89
    await agent.register_rail(rail)
    Runner.resource_mgr.add_tool(LocalFunction(card=card, func=process))
    try:
        result = await agent.invoke({"query": json.dumps({"source": source})},
                                    session=create_agent_session(session_id=session_id))
    finally:
        Runner.resource_mgr.remove_tool(card.id)
    meta = rail.last_run_meta
    if not meta or meta["status"] != "completed" or meta["error_count"]:
        raise RuntimeError(f"{name} failed to produce a completed trace: {rail.last_run_id}")
    events = store.load_run(meta["run_id"])["events"]
    tools = [event for event in events if event["kind"] == "tool"]
    if (len(tools) != 1 or tools[0]["name"] != card.name or tools[0]["payload"]["phase"] != "finish"
            or tools[0]["reads"] != [source] or tools[0]["writes"] != [dest]):
        raise RuntimeError(f"{name} did not record one verified file transformation: {meta['run_id']}")
    return {"agent_id": name, "run_id": meta["run_id"], "rail_priority": rail.priority,
            "input": source, "output": dest, "result": result,
            "model_calls": sum(event["kind"] == "model" for event in events)}


async def run_agents(output: Path, variant="baseline", *, case="incident", live=False, dispatch=None):
    """Run one trial in a fresh variant directory. An optional host dispatches each agent."""
    if type(live) is not bool:
        raise TypeError("live must be an explicit boolean")
    original = Path(business.__file__).read_text(encoding="utf-8")
    source = patch_source(original, variant)
    trial = Path(output).resolve() / variant
    # Compile only bundled code and known edits. Never load executable code from the output directory.
    policies = ModuleType("procurement")
    exec(compile(source, str(trial / "business.py"), "exec"), policies.__dict__)
    state = policies.initial_state(case)
    ws = trial / "workspace"
    ws.mkdir(parents=True, exist_ok=False)
    with (trial / "business.py").open("x", encoding="utf-8", newline="\n") as f:
        f.write(source)
    revision = hashlib.sha256(source.encode()).hexdigest()
    store = RunStore(trial / "store")
    thread = uuid4().hex
    agents = []
    filename = "input.json"
    _write(ws / filename, state)
    for index, step in enumerate(policies.make_steps(), start=1):
        callback = partial(_run_step, step, index, ws, filename, agents[-1] if agents else None,
                           store, thread, revision, variant, live)
        row = await dispatch(step["name"], callback) if dispatch else await callback()
        if row["agent_id"] != step["name"] or row["output"] != f"{index:02}_{step['name']}.json":
            raise RuntimeError(f"Dispatcher returned the wrong handoff for {step['name']}")
        agents.append(row)
        filename = row["output"]
    state = json.loads((ws / filename).read_bytes())
    report = {"state": state, "verdict": business.evaluator(state), "variant": variant,
              "mode": "live" if live else "stub", "thread_id": thread, "source_sha256": revision,
              "agents": agents, "run_ids": [agent["run_id"] for agent in agents]}
    _write(trial / "result.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--variant", choices=VARIANTS, default="baseline")
    parser.add_argument("--case", default="incident")
    parser.add_argument("--live", action="store_true", help="Opt in to billable model calls (5 agents, 2 rounds each)")
    print(json.dumps(asyncio.run(run_agents(**vars(parser.parse_args()))), ensure_ascii=False, indent=2))
