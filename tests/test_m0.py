import asyncio
import shutil
import sqlite3
from pathlib import Path


def test_wheel_cwd(tmp_path, monkeypatch):
    from agentbisect import workbench
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workbench, "HERE", tmp_path / "lib/site-packages/agentbisect")
    shutil.copytree(Path(__file__).resolve().parents[1] / "examples/research_agent",
                    tmp_path / "examples/research_agent")
    assert workbench._discover_manifests(None)
    assert workbench._resource(".env") == tmp_path / ".env"


def test_prompt_and_persistent_fts(tmp_path):
    from openjiuwen.core.single_agent.prompts.builder import PromptSection, SystemPromptBuilder
    from openjiuwen.core.memory.lite.manager import MemoryIndexManager
    from openjiuwen.core.memory.lite.config import MemorySettings
    from openjiuwen.harness.workspace.workspace import Workspace
    from agentbisect.runs import clone_workspace

    assert "probe" in SystemPromptBuilder().add_section(PromptSection("test", {"cn": "probe"})).build()

    async def index(root, word, excluded):
        workspace = Workspace(root_path=root)
        folder = workspace.get_node_path("memory")
        folder.mkdir(parents=True, exist_ok=True)
        if word:
            (folder / "MEMORY.md").write_text(word, encoding="utf8")
        settings = MemorySettings(sources=["memory"])
        settings.sync["watch"] = False
        settings.store["vector"]["enabled"] = False
        mgr = MemoryIndexManager("probe", workspace, settings)
        from agentbisect.jiuwen import SysOperation, SysOperationCard, LocalWorkConfig, OperationMode
        mgr.sys_operation = SysOperation(SysOperationCard(
            id="memory-test", mode=OperationMode.LOCAL,
            work_config=LocalWorkConfig(sandbox_root=[str(root)], restrict_to_sandbox=True)))
        try:
            await mgr.initialize()
            await mgr.sync(force=True)
            expected = word or "alphaorange"
            assert mgr.fts_available and await mgr.search(expected)
            assert not await mgr.search(excluded)
            db = mgr.db_path
        finally:
            await mgr.close()
        con = sqlite3.connect(db)
        try:
            assert con.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH ?", (expected,)).fetchone()[0]
        finally:
            con.close()

    original, branch = tmp_path / "original", tmp_path / "branch"
    asyncio.run(index(original, "alphaorange", "betagreen"))
    clone_workspace(original, branch)
    asyncio.run(index(branch, "betagreen", "alphaorange"))
    asyncio.run(index(original, None, "betagreen"))
