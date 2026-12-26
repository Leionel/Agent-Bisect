"""Tests for Day 5.9 generic failure-case minimizer and minimal repro bundle exporter."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from agentbisect.artifacts import inspect_container
from agentbisect.minimizer import (
    export_minimal_repro_bundle,
    minimize_step_sequence,
    minimize_text_context,
    minimize_workspace_files,
)
from agentbisect.provenance import verify_provenance_receipt


def _snapshot_tree(root: Path) -> dict[str, tuple[int, str]]:
    snap: dict[str, tuple[int, str]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            data = p.read_bytes()
            snap[rel] = (len(data), hashlib.sha256(data).hexdigest())
    return snap


# ---------------------------------------------------------------------------
# 1. Workspace file minimization (20 files -> 2 files, zero repo mutation)
# ---------------------------------------------------------------------------


def test_minimize_workspace_files_20_to_2_and_zero_original_mutation(tmp_path: Path) -> None:
    repo = tmp_path / "sample_repo"
    (repo / "src").mkdir(parents=True)
    (repo / "base.txt").write_text("KEEP_BASE=1\n", encoding="utf-8")

    candidates: list[str] = []
    for i in range(20):
        rel = f"src/mod_{i:02d}.py"
        marker = "TRIGGER_A" if i == 3 else ("TRIGGER_B" if i == 17 else f"NOISE_{i:02d}")
        (repo / rel).write_text(f"VALUE = '{marker}'\n", encoding="utf-8")
        candidates.append(rel)

    # Also test duplicate input handling with mixed separators
    candidates_with_dups = [*candidates, "src\\mod_03.py", "src/mod_17.py"]

    before_snap = _snapshot_tree(repo)
    seen_workspaces: list[Path] = []

    def oracle(ws: Path) -> bool:
        seen_workspaces.append(ws)
        assert ws.resolve() != repo.resolve()
        if not (ws / "base.txt").is_file():
            return False
        contents = "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted((ws / "src").glob("*.py"))
        ) if (ws / "src").is_dir() else ""
        return "TRIGGER_A" in contents and "TRIGGER_B" in contents

    res = minimize_workspace_files(
        repo,
        candidates_with_dups,
        oracle,
        keep_files=["base.txt"],
        max_trials=64,
        verify_minimality=True,
    )

    after_snap = _snapshot_tree(repo)
    assert after_snap == before_snap, "Original repository must not be modified"
    assert seen_workspaces, "Oracle should have been invoked"

    assert res["status"] == "found"
    assert res["kind"] == "workspace_files"
    assert res["original_count"] == 20
    assert res["minimized_count"] == 2
    assert res["reduction_ratio"] == 0.9
    assert sorted(res["minimal_files"]) == ["src/mod_03.py", "src/mod_17.py"]
    assert len(res["removed_files"]) == 18
    assert res["verified_1_minimal"] is True
    assert res["reverse_drop_verified"] is True
    assert res["budget_exhausted"] is False
    assert res["writes_original_repo"] is False
    assert res["trials"] > 0


# ---------------------------------------------------------------------------
# 2. Text context minimization (paragraph, line, turn, fallback, invalid)
# ---------------------------------------------------------------------------


def test_minimize_text_context_paragraph_granularity() -> None:
    paragraphs = [
        f"Paragraph {i}: filler operational context with routine diagnostics and telemetry details."
        for i in range(12)
    ]
    paragraphs[2] = "Paragraph 2: CONFIG_FLAG=ENABLE_LEGACY_PARSER triggers edge path."
    paragraphs[9] = "Paragraph 9: PAYLOAD_TOKEN=MALFORMED_NESTED_FRAME causes crash."
    text = "\n\n".join(paragraphs)

    def oracle(candidate: str) -> dict[str, object]:
        hit = "ENABLE_LEGACY_PARSER" in candidate and "MALFORMED_NESTED_FRAME" in candidate
        return {"reproduced": hit, "detail": "crash reproduced" if hit else "ok"}

    res = minimize_text_context(text, oracle, granularity="paragraph", max_trials=64)

    assert res["status"] == "found"
    assert res["kind"] == "text_context"
    assert res["granularity"] == "paragraph"
    assert res["original_units"] == 12
    assert res["minimized_units"] == 2
    assert res["kept_indices"] == [2, 9]
    assert res["original_chars"] == len(text)
    assert res["minimized_chars"] == len(res["minimized_text"])
    assert res["original_approx_tokens"] == max(1, len(text) // 4)
    assert res["minimized_approx_tokens"] == max(1, len(res["minimized_text"]) // 4)
    assert res["token_estimate_method"] == "chars_div_4_approx"
    assert res["reduction_ratio"] == round(1.0 - len(res["minimized_text"]) / len(text), 4)
    assert res["unit_reduction_ratio"] == round(1.0 - 2 / 12, 4)
    assert res["reduction_ratio"] > 0.75
    assert res["verified_1_minimal"] is True
    assert res["reverse_drop_verified"] is True
    assert res["budget_exhausted"] is False


def test_minimize_text_context_line_granularity() -> None:
    lines = [f"2026-01-01 INFO line={i} routine_event=ok" for i in range(25)]
    lines[4] = "2026-01-01 WARN line=4 state=AUTH_STALE"
    lines[19] = "2026-01-01 ERROR line=19 action=COMMIT_UNCHECKED"
    text = "\n".join(lines)

    def oracle(candidate: str) -> bool:
        pos_a = candidate.find("AUTH_STALE")
        pos_b = candidate.find("COMMIT_UNCHECKED")
        return pos_a != -1 and pos_b != -1 and pos_a < pos_b

    res = minimize_text_context(text, oracle, granularity="line", max_trials=64)

    assert res["status"] == "found"
    assert res["granularity"] == "line"
    assert res["original_units"] == 25
    assert res["minimized_units"] == 2
    assert res["kept_indices"] == [4, 19]
    assert res["unit_reduction_ratio"] == 0.92
    assert res["verified_1_minimal"] is True
    assert res["reverse_drop_verified"] is True


def test_minimize_text_context_turn_granularity_and_fallback() -> None:
    turns = [
        "System: You are a helpful assistant.",
        "User: Please inspect the repo layout.",
        "Assistant: I will list the files first.",
        "Tool: listed 15 files cleanly.",
        "[Step 1] Read configuration\nCONFIG_MODE=STRICT_TIMEOUT",
        "Agent: Proceeding with routine checks.",
        "### Step 2: Execute batch job\nBATCH_SIZE=999999 causes OOM",
        "Assistant: Wrapping up diagnostics.",
    ]
    text = "\n\n".join(turns)

    def oracle(candidate: str) -> bool:
        return "STRICT_TIMEOUT" in candidate and "BATCH_SIZE=999999" in candidate

    res = minimize_text_context(text, oracle, granularity="turn", max_trials=64)
    assert res["status"] == "found"
    assert res["granularity"] == "turn"
    assert res["original_units"] == 8
    assert res["minimized_units"] == 2
    assert res["kept_indices"] == [4, 6]
    assert res["verified_1_minimal"] is True
    assert res["reverse_drop_verified"] is True

    # Fallback to paragraph when no turn markers exist
    plain = "\n\n".join([
        "Alpha section without dialogue markers.",
        "Beta section with NEEDLE_1.",
        "Gamma filler section.",
        "Delta section with NEEDLE_2.",
    ])
    fallback_res = minimize_text_context(
        plain,
        lambda s: "NEEDLE_1" in s and "NEEDLE_2" in s,
        granularity="turn",
    )
    assert fallback_res["status"] == "found"
    assert fallback_res["original_units"] == 4
    assert fallback_res["minimized_units"] == 2
    assert fallback_res["kept_indices"] == [1, 3]
    assert fallback_res["reverse_drop_verified"] is True

    with pytest.raises(ValueError, match="Unsupported granularity"):
        minimize_text_context("hello", lambda _: False, granularity="sentence")


# ---------------------------------------------------------------------------
# 3. Step sequence minimization (40 steps -> minimal 3 ordered steps)
# ---------------------------------------------------------------------------


def test_minimize_step_sequence_40_to_3_ordered() -> None:
    steps = [
        {
            "actor": f"agent_{i % 3}",
            "tool": f"tool_{i % 5}",
            "name": f"step_{i:02d}",
            "op": "noop",
        }
        for i in range(1, 41)
    ]
    steps[6]["op"] = "acquire_lock"      # 1-based step 7
    steps[20]["op"] = "mutate_cache"     # 1-based step 21
    steps[34]["op"] = "flush_without_tx" # 1-based step 35

    def oracle(sub_steps: list[dict[str, object]]) -> bool:
        ops = [s.get("op") for s in sub_steps]
        try:
            i1 = ops.index("acquire_lock")
            i2 = ops.index("mutate_cache", i1 + 1)
            ops.index("flush_without_tx", i2 + 1)
            return True
        except ValueError:
            return False

    res = minimize_step_sequence(steps, oracle, max_trials=128, verify_minimality=True)

    assert res["status"] == "found"
    assert res["kind"] == "step_sequence"
    assert res["original_count"] == 40
    assert res["minimized_count"] == 3
    assert res["reduction_ratio"] == 0.925
    assert res["kept_step_indices"] == [7, 21, 35]
    assert len(res["removed_step_indices"]) == 37
    assert 7 not in res["removed_step_indices"]
    assert 21 not in res["removed_step_indices"]
    assert 35 not in res["removed_step_indices"]
    assert [s["original_step_index"] for s in res["minimal_steps"]] == [7, 21, 35]
    assert [s["name"] for s in res["minimal_steps"]] == ["step_07", "step_21", "step_35"]
    assert all("actor" in s and "tool" in s for s in res["minimal_steps"])
    assert res["verified_1_minimal"] is True
    assert res["reverse_drop_verified"] is True
    assert res["budget_exhausted"] is False


# ---------------------------------------------------------------------------
# 4. Boundary fail-closed cases (empty triggers / full fails / budget / flaky)
# ---------------------------------------------------------------------------


def test_boundary_fail_closed_cases(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    files = []
    for i in range(8):
        name = f"f{i}.txt"
        (repo / name).write_text(f"item {i}\n", encoding="utf-8")
        files.append(name)

    # 1) Empty set already triggers
    res_empty_hit = minimize_workspace_files(repo, files, lambda _ws: True)
    assert res_empty_hit["status"] == "missing_fact"
    assert res_empty_hit["reason"] == "predicate_holds_for_empty_set"
    assert res_empty_hit["minimal_files"] == []
    assert res_empty_hit["reduction_ratio"] == 0.0
    assert res_empty_hit["reverse_drop_verified"] is False

    # 2) Full set does not trigger
    res_full_miss = minimize_workspace_files(repo, files, lambda _ws: False)
    assert res_full_miss["status"] == "missing_fact"
    assert res_full_miss["reason"] == "predicate_does_not_hold_for_full_set"
    assert res_full_miss["minimal_files"] == []
    assert res_full_miss["reduction_ratio"] == 0.0
    assert res_full_miss["reverse_drop_verified"] is False

    # 3) Budget exhausted
    res_budget = minimize_text_context(
        "\n".join(f"line_{i}" for i in range(20)),
        lambda s: "line_3" in s and "line_14" in s,
        granularity="line",
        max_trials=3,
    )
    assert res_budget["status"] == "budget_exhausted"
    assert res_budget["budget_exhausted"] is True
    assert res_budget["verified_1_minimal"] is False
    assert res_budget["reverse_drop_verified"] is False

    # 4) Empty input fail-closed across all 3 minimizers
    assert minimize_workspace_files(repo, [], lambda _ws: True)["status"] == "missing_fact"
    assert minimize_text_context("", lambda _s: True)["status"] == "missing_fact"
    assert minimize_step_sequence([], lambda _st: True)["status"] == "missing_fact"

    # 5) Reverse-drop verification catches post-ddmin non-determinism
    call_count = 0

    def flaky_after_ddmin(sub: list[dict[str, object]]) -> bool:
        nonlocal call_count
        call_count += 1
        # For 2 items with verify_minimality=False, ddmin makes 4 probes: [], [a,b], [a], [b].
        # Subsequent probes belong to explicit reverse-drop verification.
        if call_count >= 5:
            return True
        names = {s["name"] for s in sub}
        return {"a", "b"}.issubset(names)

    flaky_res = minimize_step_sequence(
        [{"name": "a"}, {"name": "b"}],
        flaky_after_ddmin,
        verify_minimality=False,
    )
    assert flaky_res["status"] == "found"
    assert flaky_res["kept_step_indices"] == [1, 2]
    assert flaky_res["reverse_drop_verified"] is False


# ---------------------------------------------------------------------------
# 5. Security path rejection (.., absolute, .env / secret names, symlinks)
# ---------------------------------------------------------------------------


def test_security_path_rejection(tmp_path: Path) -> None:
    repo = tmp_path / "secure_repo"
    repo.mkdir()
    (repo / "ok.py").write_text("x = 1\n", encoding="utf-8")
    (repo / ".env").write_text("API_KEY=sk-12345678901234567890\n", encoding="utf-8")
    (repo / "nested").mkdir()
    (repo / "nested" / "secrets.json").write_text("{}\n", encoding="utf-8")
    outside = tmp_path / "outside.py"
    outside.write_text("y = 2\n", encoding="utf-8")

    # Parent traversal
    with pytest.raises(ValueError, match="Parent traversal"):
        minimize_workspace_files(repo, ["../outside.py"], lambda _ws: True)

    with pytest.raises(ValueError, match="Parent traversal"):
        minimize_workspace_files(repo, ["nested/../../outside.py"], lambda _ws: True)

    # Secret filenames
    with pytest.raises(ValueError, match="Secret credential file"):
        minimize_workspace_files(repo, [".env"], lambda _ws: True)

    with pytest.raises(ValueError, match="Secret credential file"):
        minimize_workspace_files(repo, ["nested/secrets.json"], lambda _ws: True)

    # Absolute paths
    with pytest.raises(ValueError, match="Absolute"):
        minimize_workspace_files(repo, [str(repo / "ok.py")], lambda _ws: True)

    with pytest.raises(ValueError, match="Absolute"):
        minimize_workspace_files(repo, ["/etc/passwd"], lambda _ws: True)

    # Symlink rejection (when OS permits symlink creation)
    link_path = repo / "link.py"
    try:
        link_path.symlink_to(outside)
    except OSError:
        pass
    else:
        with pytest.raises(ValueError, match="Symlinks and junctions"):
            minimize_workspace_files(repo, ["link.py"], lambda _ws: True)


# ---------------------------------------------------------------------------
# 6. export_minimal_repro_bundle + ZIP inspect + standalone python -I -B + provenance
# ---------------------------------------------------------------------------


def test_export_minimal_repro_bundle_workspace_zip_and_isolated_verify(tmp_path: Path) -> None:
    repo = tmp_path / "orig_repo"
    (repo / "pkg").mkdir(parents=True)
    secret_token = "sk-testsecretkey1234567890abcd"
    (repo / "pkg" / "a.py").write_text(
        f"# path: {repo.resolve()}\nKEY = '{secret_token}'\nTRIGGER_A = 1\n",
        encoding="utf-8",
    )
    (repo / "pkg" / "b.py").write_text("TRIGGER_B = 2\n", encoding="utf-8")
    (repo / "pkg" / "noise.py").write_text("NOISE = 0\n", encoding="utf-8")

    min_res = minimize_workspace_files(
        repo,
        ["pkg/a.py", "pkg/b.py", "pkg/noise.py"],
        lambda ws: (ws / "pkg" / "a.py").is_file() and (ws / "pkg" / "b.py").is_file(),
    )
    assert min_res["status"] == "found"

    bundle_dir = tmp_path / "repro_bundle"
    exported = export_minimal_repro_bundle(
        bundle_dir,
        title=f"Minimal crash repro for {repo.resolve()}",
        minimized_result=min_res,
        source_root=repo,
        include_zip=True,
        model_id="test-model-v1",
    )

    summary_path = Path(exported["summary_path"])
    readme_path = Path(exported["readme_path"])
    verify_script_path = Path(exported["verify_script_path"])
    receipt_path = Path(exported["provenance_receipt_path"])
    zip_path = Path(exported["zip_path"])

    assert summary_path.is_file()
    assert readme_path.is_file()
    assert verify_script_path.is_file()
    assert receipt_path.is_file()
    assert zip_path.is_file()

    # Check summary.json has no host path keys and is sanitized
    summary_text = summary_path.read_text(encoding="utf-8")
    summary_data = json.loads(summary_text)
    assert "bundle_dir" not in summary_data
    assert "zip_path" not in summary_data
    assert secret_token not in summary_text
    assert str(repo.resolve()) not in summary_text

    # Check copied artifact is sanitized
    copied_a = (bundle_dir / "artifacts" / "pkg" / "a.py").read_text(encoding="utf-8")
    assert secret_token not in copied_a
    assert "<REDACTED_API_KEY>" in copied_a
    assert str(repo.resolve()) not in copied_a

    # Check README content & zero agentbisect import in repro_verify.py
    readme_text = readme_path.read_text(encoding="utf-8")
    assert "python -I -B repro_verify.py" in readme_text
    assert "verified_1_minimal" in readme_text
    assert "reverse_drop_verified" in readme_text
    assert "hash_chain_only_no_sigstore_private_key" in readme_text

    verify_src = verify_script_path.read_text(encoding="utf-8")
    assert "agentbisect" not in verify_src

    # Verify provenance receipt via agentbisect.provenance.verify_provenance_receipt
    prov_check = verify_provenance_receipt(
        receipt_path,
        report_path=summary_path,
        repro_test_files=[verify_script_path],
    )
    assert prov_check["valid"] is True, prov_check["errors"]

    # Verify ZIP container integrity
    zip_check = inspect_container(zip_path)
    assert zip_check["comment_parts"] == []
    assert zip_check["hidden_sheets"] == []
    assert zip_check["uninspected"] == []
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        assert {
            "README.md",
            "summary.json",
            "repro_verify.py",
            "provenance_receipt.json",
            "artifacts/pkg/a.py",
            "artifacts/pkg/b.py",
        }.issubset(names)

    # Run repro_verify.py in an isolated subprocess with zero agentbisect importability
    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.run(
        [sys.executable, "-I", "-B", str(verify_script_path)],
        cwd=str(tmp_path),
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    payload = json.loads(proc.stdout.strip())
    assert payload["status"] == "ok"
    assert payload["kind"] == "workspace_files"

    # Extract ZIP to an independent directory and verify repro_verify.py passes there too
    extracted_dir = tmp_path / "extracted_zip"
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extracted_dir)
    proc_zip = subprocess.run(
        [sys.executable, "-I", "-B", str(extracted_dir / "repro_verify.py")],
        cwd=str(tmp_path),
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_zip.returncode == 0, f"stdout={proc_zip.stdout}\nstderr={proc_zip.stderr}"

    # Tamper with an artifact and confirm repro_verify.py fails closed
    (extracted_dir / "artifacts" / "pkg" / "b.py").write_text("TAMPERED = 999\n", encoding="utf-8")
    proc_tampered = subprocess.run(
        [sys.executable, "-I", "-B", str(extracted_dir / "repro_verify.py")],
        cwd=str(tmp_path),
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_tampered.returncode != 0
    assert "hash mismatch" in proc_tampered.stderr.lower()


def test_export_minimal_repro_bundle_text_and_steps(tmp_path: Path) -> None:
    # Text context bundle
    text_res = minimize_text_context(
        "Intro\n\nKEY_A=1\n\nNoise\n\nKEY_B=2",
        lambda s: "KEY_A=1" in s and "KEY_B=2" in s,
        granularity="paragraph",
    )
    text_bundle = export_minimal_repro_bundle(
        tmp_path / "text_bundle",
        title="Minimal Text Context",
        minimized_result=text_res,
        include_zip=True,
    )
    assert (Path(text_bundle["bundle_dir"]) / "artifacts" / "minimized_context.txt").is_file()
    assert verify_provenance_receipt(
        text_bundle["provenance_receipt_path"],
        report_path=text_bundle["summary_path"],
        repro_test_files=[text_bundle["verify_script_path"]],
    )["valid"] is True

    # Step sequence bundle with custom verify_script_text and include_zip=False
    step_res = minimize_step_sequence(
        [{"name": "s1", "actor": "a", "tool": "t1"}, {"name": "s2", "actor": "b", "tool": "t2"}],
        lambda st: any(x["name"] == "s2" for x in st),
    )
    step_bundle = export_minimal_repro_bundle(
        tmp_path / "step_bundle",
        title="Minimal Step Sequence",
        minimized_result=step_res,
        verify_script_text="print('custom ok')\n",
        include_zip=False,
    )
    assert step_bundle["zip_path"] is None
    steps_file = Path(step_bundle["bundle_dir"]) / "artifacts" / "minimized_steps.json"
    assert steps_file.is_file()
    saved_steps = json.loads(steps_file.read_text(encoding="utf-8"))
    assert len(saved_steps) == 1 and saved_steps[0]["original_step_index"] == 2
    assert verify_provenance_receipt(
        step_bundle["provenance_receipt_path"],
        report_path=step_bundle["summary_path"],
        repro_test_files=[step_bundle["verify_script_path"]],
    )["valid"] is True
