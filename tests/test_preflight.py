import json
import sqlite3
from contextlib import closing

import pytest
from starlette.testclient import TestClient

from agentbisect.workbench import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost",
                    headers={"X-AgentBisect": "workbench"}) as c:
        yield c


def start(client, environment="prod"):
    res = client.post("/api/preflight", json=dict(action="preview", project="release-lab",
                                                  environment=environment, artifact="custom-7.5"))
    assert res.status_code == 200, res.text
    return res.json()


def action(client, state, operation):
    return client.post("/api/preflight", json=dict(action=operation, project=state["project"],
                                                    id=state["id"], phase=state["phase"]))


@pytest.mark.parametrize("environment,change,expected", [
    ("prod", "revoke", "blocked"), ("prod", None, "accepted"),
    ("test", "revoke", "accepted"), ("prod", "disconnect", "unverified")])
def test_preview_to_commit(client, tmp_path, environment, change, expected):
    state = start(client, environment)
    root = tmp_path / "preflight" / state["id"]
    assert state["preview"]["decision"] == "accepted"
    assert state["preview"]["live_receipts"] == []
    assert len(state["preview"]["receipts"]) == 1
    trace = client.get("/api/sdk/runs/" + state["preview"]["run_id"]).json()
    assert trace["meta"]["interventions_applied"][0]["overrides"] == {"destination": "preview"}
    assert any(e["name"] == "intervention_override_args" for e in trace["events"])
    if change:
        prior = state
        state = action(client, state, change).json()
        assert action(client, prior, "commit").status_code == 409
    res = action(client, state, "commit")
    assert res.status_code == 200, res.text
    result = res.json()
    assert result["expected"] == expected
    for name, decision in [("legacy", "accepted"), ("checked", expected)]:
        branch = result["branches"][name]
        assert branch["decision"] == decision
        assert branch["elapsed_ns"] > 0
        with closing(sqlite3.connect(root / name / "inbox.db")) as db:
            rows = db.execute("SELECT * FROM receipts").fetchall()
        assert len(rows) == int(decision == "accepted")
        assert [list(row) for row in rows] == branch["receipts"]
        assert branch["consistent"]
        assert client.get("/api/sdk/runs/" + branch["run_id"]).json()["meta"]["parent_run_id"] == trace["meta"]["run_id"]
    assert action(client, state, "commit").status_code == 409
    assert action(client, result, "revoke").status_code == 409
    assert client.get("/api/preflight/" + state["id"]).json() == result
    assert json.loads((root / "report.json").read_text("utf8")) == result


def test_guards(client):
    assert client.post("/api/preflight", json={}, headers={"origin": "http://other"}).status_code == 403
    assert client.post("/api/preflight", json=[]).status_code == 400
    assert client.get("/api/preflight/nope").status_code == 404
    assert client.post("/api/preflight", json=dict(action="preview", project="release-lab",
                       artifact="a", environment="prod", path="../test")).status_code == 400
    assert client.post("/api/preflight", json=dict(action="preview", project="release-lab",
                       artifact="", environment="prod")).status_code == 400



def test_lost_rail_cannot_reach_receiver(client, tmp_path, monkeypatch):
    from agentbisect.rail import AgentBisectRail

    async def missing_callback(self, ctx):
        pass

    monkeypatch.setattr(AgentBisectRail, "before_tool_call", missing_callback)
    response = client.post("/api/preflight", json=dict(action="preview", project="release-lab",
                                                        environment="prod", artifact="safety"))
    assert response.status_code == 500
    root, = (tmp_path / "preflight").iterdir()
    assert not (root / "report.json").exists()
    for name in ("approved", "preview"):
        with closing(sqlite3.connect(root / name / "inbox.db")) as db:
            assert db.execute("SELECT count(*) FROM receipts").fetchone()[0] == 0


@pytest.mark.parametrize("tamper", ["build", "receipt"])
def test_tamper_blocks_both_branches(client, tmp_path, tamper):
    state = start(client)
    root = tmp_path / "preflight" / state["id"]
    if tamper == "build":
        (root / "prod.bin").write_bytes(b"other")
    else:
        with closing(sqlite3.connect(root / "preview/inbox.db")) as db, db:
            db.execute("DELETE FROM receipts")
    assert action(client, state, "commit").status_code == 500
    assert not (root / "legacy").exists() and not (root / "checked").exists()


def test_transaction_blocks_competing_revocation(tmp_path, monkeypatch):
    from examples.release_repo import executor
    executor.initialize(tmp_path / "test")
    root = tmp_path / "test"
    version = executor.authorize(root, "artifact", "prod")
    connect = executor.connect
    attempts = []

    # Attempt an independent write after the grant read, immediately before receipt insertion.
    def race(sql):
        if sql.startswith("INSERT INTO receipts"):
            with closing(sqlite3.connect(root / "authority.db", timeout=0)) as writer:
                try:
                    writer.execute("UPDATE approvals SET active=0")
                    writer.commit()
                except sqlite3.OperationalError as exc:
                    attempts.append(exc.sqlite_errorcode)

    def traced(folder, name):
        db = connect(folder, name)
        db.set_trace_callback(race)
        return db

    monkeypatch.setattr(executor, "connect", traced)
    assert executor.submit(root, "first", "artifact", "prod", version) == "accepted"
    assert attempts == [sqlite3.SQLITE_BUSY]
    executor.authorize(root, "artifact", "prod", False)
    assert executor.submit(root, "later", "artifact", "prod", version) == "blocked"
    assert executor.receipts(root) == [("first", "artifact", "prod", version)]
