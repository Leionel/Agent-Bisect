"""Regression tests for Day 5.9 offline empirical benchmarks and sanitized evidence."""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Any

from agentbisect.sanitize import scan_for_secrets

ROOT = Path(__file__).resolve().parents[1]
RESULTS_PATH = ROOT / "docs" / "evidence" / "day59" / "results.json"
REPORT_PATH = ROOT / "docs" / "V09_DAY59_EVALUATION.md"
SCRIPT_PATH = ROOT / "scripts" / "eval_day59_minimizer_and_autonomy.py"

_FORBIDDEN_HOST_PATH_RE = re.compile(
    r"(?i)(?:C:[\\/]Users|D:[\\/]Competition|(?<![A-Za-z])[A-Za-z]:[\\/][^\s\"'<>|]+|/(?:Users|home)/[^\s\"'<>|]+)"
)


def _load_benchmark_module():
    spec = importlib.util.spec_from_file_location("eval_day59_minimizer_and_autonomy", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_results() -> tuple[str, dict[str, Any]]:
    assert RESULTS_PATH.is_file(), f"Missing Day 5.9 evidence file: {RESULTS_PATH}"
    raw = RESULTS_PATH.read_text(encoding="utf-8")
    return raw, json.loads(raw)


def test_day59_results_json_and_report_exist_and_are_sanitized() -> None:
    raw_json, data = _load_results()
    assert REPORT_PATH.is_file(), f"Missing Day 5.9 evaluation report: {REPORT_PATH}"
    raw_md = REPORT_PATH.read_text(encoding="utf-8")

    # Zero host absolute paths and zero secrets in both JSON evidence and Markdown report
    assert not _FORBIDDEN_HOST_PATH_RE.findall(raw_json), "Host absolute path leaked in results.json"
    assert not _FORBIDDEN_HOST_PATH_RE.findall(raw_md), "Host absolute path leaked in V09_DAY59_EVALUATION.md"
    assert scan_for_secrets(raw_json) == []
    assert scan_for_secrets(raw_md) == []

    env = data["environment"]
    assert env["paid_llm_calls"] == 0
    assert env["network_calls"] == 0
    assert env["third_party_dependencies_added"] == 0
    assert data["sanitization"]["sanitize_payload_verified"] is True
    assert data["sanitization"]["abs_path_leak_count"] == 0
    assert data["sanitization"]["secret_leak_count"] == 0


def test_day59_results_experiment_a_minimizer_all_verified() -> None:
    _, data = _load_results()
    exp_a = data["experiment_a_minimizer"]
    scenarios = {s["scenario_id"]: s for s in exp_a["scenarios"]}

    assert set(scenarios.keys()) == {
        "A1_workspace_20_files",
        "A2_large_context_32k_chars",
        "A3_step_sequence_72_steps",
    }

    for sc in scenarios.values():
        assert sc["status"] == "found"
        assert sc["exact_match"] is True
        assert sc["verified_1_minimal"] is True
        assert sc["reverse_drop_verified"] is True
        assert sc["budget_exhausted"] is False
        bv = sc["bundle_verification"]
        assert bv["zip_created"] is True
        assert bv["provenance_valid"] is True
        assert bv["repro_verify_exit"] == 0

    a1 = scenarios["A1_workspace_20_files"]
    assert a1["original_count"] == 20
    assert a1["minimized_count"] == 2
    assert a1["reduction_ratio"] == 0.9
    assert a1["writes_original_repo"] is False
    assert a1["original_repo_unchanged"] is True

    a2 = scenarios["A2_large_context_32k_chars"]
    assert a2["original_units"] >= 40
    assert a2["minimized_units"] == 2
    assert a2["original_chars"] >= 30000
    assert a2["original_approx_tokens"] >= 7500
    assert a2["char_reduction_ratio"] >= 0.9

    a3 = scenarios["A3_step_sequence_72_steps"]
    assert 64 <= a3["original_count"] <= 80
    assert a3["minimized_count"] == 3
    assert a3["reduction_ratio"] >= 0.9

    summary = exp_a["summary"]
    assert summary["all_verified_1_minimal"] is True
    assert summary["all_reverse_drop_verified"] is True
    assert summary["all_repro_verify_exit_zero"] is True
    assert summary["all_provenance_valid"] is True


def test_day59_results_experiment_b1_external_auto_stub_honest_and_clean() -> None:
    _, data = _load_results()
    exp_b1 = data["experiment_b1_external_auto_stub"]
    targets = {row["target"]: row for row in exp_b1["targets"]}

    assert "openjiuwen-agent-store/community/tomato-reviewer" in targets
    assert "openjiuwen-agent-store/community/finsight-agent" in targets
    assert (
        "openjiuwen-agent-store/community/deepcode" in targets
        or "openjiuwen-agent-store/community/deepagent" in targets
    )

    evaluated = [row for row in targets.values() if row["status"] == "evaluated"]
    assert len(evaluated) >= 3
    for row in evaluated:
        assert row["repo_clean_after"] is True
        assert row["before"]["auto_stub_missing"] is False
        assert row["after"]["auto_stub_missing"] is True

    missing_dep_rows = [row for row in evaluated if row["has_missing_external_dep"]]
    assert len(missing_dep_rows) >= 2
    for row in missing_dep_rows:
        assert row["before"]["returncode"] != 0
        assert row["before"]["error_type"] in {"ModuleNotFoundError", "ImportError"}
        assert row["after"]["returncode"] == 0
        assert row["after"]["execution_env"] == "isolated_with_missing_dep_stubs"
        assert len(row["after"]["stubbed_imports"]) >= 1
        assert row["import_barrier_crossed"] is True

    assert exp_b1["summary"]["all_repos_clean_after"] is True


def test_day59_results_experiment_b2_disagreement_ablation_all_green() -> None:
    _, data = _load_results()
    exp_b2 = data["experiment_b2_disagreement_ablation"]
    rows = exp_b2["scenarios"]
    assert len(rows) == 6

    categories = [r["category"] for r in rows]
    assert categories.count("single_upstream_vs_downstream") == 3
    assert categories.count("conjunctive_and_multi_cause") == 2
    assert categories.count("all_locators_wrong") == 1

    for row in rows:
        assert row["disagreement_status"] == "disagreement_requires_intervention"
        assert row["resolution_status"] == row["expected_status"]
        assert row["exact_adjudication"] is True
        assert row["reverse_checked"] is True
        if row["category"] == "single_upstream_vs_downstream":
            assert row["interventions_used"] == 3
            assert row["interventions_used"] < row["baselines"]["unguided_ddmin_evaluations"]
        else:
            assert row["fallback_used"] == "who_when_ddmin"

    summary = exp_b2["summary"]
    assert summary["exact_adjudication_rate"]["hits"] == 6
    assert summary["exact_adjudication_rate"]["n"] == 6
    assert summary["reverse_undo_pass_rate"]["hits"] == 6
    assert summary["ddmin_fallback_recovery_rate"]["hits"] == 3
    assert summary["ddmin_fallback_recovery_rate"]["n"] == 3
    assert summary["mean_interventions_single_cause"] == 3.0
    assert summary["single_cause_eval_reduction_ratio"] > 0.0


def test_offline_fast_rerun_in_tmp_path_without_external_expo(tmp_path: Path) -> None:
    """Ensure core benchmark functions run fast and self-contained on any machine without expo."""
    mod = _load_benchmark_module()

    # 1. Fast offline rerun of Experiment A in tmp_path
    exp_a = mod.run_experiment_a(work_dir=tmp_path / "exp_a")
    assert exp_a["summary"]["all_exact_match"] is True
    assert exp_a["summary"]["all_verified_1_minimal"] is True
    assert exp_a["summary"]["all_reverse_drop_verified"] is True
    assert exp_a["summary"]["all_repro_verify_exit_zero"] is True
    assert exp_a["summary"]["all_provenance_valid"] is True

    # 2. Fast offline rerun of Experiment B2
    exp_b2 = mod.run_experiment_b2()
    assert exp_b2["summary"]["exact_adjudication_rate"]["hits"] == 6
    assert exp_b2["summary"]["reverse_undo_pass_rate"]["hits"] == 6
    assert exp_b2["summary"]["ddmin_fallback_recovery_rate"]["hits"] == 3

    # 3. Missing expo_root gracefully marks skipped without fabricating results
    b1_skipped = mod.run_experiment_b1(expo_root=None)
    assert b1_skipped["expo_root_available"] is False
    assert b1_skipped["summary"]["evaluated_targets"] == 0
    assert b1_skipped["summary"]["skipped_targets"] == b1_skipped["summary"]["configured_targets"]
    assert all(row["status"] == "skipped" for row in b1_skipped["targets"])

    # 4. Synthetic read-only repo verifies generic select_missing_dep_target + Before/After auto-stub
    synth_repo = tmp_path / "synth_external_repo"
    (synth_repo / "pkg").mkdir(parents=True)
    (synth_repo / "pkg" / "normal_helper.py").write_text("VALUE = 42\n", encoding="utf-8")
    (synth_repo / "pkg" / "quant_connector.py").write_text(
        "import nonexistent_quant_feed_sdk_d59 as qf\n"
        "CLIENT = qf.FeedClient(mode='offline')\n"
        "def compute_basis(x: int) -> int:\n"
        "    return x + 1\n",
        encoding="utf-8",
    )
    b1_synth = mod.evaluate_external_repo_before_after(
        synth_repo,
        target_id="synthetic/quant-connector",
        cohort="unit_test",
        work_dir=tmp_path / "b1_work",
    )
    assert b1_synth["status"] == "evaluated"
    assert b1_synth["has_missing_external_dep"] is True
    assert b1_synth["target_script"] == "pkg/quant_connector.py"
    assert b1_synth["before"]["returncode"] != 0
    assert b1_synth["before"]["error_type"] == "ModuleNotFoundError"
    assert b1_synth["after"]["returncode"] == 0
    assert b1_synth["after"]["execution_env"] == "isolated_with_missing_dep_stubs"
    stub_names = [s["module"] for s in b1_synth["after"]["stubbed_imports"]]
    assert "nonexistent_quant_feed_sdk_d59" in stub_names
    assert b1_synth["import_barrier_crossed"] is True

    # 5. Sanitizer strips any host path and passes verification
    cleaned = mod.sanitize_and_verify_payload(
        {"sample": str(tmp_path / "leak_check"), "nested": {"ok": True}},
        extra_roots=[tmp_path],
    )
    assert cleaned["sanitization"]["sanitize_payload_verified"] is True
    assert str(tmp_path) not in json.dumps(cleaned)
