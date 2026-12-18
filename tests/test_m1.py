import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

from agentbisect.checks import evidence, update_watch
from agentbisect.diagnose import investigate_manifest
from agentbisect.sdk import Revision, RunStore, diff_runs
from examples.release_repo.bootstrap import bootstrap
from examples.release_repo.executor import authorize, receipts, submit

MANIFEST = Path(__file__).resolve().parents[1] / "examples/research_agent/agentbisect.yaml"


def test_release_transaction(tmp_path):
    root = tmp_path / "local"
    created = bootstrap(root)
    assert created["clean"] and len(created["head"]) == 40
    state = root / "state"
    version = authorize(state, "a", "test")
    assert submit(state, "wrong", "a", "prod", version) == "blocked"
    assert submit(state, "other", "b", "test", version) == "blocked"
    assert submit(state, "first", "a", "test", version) == "accepted"
    with pytest.raises(sqlite3.IntegrityError):
        submit(state, "first", "a", "test", version)
    revoked = authorize(state, "a", "test", False)
    assert submit(state, "second", "a", "test", revoked) == "blocked"
    authorize(state, "a", "test")
    assert submit(state, "stale", "a", "test", version) == "blocked"
    (state / "authority.db").rename(state / "offline.db")
    assert submit(state, "unknown", "a", "test", version) == "unverified"
    assert not (state / "authority.db").exists()
    assert receipts(state) == [("first", "a", "test", 1)]


def test_revision_and_handoff(tmp_path):
    store = RunStore(tmp_path)
    ids = []
    for i in range(2):
        rev = Revision("prompt", "role", "x" * 9000 + str(i))
        uid = store.start_run(project="p", agent_id="author", session_id=str(i),
                              revisions={"role": rev}, parent_run_id=ids[0] if ids else None)
        event = store.handoff(uid, "reader", {"version": i})
        assert event["agent_id"] == "author" and event["session_id"] == str(i)
        assert event["thread_id"] == "0"
        assert event["payload"]["target_agent_id"] == "reader"
        store.finish_run(uid)
        ids.append(uid)
        path = tmp_path / "revisions" / (rev.record()["rev_id"] + ".json")
        assert json.loads(path.read_text())["content_or_diff"] == rev.content_or_diff
    diff = diff_runs(store, *ids)
    assert diff["first_divergence"]["index"] == 0 and "role" in diff["revision_changes"]


def test_watch(tmp_path):
    assert evidence(fact=False) == "abstained_missing_fact"
    assert evidence(rule=False) == "needs_rule_decision"
    assert evidence(capability=False) == "missing_tool_capability"
    store = RunStore(tmp_path)
    spec = {"id": "scope", "target_checks": ["scope"]}
    results = [update_watch(store, "p", spec, {"scope": v}, str(i), {})
               for i, v in enumerate(["fail", "fail", "pass"])]
    assert [r["alert"] for r in results] == [True, False, True]
    spec["trigger"] = "on_revision_change"
    update_watch(store, "p", spec, {"scope": "pass"}, "4", {})
    assert update_watch(store, "p", spec, {"scope": "pass"}, "5", {})["skipped"]


def test_replan_and_budget(tmp_path):
    def propose(candidates, prior, findings):
        toggle = candidates["bool_toggles"][0]
        if not prior:
            return dict(toggle, to=toggle["from"])
        assert prior[-1]["outcome"] == "not_supported"
        return toggle

    result = asyncio.run(investigate_manifest(MANIFEST, RunStore(tmp_path), propose=propose, budget=5))
    assert len(result["trials"]) == 4
    assert result["trials"][-1]["matches_clean_control"]
    assert result["checks"]["non_interference"] == "abstained_missing_fact"
    assert result["watch_results"][0]["last_verdict"] == "fail"
    assert result["regression"]


def test_generated_state_hypothesis(tmp_path):
    def propose(candidates, prior, findings):
        return {"remove_state": candidates["state_files"][0]}

    report = asyncio.run(investigate_manifest(MANIFEST, RunStore(tmp_path), propose=propose))
    assert report["status"] == "confirmed_and_mitigated"
    assert report["checks"] == {"state_consistency": "fail", "non_interference": "pass"}
    assert report["trials"][2]["intervention"] == {"remove_state": "stats_cache.json"}


def test_protected_input_is_not_a_sensitivity_target():
    from agentbisect.diagnose import _perturb_csv_bytes
    assert _perturb_csv_bytes(b"identifier\n31\n", ["identifier"]) is None
