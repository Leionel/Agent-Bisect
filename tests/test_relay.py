import json
from contextlib import closing
import sqlite3

import pytest
from starlette.testclient import TestClient

from agentbisect.workbench import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost",
                    headers={"X-AgentBisect": "workbench"}) as session:
        yield session


def start(client):
    response = client.post("/api/relay", json={"project":"release-lab", "artifact":"hotfix-x7"})
    assert response.status_code == 200, response.text
    return response.json()


def replay(client, report, edge, patch, source="omit", engine="legacy"):
    return client.post("/api/relay/replay", json=dict(id=report["id"], source=source,
                       engine=engine, edge=edge, patch=patch))


def test_controlled_cross(client, tmp_path):
    report = start(client)
    assert client.get("/api/relay/"+report["id"]).json() == report
    kept, omitted = report["variants"]["keep"], report["variants"]["omit"]
    assert kept["runs"][:2] == omitted["runs"][:2]
    assert kept["runs"][2] != omitted["runs"][2]
    assert kept["edges"][1]["sent"]["scope"] == "test"
    assert omitted["edges"][1]["original"]["scope"] == "test"
    assert omitted["edges"][1]["states"]["scope"] == "missing"
    assert omitted["edges"][0]["states"]["scope"] == "uncollected"
    for key,row in report["variants"].items():
        trace = [client.get("/api/sdk/runs/"+uid).json() for uid in row["runs"]]
        assert [r["meta"]["agent_id"] for r in trace] == ["builder","reviewer","publisher"]
        assert len({r["meta"]["session_id"] for r in trace}) == 3
        assert all(r["meta"]["thread_id"] == report["id"] for r in trace)
        assert all(any(e["kind"] == "model" for e in r["events"]) for r in trace)
        received, = [e for e in trace[2]["events"] if e["kind"]=="handoff"]
        assert received["payload"]["fields"] == row["edges"][1]["sent"]
        for engine,branch in row["branches"].items():
            wrong = key == "omit" and engine == "legacy"
            assert branch["decision"] == ("accepted" if wrong else "blocked")
            assert len(branch["receipts"]) == int(wrong)
            path = tmp_path / "relay" / report["id"] / key / engine
            with closing(sqlite3.connect(path/"inbox.db")) as db:
                assert db.execute("SELECT count(*) FROM receipts").fetchone()[0] == int(wrong)
            with closing(sqlite3.connect(path/"authority.db")) as db:
                assert db.execute("SELECT environment,active FROM approvals").fetchall() == [("test",1)]


def test_downstream_only(client, tmp_path):
    report = start(client)
    original = report["variants"]["omit"]
    for index,edge,patch,decision in [
        (1,"review","test","blocked"), (1,"review","prod","accepted"),
        (1,"review",None,"accepted"), (2,"dispatch","test","blocked")]:
        result = replay(client, report, edge, {"scope":patch}).json()
        row = result["variants"]["replay"]
        assert row["runs"][:index+1] == original["runs"][:index+1]
        assert all(a!=b for a,b in zip(row["runs"][index+1:],original["runs"][index+1:]))
        assert row["branches"]["legacy"]["decision"] == decision
        if patch == "prod":
            assert row["edges"][index]["states"]["scope"] == "conflict"
    repaired = replay(client, report, "build", {"target":"test"}, source="keep", engine="checked").json()
    row = repaired["variants"]["replay"]
    assert row["runs"][0] == original["runs"][0]
    assert set(row["runs"][1:]).isdisjoint(original["runs"])
    assert row["branches"]["checked"]["decision"] == "accepted"
    assert client.get("/api/relay/"+report["id"]).json() == report


def test_relay_guards(client):
    assert client.post("/api/relay", json={}, headers={"origin":"https://outside.invalid"}).status_code == 403
    assert client.post("/api/relay", json={"project":"release-lab","artifact":"../x"}).status_code == 400
    assert client.get("/api/relay/nope").status_code == 404
    report = start(client)
    for edge,patch in [("other",{}),("review",{"scope":"other"}),("review",{"unknown":1})]:
        assert replay(client, report, edge, patch).status_code == 400



def test_natural_request_budget_and_no_retry(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from examples.release_repo.natural import measure
    from examples.release_repo.relay import offline, ROLES

    async def run(fail):
        seen = []
        async def invoke(messages):
            role = ROLES[len(seen)%3]
            seen.append(messages[1].content)
            if fail:
                raise TimeoutError()
            answer = await offline(role, "", json.loads(messages[1].content))
            return SimpleNamespace(content=answer)
        report = await measure(tmp_path / str(fail), SimpleNamespace(invoke=invoke), "mock")
        assert len(seen) == report["requests"] == (1 if fail else 9)
        if not fail:
            assert seen[:3] == seen[3:6] == seen[6:9]
            assert all(r["status"] == "completed" for r in report["rounds"])
    asyncio.run(run(True))
    asyncio.run(run(False))


def test_checkpoint_and_lineage_integrity(client, tmp_path):
    report = start(client)
    directory = tmp_path / "relay" / report["id"]
    evidence = directory / "report.json"
    changed = json.loads(evidence.read_text("utf8"))
    changed["variants"]["omit"]["edges"][1]["original"]["scope"] = "prod"
    evidence.write_text(json.dumps(changed), "utf8")
    assert replay(client, report, "review", {"scope":"test"}).status_code == 400
    evidence.write_text(json.dumps(report), "utf8")
    (directory / "checkpoint" / "artifact.bin").write_bytes(b"different")
    assert replay(client, report, "review", {"scope":"test"}).status_code == 500


def test_fixed_envelope_extra_metadata_and_budgeted_resume(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from agentbisect.sdk import RunStore
    from examples.release_repo.natural import measure
    from examples.release_repo.relay import offline, ROLES

    async def run():
        calls = []
        async def invoke(messages):
            role = ROLES[len(calls)%3]
            calls.append(role)
            data = json.loads(await offline(role, "", json.loads(messages[1].content)))
            return SimpleNamespace(content=json.dumps(dict(data, note="extra")))
        model = SimpleNamespace(invoke=invoke)
        original = tmp_path / "raw"
        completed = await measure(original, model, "mock")
        first = completed["rounds"][0]
        assert first["status"] == "completed"
        import shutil
        resumed = tmp_path / "saved"
        trial = resumed / "round-1"
        shutil.copytree(original / "round-1/checkpoint", trial / "checkpoint")
        shutil.copyfile(original / "round-1/builder.json", trial / "builder.json")
        uid = first["runs"][0]
        shutil.copytree(original / "store/runs" / uid, resumed / "store/runs" / uid)
        (resumed / "summary.json").write_text(json.dumps(dict(model="mock",requests=1,
            rounds=[dict(round=1,calls=["builder"],status="failed",error="ValueError")])), "utf8")
        calls[:] = ["builder"]
        result = await measure(resumed, model, "mock", resume=True)
        assert calls == list(ROLES)*3
        assert result["rounds"][0]["runs"][0] == uid
        assert result["requests"] == 9 and result["rounds"][-1]["status"] == "completed"
        assert len(RunStore(resumed / "store").list_runs()) == 15
    asyncio.run(run())
