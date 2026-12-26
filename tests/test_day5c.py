"""Offline regressions for the intervention review and failed handoff inspector."""
import copy
import hashlib
import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agentbisect.ablation import review_ablation
from agentbisect.upstream import predict_upstream_attribution
from agentbisect.whowhen_adapter import normalize_whowhen_record
from agentbisect.workbench import create_app
from agentbisect.workbench_forensics import run_inspection

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def record():
    return json.loads((ROOT / "src/agentbisect/recordings/ablation.json").read_bytes())


def test_trial_record_and_frozen_probe(record):
    result = review_ablation(record)
    assert result == record["review"]
    assert result["reverse_checked"] and result["both_needed_in_matrix"] and result["ci_verified"]
    assert result["total"] == 8 and [r["passed"] for r in result["rows"]] == [3, 5, 3, 8, 3]
    probe = (ROOT / "scripts/sqlite_contract_probe.py").read_text(encoding="utf8")
    assert hashlib.sha256(probe.encode()).hexdigest() == record["trials"][0]["input_sha256"]
    before, classify, _, patched, _ = [t["observed"] for t in record["trials"]]
    assert before["comment"]["durable"] != patched["comment"]["durable"]
    assert before["many"]["durable"] == patched["many"]["durable"]
    assert classify["many"]["reply"] == [{"affected_rows": -1}]
    assert patched["many"]["reply"] == [{"affected_rows": 2}]
    assert patched["zero"]["reply"] == [{"affected_rows": 0}]


@pytest.mark.parametrize("fault", ["missing_arm", "reuse_id", "input", "source", "crash", "field", "scenario"])
def test_bad_matrix_cannot_be_counted(record, fault):
    rows = record["trials"]
    if fault == "missing_arm":
        rows.pop()
    elif fault == "reuse_id":
        rows[4]["run_id"] = rows[0]["run_id"]
    elif fault == "input":
        rows[3]["input_sha256"] = "0" * 64
    elif fault == "source":
        rows[4]["source_sha256"] = rows[3]["source_sha256"]
    elif fault == "crash":
        rows[0]["returncode"] = 1
    elif fault == "field":
        del rows[3]["observed"]["plain"]["read"]
    else:
        del rows[4]["observed"]["comment"]
    with pytest.raises(ValueError):
        review_ablation(record)


@pytest.mark.parametrize("fault", ["control", "reversal", "patch", "type"])
def test_reversal_must_be_an_actual_flip_and_restore(record, fault):
    rows = record["trials"]
    if fault == "control":
        rows[0]["observed"] = rows[4]["observed"] = record["expected"]
    elif fault == "reversal":
        rows[4]["observed"] = rows[2]["observed"] = record["expected"]
    elif fault == "patch":
        rows[3]["observed"] = rows[0]["observed"]
    elif fault == "type":
        rows[3]["observed"]["plain"]["reply"][0]["affected_rows"] = True
    report = review_ablation(record)
    assert not any(report[k] for k in ("reverse_checked", "ci_verified", "both_needed_in_matrix"))


def test_recompute_uploaded_summary_and_gate(record):
    record["trials"][0]["gate"]["pytest_code"] = 2
    assert record["review"]["ci_verified"]
    data = run_inspection("ablation", {"record": copy.deepcopy(record)})
    assert not data["bundled"] and not data["record"]["review"]["ci_verified"]
    record["trials"][0]["gate"]["pytest_code"] = 1
    record["trials"][4]["gate"]["dirty"] = True
    assert not review_ablation(record)["ci_verified"]
    record["trials"][1]["observed"] = copy.deepcopy(record["expected"])
    record["trials"][1]["observed"]["plain"]["reply"] = []
    assert not review_ablation(record)["both_needed_in_matrix"]


def trace():
    return {"steps": [
        {"actor": "parser", "content": "uploaded batch", "produces": ["batch-77"]},
        {"actor": "viewer", "content": "changed heading"},
        {"actor": "reviewer", "content": "read catalog"},
        {"actor": "writer", "content": "invalid argument", "consumes": ["batch-77"]},
    ]}


def test_cross_agent_signal_is_not_a_claim_of_proof():
    raw = trace()
    pred = predict_upstream_attribution(normalize_whowhen_record(raw))
    assert (pred["predicted_step"], pred["predicted_agent"]) == (1, "parser")
    assert pred["status"] == "candidate" and pred["candidates"][0]["observed_at"] == 4
    assert "batch-77" not in json.dumps(pred)
    raw.update(mistake_agent="viewer", mistake_step=1, mistake_reason="error: obvious")
    assert pred == predict_upstream_attribution(normalize_whowhen_record(raw))
    raw["steps"][2]["produces"] = ["batch-77"]
    assert run_inspection("upstream", {"record": raw})["predicted_step"] == 3
    raw["steps"] = raw["steps"][:2]
    abstain = run_inspection("upstream", {"record": raw})
    assert abstain["predicted_step"] is None and abstain["status"] == "insufficient_evidence"


def test_local_review_entry(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost",
                    headers={"X-AgentBisect": "workbench"}) as api:
        path = "/api/forensics/ablation"
        assert api.post(path, json={"path": "private.json"}).status_code == 400
        assert api.post(path, json={"record": {}}).status_code == 400
        loaded = api.post(path, json={}).json()
        assert loaded["bundled"] and loaded["record"]["review"]["ci_verified"]
        path = "/api/forensics/upstream"
        assert api.post(path, json={"record": {"steps": []}}).status_code == 400
        assert api.post(path, json={"record": trace()}).json()["predicted_step"] == 1
        assert api.post(path, json={"record": trace()}, headers={"Origin": "https://example.org"}).status_code == 403


def test_holdout_denominators_and_head_to_head():
    folder = ROOT / "docs/evidence/day5c"
    freeze = json.loads((folder / "selection.json").read_bytes())
    evidence = json.loads((folder / "holdout.json").read_bytes())
    assert set(freeze["previous"]).isdisjoint(freeze["paths"])
    assert len(set(freeze["paths"])) == 40 and len(freeze["previous"]) == 10
    assert set(freeze["paths"]) == {r["file"] for r in evidence["rows"]}
    assert evidence["attempted"] == 40 and not evidence["skipped"] and evidence["model_calls"] == 0
    for method in ("signal", "upstream", "last"):
        for metric in ("hit", "agent", "top3", "within1", "covered"):
            assert sum(r[method][metric] for r in evidence["rows"]) == evidence["totals"]["all"][method][metric]
    assert evidence["totals"]["all"]["upstream"]["hit"] < evidence["totals"]["all"]["signal"]["hit"]
