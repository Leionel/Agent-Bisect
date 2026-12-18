import subprocess
import sys
from zipfile import ZipFile

import pytest
from starlette.testclient import TestClient

from agentbisect.workbench import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path/"runs"), base_url="http://127.0.0.1",
                    headers={"X-AgentBisect": "workbench"}) as http:
        yield http


@pytest.mark.parametrize("project,case,east", [
    ("office", "original", 9), ("office", "note", 0), ("release", "replace", 2),
    ("release", "withdraw", 2), ("tickets", "late_revoke", 2)
])
def test_workbench(client, tmp_path, project, case, east):
    args = dict(project=project, case=case, east=east)
    run = client.post("/api/run", json=args).json()
    trials = run["trials"]
    path = "/api/item/" + run["id"] + "/"
    assert client.get(path+"experiment.json").json() == run
    assert client.get("/api/history").json()[0]["case"] == case
    assert run["contract"]["missing"]
    assert client.get(path+"handoff.contract.json").json()["projects"][project] == run["contract"]
    assert len(set(t["session"] for t in trials.values())) == len(trials)
    if project == "office":
        assert trials["rebuild"]["observed"]["chart"] == [east+1, 2, 3]
        assert not trials["rebuild"]["issues"]
        assert trials["source"]["book"]["hits"][0]["cell"] == "Audit!C2"
        assert bool(trials["sheet"]["comments"]) == (case == "note")
    if project == "release":
        assert bool(trials["manifest"]["file"]) == (case != "withdraw")
        assert trials["cache"]["issues"]
    if project == "tickets":
        assert trials["by_text"]["issues"] == ["unauthorized"]
        assert not trials["verified"]["issues"]
    for t in trials.values():
        if t["file"]:
            assert client.get(path+t["file"]).is_success
    zip_path = tmp_path/"regression.zip"
    zip_path.write_bytes(client.get(path+"regression.zip").content)
    with ZipFile(zip_path) as z:
        z.extractall(tmp_path/"export")
    subprocess.run([sys.executable, "-I", "-S", "test_bisect_handoff.py"],
                   cwd=tmp_path/"export", check=True, timeout=30)
    again = client.post("/api/run", json=args).json()
    assert again["checkpoint"] == run["checkpoint"] and again["id"] != run["id"]
    assert client.get(path+"experiment.json").json() == run


def test_workbench_limits(client):
    assert client.get("/").is_success
    assert client.get("/api/item/abc/.env").status_code == 404
    assert client.post("/api/run", json={}, headers={"origin":"https://outside.invalid"}).status_code == 403
    for arg in [None, {}, dict(project="../", case="replace", east=2),
                dict(project="office", case="original", east=100),
                dict(project="tickets", case="note", east=2)]:
        assert client.post("/api/run", json=arg).status_code == 400


def test_workbench_reopen(client, tmp_path):
    args = dict(project="release", case="replace", east=2)
    first = client.post("/api/run", json=args).json()
    with TestClient(create_app(tmp_path/"runs"), base_url="http://localhost",
                    headers={"X-AgentBisect": "workbench"}) as reopened:
        args.update(previous=first["id"], case="extra")
        again = reopened.post("/api/run", json=args).json()
        assert first["checkpoint"] == again["checkpoint"]
        assert again["trials"]["directory"]["issues"] == ["package_mismatch"]
        args.update(project="tickets", case="after")
        assert reopened.post("/api/run", json=args).status_code == 400
