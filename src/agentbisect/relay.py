"""Point-specific transfers and single-turn roles for local handoff experiments."""
import json
from uuid import uuid4

from openjiuwen.core.foundation.llm import AssistantMessage, ModelClientConfig, ModelRequestConfig
from openjiuwen.core.single_agent import AgentCard, ReActAgent, ReActAgentConfig, create_agent_session

from .agent import parse_json
from .sdk import AgentBisectRail, Revision


def transfer(point, label, sender, recipient, fields, reference, available, intervention):
    sent = intervention.transfer(point, fields)
    states = {}
    for key, expected in reference.items():
        if key not in available and key not in sent:
            states[key] = "uncollected"
        elif key not in sent or sent[key] is None:
            states[key] = "missing"
        elif type(sent[key]) is not type(expected) or sent[key] != expected:
            states[key] = "conflict"
        else:
            states[key] = "normal"
    return dict(id=point, label=label, source_run_id=sender, target_agent_id=recipient,
                original=fields, sent=sent, states=states,
                patch=intervention.handoff_overrides.get(point, {}))


class SingleTurn:
    """No tools or retries. The responder receives only the role prompt and JSON input."""
    def __init__(self, role, prompt, payload, responder, model):
        self.model_client_config = ModelClientConfig(
            client_provider="OpenAI", api_key="unused", api_base="http://127.0.0.1:9/v1")
        self.model_config = ModelRequestConfig(model=model)
        self.args = (role, prompt, payload)
        self.responder = responder
        self.called = False

    async def invoke(self, messages, **kwargs):
        if self.called:
            raise RuntimeError("Single-turn role requested a second response")
        self.called = True
        return AssistantMessage(content=await self.responder(*self.args))

    async def stream(self, messages, **kwargs):
        yield await self.invoke(messages, **kwargs)


async def run_role(store, project, thread, role, prompt, payload, responder, model, incoming=None, *, parent=None):
    agent = ReActAgent(AgentCard(id=role, name=role, description=role))
    agent.configure(ReActAgentConfig().configure_prompt_template(
        [{"role":"system", "content":prompt}]).configure_max_iterations(1))
    adapter = SingleTurn(role, prompt, payload, responder, model)
    agent._llm = adapter
    agent._get_llm = lambda: adapter
    revisions = {"model": model, "prompt": prompt}
    if incoming:
        revisions["envelope"] = Revision("handoff_payload", incoming["id"], incoming["sent"])
    rail = AgentBisectRail(store, project=project, agent_id=role, thread_id=thread,
                           parent_run_id=incoming["source_run_id"] if incoming else parent,
                           origin="fork" if incoming and incoming["patch"] else
                                  ("replay" if model == "offline" else "live"),
                           revisions=revisions, incoming=incoming)
    await agent.register_rail(rail)
    result = await agent.invoke({"query": json.dumps(payload, sort_keys=True)},
                                session=create_agent_session(session_id=uuid4().hex))
    meta = rail.last_run_meta
    if not meta or meta["status"] != "completed" or meta["error_count"] or not adapter.called:
        raise RuntimeError("Role did not finish with a verified trace")
    return meta["run_id"], parse_json(result["output"])
