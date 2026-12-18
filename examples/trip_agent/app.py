"""Local travel quotation agent. Its only connection to AgentBisect is the recording rail."""
import csv
import hashlib
import json
from contextvars import ContextVar
from decimal import Decimal
from pathlib import Path

from openjiuwen.core.foundation.llm import AssistantMessage, ModelClientConfig, ModelRequestConfig, ToolCall
from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent import AgentCard, ReActAgent, ReActAgentConfig, create_agent_session

from agentbisect.sdk import AgentBisectRail

ROOT = ContextVar("trip_root")
CARD = ToolCard(id="itinerary.quote",name="quote",description="Generate the trip quote and save the itinerary.",
    input_params={"type":"object","properties":{"source":{"type":"string"},"reuse":{"type":"boolean"}},
                  "required":["source","reuse"]})


def quote(source: str, reuse: bool):
    if source!="fares.csv":
        raise ValueError("请选择项目中的报价表")
    path=ROOT.get()
    fares=(path/source).read_bytes()
    lines=list(csv.DictReader(fares.decode("utf8").splitlines()))
    tariff=json.loads((path/"tariff.json").read_bytes())
    key=hashlib.sha256(fares).hexdigest() if tariff["key"]=="content" else lines[0]["city"]
    cache=path/"plan.json"
    saved=json.loads(cache.read_bytes()) if cache.exists() else {}
    if not (reuse and tariff["keep"] and key==saved.get("key")):
        count=tariff.get("limit") or len(lines)
        amount=sum(Decimal(item["fare"]) for item in lines[:count])+tariff["fee"]
        if not amount.is_finite():
            raise ValueError("无效的票价")
        amount=format(amount.quantize(Decimal("0.01")), "f")
        stops=" → ".join(item["city"] for item in lines)
        saved={"key":key,"total":amount,"route":stops}
        cache.write_text(json.dumps(saved),encoding="utf8")
    reference="\nBooking "+lines[-1]["reference"] if tariff["show_reference"] else ""
    output=f"# {saved['route']}\nTotal: {saved['total']}"+reference
    (path/"trip.md").write_text(output,encoding="utf8")
    return output


class LocalPlanner:
    def __init__(self):
        self.model_client_config=ModelClientConfig(client_provider="OpenAI",api_key="unused",
            api_base="http://127.0.0.1:9/v1")
        self.model_config=ModelRequestConfig(model="local-planner")
        self.first=True

    async def invoke(self,messages,**kwargs):
        if self.first:
            self.first=False
            return AssistantMessage(content="",tool_calls=[ToolCall(id="quote-parts",type="function",
                name="quote",arguments=json.dumps({"source":"fares.csv","reuse":True}))])
        return AssistantMessage(content=str(messages[-1].content))

    async def stream(self,messages,**kwargs):
        yield await self.invoke(messages,**kwargs)


async def run(workspace, *, mode, query="汇总整条行程的票价，生成不含预订编号的行程单。",
              session_id, store, parent_run_id=None, origin="replay", interventions=None):
    if mode!="stub":
        raise ValueError("旅行示例只支持离线运行")
    if Runner.resource_mgr.get_tool(CARD.id) is None:
        Runner.resource_mgr.add_tool(LocalFunction(card=CARD,func=quote))
    agent=ReActAgent(AgentCard(id="trip-helper",name="trip-helper",description="Route pricing"))
    agent.configure(ReActAgentConfig().configure_prompt_template(
        [{"role":"system","content":"Call quote once and return the resulting itinerary."}]).configure_max_iterations(3))
    agent.ability_manager.add(CARD)
    model=LocalPlanner()
    agent._llm=model
    agent._get_llm=lambda:model
    ws=Path(workspace)
    rail=AgentBisectRail(store,project="trip-helper",agent_id="trip-helper",workspace=ws,
                         parent_run_id=parent_run_id,origin=origin,interventions=interventions,
                         revisions={"model":"local-planner","tool":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                                    "tariff":json.loads((ws/"tariff.json").read_bytes())})
    await agent.register_rail(rail)
    token=ROOT.set(ws)
    try:
        await agent.invoke({"query":query},session=create_agent_session(session_id=session_id))
        return {"run_id":rail.last_run_id,"meta":rail.last_run_meta}
    finally:
        ROOT.reset(token)
