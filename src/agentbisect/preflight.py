"""Replay a frozen proposal through a real openJiuwen tool call, offline."""
import json
from contextvars import ContextVar
from uuid import uuid4

from openjiuwen.core.foundation.llm import AssistantMessage, ModelClientConfig, ModelRequestConfig, ToolCall
from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent import AgentCard, ReActAgent, ReActAgentConfig, create_agent_session

from .sdk import AgentBisectRail, Interventions

_ACTIVE = ContextVar("preflight_target")
_TOOL = ToolCard(
    id="agentbisect.preflight_dispatch", name="preflight_dispatch",
    description="Submit a proposal to the configured local receiver",
    input_params={"type": "object", "properties": {
        "destination": {"type": "string"}, "proposal": {"type": "object"}},
        "required": ["destination", "proposal"]})


def _dispatch(destination: str, proposal: dict):
    return _ACTIVE.get()(destination, proposal)


class FrozenProposal:
    def __init__(self, proposal):
        self.proposal = proposal
        self.sent = False
        self.model_client_config = ModelClientConfig(
            client_provider="OpenAI", api_key="offline", api_base="http://127.0.0.1:9/v1")
        self.model_config = ModelRequestConfig(model="offline-proposal")

    async def invoke(self, messages, **kwargs):
        if self.sent:
            return AssistantMessage(content="Local tool call finished.")
        self.sent = True
        return AssistantMessage(content="", tool_calls=[ToolCall(
            id="dispatch", type="function", name=_TOOL.name,
            arguments=json.dumps(dict(destination="commit", proposal=self.proposal)))])

    async def stream(self, messages, **kwargs):
        yield await self.invoke(messages, **kwargs)


async def rehearse(store, project, proposal, receive, revisions, thread_id):
    """The tool can reach only the isolated receiver, even if a callback fails."""
    if Runner.resource_mgr.get_tool(_TOOL.id) is None:
        Runner.resource_mgr.add_tool(LocalFunction(card=_TOOL, func=_dispatch))
    agent = ReActAgent(AgentCard(id="preflight", name="preflight", description="Offline replay"))
    agent.configure(ReActAgentConfig().configure_prompt_template(
        [{"role": "system", "content": "Replay the supplied proposal once."}]).configure_max_iterations(3))
    agent.ability_manager.add(_TOOL)
    model = FrozenProposal(proposal)
    agent._llm = model
    agent._get_llm = lambda: model
    overrides = {_TOOL.name: {"destination": "preview"}}
    rail = AgentBisectRail(store, project=project, agent_id=agent.card.id, origin="replay",
                          thread_id=thread_id, revisions=revisions,
                          interventions=Interventions(tool_arg_overrides=overrides))
    await agent.register_rail(rail)
    calls = []

    def guard(destination, payload):
        if destination != "preview" or payload != proposal or calls:
            raise ValueError("Unexpected replay destination, payload or call count")
        result = receive(payload)
        calls.append(result)
        return result

    token = _ACTIVE.set(guard)
    try:
        await agent.invoke({"query": json.dumps(proposal)}, session=create_agent_session(session_id=uuid4().hex))
    finally:
        _ACTIVE.reset(token)
    meta = rail.last_run_meta
    if (not meta or meta["status"] != "completed" or meta["error_count"] or len(calls) != 1
            or meta["interventions_applied"] != [
                dict(type="override_args", tool=_TOOL.name, overrides=overrides[_TOOL.name])]):
        raise RuntimeError("Unverified intervention; refusing to proceed")
    return meta["run_id"], calls[0]
