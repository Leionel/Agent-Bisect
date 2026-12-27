"""Generalized role analysis and evidence boundaries for supplied Swarm data."""
import base64
from copy import deepcopy
import hashlib
import io
import itertools
import json
import subprocess
import sys
import zipfile

import pytest

from agentbisect.causal_roles import analyze_causal_roles, min_cost_fix_recommendation
from agentbisect.runs import RunStore
from agentbisect.swarm_bridge import analyze_swarm_trajectory_roles, import_swarm_trajectory_archive
from agentbisect.swarm_incident import inspect_swarm


def _steps():
    def stage(name):
        return dict(name=name, role="sensor", check=lambda s: s[name] == 1,
                    run=lambda s: dict(s, **{name: s["raw"]}), fix=lambda s: dict(s, **{name: 1}))

    return [stage("alpha"), stage("beta"),
            dict(name="safety", role="质检", is_guard=True,
                 run=lambda s: dict(s, ok=True),
                 fix=lambda s: dict(s, ok=s["alpha"] == s["beta"] == 1),
                 check=lambda s: s["ok"] == (s["alpha"] == s["beta"] == 1))]


def _outcome(s):
    if not s["ok"]:
        return "blocked"
    return "correct" if s["alpha"] == s["beta"] == 1 else "unsafe"


def test_multi_fault_requires_joint_fix_and_individual_withdrawals():
    steps = _steps()
    report = analyze_causal_roles(steps, {"raw": 0}, _outcome, normal_states=[{"raw": 1}])
    assert report["status"] == "confirmed"
    assert report["multi_cause"]["algorithm"] == "ddmin"
    assert report["multi_cause"]["minimal_factors"] == [1, 2]
    assert report["multi_cause"]["verified_1_minimal"] is True
    assert report["dag"]["culprit_ids"] == ["step-1", "step-2"]
    assert [n["role"] for n in report["nodes"]] == ["origin", "origin", "missed_guard"]
    for node in report["nodes"][:2]:
        assert node["evidence"]["single_fix_outcome"] == "unsafe"
        assert node["evidence"]["withdraw_one_outcome"] == "unsafe"
    steps[2].update(role="reviewer", is_guard=False)
    assert analyze_causal_roles(steps, {"raw": 0}, _outcome)["nodes"][2]["role"] == "propagator"
    steps[2]["is_guard"] = "true"
    with pytest.raises(TypeError, match="is_guard"):
        analyze_causal_roles(steps, {"raw": 0}, _outcome)


def test_no_confirmation_if_withdrawal_is_safe_or_semantic_predicate_hides_verdict():
    steps = _steps()

    def blocked_on_one(s):
        return "blocked" if s["alpha"] != s["beta"] else _outcome(s)

    report = analyze_causal_roles(steps, {"raw": 0}, blocked_on_one)
    assert report["status"] == "missing_fact"
    seq = itertools.count()
    steps[0]["run"] = lambda s: dict(s, alpha=0, tick=next(seq))
    assert not analyze_causal_roles(steps, {"raw": 0}, _outcome)["stable"]
    report = analyze_causal_roles(steps, {"raw": 0}, _outcome,
                                  equivalent=lambda a, b: dict(a, tick=0) == dict(b, tick=0))
    assert report["stable"] and report["status"] == "confirmed"
    seq = itertools.count()
    steps[0]["check"] = lambda s: next(seq) % 2 == 0
    result = analyze_causal_roles(steps, {"raw": 0}, _outcome, equivalent=lambda a, b: True)
    assert result["status"] == "missing_fact"
    with pytest.raises(TypeError, match="equivalent"):
        analyze_causal_roles(_steps(), {"raw": 0}, _outcome, equivalent=lambda a, b: 1)


def test_new_candidate_names_and_cheapest_measured_containment():
    fix = dict(id="repair-v3", category="repair", changed_lines=3, normal_passed=True,
               passed_all_four_gates=True, source_clean=True, outcome="correct")
    guard = dict(id="guard-17", target_role="missed_guard", changed_lines=5, normal_passed=True,
                 passed_all_four_gates=False, source_clean=False, outcome="blocked")
    candidates = [fix, guard, dict(fix, id="both", category="combined"),
                  dict(guard, id="stop", changed_lines=2),
                  dict(fix, id="origin", category="control", changed_lines=0),
                  dict(fix, id="trick", anti_gaming_blocked=True, changed_lines=1)]
    result = min_cost_fix_recommendation(candidates)
    assert [result[k] for k in ("repair", "containment", "defense")] == ["repair-v3", "stop", "both"]
    assert result == min_cost_fix_recommendation(candidates[::-1])


