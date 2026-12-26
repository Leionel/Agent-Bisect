"""Day 5.8 — real project versions, explicit check selection, and no untrusted test paths."""
import json
from pathlib import Path

import pytest

from agentbisect.advisor import advise_on_changes
from agentbisect.behavior_memory import BehaviorMemoryStore, BehaviorRule
from agentbisect.investigator import InvestigationStore
from agentbisect.memory_guard import DreamingMemoryRecord
from agentbisect.repro_export import export_repro_test_package


def export(repo, folder, name="invoice", **opts):
    return export_repro_test_package(
        name=name, repo_path=repo, script_rel="invoice.py", output_dir=folder,
        assertions=[{"kind": "stdout_equals", "text": "100"}], run_self_check=False, **opts)


def test_sdk_advice_reads_symbols_expiry_and_only_continuous_guards(tmp_path):
    repo, home = tmp_path / "source", tmp_path / "home"
    repo.mkdir()
    (repo / "invoice.py").write_text("def compute_total(): return 100\nprint(compute_total())")
    store = InvestigationStore(home)
    for _ in range(2):
        store.create("billing", "Verify compute_total", repo_root=repo, auto_intake=False)
    store.create("billing", "Invoice module", repo_root=repo, auto_intake=False)
    store.create("billing", "Verify compute_total", repo_root=home, auto_intake=False)
    suite = home / "suite"
    export(repo, suite)
    export(repo, suite / "history", mode="historical_repro")
    export(repo, suite, "bug", intent="reproduce_bug")
    (suite / "test_noise.py").write_text("raise RuntimeError('never import')\n")
    BehaviorMemoryStore(home).save(BehaviorRule(
        rule_id="renamed", summary="Old path", affected_files=["lib/old.py"]))
    ledger = home / "dreaming_memory"
    ledger.mkdir()
    record = DreamingMemoryRecord(memory_id="old_rule", summary="old", content="private",
                                  expires_at="2001-01-01T00:00:00Z")
    (ledger / "old_rule.md").write_text(record.to_markdown(), encoding="utf-8")
    result = advise_on_changes(repo, ["invoice.py", "lib/old.py"], store_root=home,
                               memory_root=home, suite_dir=suite, ledger_dir=home)
    assert result["llm_calls_required"] == 0 and result["estimated_seconds"] is None
    assert [t["name"] for t in result["recommended_checks"]] == ["test_invoice.py"]
    assert len(result["related_incidents"]) == 3
    assert max(i["occurrences"] for i in result["related_incidents"]) == 2
    assert {i["match"] for i in result["related_incidents"]} == {"module", "symbol"}
    assert {r["reason"] for r in result["stale_rules"]} == {"missing_file", "expired"}
    assert "private" not in json.dumps(result)
    assert {a["id"] for a in result["actions"]} == {"view_impact", "run_recommended_checks", "dismiss"}


def test_empty_read_creates_nothing_and_rejects_outside(tmp_path):
    root = tmp_path / "empty"
    result = advise_on_changes(tmp_path, [], store_root=root)
    assert not root.exists()
    assert not result["recommended_checks"] and not result["related_incidents"]
    for path in ["../outside.py", "/tmp/foreign.py", "D:\\private.py"]:
        with pytest.raises(ValueError):
            advise_on_changes(tmp_path, [path], store_root=root)


def register(api, repo):
    project = "research-analyst"
    repo.mkdir()
    bad = "import sys\nn = int(sys.argv[1])\nprint(n + 15 if n == 100 else n)\n"
    fixed = "import sys\nn = int(sys.argv[1])\nprint(n)\n"
    (repo / "invoice.py").write_text(bad)
    row = api.post("/api/tracking", json=dict(project=project, action="add", kind="sync", target=str(repo))).json()
    cases = [dict(gate=g, name=g, assertions=[dict(kind="stdout_equals", text=str(n))], script_args=[str(n)])
             for g, n in zip(["regression", "repro", "anti_lazy", "mutation"], [8, 100, 0, 200])]
    response = api.post("/api/patch-compete", json=dict(
        project=project, source_id=row["id"], script_rel="invoice.py", export_pytest=True, cases=cases,
        candidates=[dict(kind="baseline", name="original"),
                    dict(kind="code_patch", name="fixed", file_overrides={"invoice.py": fixed})]))
    assert response.status_code == 200, response.text[:200]
    record = response.json()
    assert record["baseline_failed"] and record["result"]["export"]["self_check"]["passed"], record
    return row, record, fixed


