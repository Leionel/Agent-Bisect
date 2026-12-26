"""Day 5.9 Stage 2 tests: SDK exports, CLI `minimize`, and workbench `action == 'minimize'`."""
from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agentbisect import sdk
from agentbisect.provenance import verify_provenance_receipt
from agentbisect.workbench import create_app
from agentbisect.workbench_forensics import InspectionInputError, run_inspection


def _run_cli(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "agentbisect", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


def _extract_and_run_verifier(zip_bytes: bytes, dest: Path) -> dict:
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        zf.extractall(dest)
    verifier = dest / "repro_verify.py"
    assert verifier.is_file()
    proc = subprocess.run(
        [sys.executable, "-I", "-B", str(verifier)],
        cwd=dest,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


def test_sdk_exports_minimizer_and_day56_apis(tmp_path: Path):
    expected_new_and_d56 = [
        # Day 5.9 minimizer
        "minimize_workspace_files",
        "minimize_text_context",
        "minimize_step_sequence",
        "export_minimal_repro_bundle",
        # Day 5.6 public APIs
        "install_missing_dep_stubs",
        "uninstall_missing_dep_stubs",
        "flush_stub_log",
        "plan_experiment_template",
        "select_discriminating_experiment",
        "update_hypotheses_from_observation",
        "verify_claim_vs_artifact",
        "generate_metamorphic_variants",
        "check_metamorphic_invariance",
        "analyze_locator_disagreement",
        "resolve_disagreement_by_intervention",
    ]
    assert len(set(sdk.__all__)) == len(sdk.__all__)
    for name in expected_new_and_d56:
        assert name in sdk.__all__, f"{name} missing from sdk.__all__"
        assert callable(getattr(sdk, name)), f"sdk.{name} is not callable"

    # Smoke-call minimizer functions via sdk
    txt_res = sdk.minimize_text_context(
        "noise one\n\ntrigger ALPHA\n\nnoise two\n\ntrigger BETA",
        lambda s: ("ALPHA" in s and "BETA" in s),
        granularity="paragraph",
    )
    assert txt_res["status"] == "found"
    assert txt_res["minimized_units"] == 2
    assert txt_res["verified_1_minimal"] and txt_res["reverse_drop_verified"]

    step_res = sdk.minimize_step_sequence(
        [
            {"step": 1, "content": "init"},
            {"step": 2, "content": "BUG_TOKEN"},
            {"step": 3, "content": "cleanup"},
        ],
        lambda seq: any("BUG_TOKEN" in s["content"] for s in seq),
    )
    assert step_res["status"] == "found"
    assert step_res["kept_step_indices"] == [2]

    repo = tmp_path / "mini_repo"
    repo.mkdir()
    (repo / "keep.txt").write_text("MUST_KEEP", encoding="utf-8")
    (repo / "drop.txt").write_text("noise", encoding="utf-8")
    ws_res = sdk.minimize_workspace_files(
        repo,
        ["keep.txt", "drop.txt"],
        lambda ws: (ws / "keep.txt").is_file() and "MUST_KEEP" in (ws / "keep.txt").read_text(encoding="utf-8"),
    )
    assert ws_res["status"] == "found"
    assert ws_res["minimal_files"] == ["keep.txt"]

    bundle = sdk.export_minimal_repro_bundle(
        tmp_path / "sdk_bundle",
        title="SDK Smoke Repro",
        minimized_result=txt_res,
        include_zip=True,
    )
    assert Path(bundle["zip_path"]).is_file()

    # Smoke-call Day 5.6 APIs via sdk
    tpl = sdk.plan_experiment_template("claim_vs_artifact")
    assert isinstance(tpl, dict) and tpl.get("template") == "claim_vs_artifact"
    dis = sdk.analyze_locator_disagreement(
        {"steps": [{"actor": "assistant", "content": "s1"}, {"actor": "tool", "content": "s2"}]},
        extra_candidates=[{"locator": "alt", "top_step": 1}, {"locator": "alt2", "top_step": 2}],
    )
    assert isinstance(dis, dict) and dis["status"] == "disagreement_requires_intervention"


def test_cli_minimize_text_and_bundle_verify(tmp_path: Path):
    src_file = tmp_path / "context.txt"
    secret = "sk-testsecret1234567890abcdef"
    src_file.write_text(
        "\n\n".join(
            [
                "Intro: baseline system header with no fault.",
                f"Noise log with secret={secret} that should never leak.",
                "Fault A: NEEDLE_ALPHA appeared in cache reader.",
                "Telemetry: latency 12ms and memory steady.",
                f"Fault B: NEEDLE_BETA triggered with {secret} in context.",
                "Outro: finished processing.",
            ]
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "text_bundle"
    proc = _run_cli(
        "minimize",
        "--kind", "text",
        "--input", str(src_file),
        "--needle", "NEEDLE_ALPHA",
        "--needle", "NEEDLE_BETA",
        "--granularity", "paragraph",
        "--max-trials", "64",
        "--out-dir", str(out_dir),
        "--title", "CLI Text Repro",
        cwd=tmp_path,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert secret not in proc.stdout
    data = json.loads(proc.stdout)
    assert data["status"] == "found"
    assert data["kind"] == "text_context"
    assert data["original_units"] == 6
    assert data["minimized_units"] == 2
    assert data["verified_1_minimal"] is True
    assert data["reverse_drop_verified"] is True
    assert "NEEDLE_ALPHA" in data["minimized_text"]
    assert "NEEDLE_BETA" in data["minimized_text"]
    assert "bundle" in data

    zip_path = out_dir / "minimal_repro_bundle.zip"
    assert zip_path.is_file()
    zip_bytes = zip_path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for name in zf.namelist():
            assert secret.encode("utf-8") not in zf.read(name)

    verify_out = _extract_and_run_verifier(zip_bytes, tmp_path / "extracted_text")
    assert verify_out["status"] == "ok"
    assert verify_out["kind"] == "text_context"


def test_cli_minimize_steps_and_bundle_verify(tmp_path: Path):
    steps_file = tmp_path / "steps.json"
    steps = [
        {"step": 1, "agent": "Intake", "content": "parse prompt"},
        {"step": 2, "agent": "Cache", "content": "loaded ERR_STALE_CACHE entry"},
        {"step": 3, "agent": "Fmt", "content": "format markdown"},
        {"step": 4, "agent": "Metrics", "content": "record timing"},
        {"step": 5, "agent": "Guard", "content": "applied ERR_BYPASS_GUARD flag"},
        {"step": 6, "agent": "Send", "content": "emit output"},
    ]
    steps_file.write_text(json.dumps(steps, ensure_ascii=False, indent=2), encoding="utf-8")
    out_dir = tmp_path / "steps_bundle"
    proc = _run_cli(
        "minimize",
        "--kind", "steps",
        "--input", str(steps_file),
        "--needle", "ERR_STALE_CACHE",
        "--needle", "ERR_BYPASS_GUARD",
        "--max-trials", "64",
        "--out-dir", str(out_dir),
        "--title", "CLI Steps Repro",
        cwd=tmp_path,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads(proc.stdout)
    assert data["status"] == "found"
    assert data["kind"] == "step_sequence"
    assert data["original_count"] == 6
    assert data["minimized_count"] == 2
    assert data["kept_step_indices"] == [2, 5]
    assert data["verified_1_minimal"] is True
    assert data["reverse_drop_verified"] is True

    zip_path = out_dir / "minimal_repro_bundle.zip"
    assert zip_path.is_file()
    verify_out = _extract_and_run_verifier(zip_path.read_bytes(), tmp_path / "extracted_steps")
    assert verify_out["status"] == "ok"
    assert verify_out["kind"] == "step_sequence"


def test_cli_minimize_unmatched_and_missing_file_exit_1(tmp_path: Path):
    src_file = tmp_path / "plain.txt"
    src_file.write_text("alpha\n\nbeta", encoding="utf-8")
    proc = _run_cli(
        "minimize",
        "--kind", "text",
        "--input", str(src_file),
        "--needle", "NEVER_PRESENT",
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["status"] == "missing_fact"

    missing = _run_cli(
        "minimize",
        "--kind", "text",
        "--input", str(tmp_path / "does_not_exist.txt"),
        "--needle", "X",
        cwd=tmp_path,
    )
    assert missing.returncode == 1


def test_workbench_minimize_demo_and_export_bundle(tmp_path: Path):
    demo_steps = run_inspection("minimize", {"mode": "demo"})
    assert demo_steps["mode"] == "demo"
    assert demo_steps["kind"] == "steps"
    assert demo_steps["status"] == "found"
    assert demo_steps["metrics"]["original_count"] == 8
    assert demo_steps["metrics"]["minimized_count"] == 2
    assert demo_steps["metrics"]["kept_step_indices"] == [3, 6]
    assert demo_steps["metrics"]["verified_1_minimal"] is True
    assert demo_steps["metrics"]["reverse_drop_verified"] is True

    demo_text_bundle = run_inspection(
        "minimize",
        {"mode": "demo", "kind": "text", "export_bundle": True, "title": "Demo Text Bundle"},
    )
    assert demo_text_bundle["mode"] == "demo"
    assert demo_text_bundle["kind"] == "text"
    assert demo_text_bundle["status"] == "found"
    assert demo_text_bundle["filename"] == "minimal_repro_bundle.zip"
    assert demo_text_bundle["receipt_valid"] is True
    assert demo_text_bundle["metrics"]["minimized_units"] == 2
    assert demo_text_bundle["metrics"]["reduction_ratio"] > 0.0
    assert "ab_inspect_" not in json.dumps(demo_text_bundle)

    zip_bytes = base64.b64decode(demo_text_bundle["zip_b64"])
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        names = set(zf.namelist())
        assert {"README.md", "summary.json", "repro_verify.py", "provenance_receipt.json"} <= names
        assert "artifacts/minimized_context.txt" in names
        for name in names:
            assert b"ab_inspect_" not in zf.read(name)
        receipt = json.loads(zf.read("provenance_receipt.json"))
        summary = json.loads(zf.read("summary.json"))
        assert verify_provenance_receipt(receipt, report_payload=summary)["valid"] is True

    verify_out = _extract_and_run_verifier(zip_bytes, tmp_path / "wb_demo_extracted")
    assert verify_out["status"] == "ok"


def test_workbench_minimize_custom_text_and_steps_conjunction(tmp_path: Path):
    text_input = "\n\n".join(
        [
            "Paragraph 1: routine setup",
            "Paragraph 2: contains FACTOR_ONE",
            "Paragraph 3: irrelevant metrics",
            "Paragraph 4: contains FACTOR_TWO",
            "Paragraph 5: closing note",
        ]
    )
    res_text = run_inspection(
        "minimize",
        {
            "kind": "text",
            "text": text_input,
            "needles": ["FACTOR_ONE", "FACTOR_TWO"],
            "granularity": "paragraph",
            "export_bundle": True,
            "title": "Custom Text Conjunction",
        },
    )
    assert res_text["mode"] == "custom"
    assert res_text["status"] == "found"
    assert res_text["metrics"]["original_units"] == 5
    assert res_text["metrics"]["minimized_units"] == 2
    assert res_text["receipt_valid"] is True
    assert "FACTOR_ONE" in res_text["result"]["minimized_text"]
    assert "FACTOR_TWO" in res_text["result"]["minimized_text"]
    verify_out = _extract_and_run_verifier(
        base64.b64decode(res_text["zip_b64"]),
        tmp_path / "wb_custom_text",
    )
    assert verify_out["status"] == "ok"

    steps_input = [
        {"agent": "A", "content": "normal init"},
        {"agent": "B", "content": "sets FLAG_X"},
        {"agent": "C", "content": "logs heartbeat"},
        {"agent": "D", "content": "sets FLAG_Y"},
        {"agent": "E", "content": "finalizes"},
    ]
    res_steps = run_inspection(
        "minimize",
        {
            "kind": "steps",
            "steps": steps_input,
            "needles": ["FLAG_X", "FLAG_Y"],
            "export_bundle": True,
            "title": "Custom Steps Conjunction",
        },
    )
    assert res_steps["status"] == "found"
    assert res_steps["metrics"]["kept_step_indices"] == [2, 4]
    assert res_steps["metrics"]["original_count"] == 5
    assert res_steps["metrics"]["minimized_count"] == 2
    assert res_steps["receipt_valid"] is True
    verify_steps = _extract_and_run_verifier(
        base64.b64decode(res_steps["zip_b64"]),
        tmp_path / "wb_custom_steps",
    )
    assert verify_steps["status"] == "ok"

    # Single string `needle` alias also works
    res_single = run_inspection(
        "minimize",
        {"kind": "steps", "steps": steps_input, "needle": "FLAG_Y"},
    )
    assert res_single["status"] == "found"
    assert res_single["metrics"]["kept_step_indices"] == [4]


@pytest.mark.parametrize(
    "bad_body",
    [
        {},
        {"kind": "text", "text": "", "needles": ["ERR"]},
        {"kind": "text", "text": "   \n  ", "needles": ["ERR"]},
        {"kind": "text", "text": "hello", "needles": []},
        {"kind": "text", "text": "hello", "needle": ""},
        {"kind": "text", "text": "a" * 200_001, "needles": ["a"]},
        {"kind": "steps", "steps": [], "needles": ["ERR"]},
        {"kind": "steps", "steps": [{"content": "x"}] * 201, "needles": ["x"]},
        {"kind": "steps", "steps": ["not_a_dict"], "needles": ["x"]},
        {"mode": "demo", "max_trials": 65},
        {"mode": "demo", "max_trials": 0},
        {"mode": "demo", "export_bundle": "true"},
        {"mode": "demo", "command": ["python"]},
        {"kind": "text", "text": "no match here", "needles": ["MISSING"], "export_bundle": True},
    ],
)
def test_workbench_minimize_fail_closed_direct_and_http(bad_body: dict, tmp_path: Path):
    with pytest.raises((InspectionInputError, ValueError)):
        run_inspection("minimize", bad_body)

    with TestClient(
        create_app(tmp_path / "runs"),
        base_url="http://localhost",
        headers={"X-AgentBisect": "workbench"},
    ) as client:
        resp = client.post("/api/forensics/minimize", json=bad_body)
        assert resp.status_code == 400, resp.text[:200]


def test_workbench_minimize_http_endpoint_success(tmp_path: Path):
    with TestClient(
        create_app(tmp_path / "runs"),
        base_url="http://localhost",
        headers={"X-AgentBisect": "workbench"},
    ) as client:
        resp = client.post(
            "/api/forensics/minimize",
            json={"mode": "demo", "kind": "steps", "export_bundle": True},
        )
        assert resp.status_code == 200, resp.text[:200]
        data = resp.json()
        assert data["status"] == "found"
        assert data["receipt_valid"] is True
        assert data["filename"] == "minimal_repro_bundle.zip"
        assert data["metrics"]["minimized_count"] == 2
