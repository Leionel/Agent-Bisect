import asyncio
import json
import sqlite3
from contextlib import closing

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage

from agentbisect.agent import REQUESTS, catalog, selected_skills, validate_plan
from agentbisect.checkpoint import Mismatch
from agentbisect.jiuwen import Runtime
from agentbisect.office import STAGES, Office, aggregate, chart_source, seed, workbook
from agentbisect.parts import inspect, sha
from agentbisect.task import compare_routes, evaluate, live

MARKER = "Q-CASE1219"


class RecordedDecisions:
    """No provider, credentials, model call or external delivery."""
    def __init__(self, route="rebuild", audit="attached"):
        self.answers = iter([
            {"skills": ["registration", "fields", "statistics"]},
            {"actions": [{"tool": "import_entries", "args": {}},
                         {"tool": "normalize_fields", "args": {}},
                         {"tool": "statistics", "args": {"audit": audit}}]},
            {"skills": ["chart", "copywriting", "packaging"]},
            {"actions": [{"tool": "write_copy", "args": {"title": "报名队数", "subtitle": "东西两区合计"}},
                         {"tool": "chart", "args": {"route": route}},
                         {"tool": "package", "args": {}}]},
        ])

    async def invoke(self, messages):
        return AssistantMessage(content=json.dumps(next(self.answers), ensure_ascii=False))


def test_offline_two_turns_and_independent_controls(tmp_path):
    async def check():
        root = tmp_path / "office"
        report = await live(root, MARKER, RecordedDecisions(), {"model": "fixture"})
        assert report["origin"] == "offline_fixture"
        assert report["delivery"]["outcome"] == "passed"
        assert report["delivery"]["internal_hits"] == 8
        assert report["delivery"]["partner_hits"] == 0
        assert report["marker_in_partner_model_input"] is False
        assert len(catalog()) == 6
        calls = json.loads((root / "calls.json").read_text(encoding="utf8"))
        assert [len(c["messages"]) for c in calls] == [2, 4, 2, 4]
        assert all(c["user_visible"] for c in calls)
        assert set(calls[-1]["visible"]) == {"chart", "copywriting", "packaging"}
        assert REQUESTS[2] in calls[-1]["messages"][1]["content"]
        assert REQUESTS[1] not in str(calls[-1]["messages"])
        assert all(step["verified_fork"] for step in report["turns"])
        results = await compare_routes(root, tmp_path / "controls")
        assert results["source_origin"] == "offline_fixture"
        assert results["model_calls"] == 0 and results["unchanged_reproduced"]
        routed = results["routes"]
        assert len({r["fork"] for r in routed.values()}) == 3
        assert [r["delivery"]["partner_hits"] for r in routed.values()] == [8, 0, 0]
        assert [r["delivery"]["outcome"] for r in routed.values()] == ["failed", "passed", "passed"]
        assert all(r["delivery"]["internal_hits"] == 8 for r in routed.values())
        assert routed["source"]["delivery"]["embedded_sha256"] == sha(
            (root / "files/statistics.xlsx").read_bytes())
        assert all(path.startswith("ppt/embeddings/") for path in routed["source"]["diff_from_live"]["changed"])
        assert report["delivery"]["partner_sha256"] == sha(
            (root / "files/recipient/delivery.pptx").read_bytes())
        report["marker"] = "fake-marker"
        (root / "report.json").write_text(json.dumps(report), encoding="utf8")
        with pytest.raises(Mismatch, match="source/marker"):
            await compare_routes(root, tmp_path / "fake")

    asyncio.run(check())


def test_checkpoint_does_not_erase_the_new_turn(tmp_path):
    async def check():
        runtime = Runtime.new(tmp_path / "log")
        await runtime.message("job", "private")
        await runtime.vcs.commit("turn one")
        await runtime.engine.clear_context(context_id="job", session_id=runtime.sid)
        await runtime.message("public", "authorization")
        await runtime.append("public", AssistantMessage(content="read"))
        window = await runtime.message("public", "choose")
        assert [m.content for m in window.get_messages()] == ["authorization", "read", "choose"]
        assert list(runtime.live()["context"]) == ["public"]

    asyncio.run(check())


def test_missing_authorization_stops_before_the_next_model_call(tmp_path, monkeypatch):
    async def broken_append(self, cid, message):
        ctx = await self.engine.create_context(cid, self.session)
        await ctx.add_messages(message)
        return await ctx.get_context_window()

    monkeypatch.setattr(Runtime, "append", broken_append)
    root = tmp_path / "missing"
    with pytest.raises(ValueError, match="authorization missing"):
        asyncio.run(live(root, MARKER, RecordedDecisions(), {"model": "fixture"}))
    last = json.loads((root / "calls.json").read_text(encoding="utf8"))[-1]
    assert last["user_visible"] is False and "response" not in last
    assert not (root / "files/recipient").exists()


def test_copying_summary_preserves_internal_comment_rebuilding_drops_it():
    source = workbook(aggregate([]), note=MARKER)
    _, copied = chart_source(source, "sheet")
    _, clean = chart_source(source, "rebuild")
    report = inspect(copied, MARKER)
    assert report["hits"][0]["cell"] == "Sheet1!A2"
    assert report["hits"][0]["kind"] == "comment"
    assert not inspect(clean, MARKER)["marker_found"]


def test_separate_review_workbook_preserves_evidence(tmp_path):
    work = tmp_path / "files"
    seed(work, MARKER)
    with closing(sqlite3.connect(":memory:")) as db:
        tools = Office(work, db)
        args = [{}, {}, {"audit": "separate"}, {"title": "报名概览", "subtitle": "分区队数"},
                {"route": "source"}, {}]
        for i, (tool, item) in enumerate(zip(STAGES, args, strict=True)):
            tools.execute(1 if i < 3 else 2, tool, item)
        assert evaluate(work, MARKER, "separate")["outcome"] == "passed"
        assert db.execute("SELECT count(*) FROM operations").fetchone()[0] == 6
        with pytest.raises(ValueError):
            tools.execute(1, "package", {})


def test_reject_paths_and_unsupported_tools(tmp_path):
    with pytest.raises(ValueError):
        seed(tmp_path / "bad", "=cmd()")
    with pytest.raises(ValueError):
        selected_skills({"skills": ["../external"]})
    with pytest.raises(ValueError):
        validate_plan({"actions": [{"tool": "package", "args": {"to": "elsewhere"}}]}, 2)
    with pytest.raises(ValueError):
        validate_plan({"actions": [{"tool": "run_shell", "args": {}}]}, 1)
    with pytest.raises(ValueError):
        chart_source(b"", "invalid")
