"""The SDK boundary. Capture actual callbacks only in the current operation."""
from contextlib import asynccontextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from openjiuwen.core.context_engine import ContextEngine
from openjiuwen.core.foundation.llm import UserMessage
from openjiuwen.core.runner.callback import ContextEvents, get_callback_framework
from openjiuwen.core.session.agent import Session, create_agent_session
from openjiuwen.core.session.vcs import JsonlBackend, VersioningConfig, VersioningManager, for_session
from openjiuwen.core.session.vcs.codec import encode_context_state
from openjiuwen.core.single_agent.skills.skill_manager import Skill
from openjiuwen.core.sys_operation.sys_operation import (
    LocalWorkConfig, OperationMode, SysOperation, SysOperationCard,
)
from openjiuwen.harness.tools.skills.skill_tool import SkillTool

_active = ContextVar("agentbisect_recorder", default=None)


@dataclass
class Runtime:
    session: Session
    engine: ContextEngine
    vcs: VersioningManager
    log_root: Path
    every: int
    events: list[dict] = field(default_factory=list)

    @property
    def sid(self):
        return self.session.get_session_id()

    @classmethod
    def new(cls, log_root: Path, every=2):
        return cls.bind(uuid4().hex, log_root, every)

    @classmethod
    def bind(cls, sid, log_root, every, *, fork_root=None):
        session, engine = create_agent_session(session_id=sid), ContextEngine()
        vcs = for_session(
            session, engine, config=VersioningConfig(snapshot_every=every),
            backend_factory=lambda name: JsonlBackend(
                name, log_root if name == sid or fork_root is None else fork_root
            ),
        )
        return cls(session, engine, vcs, log_root, every)

    def rebuild_manager(self):
        self.vcs = for_session(
            self.session, self.engine, config=VersioningConfig(snapshot_every=self.every),
            backend_factory=lambda name: JsonlBackend(name, self.log_root),
        )
        self.record(source="agentbisect", event="manager_rebuilt")

    def record(self, **payload):
        self.events.append(dict(seq=len(self.events) + 1,
                                utc=datetime.now(timezone.utc).isoformat(), **payload))

    async def windows(self):
        """Default next inputs. Exclude runtime-dependent token and timing stats."""
        result = {}
        for cid in self.engine.list_context_ids(self.sid):
            window = await self.engine.get_context(cid, self.sid).get_context_window()
            result[cid] = {
                "messages": [m.model_dump(mode="json") for m in window.get_messages()],
                "tools": [t.model_dump(mode="json") for t in window.get_tools()],
            }
        return result

    def live(self):
        # Read the running engine, independently of VCS history. The VCS codec
        # persists messages, offloaded messages and the two application stores.
        ctx = {
            cid: encode_context_state(self.engine.get_context(cid, self.sid).save_state())
            for cid in self.engine.list_context_ids(self.sid)
        }
        data = self.session.dump_state()
        state = {k: deepcopy(data[k]) for k in ("global_state", "agent_state")}
        state["global_state"].pop("context", None)
        return {"context": ctx, "state": state}

    @asynccontextmanager
    async def observe(self, cid):
        fw = get_callback_framework()
        marker = object()

        async def updated(**kw):
            if _active.get() is marker and "messages" in kw:
                self.record(source="callback", event=ContextEvents.CONTEXT_UPDATED,
                            context=cid, count=len(kw["messages"]))

        async def retrieved(**kw):
            if _active.get() is marker and "window" in kw:
                self.record(source="callback", event=ContextEvents.CONTEXT_RETRIEVED,
                            context=cid, count=len(kw["window"].context_messages))

        registered = []
        token = _active.set(marker)
        try:
            for event, callback in [(ContextEvents.CONTEXT_UPDATED, updated),
                                    (ContextEvents.CONTEXT_RETRIEVED, retrieved)]:
                await fw.register(event, callback)
                registered.append((event, callback))
            yield
        finally:
            _active.reset(token)
            for event, callback in registered:
                await fw.unregister(event, callback)

    async def message(self, cid: str, text: str):
        return await self.append(cid, UserMessage(content=text))

    async def append(self, cid, message):
        # create_context reloads persisted state even for a cached object. Once
        # a checkpoint exists, that can replace unsaved messages in this turn.
        context = self.engine.get_context(cid, self.sid)
        if context is None:
            context = await self.engine.create_context(cid, self.session)
        async with self.observe(cid):
            await context.add_messages(message)
            return await context.get_context_window()

    async def read_skill(self, directory: Path):
        directory = directory.resolve(strict=True)
        skill = Skill(name=directory.name, directory=directory, description="Local delivery check")
        op = SysOperation(SysOperationCard(
            id="agentbisect-read", mode=OperationMode.LOCAL,
            work_config=LocalWorkConfig(sandbox_root=[str(directory)], restrict_to_sandbox=True),
        ))
        tool = SkillTool(op, lambda **kwargs: [skill])
        result = await tool.invoke({"skill_name": skill.name}, session=self.session)
        if not result.success:
            raise RuntimeError(result.error)
        text = result.data["skill_content"]
        if not text.strip() or text != (directory / "SKILL.md").read_text(encoding="utf-8"):
            raise ValueError("SkillTool returned incomplete or changed content")
        self.record(source="SkillTool.invoke", event="skill_read", name=skill.name,
                    sha256=sha256(text.encode("utf-8")).hexdigest())
        return text
