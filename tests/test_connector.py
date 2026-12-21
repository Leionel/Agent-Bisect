import asyncio
import json
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import ValidationError

from agentbisect.connector import Receipt, assess
from agentbisect.staging import initialize, preview


def receipt(**kw):
    data = dict(intent="T17",authorized_version=1,current_version=1,active=True)
    return Receipt(**(data | kw))


@pytest.mark.parametrize("kw,decision", [
    ({}, "defer"), (dict(committed=2),"investigate_duplicate"),
    (dict(committed=1),"do_not_repeat"), (dict(committed=0,active=False),"block_stale_grant"),
    (dict(committed=0,current_version=2),"block_stale_grant"),
    (dict(committed=0),"eligible_for_atomic_retry")])
def test_assess(kw,decision):
    result = assess([receipt(**kw)])
    assert not result["executed"] and result["findings"][0]["decision"] == decision


def test_invalid_receipt():
    with pytest.raises(ValueError):
        assess([receipt(),receipt()])
    for kw in (dict(committed=-1),dict(active="false"),dict(body="hidden"),dict(committed=True)):
        with pytest.raises(ValidationError):
            receipt(**kw)


def test_preview_isolated(tmp_path):
    original, candidate = tmp_path/"skills", tmp_path/"candidate"
    initialize(original)
    path = "ticket-resume/SKILL.md"
    old = (original/path).read_bytes()
    patch = dict(target="body",action="append",content="Use verified for pending writes")
    preview(original,candidate,[dict(applied=False,change=patch)])
    assert (original/path).read_bytes()==old and (candidate/path).read_bytes()!=old
    for changed in (dict(target="script"),dict(action="replace"),dict(content="")):
        with pytest.raises(ValueError):
            preview(original,tmp_path/"other",[dict(applied=False,change=patch | changed)])
    with pytest.raises(ValueError):
        preview(original,tmp_path/"other",[dict(applied=True,change=patch)])


def test_stdio(tmp_path):
    async def check():
        server = StdioServerParameters(command=sys.executable,
            args=["-I","-B","-m","agentbisect.connector","--output",str(tmp_path)])
        async with stdio_client(server) as streams:
            async with ClientSession(*streams) as client:
                await client.initialize()
                tools = await client.list_tools()
                assert {t.name for t in tools.tools} == {"replay_ticket","inspect_receipts","export_regression"}
                response = await client.call_tool("replay_ticket",{"case":"second"})
                rows = json.loads(response.content[0].text)["trials"]
                assert [len(r["effects"]) for r in rows] == [3,2,1,2]
                assert rows[2]["issues"] == ["missing"]
                assert (await client.call_tool("replay_ticket",{"case":"unsupported"})).isError
                assert (await client.call_tool("inspect_receipts",{"rows":[]})).isError
                assert not list(tmp_path.iterdir())
    asyncio.run(check())
