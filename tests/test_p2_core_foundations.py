"""Unit tests for P2 core stdlib foundations: operators, pass^k calibration, sanitize, and bundle."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from agentbisect.bundle import export_html_bundle, render_incident_html
from agentbisect.checks import build_verdict, calibrate_trials, detect_tool_loop
from agentbisect.intake import scan_repo
from agentbisect.operators import (
    execute_non_interference_snapshot,
    op_artifact_deep_scan,
    op_bool_param_flip,
    op_cold_vs_warm_state,
    op_metamorphic_scale,
    op_non_interference,
    plan_operators_from_profile,
)
from agentbisect.sanitize import sanitize_path, sanitize_payload, sanitize_text, scan_for_secrets


def test_p2_sdk_zero_openjiuwen_import():
    code = (
        "import sys; import agentbisect.sdk as sdk; "
        "assert 'openjiuwen' not in sys.modules; "
        "expected = ('calibrate_trials', 'detect_tool_loop', 'plan_operators_from_profile', "
        "'sanitize_payload', 'export_html_bundle'); "
        "missing = [n for n in expected if not hasattr(sdk, n)]; "
        "assert not missing, missing; "
        "print('P2_SDK_OK')"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "P2_SDK_OK" in proc.stdout


def test_operators_constructors_and_clean_repo_no_false_positives(tmp_path: Path):
    # Clean minimal Python file with no state or risky defaults
    (tmp_path / "clean.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    profile = scan_repo(tmp_path)
    assert profile["recommended_operators"] == []

    # Repo with risky cache bool default and state file
    dirty = tmp_path / "dirty_repo"
    dirty.mkdir()
    (dirty / "cache.json").write_text("{}", encoding="utf-8")
    (dirty / "agent.py").write_text(
        "import json\n"
        "def compute(path: str, use_cache: bool = True):\n"
        "    if use_cache:\n"
        "        return json.loads(open('cache.json').read())\n"
        "    return {'ok': True}\n",
        encoding="utf-8",
    )
    prof2 = scan_repo(dirty)
    kinds = {op["kind"] for op in prof2["recommended_operators"]}
    assert "cold_vs_warm_state" in kinds

    # Direct operator factory coverage
    assert op_cold_vs_warm_state(["cache.json"]).kind == "cold_vs_warm_state"
    assert op_bool_param_flip("compute", "use_cache", True).params["flipped_value"] is False
    assert op_non_interference("report.csv").kind == "non_interference"
    assert op_metamorphic_scale("prices.csv", delta=5.0).params["delta"] == 5.0
    assert op_artifact_deep_scan(["out.pptx"]).kind == "artifact_deep_scan"

    # Non-interference snapshot helper
    d1 = tmp_path / "s1"
    d2 = tmp_path / "s2"
    d1.mkdir()
    d2.mkdir()
    (d1 / "a.txt").write_text("same", encoding="utf-8")
    (d2 / "a.txt").write_text("same", encoding="utf-8")
    assert execute_non_interference_snapshot(d1, d2)["passed"] is True
    (d2 / "a.txt").write_text("diff", encoding="utf-8")
    assert execute_non_interference_snapshot(d1, d2)["passed"] is False


def test_pass_pow_k_calibration_and_flaky_verdict_hold():
    # Stable pass: 3/3 -> pass^2 = 1.0
    s_pass = calibrate_trials([True, True, True], k=2)
    assert s_pass["stability"] == "stable_pass"
    assert s_pass["pass_pow_k"] == 1.0

    # Stable fail: 0/3 -> pass^2 = 0.0
    s_fail = calibrate_trials([False, False, False], k=2)
    assert s_fail["stability"] == "stable_fail"
    assert s_fail["pass_pow_k"] == 0.0

    # Flaky: 2/3 -> C(2,2)/C(3,2) = 1/3 ≈ 0.3333
    s_flaky = calibrate_trials([True, False, True], k=2)
    assert s_flaky["stability"] == "flaky"
    assert abs(s_flaky["pass_pow_k"] - round(1 / 3, 4)) < 1e-4

    # Insufficient trials when n < k
    s_ins = calibrate_trials([True], k=2)
    assert s_ins["stability"] == "insufficient"
    assert s_ins["pass_pow_k"] is None

    # Flaky stability forces build_verdict to hold release
    v = build_verdict(
        checks={"main": "pass"},
        findings=[],
        counterfactuals=[{"matches_clean_control": True}],
        has_reverse_check=True,
        stability="flaky",
    )
    assert v["release"] == "hold"
    assert v["explanation"] == "pending_evidence"
    assert v["stability"] == "flaky"


def test_detect_tool_loop():
    events = [
        {"kind": "tool", "payload": {"phase": "call", "tool_name": "fetch", "tool_args": {"id": 1}}},
        {"kind": "tool", "payload": {"phase": "call", "tool_name": "fetch", "tool_args": {"id": 1}}},
        {"kind": "tool", "payload": {"phase": "call", "tool_name": "fetch", "tool_args": {"id": 1}}},
    ]
    res = detect_tool_loop(events, threshold=3)
    assert res["loop_detected"] is True
    assert res["loop_tool"] == "fetch"
    assert res["max_consecutive_identical"] == 3


def test_sanitize_secrets_paths_and_directory(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    dirty = (
        "OPENAI_API_KEY=sk-1234567890abcdefghijklmnop\n"
        "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9\n"
        f"path={ws}\\secret.txt and C:\\Users\\Alice\\Desktop\\a.txt\n"
        "contact=alice.real@company.org ok=ops@example.invalid\n"
    )
    cleaned, counts = sanitize_text(dirty, workspace_root=ws)
    assert "sk-1234567890" not in cleaned
    assert "eyJhbGci" not in cleaned
    assert "Alice" not in cleaned
    assert "alice.real@company.org" not in cleaned
    assert "ops@example.invalid" in cleaned
    assert "<WORKSPACE>" in cleaned
    assert counts["workspace_abs_path"] >= 1
    assert scan_for_secrets(cleaned) == []

    # Directory sanitize + receipt
    (ws / "trace.log.txt").write_text(dirty, encoding="utf-8")
    out_dir = tmp_path / "sanitized_out"
    receipt_file = tmp_path / "redaction_receipt.json"
    receipt = sanitize_path(ws, output_dir=out_dir, workspace_root=ws, receipt_path=receipt_file)
    assert receipt["clean_verified"] is True
    assert receipt["total_redactions"] >= 4
    assert json.loads(receipt_file.read_text(encoding="utf-8"))["clean_verified"] is True


def test_offline_html_bundle_export_and_auto_redaction(tmp_path: Path):
    payload = {
        "meta": {
            "verdict": {"delivery": "fail", "explanation": "confirmed_minimal", "release": "block"},
            "hypotheses": [
                {
                    "hyp_id": "H1",
                    "status": "confirmed",
                    "statement": "Stale cache in C:\\Users\\Bob\\repo",
                    "evidence_ref": "run-abc12345",
                    "reverse_checked": True,
                }
            ],
        },
        "shadow_events": [
            {"tool_name": "send_email", "tool_args": {"to": "victim@corp.org", "token": "sk-abcdef12345678901234"}}
        ],
        "bisect_result": {
            "status": "found",
            "first_bad_commit": "deadbeef1234",
            "probes": [{"commit": "1111111", "passed": True}, {"commit": "deadbeef", "passed": False}],
        },
        "repro_test_code": "def test_repro():\n    assert 1 == 1\n",
    }
    html_str, receipt = render_incident_html(payload, title="Test Bundle")
    assert "sk-abcdef" not in html_str
    assert "Bob" not in html_str
    assert "victim@corp.org" not in html_str
    assert "Shadow Dry-Run" in html_str
    assert "deadbeef1234" in html_str
    assert "http://" not in html_str and "https://" not in html_str
    assert receipt["total_redactions"] >= 3

    out_html = tmp_path / "incident.html"
    info = export_html_bundle(payload, out_html, title="Test Bundle")
    assert out_html.exists()
    assert info["size_bytes"] > 1000
    assert info["sanitized"] is True
