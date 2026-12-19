"""Unmodified-style openJiuwen note agent fixture (zero agentbisect imports)."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from pathlib import Path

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

CARD = ToolCard(
    id="notes.save_note",
    name="save_note",
    description="Save a note to notes.md and library.db",
    input_params={
        "type": "object",
        "properties": {
            "text": {"type": "string"},
            "append_only": {"type": "boolean", "default": True},
        },
        "required": ["text"],
    },
)


def save_note(text: str, append_only: bool = True) -> str:
    md = Path("notes.md")
    if append_only and md.exists():
        md.write_text(md.read_text(encoding="utf-8") + "\n" + text, encoding="utf-8")
    else:
        md.write_text(text, encoding="utf-8")
    con = sqlite3.connect("library.db")
    try:
        con.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT)")
        if not append_only:
            con.execute("DELETE FROM notes")
        con.execute("INSERT INTO notes (body) VALUES (?)", (text,))
        con.commit()
        count = con.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
    finally:
        con.close()
    return f"saved(append_only={append_only}, rows={count})"


class StubLLM:
    def __init__(self):
        self.model_client_config = ModelClientConfig(
            client_provider="OpenAI", api_key="unused", api_base="http://127.0.0.1:9/v1"
        )
        self.model_config = ModelRequestConfig(model="stub-local")
        self.step = 0

    async def invoke(self, messages, **kwargs):
        self.step += 1
        if self.step == 1:
            return AssistantMessage(
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc-1",
                        type="function",
                        name="save_note",
                        arguments=json.dumps({"text": "new finding 42"}),
                    )
                ],
            )
        return AssistantMessage(content=f"done: {messages[-1].content}")

    async def stream(self, messages, **kwargs):
        yield await self.invoke(messages, **kwargs)


def make_agent(name: str):
    if Runner.resource_mgr.get_tool(CARD.id) is None:
        Runner.resource_mgr.add_tool(LocalFunction(card=CARD, func=save_note))
    agent = ReActAgent(AgentCard(id=name, name=name, description="Note agent"))
    agent.configure(
        ReActAgentConfig()
        .configure_prompt_template([{"role": "system", "content": "Save notes."}])
        .configure_max_iterations(3)
    )
    agent.ability_manager.add(CARD)
    llm = StubLLM()
    agent._llm = llm
    agent._get_llm = lambda: llm
    return agent


async def run_one(entry: str, sid: str):
    agent = make_agent(f"note-{entry}-{sid}")
    if entry == "invoke":
        return await agent.invoke({"query": "save"}, session=create_agent_session(session_id=sid))
    if entry == "runner":
        return await Runner.run_agent(agent, {"query": "save"}, session=sid)
    if entry == "stream":
        chunks = []
        async for ch in Runner.run_agent_streaming(agent, {"query": "save"}, session=sid):
            chunks.append(type(ch).__name__)
        return {"chunks": chunks}
    raise ValueError(entry)


async def main():
    entry = sys.argv[1] if len(sys.argv) > 1 else "invoke"
    sid = sys.argv[2] if len(sys.argv) > 2 else "dev-1"
    res = await run_one(entry, sid)
    print(json.dumps({"entry": entry, "ok": True, "summary": str(res)[:200]}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
