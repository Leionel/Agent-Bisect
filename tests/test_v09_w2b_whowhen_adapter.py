"""Unit tests for the Who&When external trajectory adapter and evaluation harness."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentbisect.incident_dna import scan_repo_with_dna
from agentbisect.runs import RunStore
from agentbisect.whowhen_adapter import (
    evaluate_whowhen_dataset,
    import_whowhen_record_to_runstore,
    load_whowhen_dataset,
    normalize_whowhen_record,
    predict_last_step_baseline,
    predict_signal_attribution,
    wilson_ci_95,
)


class TestWilsonCI95:
    def test_zero_total_returns_zeros(self) -> None:
        assert wilson_ci_95(0, 0) == {"low": 0.0, "high": 0.0}
        assert wilson_ci_95(3, -5) == {"low": 0.0, "high": 0.0}

    def test_extreme_boundaries_clamped(self) -> None:
        ci_zero = wilson_ci_95(0, 10)
        assert ci_zero["low"] == 0.0
        assert ci_zero["high"] == pytest.approx(0.2775, abs=1e-4)

        ci_full = wilson_ci_95(10, 10)
        assert ci_full["low"] == pytest.approx(0.7225, abs=1e-4)
        assert ci_full["high"] == 1.0

    def test_midpoint_values(self) -> None:
        ci = wilson_ci_95(5, 10)
        assert ci["low"] == pytest.approx(0.2366, abs=1e-4)
        assert ci["high"] == pytest.approx(0.7634, abs=1e-4)

        # Out-of-range successes clamp cleanly into [0, total]
        assert wilson_ci_95(15, 10) == wilson_ci_95(10, 10)
        assert wilson_ci_95(-2, 10) == wilson_ci_95(0, 10)


class TestNormalizeAndLoad:
    def test_algorithm_and_handcrafted_variants_0_and_1_based(self) -> None:
        algo_raw = {
            "question_ID": "algo-1",
            "question": "Find budget using sk-1234567890abcdefghijklmnop",
            "history": [
                {"name": "Planner", "content": "Split into steps"},
                {"name": "Coder", "content": "Traceback (most recent call last): KeyError: 'budget'"},
                {"name": "Reporter", "content": "Done"},
            ],
            "mistake_agent": "Coder",
            "mistake_step": "1",  # 0-based string digit -> 1-based step 2
            "is_correct": False,
        }
        rec_0 = normalize_whowhen_record(algo_raw, index=0, step_index_base=0)
        assert rec_0["case_id"] == "algo-1"
        assert "sk-1234567890" not in rec_0["question"]
        assert "<REDACTED_API_KEY>" in rec_0["question"]
        assert rec_0["ground_truth_agent"] == "Coder"
        assert rec_0["ground_truth_step"] == 2
        assert rec_0["is_correct"] is False
        assert [s["step_index"] for s in rec_0["steps"]] == [1, 2, 3]

        hand_raw = {
            "case_id": "hc-7",
            "task": "Check invoice total",
            "trajectory": [
                {"agent": "Retriever", "text": "Fetched empty result from index"},
                {"sender": "Analyst", "message": "Previous step returned empty result; correction: query archive"},
            ],
            "responsible_agent": "Retriever",
            "decisive_error_step": 1,  # 1-based -> stays 1
            "correct": "false",
        }
        rec_1 = normalize_whowhen_record(hand_raw, index=1, step_index_base=1)
        assert rec_1["case_id"] == "hc-7"
        assert rec_1["ground_truth_agent"] == "Retriever"
        assert rec_1["ground_truth_step"] == 1
        assert rec_1["is_correct"] is False
        assert rec_1["steps"][0]["actor"] == "Retriever"
        assert rec_1["steps"][1]["actor"] == "Analyst"

        who_when_raw = {
            "id": "ww-3",
            "messages": [{"role": "assistant", "content": "ok"}],
            "who": "assistant",
            "when": "step 1",
        }
        rec_ww = normalize_whowhen_record(who_when_raw, index=2, step_index_base=1)
        assert rec_ww["ground_truth_agent"] == "assistant"
        assert rec_ww["ground_truth_step"] == 1

    def test_load_json_list_wrapped_dict_and_jsonl(self, tmp_path: Path) -> None:
        sample_items = [
            {
                "id": f"c-{i}",
                "steps": [{"name": "A", "content": f"msg {i}"}],
                "mistake_agent": "A",
                "mistake_step": 0,
            }
            for i in range(4)
        ]

        json_list = tmp_path / "list.json"
        json_list.write_text(json.dumps(sample_items), encoding="utf-8")
        assert len(load_whowhen_dataset(json_list, max_samples=2)) == 2

        json_records = tmp_path / "wrapped_records.json"
        json_records.write_text(json.dumps({"records": sample_items}), encoding="utf-8")
        assert [r["case_id"] for r in load_whowhen_dataset(json_records, max_samples=3)] == ["c-0", "c-1", "c-2"]

        json_data = tmp_path / "wrapped_data.json"
        json_data.write_text(json.dumps({"data": sample_items}), encoding="utf-8")
        assert len(load_whowhen_dataset(json_data, max_samples=10)) == 4

        jsonl_file = tmp_path / "traces.jsonl"
        jsonl_file.write_text(
            "\n".join(json.dumps(item) for item in sample_items) + "\n\n",
            encoding="utf-8",
        )
        loaded_jsonl = load_whowhen_dataset(jsonl_file, max_samples=3, step_index_base=0)
        assert len(loaded_jsonl) == 3
        assert loaded_jsonl[0]["ground_truth_step"] == 1


class TestRunStoreImportAndRedaction:
    def test_import_redacts_secrets_and_records_signals(self, tmp_path: Path) -> None:
        store = RunStore(tmp_path / "store")
        record = {
            "case_id": "sec-case",
            "question": "Call API with Bearer abcdefghijklmnopqrstuvwxyz",
            "steps": [
                {
                    "step_index": 1,
                    "actor": "Planner",
                    "content": "Send email to alice@corp-secret.org using C:\\Users\\alice\\keys.txt",
                },
                {
                    "step_index": 2,
                    "actor": "Executor",
                    "content": "Key sk-testsecretkey1234567890abcd failed: permission denied",
                },
            ],
            "ground_truth_agent": "Executor",
            "ground_truth_step": 2,
            "is_correct": False,
        }

        summary = import_whowhen_record_to_runstore(record, store, project="whowhen-test", redact=True)
        assert summary["event_count"] == 2
        assert summary["error_step_count"] == 1
        assert summary["redaction_count"] >= 3

        loaded = store.load_run(summary["run_id"])
        raw_dump = json.dumps(loaded, ensure_ascii=False)
        assert "sk-testsecretkey1234567890abcd" not in raw_dump
        assert "alice@corp-secret.org" not in raw_dump
        assert "abcdefghijklmnopqrstuvwxyz" not in raw_dump
        assert "C:\\Users\\alice" not in raw_dump

        step2_payload = loaded["events"][1]["payload"]
        assert step2_payload["step_index"] == 2
        assert step2_payload["actor"] == "Executor"
        assert "content_preview" in step2_payload
        assert "policy_param_violation" in step2_payload["error_signals"]


class TestPredictionAndEvaluation:
    def test_signal_attribution_beats_last_step_baseline_and_honors_denominator(self) -> None:
        records = [
            # Case 1: traceback at step 2, Reporter finishes at step 3
            normalize_whowhen_record(
                {
                    "id": "case-tb",
                    "history": [
                        {"name": "Planner", "content": "Create query plan."},
                        {"name": "Coder", "content": "Traceback (most recent call last): ZeroDivisionError"},
                        {"name": "Reporter", "content": "Final answer submitted."},
                    ],
                    "mistake_agent": "Coder",
                    "mistake_step": 1,
                },
                step_index_base=0,
            ),
            # Case 2: permission violation at step 2 + correction reference at step 3
            normalize_whowhen_record(
                {
                    "id": "case-perm",
                    "history": [
                        {"name": "Planner", "content": "Read config file."},
                        {"name": "ToolUser", "content": "Error: permission denied for path outside workspace"},
                        {"name": "Reviewer", "content": "Previous step failed; correction: use relative path"},
                        {"name": "Reporter", "content": "Unable to complete."},
                    ],
                    "mistake_agent": "ToolUser",
                    "mistake_step": 1,
                },
                step_index_base=0,
            ),
            # Case 3: missing ground_truth_step -> must be excluded honestly
            normalize_whowhen_record(
                {
                    "id": "case-missing-step",
                    "history": [{"name": "A", "content": "hello"}],
                    "mistake_agent": "A",
                    "mistake_step": None,
                },
                step_index_base=0,
            ),
            # Case 4: missing ground_truth_agent -> must be excluded honestly
            normalize_whowhen_record(
                {
                    "id": "case-missing-agent",
                    "history": [{"name": "A", "content": "hello"}],
                    "mistake_agent": "",
                    "mistake_step": 0,
                },
                step_index_base=0,
            ),
        ]

        baseline_c1 = predict_last_step_baseline(records[0])
        assert baseline_c1["predicted_step"] == 3
        assert baseline_c1["predicted_agent"] == "Reporter"

        sig_c2 = predict_signal_attribution(records[1])
        assert sig_c2["predicted_step"] == 2
        assert sig_c2["predicted_agent"] == "ToolUser"
        assert sig_c2["signal_score"] > 0
        assert any("downstream_correction_ref" in e for e in sig_c2["evidence"])
        assert len(sig_c2["step_scores"]) == 4

        report = evaluate_whowhen_dataset(records)
        assert report["evaluation_mode"] == "offline_trajectory_signal_baseline"
        assert report["total_cases"] == 4
        assert report["evaluated_cases"] == 2
        assert report["skipped_missing_label"] == 2
        assert report["skipped_reasons"] == {"missing_step": 1, "missing_agent": 1}
        assert len(report["rows"]) == 2

        assert report["baseline_last_step"]["acc_agent"] == 0.0
        assert report["baseline_last_step"]["acc_step"] == 0.0
        assert report["agentbisect_predictor"]["acc_agent"] == 1.0
        assert report["agentbisect_predictor"]["acc_step"] == 1.0
        assert report["agentbisect_predictor"]["acc_step_within_1"] == 1.0
        assert report["acc_agent"] == 1.0
        assert report["acc_step"] == 1.0
        assert report["acc_step_within_1"] == 1.0
        assert report["acc_agent_ci95"] == wilson_ci_95(2, 2)
        assert report["acc_step_ci95"] == wilson_ci_95(2, 2)
        assert report["acc_step_within_1_ci95"] == wilson_ci_95(2, 2)

    def test_custom_predictor_injection_and_all_missing(self) -> None:
        rec = normalize_whowhen_record(
            {
                "id": "custom-1",
                "history": [
                    {"name": "Alpha", "content": "step one"},
                    {"name": "Beta", "content": "step two"},
                ],
                "mistake_agent": "Alpha",
                "mistake_step": 1,
            },
            step_index_base=1,
        )

        def always_beta(_record: dict) -> dict:
            return {"predicted_step": 2, "predicted_agent": "Beta", "signal_score": 1.0, "evidence": ["forced"]}

        custom_report = evaluate_whowhen_dataset(
            [rec],
            predictor=always_beta,
            evaluation_mode="custom_predictor_test",
        )
        assert custom_report["evaluation_mode"] == "custom_predictor_test"
        assert custom_report["evaluated_cases"] == 1
        assert custom_report["acc_agent"] == 0.0
        assert custom_report["acc_step"] == 0.0
        assert custom_report["acc_step_within_1"] == 1.0
        assert custom_report["rows"][0]["evidence"] == ["forced"]

        missing_only = evaluate_whowhen_dataset([{"case_id": "x", "steps": []}])
        assert missing_only["evaluated_cases"] == 0
        assert missing_only["skipped_missing_label"] == 1
        assert missing_only["acc_agent_ci95"] == {"low": 0.0, "high": 0.0}

    def test_repo_dna_scan_stays_clean(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        assert scan_repo_with_dna(repo_root)["matched_count"] == 0
