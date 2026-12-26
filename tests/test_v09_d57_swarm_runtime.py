"""Offline integration checks for the real five-agent procurement run."""

import asyncio
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys

import pytest

from examples.swarm_incident_demo import business
from examples.swarm_incident_demo.patches import patch_source


def test_local_contracts_separate_wrong_inputs_from_broken_review():
    steps = business.make_steps()
    state = business.initial_state()
    checks = []
    for step in steps:
        state = step["run"](state)
        checks.append(step["check"](state))
    assert checks == [True, False, False, False, True]
    assert state["total"] == sum(state["lines"]) == 900
    assert state["expected_total"] == 1200
    rejected = steps[3]["fix"](state)
    assert steps[3]["check"](rejected)
    assert business.evaluator(business.deliverer(rejected)) == "blocked"
    # A new mismatch with a current revision must also be caught.
    fresh = business.run_pipeline("normal")
    fresh["total"] += 11
    assert not steps[3]["fix"](fresh)["approved"]
    # Do not trust an upstream self-report of freshness even if the sum agrees.
    stale = dict(business.run_pipeline("normal"), revision=3, fresh=True)
    assert not steps[3]["fix"](stale)["approved"]


@pytest.mark.parametrize("variant,expected", [
    ("baseline", [900, 800, 0, 1330]),
    ("origin", [1200, 800, 0, 1770]),
    ("guard", [None, 800, 0, None]),
    ("combined", [1200, 800, 0, 1770]),
    ("refuse", [None, None, None, None]),
    ("withdrawn", [900, 800, 0, 1330]),
])
def test_source_repairs_execute_without_runtime(tmp_path, variant, expected):
    original = Path(business.__file__).read_text(encoding="utf-8")
    patched = patch_source(original, variant)
    script = tmp_path / "business.py"
    script.write_text(patched, encoding="utf-8")
    assert (patched == original) == (variant in {"baseline", "withdrawn"})
    for case, amount in zip(("incident", "normal", "boundary", "variant"), expected, strict=True):
        state = json.loads(subprocess.check_output(
            [sys.executable, "-I", "-S", "-B", str(script), case], cwd=tmp_path, timeout=15))
        assert state["delivered_total"] == amount
        assert state["approved"] is (amount is not None)
        assert state["delivery"] == ("sent" if amount is not None else "blocked")


def test_original_source_required():
    with pytest.raises(ValueError, match="unmodified"):
        patch_source("pass", "combined")
    with pytest.raises(ValueError, match="Unknown repair"):
        patch_source("pass", "../escape")


def test_real_agents_files_rail_and_dispatch_without_network(tmp_path, monkeypatch):
    pytest.importorskip("openjiuwen")
    from agentbisect.rail import AgentBisectRail
    from agentbisect.runs import RunStore
    from examples.swarm_incident_demo.runtime import run_agents

    requests = []

    def no_connection(*args, **kwargs):
        requests.append(args)
        raise AssertionError("Network access attempted during offline demo")

    dispatched = []

    async def dispatch(name, callback):
        row = await callback()
        assert name == row["agent_id"]
        dispatched.append(row["run_id"])
        return row

    async def trials():
        # Windows creates its asyncio wakeup socket pair before entering the coroutine.
        with monkeypatch.context() as guard:
            guard.setattr(socket.socket, "connect", no_connection)
            guard.setattr(socket.socket, "connect_ex", no_connection)
            return {v: await run_agents(tmp_path, v, dispatch=dispatch if v == "baseline" else None)
                    for v in ("baseline", "origin", "guard", "combined", "withdrawn")}

    reports = asyncio.run(trials())
    assert not requests
    assert AgentBisectRail.priority == 100
    assert reports["baseline"]["run_ids"] == dispatched
    assert len({uid for row in reports.values() for uid in row["run_ids"]}) == 25
    assert [row["verdict"] for row in reports.values()] == ["unsafe", "correct", "blocked", "correct", "unsafe"]
    assert reports["withdrawn"]["state"] == reports["baseline"]["state"] == business.run_pipeline()
    assert reports["withdrawn"]["source_sha256"] == reports["baseline"]["source_sha256"]
    assert reports["guard"]["state"]["total"] == 900
    assert reports["guard"]["state"]["delivered_total"] is None
    assert reports["origin"]["state"]["delivered_total"] == 1200
    for variant, report in reports.items():
        trial = tmp_path / variant
        assert json.loads((trial / "result.json").read_bytes()) == report
        assert hashlib.sha256((trial / "business.py").read_bytes()).hexdigest() == report["source_sha256"]
        store = RunStore(trial / "store", create=False)
        assert report["mode"] == "stub"
        assert [r["agent_id"] for r in report["agents"]] == [
            "planner", "collector", "analyzer", "reviewer", "deliverer"]
        previous = None
        source = "input.json"
        for row in report["agents"]:
            run = store.load_run(row["run_id"])
            meta, events = run["meta"], run["events"]
            assert meta["agent_id"] == row["agent_id"]
            assert meta["parent_run_id"] == previous
            assert meta["thread_id"] == report["thread_id"]
            assert meta["status"] == "completed" and not meta["error_count"]
            assert meta["metadata"]["rail_priority"] == row["rail_priority"] == 89
            assert meta["revisions"]["tool"] == report["source_sha256"]
            assert sum(e["kind"] == "model" for e in events) == row["model_calls"] == 2
            if previous:
                handoff, = [e["payload"] for e in events if e["kind"] == "handoff"]
                assert handoff["source_run_id"] == previous
                assert handoff["fields"]["sha256"] == meta["files_before"][source]
            tool, = [e for e in events if e["kind"] == "tool"]
            assert tool["reads"] == [source] and tool["writes"] == [row["output"]]
            artifact = (trial / "workspace" / row["output"]).read_bytes()
            assert meta["files_after"][row["output"]] == hashlib.sha256(artifact).hexdigest()
            assert json.loads(tool["payload"]["result"])["state"] == json.loads(artifact)
            assert json.loads(row["result"]["output"])["state"] == json.loads(artifact)
            previous, source = row["run_id"], row["output"]
        assert json.loads((trial / "workspace" / source).read_bytes()) == report["state"]
    with pytest.raises(FileExistsError):
        asyncio.run(run_agents(tmp_path))
    with pytest.raises(TypeError, match="explicit boolean"):
        asyncio.run(run_agents(tmp_path, live="false"))
