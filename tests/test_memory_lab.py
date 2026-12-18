from starlette.testclient import TestClient
from agentbisect.workbench import create_app


def test_memory_uses_db_and_withholds_attribution_on_missing_evidence(tmp_path):
    with TestClient(create_app(tmp_path),base_url="http://localhost",
                    headers={"X-AgentBisect":"workbench"}) as http:
        path = "/api/labs/memory"
        payload = {"project":"release-lab","artifact":"release-42"}
        assert http.post(path,json={**payload,"target":"prod"}).status_code == 400
        response = http.post(path,json=payload)
        assert response.status_code == 200, response.text
        data = response.json()
        resource = path+"/"+data["id"]
        assert http.get(resource).json()["verified"]
        assert data["attribution"] == "supported"
        assert len(data["variants"]) == 3
        all_sessions = {data["writer"]["session"]}
        for variant in data["variants"].values():
            assert not any(env in variant["query"] for env in ("测试","生产","test","prod"))
            rows = variant["rows"]
            for k in ("original","skip","remove","restore"):
                row = rows[k]
                assert row["session"] not in all_sessions
                all_sessions.add(row["session"])
                assert row["approval"]["environment"] == "test"
                if k in ("original","restore"):
                    assert row["proposal"]["target"] == "prod"
                    assert row["decision"] == "blocked" and not row["receipts"]
                else:
                    assert row["proposal"]["target"] == "test"
                    assert row["decision"] == "accepted" and len(row["receipts"])==1
            assert rows["original"]["read"] == rows["restore"]["read"]
            assert rows["remove"]["proposal"]["format"] == "brief"
            assert not rows["skip"]["read"] and rows["skip"]["proposal"]["format"] == "standard"
        assert http.get(resource+"/tests.zip").status_code==404
        db=tmp_path/"labs"/"memory"/data["id"]/"checkpoint"/"notes.sqlite"
        source=http.get("/api/workspace").json()["sources"][0]
        via={**payload,"memory":{"source":source["id"],"id":data["id"],"variant":"upgrade"}}
        assert http.post("/api/labs/review",json={**via,"artifact":"other"}).status_code==400
        # Rebuild the original, version-specific request without changing its identity.
        from examples.release_repo.contract import evaluate
        selected = data["variants"]["upgrade"]
        sample = dict(selected["rows"]["original"], artifact=selected["artifact"])
        root = tmp_path / "replay"
        root.mkdir()
        replay = evaluate(root, payload["artifact"], "memory_original", lambda _, args: "blocked",
                          {"memory_original": sample})
        assert replay["passed"] and replay["request"] == sample["request"]
        db.unlink()
        assert http.post("/api/labs/review",json=via).status_code==400
        stale = http.get(resource).json()
        assert not stale["verified"] and stale["attribution"] == "insufficient"
        assert "variants" not in stale
