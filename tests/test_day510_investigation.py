"""Day 5.10 regression boundaries and end-to-end investigation evidence."""
import asyncio
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentbisect import investigator as inv
from agentbisect.experiment_planner import verify_claim_vs_artifact
from agentbisect.trace import trace_script


def _source(tmp_path, *, budget=None):
    repo = tmp_path / "src"
    repo.mkdir()
    (repo / "main.py").write_text("from calculate import total\nprint(total(5))\n", encoding="utf-8")
    (repo / "calculate.py").write_text("def total(amount):\n    return amount * 23\n", encoding="utf-8")
    st = inv.InvestigationStore(tmp_path / "data")
    meta = st.create("local", "total?", repo_root=repo, script_rel="main.py", budget=budget)
    return st, meta["inv_id"], repo


FIX = {"calculate.py": "def total(amount):\n    return amount * 20\n"}
EXPECT = [{"kind": "returncode", "equals": 0}, {"kind": "stdout_equals", "text": "100"}]


def test_read_only_silent_mutation():
    res = verify_claim_vs_artifact(claimed_success=True, expected_write=False,
                                   before_files={}, after_files={"changed": "abc"})
    assert res["mismatch"] and res["verdict"] == "unexpected_write"


def test_installed_parent_refuses_stub(tmp_path, monkeypatch):
    site = tmp_path / "site-packages"
    pkg = site / "installed_vendor"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(site))
    repo = tmp_path / "src"
    repo.mkdir()
    (repo / "main.py").write_text("import installed_vendor.missing\n", encoding="utf-8")
    res = trace_script(repo, "main.py", output_dir=tmp_path / "out", auto_stub_missing=True)
    assert res["returncode"] != 0 and "ModuleNotFoundError" in res["stderr"]
    assert not res["stubbed_imports"]


def test_budget_preflight_without_partial_runs(tmp_path):
    st, iid, repo = _source(tmp_path, budget={"max_trials": 3})
    token = inv._ACTIVE_CTX.set({"store": st, "inv_id": iid, "repo_root": str(repo)})
    try:
        result = json.loads(inv._tool_verify_candidate_fix(FIX, EXPECT, normal_cases=[{"name": "extra"}]))
    finally:
        inv._ACTIVE_CTX.reset(token)
    assert result["reason"] == "trial_budget_exhausted"
    assert result["required_trials"] == 4 and result["remaining_trials"] == 3
    assert st.load(iid)["meta"]["trials"] == []
    assert not (st.root / "workspaces").exists()


