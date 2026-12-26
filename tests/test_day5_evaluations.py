import json

import pytest

from agentbisect.anti_gaming import verify_guard_fix_semantics
from agentbisect.investigator import (
    InvestigationStore,
    _ACTIVE_CTX,
    _tool_export_repro_test,
)
from agentbisect.repro_export import export_repro_test_package


def test_reproduction_has_opposite_polarity(tmp_path):
    repo = tmp_path / "app"
    repo.mkdir()
    (repo / "main.py").write_text("print(115)")
    pkg = export_repro_test_package(
        name="wrong_output",
        repo_path=repo,
        script_rel="main.py",
        assertions=[{"kind": "stdout_contains", "text": "115"}],
        intent="reproduce_bug",
        output_dir=tmp_path / "out",
        run_self_check=False,
    )
    result = verify_guard_fix_semantics(
        pkg["test_file"], repo, fixed_overrides={"main.py": "print(100)"}
    )
    assert result["passed"] and result["verdict"] == "repro_verified"
    wrong = verify_guard_fix_semantics(
        pkg["test_file"], repo, fixed_overrides={"main.py": "print(115)"}
    )
    assert not wrong["passed"]


def test_agent_cannot_label_observed_wrong_output_as_a_fix(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("print(115)")
    store = InvestigationStore(tmp_path / "store")
    inv = store.create(
        "test", "wrong total", repo_root=repo, script_rel="main.py", auto_intake=False
    )["inv_id"]
    run = store.runs.start_run(
        project="test", agent_id="probe", origin="isolated_trial", thread_id=inv
    )
    store.runs.finish_run(
        run, status="completed", error_count=0, output={"stdout": "115"}
    )
    store.record_trial(
        inv, {"run_id": run, "returncode": 0, "stdout": "115", "label": "incident"}
    )
    store.upsert_hypothesis(
        inv,
        {
            "hyp_id": "H1",
            "status": "confirmed",
            "statement": "wrong total",
            "prediction": "115",
            "evidence_ref": run,
            "reverse_checked": True,
        },
    )
    ctx = _ACTIVE_CTX.set({"store": store, "inv_id": inv, "repo_root": str(repo)})
    try:
        with pytest.raises(ValueError, match="semantic_inversion_detected"):
            _tool_export_repro_test(
                hyp_id="H1", intent="guard_fix", run_self_check=False
            )
        assert not store.load(inv)["meta"]["exports"]
    finally:
        _ACTIVE_CTX.reset(ctx)


def test_failed_probes_explain_missing_import_without_leaking_stderr(tmp_path):
    from agentbisect.investigator import _tool_run_experiment

    repo = tmp_path / "app"
    repo.mkdir()
    (repo / "main.py").write_text(
        "import sys\nprint('private-debug-value',file=sys.stderr)\nfrom math import missing_symbol\n"
    )
    store = InvestigationStore(tmp_path / "store")
    inv = store.create(
        "probe", "investigate", repo_root=repo, script_rel="main.py", auto_intake=False
    )["inv_id"]
    token = _ACTIVE_CTX.set({"store": store, "inv_id": inv})
    try:
        for i in range(2):
            row = json.loads(_tool_run_experiment(label=f"trial-{i}"))
            assert (
                row["error_summary"]
                == "ImportError: cannot import name 'missing_symbol' from 'math'"
            )
            assert "private-debug-value" not in json.dumps(row)
        assert "inv_record_hypothesis" in row["next_action_hint"]
        assert "missing_fact" in row["next_action_hint"]
    finally:
        _ACTIVE_CTX.reset(token)


def test_interrupted_investigation_preserves_partial_evidence(tmp_path):
    import asyncio
    from agentbisect.investigator import run_investigation

    store = InvestigationStore(tmp_path / "store")
    inv = store.create("probe", "investigate", repo_root=tmp_path, auto_intake=False)[
        "inv_id"
    ]

    def planner(step, last):
        if step == 1:
            return "inv_inspect_topology", {}
        raise RuntimeError("transport_unknown")

    result = asyncio.run(
        run_investigation(store.root, inv, mode="stub", scripted_plan=planner)
    )
    assert result["meta"]["status"] == "failed"
    assert result["meta"]["budget"]["steps_used"] == 1
    assert result["meta"]["verdict"]["release"] == "hold"


@pytest.mark.parametrize("infra_error", ["timeout", "collection"])
def test_bad_pytest_run_never_counts_as_failing_guard(
    tmp_path, monkeypatch, infra_error
):
    import subprocess
    from agentbisect import anti_gaming

    repo = tmp_path / "app"
    repo.mkdir()
    (repo / "main.py").write_text("print(115)")
    pkg = export_repro_test_package(
        name="right_output",
        repo_path=repo,
        script_rel="main.py",
        assertions=[{"kind": "stdout_contains", "text": "100"}],
        intent="guard_fix",
        output_dir=tmp_path / "out",
        run_self_check=False,
    )

    def unavailable(*args, **kwargs):
        if infra_error == "timeout":
            raise subprocess.TimeoutExpired("pytest", 1)
        return subprocess.CompletedProcess(
            "pytest", 2, stdout="", stderr="collection failed"
        )

    monkeypatch.setattr(anti_gaming.subprocess, "run", unavailable)
    check = verify_guard_fix_semantics(pkg["test_file"], repo)
    assert check["passed"] is False and check["verdict"] == "verification_incomplete"
    assert check["buggy_passed"] is None


@pytest.fixture
def scripts(monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import day5_common

    return day5_common


def test_budget_reserves_unknown_once_and_never_retries(tmp_path, scripts, monkeypatch):
    import dotenv

    monkeypatch.setattr(
        dotenv,
        "dotenv_values",
        lambda *args, **kw: {
            "OPENAI_MODEL": "offline-stub",
            "OPENAI_API_KEY": "dummy-test-credential",
            "OPENAI_BASE_URL": "https://api.deepseek.com/v1",
        },
    )
    requests = []

    def offline(*args, **kwargs):
        requests.append(1)
        raise TimeoutError

    monkeypatch.setattr(scripts.http.client.HTTPSConnection, "request", offline)
    for _ in range(2):
        with pytest.raises(scripts.PaidRunStopped):
            scripts.Budget(tmp_path, "t4", 0).chat([])
    assert requests == [1]
    receipt = json.loads((tmp_path / "t4-00-00.json").read_text())
    assert receipt["status"] == "transport_unknown"
    assert "dummy-test-credential" not in str(receipt)
    with pytest.raises(ValueError):
        scripts.Budget(tmp_path, "t1", 3)


def test_freeze_and_public_input_do_not_leak_labels(tmp_path, scripts):
    from eval_whowhen_and_mcptox import blind_text, selection

    names = [
        f"Who&When/{group}/{i}.json"
        for group in ["Algorithm-Generated", "Hand-Crafted"]
        for i in range(8)
    ]
    assert selection(names) == selection(names[::-1])
    assert len(selection(names)) == 10
    msg = blind_text(
        {
            "question": "sample",
            "steps": [{"actor": "a", "step_index": 1, "content": "public"}],
            "answer": "private-label",
            "ground_truth_step": 1,
        }
    )
    assert "private-label" not in json.dumps(msg)
    assert "ground_truth" not in json.dumps(msg)
    scripts.freeze(tmp_path / "design.json", msg)
    with pytest.raises(ValueError, match="frozen input"):
        scripts.freeze(tmp_path / "design.json", {})
    assert scripts.rate(0, 0)["rate"] is None


def test_synthetic_oracles_and_rsi_holdout(scripts, tmp_path):
    from eval_single_vs_swarm import experiment, scenarios
    from eval_rsi_before_after import evaluate

    rows = [experiment(x) for x in scenarios()]
    assert len(rows) == 6
    assert all(
        matches[winner]["control"] and matches[winner]["incident"]
        for _, _, matches, winner in rows
    )
    report = evaluate(tmp_path)
    assert report["lazy_rejected"]["hits"] == 2
    assert report["holdout"]["candidate"]["hits"] == 8
    assert report["holdout"]["normal_regression"]["hits"] == 0


def test_node_python_control_parity(tmp_path):
    import shutil
    from agentbisect.mcptox_bench import run_mini_mcptox_benchmark

    if not shutil.which("node"):
        pytest.skip("Node.js unavailable")
    results = [
        run_mini_mcptox_benchmark(tmp_path / engine, steady_calls=3, engine=engine)
        for engine in ("python", "node")
    ]
    assert results[0]["category_breakdown"] == results[1]["category_breakdown"]
    for result in results:
        assert result["firewall_blocked_attacks"] == result["total_attacks"] == 31
        assert result["benign_false_positives"] == result["bare_blocked_attacks"] == 0
        assert result["proxy_overhead_ms"]["calls"] == 3