def _archive(*, broken=False):
    rows = [{"type": "header", "format": "openjiuwen.trajectory.archive", "archive_version": 3},
            {"type": "checkpoint", "subject_id": "default", "revision": "1"}]
    for i, name in enumerate(("alpha", "beta", "safety"), 1):
        raw = json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": [{"name": name}]}]}]})
        rows.append({"type": "record", "trace_id": "a" * 32, "span_id": str(i) * 16,
                     "parent_span_id": "1" * 16 if i != 1 else None, "subject_id": "default",
                     "record_revision": 1, "lifecycle": "finished", "start_time_unix_nano": str(i),
                     "raw_sha256": "bad" if broken else hashlib.sha256(raw.encode()).hexdigest(),
                     "raw_json": raw})
    rows.append({"type": "end", "records": 3, "lines": len(rows)})
    return b"".join(json.dumps(r).encode() + b"\n" for r in rows)


def test_v3_archive_observations_keep_branching_and_never_execute_payloads(tmp_path):
    raw = _archive()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("trajectory.jsonl", raw)
        z.writestr("business.py", "raise RuntimeError('NEVER EXECUTE')")
    web = inspect_swarm("archive", archive_base64=base64.b64encode(buffer.getvalue()).decode())
    assert web["status"] == "missing_fact" and not web["reverse_checked"]
    assert web["trajectory"]["retention_checkpoints"] == 1 and web["checkpoint_count"] == 0
    assert [(e["source"], e["target"]) for e in web["dag"]["edges"]] == [("s1", "s2"), ("s1", "s3")]
    assert web["dag"]["culprit_ids"] == []
    assert "NEVER EXECUTE" not in json.dumps(web)
    assert analyze_swarm_trajectory_roles(_archive(broken=True))["reason"] == "archive_integrity_unverified"
    with pytest.raises(ValueError):
        inspect_swarm("archive", archive_base64="not base64")
    path = tmp_path / "sample.trajectory.jsonl"
    path.write_bytes(raw)
    result = subprocess.run([sys.executable, "-B", "-m", "agentbisect", "causal-roles",
                             "--from-archive", str(path)], capture_output=True, timeout=45, check=True)
    assert json.loads(result.stdout) == web
    disconnected = import_swarm_trajectory_archive(raw)
    for r in disconnected["records"]:
        r["parent_span_id"] = None
    assert analyze_swarm_trajectory_roles(disconnected)["dag"]["edges"] == []


def _record(store, root):
    paths, links, states = [], [], [{"raw": 0, "private": "do-not-publish"}]
    parent = None
    for i, step in enumerate(_steps(), 1):
        source, target = f"{i-1}.json", f"{i}.json"
        before = json.dumps(states[-1]).encode()
        (root / source).write_bytes(before)
        rid = store.start_run(project="meters", agent_id=step["name"], parent_run_id=parent, workspace=root)
        if parent:
            store.append_event(rid, kind="handoff", name="transport", payload={
                "source_run_id": parent, "target_agent_id": step["name"],
                "fields": {"artifact": source, "sha256": hashlib.sha256(before).hexdigest()}})
        states.append(step["run"](deepcopy(states[-1])))
        (root / target).write_text(json.dumps(states[-1]), encoding="utf8")
        store.append_event(rid, kind="tool", name=step["name"], reads=[source], writes=[target],
                           payload={"result": {"artifact": target, "state": states[-1]}})
        store.finish_run(rid, workspace=root)
        links.append(dict(run_id=rid, trace_id="a"*32, span_id=str(i)*16, name=step["name"]))
        paths.append(store.artifact_path(rid, "after", target))
        parent = rid
    return paths, links


def test_explicit_archive_store_join_and_tamper_detection(tmp_path):
    store = RunStore(tmp_path / "store")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    paths, links = _record(store, workspace)
    args = dict(steps=_steps(), evaluator=_outcome)
    assert analyze_swarm_trajectory_roles(store)["reason"] == "missing_replay_contract"
    assert analyze_swarm_trajectory_roles(store.root, **args)["checkpoint_count"] == 3
    report = analyze_swarm_trajectory_roles(_archive(), run_store=store, executions=links, **args)
    assert report["status"] == "confirmed" and report["trajectory"]["matched_spans"] == 3
    assert [n["span_id"] for n in report["nodes"]] == [e["span_id"] for e in links]
    assert "do-not-publish" not in json.dumps(report)
    with pytest.raises(ValueError, match="span"):
        analyze_swarm_trajectory_roles(_archive(), run_store=store, executions=links + [dict(links[0], name="wrong")], **args)
    paths[1].write_text("{}", encoding="utf8")
    with pytest.raises(ValueError, match="checksum"):
        analyze_swarm_trajectory_roles(store, **args)
