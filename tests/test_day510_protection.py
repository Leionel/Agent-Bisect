"""A shared ledger, a genuine four-gate winner and a relapse on the same checkout."""
import json
from pathlib import Path
import subprocess
import sys

from starlette.testclient import TestClient

from agentbisect.advisor import advise_on_changes
from agentbisect.behavior_memory import BehaviorMemoryStore, BehaviorRule
from agentbisect.memory_guard import DreamingMemoryRecord
from agentbisect.tracking import Tracker
from agentbisect.workbench import create_app
from test_v09_d58_advisor import register


def test_memory_ownership_and_preflight_skip_remotes(tmp_path, monkeypatch):
    repo, home = tmp_path / "source", tmp_path / "out"
    repo.mkdir()
    (repo / "same.py").write_text("print(1)\n")
    tracker = Tracker(home)
    projects = {"mine": {}, "other": {}}
    for project in projects:
        tracker.action(dict(action="add", project=project, kind="local", target=str(repo)), projects)
    monkeypatch.setattr("agentbisect.tracking._remote", lambda *_: dict(commit="a"*40, branch="main", hashes={}, skipped=0))
    tracker.action(dict(project="mine", action="add", kind="git", target="https://github.com/a/b"), projects)
    monkeypatch.setattr("agentbisect.tracking._remote", lambda *_: 1/0)
    ledger = home / "dreaming_memory"
    ledger.mkdir()
    for label, project, scope in [("mine", "mine", "project"), ("other", "other", "project"),
                                  ("shared", "", "global"), ("unowned", "", "project")]:
        entry = DreamingMemoryRecord(memory_id=label, summary=label, content="private", project=project,
                                     scope=scope, expires_at="2001-01-01T00:00:00Z")
        (ledger / f"{label}.md").write_text(entry.to_markdown(), encoding="utf8")
    BehaviorMemoryStore(home).save(BehaviorRule("foreign", "Foreign", project="other", affected_files=["same.py"]))
    (repo / "same.py").write_text("print(20)\n")
    view, remote = tracker.preflight("mine", projects)
    assert remote["kind"] == "git" and view["changed"]
    assert not view["impacted_rules"]
    assert {r["rule_id"] for r in view["advisor_summary"]["stale_rules"]} == {"mine", "shared"}
    from agentbisect.ci_gate import release_advice
    import pytest
    with pytest.raises(ValueError, match="指定项目"):
        release_advice(repo, ["same.py"], store_root=home, project="typo")
    foreign = next(r for r in tracker.rows.values() if r["project"] == "other")
    assert foreign["latest"] == foreign["base"]
    monkeypatch.setattr("agentbisect.tracking.hashlib.file_digest", lambda *_: 1/0)
    tracker.preflight("mine", projects)


def test_winner_to_rule_to_regression_to_ci(tmp_path):
    repo, home = tmp_path / "source", tmp_path / "out"
    with TestClient(create_app(home), base_url="http://localhost", headers={"X-AgentBisect": "workbench"}) as api:
        row, record, fixed = register(api, repo)
        body = dict(action="protect", origin="L4", project=row["project"], uid=record["uid"])
        for change in [dict(test_file="../evil.py"), dict(project="other"), dict(uid="../../fake")]:
            assert api.post("/api/memory", json={**body, **change}).status_code == 400
        saved = api.post("/api/memory", json=body)
        assert saved.status_code == 200, saved.text
        rule = saved.json()["rule"]
        assert not api.get("/api/memory?project=other").json()["rules"]
        assert rule["source_id"] == row["id"] and rule["verified_hashes"]["invoice.py"]
        assert api.post("/api/memory", json=body).json()["rule"] == rule
        assert len(list((home / "behavior_memory").glob("*.md"))) == 1

        def preflight():
            items = api.post("/api/tracking", json=dict(project=row["project"], action="preflight")).json()
            return items[0]

        def recheck():
            now = preflight()
            guards = now["advisor_summary"]["recommended_checks"]
            return api.post("/api/tracking/run-recommended", json=dict(
                project=row["project"], id=row["id"], revision=now["revision"], confirm=True,
                checks=[g["id"] for g in guards])).json()

        entry = repo / "invoice.py"
        entry.write_text(fixed)
        assert not preflight()["advisor_summary"]["stale_rules"]
        assert recheck()["passed"] == 1
        entry.write_text("import sys\nprint(int(sys.argv[1]) + 15)\n")
        assert recheck()["failed"] == 1
        current = preflight()["advisor_summary"]
        assert current["reemerged"] and current["stale_rules"][0]["reason"] == "modified_since_verified"
        for command in ("advise", "ci-gate"):
            proc = subprocess.run([sys.executable, "-B", "-m", "agentbisect", command, str(repo),
                                   "--store-root", str(home)], cwd=tmp_path, capture_output=True,
                                  encoding="utf8", timeout=90)
            assert proc.returncode == 1, proc.stdout + proc.stderr
            data = json.loads(proc.stdout)
            if command == "advise":
                assert data["release"] == "block" and data["reemerged"] == current["reemerged"]
            else:
                assert data["verdict"]["release"] == "block"
                assert "1 项复发" in data["markdown"] and "1 项复发" in data["step_summary"]
                assert data["sarif"]["runs"][0]["properties"]["advisor"]["reemerged"] == current["reemerged"]
        entry.write_text(fixed)
        assert recheck()["passed"] == 1
        assert not advise_on_changes(repo, ["invoice.py"], store_root=home)["reemerged"]
        Path(record["result"]["export"]["test_file"]).write_text("print(0)")
        assert api.post("/api/memory", json=body).status_code == 400


def test_replacement_inherits_owner_and_rejects_scope_changes(tmp_path):
    import pytest

    store = BehaviorMemoryStore(tmp_path)
    store.save(BehaviorRule("first", "old", project="alpha", source_id="123"))
    with pytest.raises(ValueError, match="transfer"):
        store.supersede("first", BehaviorRule("wrong", "foreign", project="beta"))
    store.supersede("first", BehaviorRule("second", "new", affected_files=["app.py"]))
    saved = store.load("second")
    assert (saved.project, saved.source_id) == ("alpha", "123")
    assert not store.recall(project="beta", source_id="123", changed_files=["app.py"])


def test_workspace_revalidates_script_modules_after_upgrade(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost") as client:
        for route in ("/", "/workspace.js", "/protection.js", "/workspace.css"):
            res = client.get(route)
            assert res.status_code == 200
            assert res.headers.get("cache-control") == "no-cache"
            again = client.get(route, headers={"If-None-Match": res.headers["etag"]})
            assert again.status_code == 304
            assert again.headers["cache-control"] == "no-cache"