def test_web_current_project_pass_regress_recover_and_stale_selection(tmp_path, monkeypatch):
    from starlette.testclient import TestClient
    from agentbisect.workbench import create_app

    repo, home = tmp_path / "source", tmp_path / "out"
    with TestClient(create_app(home), base_url="http://localhost", headers={"X-AgentBisect": "workbench"}) as api:
        row, record, fixed = register(api, repo)
        entry = repo / "invoice.py"
        url = "/api/tracking/run-recommended"

        def scan():
            return api.post("/api/tracking", json=dict(id=row["id"], project=row["project"], action="scan")).json()

        def payload():
            result = scan()
            check, = result["advisor_summary"]["recommended_checks"]
            return dict(id=row["id"], project=row["project"], revision=result["revision"], checks=[check["id"]],
                        confirm=True)

        entry.write_text(fixed)
        request = payload()
        for invalid in (dict(confirm=False), dict(project="trip-helper"), dict(id="unknown"), dict(checks=[]),
                        dict(checks=["0" * 24]), dict(checks=["../../test.py"]), dict(test_file="invoice.py")):
            assert api.post(url, json={**request, **invalid}).status_code == 400
        assert api.post(url, json=request, headers={"Origin": "https://example.org"}).status_code == 403
        assert not (home / "advisor_runs.jsonl").exists()
        good = api.post(url, json=request)
        assert good.status_code == 200, good.text
        assert good.json()["passed"] == 1, good.text
        current = scan()["advisor_summary"]
        assert current["estimated_seconds"] > 0 and current["risk"] == "checked"
        entry.write_text("import sys\nprint(int(sys.argv[1]) + 15)\n")
        assert api.post(url, json=request).status_code == 400
        failed = api.post(url, json=payload()).json()
        assert failed["failed"] == 1 and failed["reemerged"] == request["checks"]
        assert scan()["advisor_summary"]["risk"] == "high"
        report = advise_on_changes(repo, ["invoice.py"], store_root=home)
        assert report["reemerged"] == request["checks"]
        assert "正常对照" in failed["tests"][0]["detail"]
        monkeypatch.setenv("AB_SHOULD_NOT_ESCAPE", "secret")
        entry.write_text("import os\nassert not os.getenv('AB_SHOULD_NOT_ESCAPE')\n"
                         "assert os.environ['AGENTBISECT_OFFLINE'] == '1'\n"
                         "open('write.txt','w').close()\n" + fixed)
        recovered = api.post(url, json=payload()).json()
        assert recovered["tests"][0]["recovered"] and recovered["tests"][0]["passed"], recovered
        assert not (repo / "write.txt").exists()
        assert scan()["advisor_summary"]["reemerged"] == []
        entry.write_text("import missing_billing_dependency_for_test\n")
        incomplete = api.post(url, json=payload()).json()
        assert incomplete["errors"] == 1 and not incomplete["reemerged"]
        assert scan()["advisor_summary"]["risk"] == "incomplete"
        test = Path(record["result"]["export"]["test_file"])
        current = payload()
        test.write_text(test.read_text("utf-8") + "\nraise Exception('tampered')", encoding="utf-8")
        assert api.post(url, json=current).status_code == 400
        assert scan()["advisor_summary"]["recommended_checks"] == []
        assert len((home / "advisor_runs.jsonl").read_text().splitlines()) == 4


def test_l3_confirmed_guard_uses_current_source_and_never_runs_a_loose_file(tmp_path):
    from agentbisect.investigator import _ACTIVE_CTX, _tool_record_hypothesis, _tool_run_experiment
    from agentbisect.tracking import Tracker

    home, repo = tmp_path / "workbench", tmp_path / "project"
    repo.mkdir()
    entry = repo / "invoice.py"
    entry.write_text("import json\nprint(json.load(open('order.json'))['price'] + 15)\n")
    (repo / "order.json").write_text('{"price":100}')
    tracker = Tracker(home)
    add = tracker.action(dict(project="p", action="add", target=str(repo), kind="local"), {"p": {}})
    store = InvestigationStore(home / "sdk_store")
    inv = store.create("p", "Do invoices preserve prices?", repo_root=repo, script_rel="invoice.py",
                       source_id=add["id"], auto_intake=False)
    token = _ACTIVE_CTX.set({"store": store, "inv_id": inv["inv_id"], "repo_root": str(repo)})
    try:
        run = json.loads(_tool_run_experiment(label="correct_input", file_overrides={"order.json": '{"price":105}'}))
        _tool_record_hypothesis(hyp_id="H1", statement="Price inflated", prediction="input + 15",
                                status="confirmed", evidence_ref=run["run_id"], reverse_checked=True)
        store.export_confirmed_repro_test(inv["inv_id"], hyp_id="H1", name="fixed", intent="guard_fix",
                                          assertions=[dict(kind="stdout_equals", text="105")],
                                          run_self_check=False)
    finally:
        _ACTIVE_CTX.reset(token)
    export(repo, home / "exports", name="no_binding")
    entry.write_text("import json\nprint(json.load(open('order.json'))['price'])\n")
    result = tracker.action(dict(project="p", action="scan", id=add["id"]), {"p": {}})
    check, = result["advisor_summary"]["recommended_checks"]
    assert check["origin"] == "L3" and check["name"] == "test_fixed.py"
    report = tracker.run_recommended(dict(id=add["id"], project="p", revision=result["revision"],
                                          confirm=True, checks=[check["id"]]))
    assert report["passed"] == 1 and json.loads((repo / "order.json").read_text())["price"] == 100
