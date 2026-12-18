"""Project scoped navigation and real offline experiment regressions."""
import json
from pathlib import Path

from starlette.testclient import TestClient

from agentbisect.workbench import create_app

HEADERS = {"X-AgentBisect": "workbench"}
BASE = "http://localhost"
PROJECT = "research-analyst"


def client(root, **options):
    return TestClient(create_app(root, **options), base_url=BASE, headers=HEADERS)


def test_browsing_and_archived_evidence(tmp_path):
    archive = tmp_path / "prior"
    frozen = archive / "relay" / ("b"*32)
    frozen.mkdir(parents=True)
    report = dict(project="release-lab", mode="cross", artifact="build.7", id=frozen.name)
    (frozen / "report.json").write_text(json.dumps(report))
    before = list(archive.rglob("*"))
    with client(tmp_path / "current", evidence=[archive]) as http:
        assert http.get("/").is_success
        assert http.get("/api/history").json() == []
        index = http.get("/api/workspace").json()
        assert not index["sources"][0]["records"]
        assert {"preflight", "relay"} <= set(index["projects"]["release-lab"]["capabilities"])
        assert "sdk" in index["projects"][PROJECT]["capabilities"]
        source = index["sources"][1]
        assert source["records"][0]["id"] == frozen.name
        url = source["prefix"] + "/api/relay"
        assert http.get(url + "/" + frozen.name).json() == report
        assert http.post(url, json={"project":"release-lab","artifact":"not-allowed"}).status_code in (403,405)
        case = dict(project="release-lab", source=source["id"], kind="relay", id=frozen.name, saved=True)
        assert http.post("/api/cases", json={**case, "project": PROJECT}).status_code == 400
        assert http.post("/api/cases", json=case).is_success
        assert http.get("/api/workspace").json()["sources"][1]["records"][0]["saved"]
        assert http.post("/api/cases", json={**case, "saved": False}).is_success
        assert not http.get("/api/workspace").json()["sources"][1]["records"][0]["saved"]
        assert list(archive.rglob("*")) == before
        assert http.get("/api/relay/" + frozen.name).status_code == 404
        assert http.get("/api/sdk/runs").json()["runs"] == []


def test_workbench_probe_intervene_and_recheck(tmp_path):
    with client(tmp_path) as http:
        def run(**kw):
            return http.post("/api/investigations", json={"project":PROJECT, **kw})
        assert run(action="probe", value="bad").status_code == 400
        assert run(action="probe", value="16").status_code == 400
        assert run(action="probe", mode="live").status_code == 400
        assert not http.get("/api/sdk/runs").json()["runs"]
        first = run(action="probe", value="52").json()
        uid = first["diag_id"]
        assert first["trials"][0]["mutation"]["new"] == "52.0"
        assert not any(t["role"] == "counterfactual" for t in first["trials"])
        assert first["checks"] == {"state_consistency":"fail","non_interference":"pass"}
        diag = "/api/diagnoses/" + uid
        assert http.get(diag).json() == first
        assert http.get("/api/diagnoses/invalid").status_code == 404
        assert run(action="intervene", id=uid, index=90).status_code == 400
        assert http.post("/api/investigations",json={"action":"intervene","project":"wrong","id":uid,"index":0}).status_code == 400
        fixed = run(action="intervene", id=uid, index=0).json()
        assert fixed["parent"] == uid and fixed["diag_id"] != uid
        assert fixed["checks"]["state_consistency"] == "fail"
        assert fixed["trials"][-1]["matches_clean_control"]
        assert len(http.get("/api/sdk/runs").json()["runs"]) == 6
        assert http.get(diag).json() == first
        assert http.get("/api/sdk/regression/" + fixed["diag_id"]).is_success
        check = run(action="recheck", id=fixed["diag_id"]).json()
        assert check["parent"] == fixed["diag_id"] and check["checks"] == first["checks"]
        assert check["trials"][0]["mutation"] == first["trials"][0]["mutation"]
        assert not any(t["role"]=="counterfactual" for t in check["trials"])
        assert http.get("/api/workspace").json()["sources"][0]["records"]
        snapshot = tmp_path / "sdk_store" / "runs" / first["trials"][0]["run_id"] / "artifacts_before"
        assert http.post("/api/sdk/fork", json={"project":PROJECT, "stage":"bad",
                         "source_run_id":first["baseline_run_id"]}).status_code == 400
        (snapshot / "changed").write_text("drift")
        assert run(action="intervene", id=uid,index=0).status_code == 400
    with client(tmp_path) as http:
        assert http.get(diag).json() == first
        assert len(http.get("/api/workspace").json()["sources"][0]["records"]) == 14


def test_source_scoped_identity_for_duplicate_reports(tmp_path):
    uid = 'c' * 32
    run = 'd' * 32
    roots = [tmp_path / name for name in ('first', 'second')]
    for folder in roots:
        report = folder / 'relay' / uid / 'report.json'
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({
            "id": uid, "project": "release-lab", "mode": "cross", "artifact": "same",
            "note": folder.name, "variants": {"keep": {"branches": {"checked": {"run_id": run}}}},
        }))
    with client(tmp_path / "output", evidence=roots) as http:
        def archives():
            return http.get("/api/workspace").json()["sources"][1:]
        one, two = archives()
        assert one["id"] != two["id"]
        for src, folder in zip([one, two], roots):
            assert src["records"][0]["roles"][run] == "checked"
            assert http.get(src["prefix"] + '/api/relay/' + uid).json()["note"] == folder.name
        assert http.post("/api/cases", json={"source": two["id"], "kind": "relay", "project": "release-lab",
                                             "id": uid, "saved": True}).is_success
        assert [src["records"][0]["saved"] for src in archives()] == [False, True]
    with client(tmp_path / "output", evidence=roots[::-1]) as http:
        assert [src["records"][0]["saved"] for src in archives()] == [True, False]
