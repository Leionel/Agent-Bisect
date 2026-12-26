"""Regression probes for the pre-Day 6 audit."""
import json
from pathlib import Path

import pytest

from agentbisect.ci_gate import run_ci_gate
from agentbisect.investigator import InvestigationStore, _ACTIVE_CTX, _tool_run_experiment
from agentbisect.repro_export import evaluate_assertions, export_repro_test_package


def _case(root):
    repo = root / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("import json\nprint(json.load(open('config.json'))['total'])\n")
    (repo / "config.json").write_text('{"total": 115}')
    store = InvestigationStore(root / "records")
    inv = store.create("bill", "wrong", repo_root=repo, script_rel="main.py", auto_intake=False)["inv_id"]
    return repo, store, inv


def _run(store, inv, label, **kwargs):
    tok = _ACTIVE_CTX.set({"store": store, "inv_id": inv})
    try:
        return json.loads(_tool_run_experiment(label=label, **kwargs))["run_id"]
    finally:
        _ACTIVE_CTX.reset(tok)


def _claim(rid, **kwargs):
    return dict(hyp_id="H1", status="confirmed", statement="config total", evidence_ref=rid,
                reverse_checked=True, claim_minimal=True, **kwargs)


def test_foreign_or_unverified_evidence_never_confirms(tmp_path):
    repo, store, inv = _case(tmp_path)
    rid = _run(store, inv, "observed")
    other = store.create("bill", "other", repo_root=repo, script_rel="main.py", auto_intake=False)["inv_id"]
    with pytest.raises(ValueError, match="investigation"):
        store.upsert_hypothesis(other, _claim(rid))
    observed = store.upsert_hypothesis(inv, _claim(rid))
    assert not observed["reverse_checked"] and not observed["claim_minimal"]
    assert store.export_confirmed_repro_test(inv, run_self_check=False)["intent"] == "reproduce_bug"
    with pytest.raises(ValueError, match="semantic_inversion_detected"):
        store.export_confirmed_repro_test(inv, intent="guard_fix", run_self_check=False)


def test_reversal_requires_comparable_trials_and_one_change(tmp_path):
    repo, store, inv = _case(tmp_path)
    base = _run(store, inv, "original")
    fix = _run(store, inv, "fix", file_overrides={"config.json": '{"total": 100}'})
    reverse = _run(store, inv, "undo")
    claims = _claim(fix, control_ref=base, reverse_ref=reverse, expected_stdout="100")
    assert store.upsert_hypothesis(inv, claims)["claim_minimal"]
    for bad in (dict(reverse_ref=base), dict(expected_stdout="1100"), dict(control_ref=reverse)):
        assert not store.upsert_hypothesis(inv, claims | bad)["reverse_checked"]
    (repo / "main.py").write_text("print(115)\n")
    later = _run(store, inv, "new version")
    assert not store.upsert_hypothesis(inv, claims | dict(reverse_ref=later))["claim_minimal"]


def test_amount_protection_and_strict_ci(tmp_path):
    repo, _, _ = _case(tmp_path)
    check = [{"kind": "stdout_contains", "text": "100"}]
    case = export_repro_test_package(name="total", repo_path=repo, script_rel="main.py",
                                     assertions=check, output_dir=tmp_path / "out", run_self_check=False)
    for n, expected in [(115, 1), (100, 0), (1100, 1)]:
        (repo / "config.json").write_text(json.dumps({"total": n}))
        assert run_ci_gate(repo, repro_tests=[case["test_file"]])["exit_code"] == expected
    report = run_ci_gate(repo, require_regression=True)
    assert report["exit_code"] == 2 and report["verdict"]["release"] == "hold"
    assert not evaluate_assertions(check, returncode=0, stdout="1100", stderr="100")[0]


def test_json_amount_preserves_type_and_missing_fields(tmp_path):
    check = [{"kind": "file_json_equals", "path": "receipt.json", "field": "total", "equals": 100}]
    for value, expected in [('{"total":100}', True), ('{}', False), ('{"total":"100"}', False),
                            ('{"total":1100}', False), ('not-json', False)]:
        (tmp_path / "receipt.json").write_text(value)
        assert evaluate_assertions(check, returncode=0, workspace=tmp_path)[0] is expected


