"""P0-1 tests: bridge L3 Investigation confirmed hypotheses to standalone export_repro_test."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentbisect.investigator import (
    InvestigationStore,
    _ACTIVE_CTX,
    _tool_export_repro_test,
    _tool_read_file,
    _tool_record_hypothesis,
    _tool_run_experiment,
)
from agentbisect.repro_export import export_repro_test_package

REPO = Path(__file__).resolve().parents[1]


def _make_mini_repo(root: Path) -> Path:
    repo = root / "mini_agent_repo"
    repo.mkdir()
    (repo / "config.json").write_text('{"mode": "base"}\n', encoding="utf-8")
    (repo / "app.py").write_text(
        'import json, pathlib\n'
        'cfg = json.loads(pathlib.Path("config.json").read_text(encoding="utf-8"))\n'
        'mode = cfg["mode"]\n'
        'pathlib.Path("result.txt").write_text(f"result={mode}\\n", encoding="utf-8")\n'
        'print(f"STATUS:{mode}")\n',
        encoding="utf-8",
    )
    return repo


def test_pure_stdlib_top_level_imports_repro_export_and_investigator():
    code = (
        "import sys; "
        "import agentbisect.repro_export, agentbisect.investigator; "
        "bad = [m for m in sys.modules if m.startswith(('openjiuwen', 'mcp'))]; "
        "assert not bad, f'unexpected heavy imports: {bad}'"
    )
    proc = subprocess.run(
        [sys.executable, "-B", "-c", code],
        cwd=str(REPO),
        env={"PYTHONPATH": str(REPO / "src"), "SystemRoot": r"C:\Windows"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr


def test_zero_domain_hardcoding_p0_1_modules():
    forbidden = (
        "experiment.csv",
        "research_agent",
        "compute_stats",
        "stats_cache",
        "fares.csv",
        "trip-helper",
        "tariff.json",
        "replay_ticket",
        "inspect_receipts",
    )
    for rel in (
        "src/agentbisect/repro_export.py",
        "src/agentbisect/investigator.py",
        "src/agentbisect/web/investigator_panel.js",
    ):
        text = (REPO / rel).read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{rel} must stay domain-agnostic (found {token!r})"


def test_export_repro_rejects_unconfirmed_hypothesis(tmp_path: Path):
    mini = _make_mini_repo(tmp_path)
    store = InvestigationStore(tmp_path / "store")
    meta = store.create("demo-proj", "Check mode drift", repo_root=mini, script_rel="app.py")
    inv_id = meta["inv_id"]

    with pytest.raises(ValueError, match="No confirmed hypothesis"):
        store.export_confirmed_repro_test(inv_id)

    store.upsert_hypothesis(inv_id, {
        "hyp_id": "H1",
        "statement": "Unverified guess",
        "prediction": "Outputs variant",
        "status": "pending",
    })
    with pytest.raises(ValueError, match="only 'confirmed'"):
        store.export_confirmed_repro_test(inv_id, hyp_id="H1")


def test_l3_confirmed_hypothesis_exports_standalone_pytest_and_self_checks(tmp_path: Path):
    mini = _make_mini_repo(tmp_path)
    store = InvestigationStore(tmp_path / "store")
    meta = store.create("demo-proj", "Why does override change result?", repo_root=mini, script_rel="app.py")
    inv_id = meta["inv_id"]

    token = _ACTIVE_CTX.set({"store": store, "inv_id": inv_id, "repo_root": str(mini)})
    try:
        trial_raw = _tool_run_experiment(
            label="override_mode",
            file_overrides={"config.json": '{"mode": "variant"}\n'},
        )
        trial = json.loads(trial_raw)
        assert trial["returncode"] == 0
        assert trial["file_overrides"] == {"config.json": '{"mode": "variant"}\n'}
        run_id = trial["run_id"]
        assert run_id

        _tool_record_hypothesis(
            hyp_id="H1",
            statement="Override config changes output",
            prediction="STATUS:variant and result.txt written",
            status="confirmed",
            evidence_ref=run_id,
            reverse_checked=True,
            claim_minimal=True,
        )

        # 1. Auto-derived assertions & overrides via L3 agent tool
        exported_auto = json.loads(_tool_export_repro_test(hyp_id="H1", run_self_check=True))
        assert exported_auto["hyp_id"] == "H1"
        assert exported_auto["evidence_ref"] == run_id
        assert exported_auto["zero_agentbisect_import"] is True
        assert exported_auto["self_check"]["ran"] is True
        assert exported_auto["self_check"]["passed"] is True, exported_auto["self_check"]["output"]
        test_path = Path(exported_auto["test_file"])
        assert test_path.is_file()
        src = test_path.read_text(encoding="utf-8")
        assert "import agentbisect" not in src and "from agentbisect" not in src
        assert '{"mode": "variant"}\\n' in src

        # 2. Explicit custom assertions via store API
        exported_custom = store.export_confirmed_repro_test(
            inv_id,
            hyp_id="H1",
            name="custom_variant_check",
            assertions=[
                {"kind": "returncode", "equals": 0},
                {"kind": "stdout_contains", "text": "STATUS:variant"},
                {"kind": "file_contains", "path": "result.txt", "text": "result=variant"},
            ],
            run_self_check=True,
        )
        assert exported_custom["self_check"]["passed"] is True, exported_custom["self_check"]["output"]
    finally:
        _ACTIVE_CTX.reset(token)

    (mini / "app.py").write_text("print('changed after incident')", encoding="utf-8")
    historical = store.export_confirmed_repro_test(
        inv_id, hyp_id="H1", mode="historical_repro", run_self_check=True,
    )
    assert historical["self_check"]["passed"], historical["self_check"]["output"]
    assert "changed after incident" not in (Path(historical["fixture_dir"]) / "app.py").read_text()
    assert test_path.is_file()
    loaded = store.load(inv_id)
    assert len(loaded["meta"]["exports"]) == 3
    assert any(ev["kind"] == "export_repro" for ev in loaded["timeline"])


def test_shared_export_repro_test_package_rejects_bad_inputs(tmp_path: Path):
    mini = _make_mini_repo(tmp_path)
    with pytest.raises(ValueError, match="Invalid test name"):
        export_repro_test_package(
            name="BAD-NAME!",
            repo_path=mini,
            script_rel="app.py",
            assertions=[{"kind": "returncode", "equals": 0}],
            output_dir=tmp_path / "out1",
            run_self_check=False,
        )
    with pytest.raises(ValueError, match="Invalid script_rel"):
        export_repro_test_package(
            name="bad_script",
            repo_path=mini,
            script_rel="../escape.py",
            assertions=[{"kind": "returncode", "equals": 0}],
            output_dir=tmp_path / "out2",
            run_self_check=False,
        )


def test_inv_tools_accept_none_optional_params_like_openjiuwen(tmp_path: Path):
    """openJiuwen LocalFunction.invoke injects None for omitted optional schema params."""
    mini = _make_mini_repo(tmp_path)
    store = InvestigationStore(tmp_path / "store")
    meta = store.create("demo-proj", "Test None optional params", repo_root=mini, script_rel="app.py")
    inv_id = meta["inv_id"]

    token = _ACTIVE_CTX.set({"store": store, "inv_id": inv_id, "repo_root": str(mini)})
    try:
        read_res = json.loads(_tool_read_file(rel_path="app.py", start_line=None, end_line=None))
        assert read_res["start"] == 1
        assert "STATUS:" in read_res["content"]

        trial = json.loads(_tool_run_experiment(label="base", script_args=None, file_overrides=None))
        hyp = json.loads(
            _tool_record_hypothesis(
                hyp_id="H1",
                statement="Base run writes result.txt",
                prediction="STATUS:base",
                status="confirmed",
                evidence_ref=trial["run_id"],
                reverse_checked=None,
                claim_minimal=None,
            )
        )
        assert hyp["status"] == "confirmed"
        assert hyp["reverse_checked"] is False

        # Omitting run_self_check -> openJiuwen passes None; must still default to True!
        exported = json.loads(
            _tool_export_repro_test(
                hyp_id=None,
                name=None,
                assertions=[
                    {"kind": "returncode", "value": 0},
                    {"kind": "stdout_contains", "value": "STATUS:base"},
                    {"kind": "file_contains", "path": "result.txt", "value": "result=base"},
                    {"kind": "file_changed", "path": "result.txt"},
                ],
                file_overrides=None,
                script_args=None,
                run_self_check=None,
            )
        )
        assert exported["self_check"]["ran"] is True
        assert exported["self_check"]["passed"] is True, exported["self_check"]["output"]
    finally:
        _ACTIVE_CTX.reset(token)