def test_guard_fix_from_stubs_runs_standalone_on_buggy_fixed_and_real_parent(tmp_path):
    st, iid, repo = _source(tmp_path)
    prefix = "from no_vendor_510.submodule import tool\n@tool(name='sum')\n"
    (repo / "calculate.py").write_text(prefix + "def total(amount):\n    return amount * 23\n", encoding="utf-8")
    body = {"candidate_overrides": {"calculate.py": prefix + FIX["calculate.py"]}, "assertions": EXPECT}
    missing = inv.verify_candidate_fix(st, iid, body)
    assert missing["verification"]["reason"] == "missing_dependency"
    assert "auto_stub_missing" in missing["verification"]["next_action_hint"]
    body["auto_stub_missing"] = True
    data = inv.verify_candidate_fix(st, iid, body)
    assert data["verification"]["verified"], data
    meta = data["meta"]
    assert meta["budget"]["trials_used"] == 4 == len(meta["trials"])
    assert len({t["run_id"] for t in meta["trials"]}) == 4
    assert [t["stdout"].strip() for t in meta["trials"][1:]] == ["115", "100", "115"]
    assert meta["last_verification"]["verified"]
    assert not meta["hypotheses"][-1]["claim_minimal"]
    assert meta["hypotheses"][-1]["evidence_ref"] == meta["trials"][1]["run_id"]
    record = st.export_confirmed_repro_test(iid, intent="guard_fix", assertions=EXPECT,
                                           verify_buggy_fails=True, run_self_check=False)
    assert record["guard_fix_verification"]["passed"]
    assert record["verified_files"] == ["calculate.py", "main.py"]
    assert record["verified_hashes"]["main.py"] == hashlib.sha256((repo / "main.py").read_bytes()).hexdigest()
    assert record["verified_hashes"]["calculate.py"] != hashlib.sha256((repo / "calculate.py").read_bytes()).hexdigest()
    assert {r["module"] for r in record["stubbed_imports"]} == {"no_vendor_510", "no_vendor_510.submodule"}
    test = Path(record["test_file"])
    text = test.read_text(encoding="utf-8")
    assert "import agentbisect" not in text and str(repo) not in text
    assert FIX["calculate.py"] not in text
    # Direct test-function invocation with stdlib only. No site-packages or AgentBisect.
    command = [sys.executable, "-I", "-S", "-c",
               "import sys,runpy,pathlib;runpy.run_path(sys.argv[1])[sys.argv[2]](pathlib.Path.cwd())",
               str(test), test.stem]
    def check(name):
        work = tmp_path / name
        work.mkdir()
        return subprocess.run(command, cwd=work, capture_output=True, text=True, timeout=20,
                              env={**os.environ, "AGENTBISECT_TARGET_REPO": str(repo), "PYTHONPATH": ""})
    buggy = check("buggy")
    assert buggy.returncode and "stdout differs" in buggy.stderr, buggy.stderr
    (repo / "calculate.py").write_text(body["candidate_overrides"]["calculate.py"], encoding="utf-8")
    assert record["verified_hashes"]["calculate.py"] == hashlib.sha256((repo / "calculate.py").read_bytes()).hexdigest()
    good = check("repaired")
    assert good.returncode == 0, good.stderr
    (repo / "no_vendor_510").mkdir()
    (repo / "no_vendor_510/__init__.py").touch()
    assert check("real_parent").returncode


@pytest.mark.parametrize("name", ["os", "json.test", "openjiuwen", "../unsafe", "sdk'"])
def test_export_denies_untrusted_stub_names(name):
    from agentbisect.repro_export import render_standalone_pytest
    with pytest.raises(ValueError):
        render_standalone_pytest(name="test", script_rel="main.py", script_args=[], file_overrides={},
                                 assertions=EXPECT, stubbed_imports=[{"module": name}])


def test_default_offline_agent_leaves_budget_and_disagreement_evidence(tmp_path):
    st, _, repo = _source(tmp_path)
    (repo / "main.py").write_text("import missing_vendor510\nprint(115)\n", encoding="utf-8")
    meta = st.create("offline", "为什么下游失败？", repo_root=repo, script_rel="main.py", shadow_events=[
        {"actor": "planner", "content": "Define batch export plan."},
        {"actor": "fetcher", "content": "Fetched customer ledger.", "produces": ["ledger-v1"]},
        {"actor": "formatter", "content": "Formatted table headers."},
        {"actor": "writer", "content": "invalid argument while writing batch", "consumes": ["ledger-v1"]},
    ])
    data = asyncio.run(inv.run_investigation(st.root, meta["inv_id"], mode="stub", auto_stub_missing=True))
    saved = data["meta"]
    assert [saved["budget"][k] for k in ("max_steps", "max_trials", "max_llm_calls")] == [12, 6, 10]
    assert saved["budget"]["trials_used"] == len(saved["trials"]) == 1
    assert saved["trials"][0]["execution_env"] == "isolated_with_missing_dep_stubs"
    assert saved["trials"][0]["returncode"] == 0
    assert saved["disagreement"]["status"] == "disagreement_requires_intervention"
    assert saved["disagreement"]["recommended_experiment"]["step"] == 2
    assert saved["disagreement"]["recommended_experiment"]["changed_steps"] == 1
    assert {"experiment_planned", "locator_disagreement"} <= {e["kind"] for e in data["timeline"]}
    assert not any(h["status"] == "confirmed" for h in saved["hypotheses"])