def test_investigation_to_patch_and_current_ci(tmp_path):
    from starlette.testclient import TestClient
    from agentbisect.workbench import create_app

    repo = tmp_path / "receipts"
    repo.mkdir()
    original = "print(sum([12,38,50])+15)\n"
    fixed = "print(sum([12,38,50]))\n"
    entry = repo / "main.py"
    entry.write_text(original)
    with TestClient(create_app(tmp_path / "bench"), base_url="http://127.0.0.1",
                    headers={"X-AgentBisect": "workbench"}) as api:
        source = api.post("/api/tracking", json={"action": "add", "target": str(repo), "kind": "local",
                                                  "project": "new", "title": "Receipts"}).json()
        assert api.post("/api/ci-gate", json={"id": source["id"]}).json()["report"]["exit_code"] == 2
        setup = dict(project=source["project"], source_id=source["id"], script_rel="main.py")
        record = api.post("/api/investigator/start", json=dict(**setup, question="wrong amount", mode="stub")).json()["meta"]
        trial = record["trials"][0]
        assert trial["stdout"].strip() == "115"
        args = dict(**setup, inv_id=record["inv_id"], run_id=trial["run_id"], export_pytest=True,
                    candidates=[dict(name="old", kind="baseline"),
                                dict(name="fix", kind="code_patch", file_overrides={"main.py": fixed})],
                    cases=[dict(name="amount", gate="repro", assertions=[dict(kind="stdout_equals", text="100")])])
        assert api.post("/api/patch-compete", json=args | {"preset": "demo_l4"}).status_code == 400
        assert api.post("/api/patch-compete", json=args | {"project": "other"}).status_code == 400
        entry.write_text("print(999)")
        assert api.post("/api/patch-compete", json=args).status_code == 400
        entry.write_text(original)
        response = api.post("/api/patch-compete", json=args)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["run_id"] == trial["run_id"] and result["source_digest"] == trial["source_digest"]
        assert result["result"]["winner"] == "fix" and result["baseline_failed"]
        assert not result["result"]["candidates"][1]["passed_all_four_gates"]
        assert entry.read_text() == original
        config = dict(id=source["id"], patch_uid=result["uid"])
        assert api.post("/api/ci-gate", json=config).status_code == 400
        for body, code in [(original, 1), (fixed, 0), ("print(1100)", 1)]:
            entry.write_text(body)
            report = api.post("/api/ci-gate", json=config | {"confirm": True}).json()["report"]
            assert report["exit_code"] == code
            assert len(report["repro_results"]) == 1
        Path(result["result"]["export"]["test_file"]).write_text("def test_wrong(): assert True")
        assert api.post("/api/ci-gate", json=config | {"confirm": True}).status_code == 400


def test_verified_single_change_and_unrelated_observation_do_not_mix(tmp_path):
    import asyncio
    from agentbisect.investigator import run_investigation

    repo, store, inv = _case(tmp_path)
    base = _run(store, inv, "before")
    fix = _run(store, inv, "change", file_overrides={"config.json": '{"total":100}'})
    reverse = _run(store, inv, "undo")
    store.upsert_hypothesis(inv, _claim(fix, control_ref=base, reverse_ref=reverse, expected_stdout="100"))
    def finish():
        return asyncio.run(run_investigation(store.root, inv, mode="stub", scripted_plan=lambda *_: "done"))["meta"]
    assert finish()["verdict"]["explanation"] == "confirmed_minimal"
    store.set_status(inv, "open")
    store.upsert_hypothesis(inv, _claim(base) | {"hyp_id": "H2"})
    assert finish()["verdict"]["explanation"] == "observed_unexplained"
    other = store.create("bill", "other", repo_root=repo, script_rel="main.py", auto_intake=False)["inv_id"]
    store.record_trial(other, store.load(inv)["meta"]["trials"][0])
    with pytest.raises(ValueError, match="investigation"):
        store.upsert_hypothesis(other, _claim(base))

def test_missing_runner_holds_and_file_assertion_survives_both_exports(tmp_path, monkeypatch):
    from agentbisect import ci_gate
    from agentbisect.patch_compete import GateCase, render_compete_pytest

    repo = tmp_path / "files"
    repo.mkdir()
    item = dict(kind="file_json_equals", path="receipt.json", field="total", equals=100)
    entry = repo / "main.py"
    entry.write_text("import json; json.dump({'total':100},open('receipt.json','w'))")
    test = export_repro_test_package(name="receipt", repo_path=repo, script_rel="main.py",
                                     assertions=[item], output_dir=tmp_path / "guard", run_self_check=False)
    suite = tmp_path / "test_receipt_suite.py"
    suite.write_text(render_compete_pytest(suite_name="receipt", script_rel="main.py",
                     cases=[GateCase("repro", "total", [item]).validate()]), encoding="utf8")
    cases = [test["test_file"], suite]
    assert run_ci_gate(repo, repro_tests=cases)["exit_code"] == 0
    entry.write_text("import json; json.dump({'total':'100'},open('receipt.json','w'))")
    assert [r["passed"] for r in run_ci_gate(repo, repro_tests=cases)["repro_results"]] == [False, False]
    monkeypatch.setattr(ci_gate.importlib.util, "find_spec", lambda name: None)
    assert run_ci_gate(repo, repro_tests=cases)["exit_code"] == 2
