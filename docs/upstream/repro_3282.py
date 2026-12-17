"""Standalone reproducer, Python 3.12 + openjiuwen[observability]==0.1.22."""
import asyncio
import json
import tempfile
from importlib.metadata import version
from pathlib import Path

from openjiuwen.core.context_engine import ContextEngine
from openjiuwen.core.foundation.llm import UserMessage
from openjiuwen.core.session.agent import create_agent_session
from openjiuwen.core.session.vcs import JsonlBackend, VersioningConfig, for_session


async def trial(root, rebuild, append, noop):
    sid = "demo"
    session = create_agent_session(session_id=sid)
    engine = ContextEngine()

    def manager():
        return for_session(session, engine, config=VersioningConfig(snapshot_every=2),
                           backend_factory=lambda name: JsonlBackend(name, root))

    vc = manager()
    private = await engine.create_context("job", session)
    public = await engine.create_context("public", session)
    await private.add_messages(UserMessage(content="DRAFT"))
    await public.add_messages(UserMessage(content="KEEP"))
    commits = [await vc.commit("before")]
    if noop:
        commits.append(await vc.commit("no change"))
    if rebuild:
        vc = manager()
    await engine.clear_context(context_id="job", session_id=sid)
    if append:
        await public.add_messages(UserMessage(content="NEW"))
    commits.append(await vc.commit("after"))
    restored = await manager().restore(commits[-1])
    snapshot = await JsonlBackend(sid, root).latest_snapshot()
    return dict(rebuild=rebuild, append=append, noop=noop, unique_commits=len(set(commits)),
                event=vc.current_head().event_id,
                snapshot_at=snapshot.event_id_high if snapshot else None,
                live=sorted(engine.list_context_ids(sid)), restored=sorted(restored["context"]))


async def main():
    with tempfile.TemporaryDirectory() as folder:
        rows = []
        for args in [(False, True, False), (True, True, False),
                     (False, True, True), (False, False, False)]:
            rows.append(await trial(Path(folder) / str(len(rows)), *args))
        print(json.dumps(dict(openjiuwen=version("openjiuwen"), cases=rows)))


if __name__ == "__main__":
    asyncio.run(main())
