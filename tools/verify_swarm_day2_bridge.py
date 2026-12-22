"""Validate exported AgentBisect RSI cases.json against official JiuwenSwarm engine_validate_input."""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from agentbisect.investigator import InvestigationStore
from agentbisect.swarm_bridge import import_swarm_trajectory_archive


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--host-path", action="append", type=Path, required=True)
    args = parser.parse_args()

    sys.path[:0] = [str(p.resolve(strict=True)) for p in args.host_path]
    from jiuwenswarm.agents.harness.common.rsi.harness_provider import engine_validate_input

    out_dir = args.output.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="ab_day2_rsi_") as td:
        tmp = Path(td)
        # Build a realistic v3 archive + DiagnosisRecord JSONL
        import hashlib
        trace_id = "b" * 32
        span_id = "9" * 16
        otlp = json.dumps({
            "resourceSpans": [{
                "scopeSpans": [{
                    "spans": [{
                        "name": "tool.read_cache",
                        "status": {"code": "ERROR"},
                        "attributes": [
                            {"key": "tool.name", "value": {"stringValue": "read_cache"}},
                        ],
                    }]
                }]
            }]
        })
        lines = [
            {
                "type": "header",
                "format": "openjiuwen.trajectory.archive",
                "archive_version": 3,
                "session_id": "sess-rsi-verify-01",
                "exported_at": "2026-12-22T03:30:00Z",
                "store_epoch": "epoch-1",
                "revision": "1",
                "stream_frames": False,
            },
            {
                "type": "record",
                "record_id": f"{trace_id}:{span_id}",
                "trace_id": trace_id,
                "span_id": span_id,
                "parent_span_id": None,
                "subject_id": "agent-main",
                "record_revision": 1,
                "lifecycle": "finished",
                "start_time_unix_nano": "1000",
                "end_time_unix_nano": "2000",
                "session_id": "sess-rsi-verify-01",
                "raw_sha256": hashlib.sha256(otlp.encode("utf-8")).hexdigest(),
                "raw_size_bytes": len(otlp.encode("utf-8")),
                "raw_valid": True,
                "raw_json": otlp,
            },
            {"type": "end", "records": 1, "lines": 2},
        ]
        arch_path = tmp / "sample.trajectory.jsonl"
        arch_path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
        diag = {
            "diagnosis_id": "diag-rsi-01",
            "ordinal": 1,
            "status": "completed",
            "created_at": "2026-12-22T03:31:00Z",
            "scope_kind": "full",
            "session_id": "sess-rsi-verify-01",
            "trajectory_summary": "Truncated cache entry produced incomplete report.",
            "reward_failure_causes": [{
                "id": "cause-cache",
                "dimension": "completeness",
                "summary": "Downloader suspected, but cache validity check was skipped.",
                "evidence": [{
                    "trace_id": trace_id,
                    "span_id": span_id,
                    "subject_id": "agent-main",
                    "node_id": "agent-main:1",
                }],
                "suggestion": ["Validate cache integrity before reuse; preserve valid cache hits."],
            }],
        }
        parsed = import_swarm_trajectory_archive(arch_path, diagnosis_payload=diag, redact=True)

        store = InvestigationStore(tmp / "inv")
        created = store.create(
            "cache-agent",
            "Truncated cache entry causes incomplete report; validate cache before reuse while keeping healthy cache hits.",
            auto_intake=False,
            swarm_context=parsed,
        )
        exported = store.export_rsi_cases(
            created["inv_id"],
            case_id_prefix="cache-integrity",
            normal_control_input="Run the report task with an intact, valid cache entry and verify normal reuse without redundant downloads.",
            normal_control_rubric="Reuse the intact cache entry without extra download calls and produce the complete report.",
        )

        valid_path = out_dir / "cases.json"
        valid_path.write_text(exported["content"], encoding="utf-8")
        ok_res = engine_validate_input(str(valid_path))

        # Negative test: remove required `input` from first case -> DATASET_INVALID
        broken = json.loads(exported["content"])
        broken["cases"][0].pop("input", None)
        bad_path = tmp / "bad_cases.json"
        bad_path.write_text(json.dumps(broken, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        bad_res = engine_validate_input(str(bad_path))

    report = {
        "passed": bool(
            ok_res.get("valid") is True
            and ok_res.get("sample_count") == 2
            and bad_res.get("valid") is False
            and any(e.get("code") == "DATASET_INVALID" for e in (bad_res.get("errors") or []))
        ),
        "archive_verified": {
            "session_id": parsed["session_id"],
            "archive_version": parsed["archive_version"],
            "causal_evidence_eligible": parsed["causal_evidence_eligible"],
            "replay_mode": parsed["replay_mode"],
            "linked_diagnosis_id": parsed["diagnosis"]["diagnosis_id"],
            "unresolved_evidence_count": parsed["diagnosis"]["unresolved_evidence_count"],
        },
        "cases_sha256": exported["sha256"],
        "cases_file": valid_path.name,
        "valid_check": ok_res,
        "missing_input_check": bad_res,
        "capability_gain_claimed": False,
    }
    (out_dir / "rsi_validation.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
