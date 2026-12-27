"""Tests for Day 2 JiuwenSwarm trajectory archive bridge, DiagnosisRecord linking, RSI export & workbench routes."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agentbisect.investigator import InvestigationStore
from agentbisect.swarm_bridge import (
    TRAJECTORY_ARCHIVE_FORMAT,
    build_rsi_cases_from_investigation,
    export_rsi_dataset_file,
    import_swarm_trajectory_archive,
)
from agentbisect.workbench import create_app


def _make_v3_archive_lines(
    *,
    session_id: str = "sess-demo-01",
    archive_version: int = 3,
    include_end: bool = True,
    corrupt_sha: bool = False,
    missing_blob: bool = False,
) -> list[dict]:
    trace_id = "a" * 32
    span1 = "1" * 16
    span2 = "2" * 16
    span_running = "3" * 16

    otlp_1 = json.dumps({
        "resourceSpans": [{
            "scopeSpans": [{
                "spans": [{
                    "name": "tool.download_report",
                    "status": {"code": "OK"},
                    "attributes": [
                        {"key": "tool.name", "value": {"stringValue": "download_report"}},
                        {"key": "note", "value": {"stringValue": "api_key=sk-1234567890abcdef1234567890"}},
                    ],
                }]
            }]
        }]
    }, ensure_ascii=False)
    otlp_2 = json.dumps({
        "resourceSpans": [{
            "scopeSpans": [{
                "spans": [{
                    "name": "tool.read_cache",
                    "status": {"code": "ERROR"},
                    "attributes": [
                        {"key": "tool.name", "value": {"stringValue": "read_cache"}},
                        {"key": "error.message", "value": {"stringValue": "truncated cache accepted"}},
                    ],
                }]
            }]
        }]
    }, ensure_ascii=False)
    otlp_3 = json.dumps({"name": "inflight.step", "attributes": {}}, ensure_ascii=False)

    blob_hash = hashlib.sha256(b"prompt-blob").hexdigest()
    seq_hash = hashlib.sha256(b"seq-node-1").hexdigest()

    lines: list[dict] = [
        {
            "type": "header",
            "format": TRAJECTORY_ARCHIVE_FORMAT,
            "archive_version": archive_version,
            "session_id": session_id,
            "exported_at": "2026-12-22T03:00:00Z",
            "store_epoch": "epoch-1",
            "revision": "5",
            "stream_frames": False,
        },
        {"type": "checkpoint", "subject_id": "worker-1", "revision": "1"},
    ]
    if not missing_blob:
        lines.append({"type": "blob", "hash": blob_hash, "text": "System prompt secret sk-abcdef123456789012345678"})
    lines.append({"type": "sequence", "hash": seq_hash, "prev": None, "blob": blob_hash, "depth": 1})

    sha1 = hashlib.sha256(otlp_1.encode("utf-8")).hexdigest()
    sha2 = hashlib.sha256(otlp_2.encode("utf-8")).hexdigest()
    sha3 = hashlib.sha256(otlp_3.encode("utf-8")).hexdigest()
    if corrupt_sha:
        sha2 = "0" * 64

    # Duplicate revision for span1: rev 1 then rev 2 (rev 2 should win)
    lines.append({
        "type": "record",
        "record_id": f"{trace_id}:{span1}",
        "trace_id": trace_id,
        "span_id": span1,
        "parent_span_id": None,
        "subject_id": "worker-1",
        "record_revision": 1,
        "lifecycle": "running",
        "start_time_unix_nano": "1000",
        "end_time_unix_nano": "1100",
        "session_id": session_id,
        "raw_sha256": sha1,
        "raw_size_bytes": len(otlp_1.encode("utf-8")),
        "raw_valid": True,
        "raw_json": otlp_1,
        "sequences": {"messages": {"hash": seq_hash}},
    })
    lines.append({
        "type": "record",
        "record_id": f"{trace_id}:{span1}",
        "trace_id": trace_id,
        "span_id": span1,
        "parent_span_id": None,
        "subject_id": "worker-1",
        "record_revision": 2,
        "lifecycle": "finished",
        "start_time_unix_nano": "1000",
        "end_time_unix_nano": "1500",
        "session_id": session_id,
        "raw_sha256": sha1,
        "raw_size_bytes": len(otlp_1.encode("utf-8")),
        "raw_valid": True,
        "raw_json": otlp_1,
        "sequences": {"messages": {"hash": seq_hash}},
    })
    lines.append({
        "type": "record",
        "record_id": f"{trace_id}:{span2}",
        "trace_id": trace_id,
        "span_id": span2,
        "parent_span_id": span1,
        "subject_id": "worker-1",
        "record_revision": 1,
        "lifecycle": "finished",
        "start_time_unix_nano": "2000",
        "end_time_unix_nano": "2500",
        "session_id": session_id,
        "raw_sha256": sha2,
        "raw_size_bytes": len(otlp_2.encode("utf-8")),
        "raw_valid": True,
        "raw_json": otlp_2,
    })
    lines.append({
        "type": "record",
        "record_id": f"{trace_id}:{span_running}",
        "trace_id": trace_id,
        "span_id": span_running,
        "parent_span_id": span2,
        "subject_id": "worker-1",
        "record_revision": 1,
        "lifecycle": "running",
        "start_time_unix_nano": "3000",
        "end_time_unix_nano": "0",
        "session_id": session_id,
        "raw_sha256": sha3,
        "raw_size_bytes": len(otlp_3.encode("utf-8")),
        "raw_valid": True,
        "raw_json": otlp_3,
    })
    if include_end:
        rec_count = sum(1 for x in lines if x["type"] == "record")
        lines.append({"type": "end", "records": rec_count, "lines": len(lines)})
    return lines


def _pack_zip(lines: list[dict], entry_name: str = "trajectory.jsonl") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(entry_name, "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")
    return buf.getvalue()


def _sample_diagnosis(session_id: str = "sess-demo-01") -> dict:
    return {
        "diagnosis_id": "diag-001",
        "ordinal": 1,
        "status": "completed",
        "created_at": "2026-12-22T03:05:00Z",
        "scope_kind": "full",
        "session_id": session_id,
        "trajectory_summary": "Report missing fields after download and cache lookup.",
        "input": {"scope": {"kind": "full"}},
        "reward_failure_causes": [
            {
                "id": "cause-1",
                "dimension": "accuracy",
                "summary": "Download tool failed to retrieve full report payload.",
                "evidence": [
                    {
                        "trace_id": "a" * 32,
                        "span_id": "2" * 16,
                        "subject_id": "worker-1",
                        "node_id": "worker-1:2",
                    }
                ],
                "suggestion": ["Inspect cache validation vs downloader behavior in isolation."],
            }
        ],
        "evolution_judge": [
            {
                "id": "evo-1",
                "category": "skill",
                "summary": "Skill should check cache integrity before reuse.",
                "evidence": [
                    {
                        "trace_id": "a" * 32,
                        "span_id": "2" * 16,
                        "subject_id": "worker-1",
                        "node_id": "worker-1:2",
                    }
                ],
                "score": 0.8,
                "target": "report-skill",
            }
        ],
    }


def test_import_v3_zip_and_link_diagnosis_record(tmp_path: Path) -> None:
    raw_zip = _pack_zip(_make_v3_archive_lines())
    zip_path = tmp_path / "sample.trajectory.zip"
    zip_path.write_bytes(raw_zip)

    res = import_swarm_trajectory_archive(zip_path, diagnosis_payload=_sample_diagnosis(), redact=True)
    assert res["version_supported"] is True
    assert res["archive_version"] == 3
    assert res["causal_evidence_eligible"] is True
    assert res["world_snapshot_available"] is False
    assert res["replay_mode"] == "rerun_from_scratch"
    assert res["integrity"]["finished_records"] == 2
    assert res["integrity"]["excluded_running_count"] == 1
    assert res["integrity"]["duplicate_records"] == 1
    # Redaction applied to secret token inside span attributes
    attr_note = res["records"][0]["attributes"]["note"]
    assert "sk-1234567890" not in attr_note

    diag = res["diagnosis"]
    assert diag is not None
    assert diag["diagnosis_id"] == "diag-001"
    assert diag["auto_approved"] is False
    assert diag["unresolved_evidence_count"] == 0
    assert diag["reward_failure_causes"][0]["matched_evidence"][0]["node_id"] == "worker-1:2"
    assert len(res["seed_hypotheses"]) == 2
    assert all(h["status"] == "pending" for h in res["seed_hypotheses"])


def test_import_rejects_cross_session_diagnosis_and_unsafe_zip() -> None:
    raw_zip = _pack_zip(_make_v3_archive_lines(session_id="sess-A"))
    with pytest.raises(ValueError, match="session_id"):
        import_swarm_trajectory_archive(raw_zip, filename="a.zip", diagnosis_payload=_sample_diagnosis("sess-B"))

    unsafe_zip = _pack_zip(_make_v3_archive_lines(), entry_name="../evil.jsonl")
    with pytest.raises(ValueError, match="unsafe archive member"):
        import_swarm_trajectory_archive(unsafe_zip, filename="evil.zip")

    with pytest.raises(ValueError, match="byte limit"):
        import_swarm_trajectory_archive(raw_zip, filename="big.zip", max_uncompressed_bytes=64)


def test_import_marks_integrity_degraded_for_unknown_version_missing_end_or_missing_blob() -> None:
    bad_ver = _pack_zip(_make_v3_archive_lines(archive_version=99))
    r1 = import_swarm_trajectory_archive(bad_ver, filename="v99.zip")
    assert r1["version_supported"] is False
    assert r1["causal_evidence_eligible"] is False

    no_end = _pack_zip(_make_v3_archive_lines(include_end=False))
    r2 = import_swarm_trajectory_archive(no_end, filename="trunc.zip")
    assert r2["integrity"]["has_end_marker"] is False
    assert r2["causal_evidence_eligible"] is False

    miss_blob = _pack_zip(_make_v3_archive_lines(missing_blob=True, corrupt_sha=True))
    r3 = import_swarm_trajectory_archive(miss_blob, filename="corrupt.zip")
    assert len(r3["integrity"]["missing_blobs"]) == 1
    assert r3["integrity"]["sha_mismatches"] == 1
    assert r3["causal_evidence_eligible"] is False


def test_workbench_swarm_import_escalate_and_rsi_export_and_cli(tmp_path: Path) -> None:
    raw_zip = _pack_zip(_make_v3_archive_lines())
    diag = _sample_diagnosis()

    with TestClient(
        create_app(tmp_path / "wb"),
        base_url="http://127.0.0.1:8765",
        headers={"X-AgentBisect": "workbench"},
    ) as http:
        imp = http.post(
            "/api/swarm/import",
            json={
                "project": "demo-swarm",
                "filename": "sess.trajectory.zip",
                "archive_b64": base64.b64encode(raw_zip).decode("ascii"),
                "diagnosis_json": diag,
            },
        )
        assert imp.status_code == 200, imp.text
        loaded = imp.json()
        inv_id = loaded["meta"]["inv_id"]
        assert loaded["meta"]["swarm_context"]["session_id"] == "sess-demo-01"
        assert loaded["meta"]["execution_mode"] == "sequential_single_agent"
        assert len(loaded["meta"]["hypotheses"]) == 2
        assert all(h["status"] == "pending" for h in loaded["meta"]["hypotheses"])

        # Escalate to independent 3-role review (reuses remaining budget)
        esc = http.post(
            f"/api/investigator/{inv_id}/escalate",
            json={
                "reason": "Forced redownload passes truncated cache but wastes normal requests",
                "host_supports_swarm": True,
                "decisive_counterexample": {
                    "case_id": "healthy-cache-control",
                    "impact": "Eliminated force-redownload candidate; selected validate-then-refresh fix.",
                },
            },
        )
        assert esc.status_code == 200, esc.text
        esc_data = esc.json()
        assert esc_data["meta"]["execution_mode"] == "sequential_single_agent"
        assert esc_data["escalation"]["execution_mode"] == "swarm_3role"
        assert esc_data["escalation"]["status"] == "planned"
        assert esc_data["escalation"]["decisive_counterexample"]["case_id"] == "healthy-cache-control"
        assert len(esc_data["escalation"]["roles_plan"]) == 3

        # Degrade gracefully when host lacks multi-agent support
        esc_single = http.post(
            f"/api/investigator/{inv_id}/escalate",
            json={"reason": "Host fallback check", "host_supports_swarm": False},
        )
        assert esc_single.status_code == 200
        assert esc_single.json()["meta"]["execution_mode"] == "sequential_single_agent"

        # Export RSI cases.json
        rsi = http.post(
            f"/api/investigator/{inv_id}/export-rsi",
            json={"case_id_prefix": "demo-cache"},
        )
        assert rsi.status_code == 200, rsi.text
        rsi_data = rsi.json()
        assert rsi_data["case_count"] == 2
        assert rsi_data["case_ids"] == ["demo-cache-regression", "demo-cache-control"]
        parsed_cases = json.loads(rsi_data["content"])
        assert len(parsed_cases["cases"]) == 2
        # Strict separation: public input must not embed reference rubric payload
        assert "reference" in parsed_cases["cases"][0]
        assert "rubric" in parsed_cases["cases"][0]["reference"]
        assert "compatibility_note" not in parsed_cases["cases"][0]["input"]

    # Zero-cold-start CLI checks
    zip_path = tmp_path / "cli.trajectory.zip"
    diag_path = tmp_path / "diag.json"
    zip_path.write_bytes(raw_zip)
    diag_path.write_text(json.dumps(diag), encoding="utf-8")

    p_imp = subprocess.run(
        [sys.executable, "-m", "agentbisect", "swarm-import", str(zip_path), "--diagnosis", str(diag_path)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert p_imp.returncode == 0, p_imp.stderr
    imp_cli = json.loads(p_imp.stdout)
    assert imp_cli["session_id"] == "sess-demo-01"

    store = InvestigationStore(tmp_path / "wb" / "sdk_store")
    meta_path = store._dir(inv_id) / "meta.json"
    rsi_out = tmp_path / "cli_cases.json"
    p_rsi = subprocess.run(
        [sys.executable, "-m", "agentbisect", "export-rsi", str(meta_path), "--output", str(rsi_out)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert p_rsi.returncode == 0, p_rsi.stderr
    assert rsi_out.is_file()
    rsi_cli = json.loads(p_rsi.stdout)
    assert rsi_cli["case_count"] == 2


def test_workbench_tomato_demo_and_evolution_gate_showcase_and_readonly_guard(tmp_path: Path) -> None:
    import agentbisect

    assert agentbisect.__version__ == "0.9.0"
    ev_dir = tmp_path / "readonly_ev"
    ev_dir.mkdir()

    with TestClient(
        create_app(tmp_path / "wb_demo", evidence=[ev_dir]),
        base_url="http://127.0.0.1:8765",
        headers={"X-AgentBisect": "workbench"},
    ) as http:
        # 1. One-click tomato-reviewer v3 demo archive import + counterfactual refutation
        demo = http.post("/api/swarm/demo-tomato", json={"project": "tomato-reviewer"})
        assert demo.status_code == 200, demo.text
        d_json = demo.json()
        meta = d_json["meta"]
        inv_id = meta["inv_id"]
        assert meta["swarm_context"]["archive_version"] == 3
        assert meta["swarm_context"]["demo_preset"] == "tomato-reviewer"
        assert any(h["status"] == "refuted" for h in meta["hypotheses"])
        assert any(h["status"] == "confirmed" and h.get("reverse_checked") for h in meta["hypotheses"])
        assert len(meta["trials"]) == 2

        # Escalate using the suggested decisive counterexample
        suggested = meta["swarm_context"]["suggested_decisive_counterexample"]
        esc = http.post(
            f"/api/investigator/{inv_id}/escalate",
            json={"reason": "Verify normal cache control", "host_supports_swarm": True, "decisive_counterexample": suggested},
        )
        assert esc.status_code == 200
        assert esc.json()["escalation"]["decisive_counterexample"]["case_id"] == "valid_cache_hit_control"

        # 2. Skill Evolution Gate 4-candidate + custom behavioral showcase
        evo = http.post(
            "/api/evolution-gate/demo",
            json={"custom_content": "---\nname: pep-cache-policy\ncache_policy: reject_all\n---\nReject all\n"},
        )
        assert evo.status_code == 200, evo.text
        evo_data = evo.json()
        assert evo_data["writes_original_repo"] is False
        by_id = {c["id"]: c for c in evo_data["candidates"]}
        assert by_id["validate_and_refresh"]["allow_write"] is True
        assert by_id["validate_and_refresh"]["skill_loaded_confirmed"] is True
        assert by_id["validate_and_refresh"]["behavior_changed"] is True
        assert by_id["force_redownload_lazy"]["decision"] == "reject"
        assert by_id["force_redownload_lazy"]["rejection_kind"] == "normal_control_regressed"
        assert by_id["secret_leak"]["decision"] == "reject"
        assert by_id["secret_leak"]["findings"]
        assert by_id["noop_comment_only"]["decision"] == "hold_insufficient_evidence"
        assert by_id["noop_comment_only"]["rejection_kind"] == "no_behavior_delta"
        assert by_id["custom_candidate"]["decision"] == "reject"

        # 3. Readonly --evidence mount must reject both new POST routes
        ws = http.get("/api/workspace").json()
        prefix = next(s["prefix"] for s in ws["sources"] if s["prefix"])
        assert http.post(f"{prefix}/api/swarm/demo-tomato", json={}).status_code in {403, 404, 405}
        assert http.post(f"{prefix}/api/evolution-gate/demo", json={}).status_code in {403, 404, 405}