def test_inv_missing_dependency_hint_and_no_false_trace(tmp_path):
    st, iid, repo = _source(tmp_path)
    (repo / "main.py").write_text("import vendor_510_never_installed\n", encoding="utf-8")
    tok = inv._ACTIVE_CTX.set({"store": st, "inv_id": iid, "repo_root": str(repo)})
    try:
        result = json.loads(inv._tool_run_experiment("missing"))
        plan = json.loads(inv._tool_plan_discriminating_experiment())
    finally:
        inv._ACTIVE_CTX.reset(tok)
    assert result["returncode"] != 0 and "auto_stub_missing" in result["next_action_hint"]
    assert plan["disagreement"]["status"] == "insufficient_evidence"
    assert st.load(iid)["meta"]["disagreement"]["step_count"] == 0


def test_http_verify_forwards_script_args_and_requires_correct_assertions(tmp_path):
    from starlette.testclient import TestClient
    from agentbisect.workbench import create_app

    bench, repo = tmp_path / "b", tmp_path / "r"
    bench.mkdir()
    repo.mkdir()
    (repo / "main.py").write_text(
        "import sys, missing_sdk_510\nfrom calculate import total\nprint(total(int(sys.argv[1])))\n",
        encoding="utf-8",
    )
    (repo / "calculate.py").write_text("def total(amount):\n    return amount * 23\n", encoding="utf-8")
    st = inv.InvestigationStore(bench / "sdk_store")
    with TestClient(create_app(bench), base_url="http://127.0.0.1",
                    headers={"X-AgentBisect": "workbench"}) as client:
        project = "research-analyst"
        source = client.post("/api/tracking", json=dict(action="add", project=project, kind="local", target=str(repo)))
        assert source.status_code == 200, source.text
        start = dict(project=project, source_id=source.json()["id"], question="total?",
                     script_rel="main.py", script_args=["5"], run_now=False)
        assert client.post("/api/investigator/start", json={**start, "project": "foreign"}).status_code == 400
        created = client.post("/api/investigator/start", json=start)
        assert created.status_code == 200, created.text
        iid = created.json()["meta"]["inv_id"]
        url = f"/api/investigator/{iid}"
        rejected = client.post(url + "/verify-fix", json={"candidate_overrides": FIX, "assertions": []})
        assert rejected.status_code == 400
        assert not st.load(iid)["meta"]["trials"]
        response = client.post(url + "/verify-fix", json={
            "candidate_overrides": FIX, "assertions": EXPECT, "auto_stub_missing": True,
        })
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["verification"]["verified"]
        meta = client.get(url).json()["meta"]
        assert meta["last_verification"]["verified"]
        assert meta["budget"]["trials_used"] == 3
        assert all(row["script_args"] == ["5"] for row in meta["trials"])
        assert all(row["stubbed_imports"][0]["module"] == "missing_sdk_510" for row in meta["trials"])
        assert (repo / "calculate.py").read_text(encoding="utf-8").endswith("amount * 23\n")
        exported = client.post(url + "/export-repro", json=dict(intent="guard_fix", assertions=EXPECT,
                                                                name="price_guard", run_self_check=False))
        assert exported.status_code == 200, exported.text
        record = exported.json()["export"]
        assert record["guard_fix_verification"]["passed"]
        stored = client.post("/api/memory", json=dict(action="protect", origin="L3", project=project,
                                                       inv_id=iid, name=record["name"]))
        assert stored.status_code == 200, stored.text
        rule = stored.json()["rule"]
        assert rule["affected_files"] == ["calculate.py", "main.py"]
        assert rule["verified_hashes"] == record["verified_hashes"]
        (repo / "calculate.py").write_text(FIX["calculate.py"], encoding="utf-8")
        preflight = client.post("/api/tracking", json=dict(action="preflight", project=project)).json()[0]
        summary = preflight["advisor_summary"]
        assert not summary["stale_rules"]
        assert summary["recommended_checks"][0]["matched_files"] == ["calculate.py"]


def test_plain_process_does_not_preload_the_agent_runtime(tmp_path):
    repo = tmp_path / "plain"
    repo.mkdir()
    (repo / "app.py").write_text("import sys\nassert 'openjiuwen' not in sys.modules\nprint(115)\n")
    run = trace_script(repo, "app.py", output_dir=tmp_path / "store", offline=True)
    assert run["returncode"] == 0 and run["stdout"].strip() == "115"
    assert run["record_kind"] == "process" and run["run_ids"]
