"""Tests for AgentBisect v0.9 Wave 2A #2: in-toto Statement/v1 provenance receipts."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from agentbisect.provenance import (
    IN_TOTO_STATEMENT_TYPE,
    PREDICATE_TYPE,
    build_provenance_receipt,
    sha256_canonical_json,
    sha256_file,
    verify_provenance_receipt,
)


def _sample_report() -> dict[str, object]:
    return {
        "summary": "regression-found",
        "score": 0.95,
        "case": "中文用例-01",
        "details": {"b": 2, "a": 1},
    }


def _make_repro_files(tmp_path: Path) -> list[Path]:
    t1 = tmp_path / "test_repro_alpha.py"
    t2 = tmp_path / "test_repro_beta.py"
    t1.write_text("def test_alpha():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    t2.write_text("def test_beta():\n    assert 'ok'.upper() == 'OK'\n", encoding="utf-8")
    return [t1, t2]


def test_sha256_canonical_json_is_key_order_invariant_and_utf8() -> None:
    a = {"b": 2, "a": "你好", "nested": {"y": True, "x": None}}
    b = {"nested": {"x": None, "y": True}, "a": "你好", "b": 2}
    digest_a = sha256_canonical_json(a)
    digest_b = sha256_canonical_json(b)
    assert digest_a == digest_b
    assert len(digest_a) == 64
    assert digest_a == digest_a.lower()


def test_sha256_file_streams_large_file(tmp_path: Path) -> None:
    target = tmp_path / "large.bin"
    payload = b"agentbisect-provenance-" * 6000
    target.write_bytes(payload)
    digest = sha256_file(target)
    assert len(digest) == 64
    assert digest == digest.lower()


def test_build_and_atomic_write_and_full_verify_pass(tmp_path: Path) -> None:
    report = _sample_report()
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    repro_files = _make_repro_files(tmp_path)
    extra_digest = sha256_canonical_json({"artifact": "trace-summary"})
    out_path = tmp_path / "nested" / "receipt.intoto.json"
    pin = "a" * 64

    receipt = build_provenance_receipt(
        subject_name="evaluation-report.json",
        report_payload=report,
        tested_commit="deadbeef1234567890",
        dirty=False,
        tool_pin_sha256=pin,
        model_id="gemini-test-model",
        repro_test_files=repro_files,
        extra_subjects=[{"name": "trace-summary.json", "digest": {"sha256": extra_digest}}],
        out_path=out_path,
    )

    assert out_path.is_file()
    leftover_tmps = list(out_path.parent.glob("*.tmp"))
    assert leftover_tmps == []

    loaded = json.loads(out_path.read_text(encoding="utf-8"))
    assert loaded == receipt
    assert receipt["_type"] == IN_TOTO_STATEMENT_TYPE
    assert receipt["predicateType"] == PREDICATE_TYPE
    assert receipt["predicate"]["builder"] == {"id": "agentbisect/0.9.0", "pure_stdlib": True}
    assert receipt["predicate"]["attestation_scope"] == "hash_chain_only_no_sigstore_private_key"
    assert receipt["predicate"]["integrity"]["algorithm"] == "sha256"
    assert len(receipt["predicate"]["integrity"]["statement_digest"]) == 64
    assert [s["name"] for s in receipt["subject"]] == [
        "evaluation-report.json",
        "test_repro_alpha.py",
        "test_repro_beta.py",
        "trace-summary.json",
    ]

    result = verify_provenance_receipt(
        out_path,
        report_payload=report,
        report_path=report_path,
        repro_test_files=list(reversed(repro_files)),
        expected_tool_pin_sha256=pin,
    )
    assert result["valid"] is True
    assert result["errors"] == []
    assert result["tested_commit"] == "deadbeef1234567890"
    assert result["dirty"] is False
    assert result["statement_digest"] == receipt["predicate"]["integrity"]["statement_digest"]
    assert all(result["checks"].values())
    assert result["checks"]["statement_digest"] is True
    assert result["checks"]["report_payload_sha256"] is True
    assert result["checks"]["report_path_sha256"] is True
    assert result["checks"]["repro_test_files_sha256"] is True
    assert result["checks"]["tool_pin_sha256"] is True


def test_tampered_receipt_field_detected() -> None:
    receipt = build_provenance_receipt(
        subject_name="eval.json",
        report_payload=_sample_report(),
        tested_commit="abc123",
        dirty=False,
    )
    tampered = copy.deepcopy(receipt)
    tampered["predicate"]["buildMetadata"]["dirty"] = True

    result = verify_provenance_receipt(tampered)
    assert result["valid"] is False
    assert result["checks"]["statement_digest"] is False
    assert any("statement_digest" in err for err in result["errors"])


def test_tampered_attestation_scope_detected_even_if_redigested() -> None:
    receipt = build_provenance_receipt(
        subject_name="eval.json",
        report_payload=_sample_report(),
    )
    tampered = copy.deepcopy(receipt)
    tampered["predicate"]["attestation_scope"] = "sigstore_keyless_verified"
    without_digest = copy.deepcopy(tampered)
    del without_digest["predicate"]["integrity"]["statement_digest"]
    tampered["predicate"]["integrity"]["statement_digest"] = sha256_canonical_json(without_digest)

    result = verify_provenance_receipt(tampered)
    assert result["valid"] is False
    assert result["checks"]["attestation_scope"] is False


def test_tampered_report_payload_and_file_detected(tmp_path: Path) -> None:
    report = _sample_report()
    report_path = tmp_path / "report.json"
    receipt = build_provenance_receipt(
        subject_name="report.json",
        report_payload=report,
    )

    bad_report = dict(report, score=0.1)
    report_path.write_text(json.dumps(bad_report, ensure_ascii=False), encoding="utf-8")

    result_payload = verify_provenance_receipt(receipt, report_payload=bad_report)
    assert result_payload["valid"] is False
    assert result_payload["checks"]["report_payload_sha256"] is False

    result_path = verify_provenance_receipt(receipt, report_path=report_path)
    assert result_path["valid"] is False
    assert result_path["checks"]["report_path_sha256"] is False


def test_tampered_missing_and_omitted_repro_test_files_detected(tmp_path: Path) -> None:
    repro_files = _make_repro_files(tmp_path)
    receipt = build_provenance_receipt(
        subject_name="report.json",
        report_payload=_sample_report(),
        repro_test_files=repro_files,
    )

    # Omitted file breaks aggregate hash
    res_omitted = verify_provenance_receipt(receipt, repro_test_files=[repro_files[0]])
    assert res_omitted["valid"] is False
    assert res_omitted["checks"]["repro_test_files_sha256"] is False

    # Tampered file breaks both per-file and aggregate hash
    original = repro_files[0].read_text(encoding="utf-8")
    repro_files[0].write_text(original + "# tampered\n", encoding="utf-8")
    res_tampered = verify_provenance_receipt(receipt, repro_test_files=repro_files)
    assert res_tampered["valid"] is False
    assert res_tampered["checks"]["repro_test_files_sha256"] is False

    # Missing file fails cleanly
    repro_files[0].unlink()
    res_missing = verify_provenance_receipt(receipt, repro_test_files=repro_files)
    assert res_missing["valid"] is False
    assert res_missing["checks"]["repro_test_files_sha256"] is False
    assert any("Missing repro test file" in err for err in res_missing["errors"])


def test_tool_pin_mismatch_detected() -> None:
    receipt = build_provenance_receipt(
        subject_name="report.json",
        report_payload=_sample_report(),
        tool_pin_sha256="1" * 64,
    )
    ok_res = verify_provenance_receipt(receipt, expected_tool_pin_sha256="1" * 64)
    assert ok_res["valid"] is True
    assert ok_res["checks"]["tool_pin_sha256"] is True

    bad_res = verify_provenance_receipt(receipt, expected_tool_pin_sha256="2" * 64)
    assert bad_res["valid"] is False
    assert bad_res["checks"]["tool_pin_sha256"] is False


def test_verify_invalid_receipt_file_fails_closed(tmp_path: Path) -> None:
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    res = verify_provenance_receipt(corrupt)
    assert res["valid"] is False
    assert res["checks"]["receipt_loaded"] is False
    assert res["errors"]


def test_build_validation_errors() -> None:
    with pytest.raises(ValueError):
        build_provenance_receipt(subject_name="   ", report_payload={})
    with pytest.raises(ValueError):
        build_provenance_receipt(subject_name="r.json", report_payload=["not-a-dict"])  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        build_provenance_receipt(
            subject_name="r.json",
            report_payload={},
            extra_subjects=[{"name": "bad"}],
        )
