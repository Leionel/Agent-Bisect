"""Two locally scheduled openJiuwen agents with a deterministic model and real tools."""
import asyncio
import json
from pathlib import Path
import runpy
import shutil
import sys
from uuid import uuid4


def offline(event, args):
    # The Proactor event loop on Windows needs a local socket pair.
    if event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] in ("127.0.0.1", "::1"):
        return
    if event in ("socket.connect", "socket.sendto", "socket.getaddrinfo"):
        raise RuntimeError("External connections disabled")


async def investigate():
    from agentbisect.sdk import AgentBisectRail, RunStore, export_repro_test_package
    from openjiuwen.core.foundation.llm import AssistantMessage, ModelClientConfig, ModelRequestConfig, ToolCall
    from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
    from openjiuwen.core.runner import Runner
    from openjiuwen.core.single_agent import AgentCard, ReActAgent, ReActAgentConfig, create_agent_session

    class OfflineModel:
        model_client_config = ModelClientConfig(
            client_provider="OpenAI", api_key="unused", api_base="http://127.0.0.1:9/v1")
        model_config = ModelRequestConfig(model="offline")
        calls = 0

        async def invoke(self, messages, **kwargs):
            self.calls += 1
            if self.calls == 1:
                call = ToolCall(id="call_" + name, type="function", name=name,
                                arguments=json.dumps({"source": source_file}))
                return AssistantMessage(content="", tool_calls=[call])
            return AssistantMessage(content=str(messages[-1].content))

        async def stream(self, messages, **kwargs):
            yield await self.invoke(messages, **kwargs)

    fixed = Path(shutil.copytree("buggy", "fixed")) / "handoff.py"
    fixed.write_text(fixed.read_text("utf8").replace('{"units": request["units"]}', 'dict(request)'),
                     encoding="utf8")
    store = RunStore(Path("records"))
    result = {}
    for variant in ("buggy", "fixed"):
        ws = Path("receipts") / variant
        ws.mkdir(parents=True)
        project = Path(variant)
        child = json.loads((project / "requests.json").read_bytes())[0]
        (ws / "request.json").write_text(json.dumps(child), encoding="utf8")
        handlers = {name: runpy.run_path(str(project / file))[name]
                    for name, file in (("collect", "handoff.py"), ("bill", "billing.py"))}
        thread = uuid4().hex
        parent = None
        runs = []
        for name, source_file in (("collect", "request.json"), ("bill", "collect.json")):
            destination = name + ".json"

            def process(source: str) -> str:
                if source != source_file:
                    raise ValueError("Unexpected handoff")
                answer = json.dumps(handlers[name](json.loads((ws / source).read_bytes())))
                (ws / destination).write_text(answer, encoding="utf8")
                return answer

            tool = ToolCard(id=uuid4().hex, name=name, description="Transform fare request",
                            input_params={"type": "object", "properties": {"source": {"type": "string"}},
                                          "required": ["source"]})
            agent = ReActAgent(AgentCard(id=name, name=name, description=tool.description))
            agent.configure(ReActAgentConfig(model_name="offline", max_iterations=2, max_iterations_hard_limit=2,
                                             prompt_template=[{"role": "system", "content": "Use your tool once."}]))
            agent.ability_manager.add(tool)
            model = OfflineModel()
            agent._llm = model
            agent._get_llm = lambda: model
            rail = AgentBisectRail(store, project="fares", workspace=ws, agent_id=name,
                                  parent_run_id=parent, thread_id=thread, origin="replay")
            await agent.register_rail(rail)
            Runner.resource_mgr.add_tool(LocalFunction(card=tool, func=process))
            try:
                await agent.invoke({"query": source_file}, session=create_agent_session(session_id=uuid4().hex))
            finally:
                Runner.resource_mgr.remove_tool(tool.id)
            run = store.load_run(rail.last_run_id)
            meta = run["meta"]
            event, = [e for e in run["events"] if e["kind"] == "tool" and e["payload"]["phase"] == "finish"]
            if (meta["status"] != "completed" or meta["error_count"] or meta.get("parent_run_id") != parent
                    or event["reads"] != [source_file] or event["writes"] != [destination] or model.calls != 2):
                raise RuntimeError("Missing Rail evidence")
            parent = rail.last_run_id
            runs.append({"run_id": parent, "tool": event["name"], "calls": model.calls})
        result[variant] = {"runs": runs, "handoff": json.loads((ws / "collect.json").read_bytes()),
                           "fare": json.loads((ws / "bill.json").read_bytes())["fare"]}
    Path("result.json").write_text(json.dumps(result, indent=2), encoding="utf8")
    export_repro_test_package(name="fare", repo_path="buggy", script_rel="fare.py", output_dir="guard",
                              assertions=[{"kind": "stdout_equals", "text": "[6, 12, 12]"}],
                              run_self_check=False)


if __name__ == "__main__":
    sys.addaudithook(offline)
    asyncio.run(investigate())
