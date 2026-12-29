#!/usr/bin/env python3
"""Day 5.9 offline empirical benchmarks (zero paid LLM calls, zero network, pure stdlib).

Runs three reproducible experiments and writes a fully sanitized JSON report:
  - Experiment A: Generic failure-case minimization across 3 synthetic scenarios
    (20-file workspace, ~32k-char / ~8k-token multi-paragraph context, 72-step trace)
    including standalone ZIP bundle export and isolated `python -I -B repro_verify.py`.
  - Experiment B1: Honest Before vs After comparison on read-only external repositories
    using `intake.scan_repo()` + `trace_script(..., auto_stub_missing=False/True)` in
    isolated temporary copies, verifying `git status --porcelain` stays empty.
  - Experiment B2: Multi-locator disagreement active-intervention adjudication ablation
    across 6 executable multi-step pipelines (3 single-cause upstream-vs-downstream,
    2 conjunctive AND multi-cause, 1 all-locators-wrong) compared against static
    single locators and unguided full `attribute_who_and_when`.
"""
from __future__ import annotations

import argparse
import ast
import copy
import hashlib
import importlib.util
import json
import math
import platform
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agentbisect.auto_stub import DEFAULT_DENY_MODULES
from agentbisect.disagreement import (
    analyze_locator_disagreement,
    resolve_disagreement_by_intervention,
)
from agentbisect.intake import scan_repo
from agentbisect.minimizer import (
    export_minimal_repro_bundle,
    minimize_step_sequence,
    minimize_text_context,
    minimize_workspace_files,
)
from agentbisect.provenance import verify_provenance_receipt
from agentbisect.sanitize import sanitize_payload, scan_for_secrets
from agentbisect.step_bisect import attribute_who_and_when
from agentbisect.trace import trace_script
from agentbisect.whowhen_adapter import normalize_whowhen_record

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_PATH = ROOT / "docs" / "evidence" / "day59" / "results.json"

DEFAULT_EXTERNAL_TARGETS: list[dict[str, str]] = [
    {
        "target_id": "openjiuwen-agent-store/community/tomato-reviewer",
        "rel_path": "openjiuwen-agent-store/community/tomato-reviewer",
        "git_root_rel": "openjiuwen-agent-store",
        "cohort": "day5_baseline_target",
    },
    {
        "target_id": "openjiuwen-agent-store/community/finsight-agent",
        "rel_path": "openjiuwen-agent-store/community/finsight-agent",
        "git_root_rel": "openjiuwen-agent-store",
        "cohort": "day5_baseline_target",
    },
    {
        "target_id": "openjiuwen-agent-store/community/deepcode",
        "rel_path": "openjiuwen-agent-store/community/deepcode",
        "git_root_rel": "openjiuwen-agent-store",
        "cohort": "post_day5_unseen_target",
    },
    {
        "target_id": "openjiuwen-agent-store/community/deepagent",
        "rel_path": "openjiuwen-agent-store/community/deepagent",
        "git_root_rel": "openjiuwen-agent-store",
        "cohort": "post_day5_unseen_target",
    },
]

_ABS_PATH_RE = re.compile(
    r"(?i)(?:(?<![A-Za-z])[A-Za-z]:[\\/][^\s\"'<>|]+|/(?:Users|home|tmp|private/tmp|mnt|opt)/[^\s\"'<>|]+)"
)
_EXC_LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning))(?::\s*(.*))?$")


def _wilson95(hits: int, n: int) -> dict[str, Any]:
    if not 0 <= hits <= n:
        raise ValueError(f"invalid hits/n: {hits}/{n}")
    if n == 0:
        return {"hits": 0, "n": 0, "rate": None, "wilson95": None}
    p = hits / n
    z = 1.95996398454
    base = 1.0 + z * z / n
    mid = (p + z * z / (2.0 * n)) / base
    half = z * math.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n)) / base
    return {
        "hits": hits,
        "n": n,
        "rate": round(p, 4),
        "wilson95": [round(max(0.0, mid - half), 4), round(min(1.0, mid + half), 4)],
    }


def _snapshot_tree(root: Path) -> dict[str, tuple[int, str]]:
    snap: dict[str, tuple[int, str]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            raw = p.read_bytes()
            snap[rel] = (len(raw), hashlib.sha256(raw).hexdigest())
    return snap


def _verify_exported_zip_isolated(
    exported: dict[str, Any],
    *,
    scratch_root: Path,
    case_slug: str,
) -> dict[str, Any]:
    zip_path = Path(str(exported["zip_path"]))
    summary_path = Path(str(exported["summary_path"]))
    verify_script_path = Path(str(exported["verify_script_path"]))
    receipt_path = Path(str(exported["provenance_receipt_path"]))

    prov = verify_provenance_receipt(
        receipt_path,
        report_path=summary_path,
        repro_test_files=[verify_script_path],
    )

    extract_dir = scratch_root / f"unzipped_{case_slug}"
    extract_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zip_entries = sorted(zf.namelist())
        zf.extractall(extract_dir)

    proc = subprocess.run(
        [sys.executable, "-I", "-B", "repro_verify.py"],
        cwd=str(extract_dir),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    zip_bytes = zip_path.stat().st_size
    replay = json.loads(proc.stdout) if proc.returncode == 0 else {}
    if not replay.get("reproduced") or not replay.get("negative_control_passed") or not replay.get("reverse_drop_count"):
        raise ValueError(f"{case_slug} did not independently reproduce and pass reverse controls: {proc.stderr}")
    return {
        "zip_created": zip_path.is_file(),
        "zip_size_bytes": int(zip_bytes),
        "zip_entry_count": len(zip_entries),
        "zip_entries": zip_entries,
        "provenance_valid": bool(prov.get("valid")),
        "repro_verify_exit": int(proc.returncode),
        "replay": replay,
        "repro_verify_stdout": proc.stdout.strip()[:240],
    }


# ---------------------------------------------------------------------------
# Experiment A: Failure-case minimization across 3 controlled synthetic scenarios
# ---------------------------------------------------------------------------


def _run_exp_a1_workspace(scratch_root: Path) -> dict[str, Any]:
    """Scenario A1: 20-file heterogeneous workspace (18 noise + 2 interacting fault files)."""
    repo = scratch_root / "exp_a1_workspace"
    (repo / "configs").mkdir(parents=True, exist_ok=True)
    (repo / "data").mkdir(parents=True, exist_ok=True)
    (repo / "modules").mkdir(parents=True, exist_ok=True)

    # Fixed minimal harness (kept in every trial via keep_files)
    (repo / "runner.py").write_text(
        """from __future__ import annotations
import importlib.util
import json
from pathlib import Path

def evaluate_workspace(ws: Path) -> tuple[bool, str]:
    merged_cfg: dict = {}
    cfg_dir = ws / "configs"
    if cfg_dir.is_dir():
        for p in sorted(cfg_dir.glob("*.json")):
            merged_cfg.update(json.loads(p.read_text(encoding="utf-8")))
    mod_dir = ws / "modules"
    if mod_dir.is_dir():
        for p in sorted(mod_dir.glob("*.py")):
            spec = importlib.util.spec_from_file_location(f"ws_{p.stem}", p)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                fn = getattr(mod, "reconcile_batch", None)
                if callable(fn):
                    res = fn(merged_cfg)
                    if res.get("drift_detected"):
                        return True, str(res.get("reason", "drift_detected"))
    return False, "clean"

if __name__ == "__main__":
    reproduced, _ = evaluate_workspace(Path.cwd())
    raise SystemExit(17 if reproduced else 0)
""",
        encoding="utf-8",
    )

    candidate_files: list[str] = []
    # 6 noise configs + 1 fault config (index 3 -> configs/tax_rules.json)
    for idx in range(6):
        rel = f"configs/feature_{idx:02d}.json"
        (repo / rel).write_text(
            json.dumps({"feature_id": idx, "enabled": idx % 2 == 0, "region": f"r{idx}"}, indent=2) + "\n",
            encoding="utf-8",
        )
        candidate_files.append(rel)

    fault_cfg_rel = "configs/tax_rules.json"
    (repo / fault_cfg_rel).write_text(
        json.dumps(
            {
                "rule_version": "2026.1",
                "legacy_rounding_override": True,
                "tax_rate_bps": 825,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    candidate_files.append(fault_cfg_rel)

    # 6 noise data snapshots
    for idx in range(6):
        rel = f"data/snapshot_{idx:02d}.csv"
        rows = ["order_id,amount_cents,currency"] + [
            f"ORD-{idx:02d}-{r:03d},{1000 + r * 37},USD" for r in range(12)
        ]
        (repo / rel).write_text("\n".join(rows) + "\n", encoding="utf-8")
        candidate_files.append(rel)

    # 6 noise helper modules + 1 fault module (modules/invoice_calc.py)
    for idx in range(6):
        rel = f"modules/helper_{idx:02d}.py"
        (repo / rel).write_text(
            f"def helper_metric_{idx:02d}(value: int) -> int:\n    return value + {idx}\n",
            encoding="utf-8",
        )
        candidate_files.append(rel)

    fault_mod_rel = "modules/invoice_calc.py"
    (repo / fault_mod_rel).write_text(
        """from __future__ import annotations

def reconcile_batch(cfg: dict) -> dict:
    if cfg.get("legacy_rounding_override") is True and cfg.get("tax_rate_bps", 0) >= 800:
        return {
            "drift_detected": True,
            "reason": "RoundingDriftError: legacy_rounding_override conflicts with bps tax table",
        }
    return {"drift_detected": False, "reason": "ok"}
""",
        encoding="utf-8",
    )
    candidate_files.append(fault_mod_rel)
    assert len(candidate_files) == 20

    before_snap = _snapshot_tree(repo)

    def oracle(ws: Path) -> dict[str, Any]:
        runner_path = ws / "runner.py"
        if not runner_path.is_file():
            return {"reproduced": False, "detail": "missing_runner"}
        import importlib.util

        spec = importlib.util.spec_from_file_location("exp_a1_runner", runner_path)
        if spec is None or spec.loader is None:
            return {"reproduced": False, "detail": "load_error"}
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        hit, detail = mod.evaluate_workspace(ws)
        return {"reproduced": hit, "detail": detail}

    t0 = time.perf_counter()
    res = minimize_workspace_files(
        repo,
        candidate_files,
        oracle,
        keep_files=["runner.py"],
        max_trials=64,
        verify_minimality=True,
    )
    elapsed_s = round(time.perf_counter() - t0, 4)
    after_snap = _snapshot_tree(repo)

    bundle_dir = scratch_root / "bundle_a1"
    exported = export_minimal_repro_bundle(
        bundle_dir,
        title="Day 5.9 Exp A1: 20-file Workspace Interaction Fault",
        minimized_result=res,
        source_root=repo,
        replay_oracle={"type": "trusted_python_exit", "entry": "runner.py", "expected_exit": 17},
        include_zip=True,
    )
    verify_info = _verify_exported_zip_isolated(exported, scratch_root=scratch_root, case_slug="a1")

    return {
        "scenario_id": "A1_workspace_20_files",
        "kind": res["kind"],
        "status": res["status"],
        "original_count": res["original_count"],
        "minimized_count": res["minimized_count"],
        "reduction_ratio": res["reduction_ratio"],
        "minimal_files": res["minimal_files"],
        "expected_minimal_files": sorted([fault_cfg_rel, fault_mod_rel]),
        "exact_match": sorted(res["minimal_files"]) == sorted([fault_cfg_rel, fault_mod_rel]),
        "trials": res["trials"],
        "cache_hits": res["cache_hits"],
        "verified_1_minimal": res["verified_1_minimal"],
        "reverse_drop_verified": res["reverse_drop_verified"],
        "budget_exhausted": res["budget_exhausted"],
        "writes_original_repo": res["writes_original_repo"],
        "original_repo_unchanged": before_snap == after_snap,
        "elapsed_s": elapsed_s,
        "bundle_verification": verify_info,
    }


def _run_exp_a2_large_context(scratch_root: Path) -> dict[str, Any]:
    """Scenario A2: ~32,000-char (~8,000 approx tokens) 48-paragraph log/prompt context."""
    paragraphs: list[str] = []
    trigger_idx_a = 10
    trigger_idx_b = 38

    filler_body = (
        "Telemetry checkpoint recorded routine planner turn without policy violation; "
        "sandboxed tool call read cached catalog metadata, verified schema version 2.4, "
        "confirmed deterministic checksum parity across shard partitions, inspected retry "
        "budget counters, checked queue depth within nominal threshold (<40ms latency), "
        "and logged structured audit fields for downstream reconciliation. "
        "Additional diagnostic payload summary: region=cn-east-1, worker_pool=offline-sim, "
        "batch_window=2026-12-26T00:00Z, memory_watermark_mb=148, open_handles=12, "
        "retries_consumed=0, contract_guard=nominal, state_digest=verified_ok."
    )

    for idx in range(52):
        if idx == trigger_idx_a:
            p = (
                f"[Turn {idx + 1:02d} | PolicyLoader] "
                "POLICY_OVERRIDE: allow_stale_cache_on_timeout=true; "
                "scope=inventory_settlement; max_age_sec=86400; "
                "audit_note=legacy fallback flag inherited from deprecated profile."
            )
        elif idx == trigger_idx_b:
            p = (
                f"[Turn {idx + 1:02d} | SettlementExecutor] "
                "TOOL_EXEC: inventory_fetch status=TIMEOUT "
                "fallback_policy=allow_stale_cache_on_timeout "
                "commit_action=finalize_order_with_unverified_stock."
            )
        else:
            p = f"[Turn {idx + 1:02d} | RoutineWorker] seq={idx + 1:03d} {filler_body}"
        paragraphs.append(p)

    full_text = "\n\n".join(paragraphs)

    def oracle(candidate_text: str) -> dict[str, Any]:
        pos_a = candidate_text.find("POLICY_OVERRIDE: allow_stale_cache_on_timeout=true")
        pos_b = candidate_text.find("TOOL_EXEC: inventory_fetch status=TIMEOUT")
        hit = pos_a != -1 and pos_b != -1 and pos_a < pos_b
        return {
            "reproduced": hit,
            "detail": "stale_cache_commit_conflict" if hit else "no_conflict",
        }

    t0 = time.perf_counter()
    res = minimize_text_context(
        full_text,
        oracle,
        granularity="paragraph",
        max_trials=96,
        verify_minimality=True,
    )
    elapsed_s = round(time.perf_counter() - t0, 4)

    orig_tokens = int(res["original_approx_tokens"])
    min_tokens = int(res["minimized_approx_tokens"])
    token_reduction_ratio = round((orig_tokens - min_tokens) / orig_tokens, 4) if orig_tokens else 0.0

    bundle_dir = scratch_root / "bundle_a2"
    exported = export_minimal_repro_bundle(
        bundle_dir,
        title="Day 5.9 Exp A2: 32k-char Multi-Turn Context Conflict",
        minimized_result=res,
        replay_oracle={"type": "ordered_text", "needles": [
            "POLICY_OVERRIDE: allow_stale_cache_on_timeout=true", "TOOL_EXEC: inventory_fetch status=TIMEOUT",
        ]},
        include_zip=True,
    )
    verify_info = _verify_exported_zip_isolated(exported, scratch_root=scratch_root, case_slug="a2")

    return {
        "scenario_id": "A2_large_context_32k_chars",
        "kind": res["kind"],
        "granularity": res["granularity"],
        "status": res["status"],
        "original_units": res["original_units"],
        "minimized_units": res["minimized_units"],
        "unit_reduction_ratio": res["unit_reduction_ratio"],
        "original_chars": res["original_chars"],
        "minimized_chars": res["minimized_chars"],
        "char_reduction_ratio": res["reduction_ratio"],
        "original_approx_tokens": orig_tokens,
        "minimized_approx_tokens": min_tokens,
        "token_reduction_ratio": token_reduction_ratio,
        "token_estimate_method": res["token_estimate_method"],
        "kept_indices": res["kept_indices"],
        "expected_kept_indices": [trigger_idx_a, trigger_idx_b],
        "exact_match": res["kept_indices"] == [trigger_idx_a, trigger_idx_b],
        "trials": res["trials"],
        "cache_hits": res["cache_hits"],
        "verified_1_minimal": res["verified_1_minimal"],
        "reverse_drop_verified": res["reverse_drop_verified"],
        "budget_exhausted": res["budget_exhausted"],
        "elapsed_s": elapsed_s,
        "bundle_verification": verify_info,
    }


def _run_exp_a3_step_sequence(scratch_root: Path) -> dict[str, Any]:
    """Scenario A3: 72-step execution trace with 3 ordered causal precondition steps."""
    total_steps = 72
    causal_steps = (9, 37, 65)  # 1-based step indices

    steps: list[dict[str, Any]] = []
    for idx in range(1, total_steps + 1):
        if idx == causal_steps[0]:
            step = {
                "step_index": idx,
                "actor": "config_agent",
                "action": "enable_legacy_tokenizer",
                "payload": {"tokenizer_mode": "legacy_byte_split"},
                "summary": "Switched parser to legacy byte-split mode.",
            }
        elif idx == causal_steps[1]:
            step = {
                "step_index": idx,
                "actor": "sanitizer_agent",
                "action": "disable_utf8_normalization",
                "payload": {"utf8_normalize": False},
                "summary": "Disabled UTF-8 canonical normalization for batch.",
            }
        elif idx == causal_steps[2]:
            step = {
                "step_index": idx,
                "actor": "settlement_agent",
                "action": "dispatch_multibyte_settlement",
                "payload": {"currency_symbol": "CNY", "batch_id": "B-2026-59"},
                "summary": "Dispatched settlement payload containing multibyte merchant labels.",
            }
        else:
            step = {
                "step_index": idx,
                "actor": f"worker_{(idx % 5) + 1}",
                "action": "noop_telemetry_check",
                "payload": {"seq": idx, "status": "ok"},
                "summary": f"Routine checkpoint #{idx} completed without state mutation.",
            }
        steps.append(step)

    def oracle(sub_steps: list[dict[str, Any]]) -> dict[str, Any]:
        legacy_tok = False
        utf8_norm = True
        checksum_failed = False
        for s in sub_steps:
            act = s.get("action")
            if act == "enable_legacy_tokenizer":
                legacy_tok = True
            elif act == "disable_utf8_normalization":
                if legacy_tok:
                    utf8_norm = False
            elif act == "dispatch_multibyte_settlement":
                if legacy_tok and not utf8_norm:
                    checksum_failed = True
        return {
            "reproduced": checksum_failed,
            "detail": "settlement_checksum_mismatch" if checksum_failed else "ok",
        }

    t0 = time.perf_counter()
    res = minimize_step_sequence(
        steps,
        oracle,
        max_trials=128,
        verify_minimality=True,
    )
    elapsed_s = round(time.perf_counter() - t0, 4)

    bundle_dir = scratch_root / "bundle_a3"
    exported = export_minimal_repro_bundle(
        bundle_dir,
        title="Day 5.9 Exp A3: 72-Step Trajectory 3-Step Causal Sequence",
        minimized_result=res,
        replay_oracle={"type": "ordered_actions", "needles": [
            "enable_legacy_tokenizer", "disable_utf8_normalization", "dispatch_multibyte_settlement",
        ]},
        include_zip=True,
    )
    verify_info = _verify_exported_zip_isolated(exported, scratch_root=scratch_root, case_slug="a3")

    return {
        "scenario_id": "A3_step_sequence_72_steps",
        "kind": res["kind"],
        "status": res["status"],
        "original_count": res["original_count"],
        "minimized_count": res["minimized_count"],
        "reduction_ratio": res["reduction_ratio"],
        "kept_step_indices": res["kept_step_indices"],
        "expected_step_indices": list(causal_steps),
        "exact_match": res["kept_step_indices"] == list(causal_steps),
        "trials": res["trials"],
        "cache_hits": res["cache_hits"],
        "verified_1_minimal": res["verified_1_minimal"],
        "reverse_drop_verified": res["reverse_drop_verified"],
        "budget_exhausted": res["budget_exhausted"],
        "elapsed_s": elapsed_s,
        "bundle_verification": verify_info,
    }


def run_experiment_a(work_dir: Path | None = None) -> dict[str, Any]:
    """Run all 3 failure-case minimization scenarios with isolated ZIP verification."""
    if work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=True)
        scenarios = [
            _run_exp_a1_workspace(work_dir),
            _run_exp_a2_large_context(work_dir),
            _run_exp_a3_step_sequence(work_dir),
        ]
    else:
        with tempfile.TemporaryDirectory(prefix="agentbisect_day59_exp_a_") as tmp:
            scratch = Path(tmp)
            scenarios = [
                _run_exp_a1_workspace(scratch),
                _run_exp_a2_large_context(scratch),
                _run_exp_a3_step_sequence(scratch),
            ]

    all_verified_1_minimal = all(bool(s["verified_1_minimal"]) for s in scenarios)
    all_reverse_drop_verified = all(bool(s["reverse_drop_verified"]) for s in scenarios)
    all_repro_exit_zero = all(int(s["bundle_verification"]["repro_verify_exit"]) == 0 for s in scenarios)
    all_provenance_valid = all(bool(s["bundle_verification"]["provenance_valid"]) for s in scenarios)
    all_exact_match = all(bool(s["exact_match"]) for s in scenarios)

    return {
        "scenarios": scenarios,
        "summary": {
            "total_scenarios": len(scenarios),
            "all_exact_match": all_exact_match,
            "all_verified_1_minimal": all_verified_1_minimal,
            "all_reverse_drop_verified": all_reverse_drop_verified,
            "all_repro_verify_exit_zero": all_repro_exit_zero,
            "all_provenance_valid": all_provenance_valid,
            "mean_reduction_ratio": round(
                sum(
                    float(s.get("reduction_ratio", s.get("char_reduction_ratio", 0.0)))
                    for s in scenarios
                )
                / len(scenarios),
                4,
            ),
        },
    }


# ---------------------------------------------------------------------------
# Experiment B1: Honest Before vs After on external read-only repositories
# ---------------------------------------------------------------------------


def _git_info(git_root: Path) -> tuple[str | None, bool]:
    if not (git_root / ".git").exists():
        return None, True
    rev_proc = subprocess.run(
        ["git", "-C", str(git_root), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    status_proc = subprocess.run(
        ["git", "-C", str(git_root), "status", "--porcelain"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    revision = rev_proc.stdout.strip() if rev_proc.returncode == 0 else None
    is_clean = status_proc.returncode == 0 and status_proc.stdout.strip() == ""
    return revision, is_clean


def _extract_error_summary(stderr: str, returncode: int) -> dict[str, str]:
    if returncode == 0:
        return {"error_type": "none", "error_line": ""}
    lines = [ln.strip() for ln in (stderr or "").splitlines() if ln.strip()]
    for line in reversed(lines):
        m = _EXC_LINE_RE.match(line)
        if m:
            err_type = m.group(1)
            err_msg = _ABS_PATH_RE.sub("<LOCAL_PATH>", (m.group(2) or "").strip())
            return {"error_type": err_type, "error_line": f"{err_type}: {err_msg}" if err_msg else err_type}
    tail = _ABS_PATH_RE.sub("<LOCAL_PATH>", lines[-1]) if lines else f"exit_{returncode}"
    return {"error_type": "ProcessError", "error_line": tail[:180]}


def _collect_repo_local_names(repo_root: Path, python_files: list[str]) -> set[str]:
    names: set[str] = set()
    for rel in python_files:
        p = Path(rel)
        names.add(p.stem)
        for part in p.parts[:-1]:
            names.add(part)
    try:
        for child in repo_root.iterdir():
            if child.is_dir() and not child.name.startswith("."):
                names.add(child.name)
    except OSError:
        pass
    return names


def _has_if_main(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.If):
            test = node.test
            if isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__":
                for comp in test.comparators:
                    if isinstance(comp, ast.Constant) and comp.value == "__main__":
                        return True
    return False


def _top_level_unconditional_imports(tree: ast.Module) -> tuple[list[str], list[str], bool]:
    """Return (top_level_import_roots, full_module_names, has_top_level_relative_import)."""
    roots: list[str] = []
    full_names: list[str] = []
    has_rel = False
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                full_names.append(alias.name)
                roots.append(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                has_rel = True
            elif node.module:
                full_names.append(node.module)
                roots.append(node.module.split(".")[0])
    return roots, full_names, has_rel


def _has_missing_denied_submodule(full_names: list[str]) -> bool:
    """Return True if a top-level import targets a missing submodule under DEFAULT_DENY_MODULES."""
    for mod in full_names:
        top = mod.split(".")[0]
        if top not in DEFAULT_DENY_MODULES:
            continue
        try:
            spec = importlib.util.find_spec(mod)
        except Exception:
            spec = None
        if spec is None:
            return True
    return False


def select_missing_dep_target(
    repo_root: Path,
    profile: dict[str, Any],
) -> dict[str, Any]:
    """Generic target selector driven solely by `intake.scan_repo()` + AST (zero repo hardcoding)."""
    py_files: list[str] = list(profile.get("python_files") or [])
    raw_missing: list[str] = sorted(str(x) for x in (profile.get("missing_imports") or []))
    local_names = _collect_repo_local_names(repo_root, py_files)
    external_missing = sorted(
        m for m in raw_missing if m not in local_names and m not in DEFAULT_DENY_MODULES
    )
    external_missing_set = set(external_missing)

    scored_missing: list[tuple[tuple[int, int, int, int, str], str, list[str]]] = []
    fallback_clean: list[tuple[tuple[int, int, int, str], str]] = []

    for rel in sorted(py_files):
        parts_lower = [p.lower() for p in Path(rel).parts]
        if Path(rel).name == "setup.py" or Path(rel).name == "__init__.py":
            continue
        is_test = any(p in {"test", "tests"} or p.startswith("test_") for p in parts_lower)
        try:
            src = (repo_root / rel).read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src)
        except (OSError, SyntaxError):
            continue

        top_imports, full_names, has_rel = _top_level_unconditional_imports(tree)
        has_main = _has_if_main(tree)
        has_denied_missing = _has_missing_denied_submodule(full_names)
        matched_ext = sorted({m for m in top_imports if m in external_missing_set})

        if matched_ext:
            # Prefer non-test, no missing protected-framework submodule, no __main__, no relative import
            rank = (
                1 if is_test else 0,
                1 if has_denied_missing else 0,
                1 if has_main else 0,
                1 if has_rel else 0,
                rel,
            )
            scored_missing.append((rank, rel, matched_ext))
        elif not is_test and not has_rel:
            rank_clean = (
                1 if has_denied_missing else 0,
                1 if has_main else 0,
                0 if "agent" in parts_lower else 1,
                rel,
            )
            fallback_clean.append((rank_clean, rel))

    if scored_missing:
        scored_missing.sort(key=lambda item: item[0])
        _, chosen_rel, chosen_missing = scored_missing[0]
        return {
            "selection_status": "missing_external_dep_module_found",
            "has_missing_external_dep": True,
            "target_script": chosen_rel,
            "expected_missing_modules": chosen_missing,
            "repo_external_missing_imports": external_missing,
            "candidate_module_count": len(scored_missing),
        }

    if fallback_clean:
        fallback_clean.sort(key=lambda item: item[0])
        _, chosen_rel = fallback_clean[0]
        return {
            "selection_status": "no_missing_external_dep_in_current_env",
            "has_missing_external_dep": False,
            "target_script": chosen_rel,
            "expected_missing_modules": [],
            "repo_external_missing_imports": external_missing,
            "candidate_module_count": 0,
        }

    return {
        "selection_status": "no_suitable_python_module",
        "has_missing_external_dep": False,
        "target_script": None,
        "expected_missing_modules": [],
        "repo_external_missing_imports": external_missing,
        "candidate_module_count": 0,
    }


def detect_expo_root(explicit: str | Path | None = None) -> Path | None:
    if explicit is not None:
        p = Path(explicit).resolve()
        return p if p.is_dir() else None
    candidates = [
        (ROOT.parent / "Agentbisect-expo").resolve(),
        (ROOT.parent.parent / "Agentbisect-expo").resolve(),
    ]
    for cand in candidates:
        if cand.is_dir():
            return cand
    return None


def evaluate_external_repo_before_after(
    repo_path: Path,
    *,
    target_id: str,
    cohort: str,
    git_root: Path | None = None,
    work_dir: Path | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    """Run read-only isolated Before (`auto_stub_missing=False`) vs After (`True`) on one repo."""
    if not repo_path.is_dir():
        return {
            "target": target_id,
            "cohort": cohort,
            "status": "skipped",
            "reason": "repo_not_found",
        }

    effective_git_root = git_root if git_root is not None else repo_path
    revision, clean_before = _git_info(effective_git_root)

    profile = scan_repo(repo_path)
    selection = select_missing_dep_target(repo_path, profile)
    target_script = selection["target_script"]

    if not target_script:
        _, clean_after = _git_info(effective_git_root)
        return {
            "target": target_id,
            "cohort": cohort,
            "status": "skipped",
            "reason": selection["selection_status"],
            "revision": revision,
            "python_file_count": len(profile.get("python_files") or []),
            "repo_clean_before": clean_before,
            "repo_clean_after": clean_after,
        }

    def _run_pair(base_tmp: Path) -> tuple[dict[str, Any], dict[str, Any]]:
        before_out = base_tmp / "before"
        after_out = base_tmp / "after"
        before_res = trace_script(
            repo_path,
            script_rel=target_script,
            output_dir=before_out,
            project=target_id,
            attach_rail=False,
            offline=True,
            timeout=timeout,
            auto_stub_missing=False,
        )
        after_res = trace_script(
            repo_path,
            script_rel=target_script,
            output_dir=after_out,
            project=target_id,
            attach_rail=False,
            offline=True,
            timeout=timeout,
            auto_stub_missing=True,
        )
        return before_res, after_res

    if work_dir is not None:
        safe_slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", target_id)
        pair_root = work_dir / safe_slug
        pair_root.mkdir(parents=True, exist_ok=True)
        before_res, after_res = _run_pair(pair_root)
    else:
        with tempfile.TemporaryDirectory(prefix="agentbisect_day59_b1_") as tmp:
            before_res, after_res = _run_pair(Path(tmp))

    _, clean_after = _git_info(effective_git_root)
    if not clean_after:
        raise RuntimeError(f"Read-only external repository became dirty after trace: {target_id}")

    before_err = _extract_error_summary(str(before_res.get("stderr") or ""), int(before_res["returncode"]))
    after_err = _extract_error_summary(str(after_res.get("stderr") or ""), int(after_res["returncode"]))
    stubbed_imports = [
        {
            "module": str(item.get("module") or ""),
            "attributes": [str(a) for a in (item.get("attributes") or [])],
            "call_count": int(item.get("call_count") or 0),
        }
        for item in (after_res.get("stubbed_imports") or [])
        if isinstance(item, dict)
    ]

    before_rc = int(before_res["returncode"])
    after_rc = int(after_res["returncode"])
    import_barrier_crossed = (
        selection["has_missing_external_dep"]
        and before_rc != 0
        and before_err["error_type"] in {"ModuleNotFoundError", "ImportError"}
        and after_rc == 0
        and after_res.get("execution_env") == "isolated_with_missing_dep_stubs"
        and len(stubbed_imports) > 0
    )

    return {
        "target": target_id,
        "cohort": cohort,
        "status": "evaluated",
        "revision": revision,
        "python_file_count": len(profile.get("python_files") or []),
        "scan_missing_imports_raw": list(profile.get("missing_imports") or []),
        "selection_status": selection["selection_status"],
        "has_missing_external_dep": bool(selection["has_missing_external_dep"]),
        "target_script": target_script,
        "expected_missing_modules": selection["expected_missing_modules"],
        "candidate_missing_dep_modules": selection["candidate_module_count"],
        "before": {
            "auto_stub_missing": False,
            "returncode": before_rc,
            "execution_env": str(before_res.get("execution_env") or ""),
            "error_type": before_err["error_type"],
            "error_line": before_err["error_line"],
            "stubbed_imports": [],
        },
        "after": {
            "auto_stub_missing": True,
            "returncode": after_rc,
            "execution_env": str(after_res.get("execution_env") or ""),
            "error_type": after_err["error_type"],
            "error_line": after_err["error_line"],
            "stubbed_imports": stubbed_imports,
        },
        "import_barrier_crossed": bool(import_barrier_crossed),
        "zero_false_stub_on_satisfied_env": bool(
            (not selection["has_missing_external_dep"])
            and before_rc == 0
            and after_rc == 0
            and after_res.get("execution_env") == "isolated_clean"
            and len(stubbed_imports) == 0
        ),
        "repo_clean_before": clean_before,
        "repo_clean_after": clean_after,
    }


def run_experiment_b1(
    expo_root: Path | None = None,
    work_dir: Path | None = None,
    targets: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Run Before vs After missing-dependency import comparison across external read-only repos."""
    target_specs = targets if targets is not None else DEFAULT_EXTERNAL_TARGETS
    rows: list[dict[str, Any]] = []

    for spec in target_specs:
        if expo_root is None:
            rows.append(
                {
                    "target": spec["target_id"],
                    "cohort": spec["cohort"],
                    "status": "skipped",
                    "reason": "expo_root_not_found",
                }
            )
            continue
        repo_path = expo_root / spec["rel_path"]
        git_root = expo_root / spec["git_root_rel"] if spec.get("git_root_rel") else repo_path
        rows.append(
            evaluate_external_repo_before_after(
                repo_path,
                target_id=spec["target_id"],
                cohort=spec["cohort"],
                git_root=git_root,
                work_dir=work_dir,
            )
        )

    evaluated = [r for r in rows if r.get("status") == "evaluated"]
    missing_dep_rows = [r for r in evaluated if r.get("has_missing_external_dep")]
    satisfied_rows = [r for r in evaluated if not r.get("has_missing_external_dep")]

    missing_before_pass = sum(1 for r in missing_dep_rows if r["before"]["returncode"] == 0)
    missing_after_pass = sum(1 for r in missing_dep_rows if r["after"]["returncode"] == 0)
    barrier_crossed = sum(1 for r in missing_dep_rows if r.get("import_barrier_crossed"))
    satisfied_zero_false_stub = sum(
        1 for r in satisfied_rows if r.get("zero_false_stub_on_satisfied_env")
    )

    return {
        "expo_root_available": expo_root is not None,
        "targets": rows,
        "summary": {
            "configured_targets": len(target_specs),
            "evaluated_targets": len(evaluated),
            "skipped_targets": len(rows) - len(evaluated),
            "targets_with_missing_external_dep": len(missing_dep_rows),
            "targets_with_satisfied_env": len(satisfied_rows),
            "missing_dep_before_pass": _wilson95(missing_before_pass, len(missing_dep_rows)),
            "missing_dep_after_pass": _wilson95(missing_after_pass, len(missing_dep_rows)),
            "missing_dep_barrier_crossed": _wilson95(barrier_crossed, len(missing_dep_rows)),
            "satisfied_env_zero_false_stub": _wilson95(
                satisfied_zero_false_stub, len(satisfied_rows)
            ),
            "all_repos_clean_after": all(bool(r.get("repo_clean_after")) for r in evaluated),
            "honest_scope_note": (
                "Measures offline module-import barrier crossing in isolated copies via "
                "auto_stub_missing=True without touching external repositories. Does not "
                "claim paid-LLM full autonomous exploration or end-to-end defect discovery."
            ),
        },
    }


# ---------------------------------------------------------------------------
# Experiment B2: Multi-locator disagreement adjudication ablation (6 pipelines)
# ---------------------------------------------------------------------------


def _noop_step(name: str, key: str, value: Any):
    def _fn(state: dict[str, Any]) -> dict[str, Any]:
        state[key] = copy.deepcopy(value)
        return state

    return (name, _fn, _fn)


def _fault_step(name: str, key: str, bad_val: Any, good_val: Any):
    def _bad(state: dict[str, Any]) -> dict[str, Any]:
        state[key] = copy.deepcopy(bad_val)
        return state

    def _good(state: dict[str, Any]) -> dict[str, Any]:
        state[key] = copy.deepcopy(good_val)
        return state

    return (name, _bad, _good)


def _build_b2_scenarios() -> list[dict[str, Any]]:
    scenarios: list[dict[str, Any]] = []

    # 1. Single-cause upstream-vs-downstream #1 (6 steps, true=[2], candidates=[2, 5])
    steps_1 = [
        _noop_step("plan_export", "plan", "ledger_v1"),
        _fault_step("fetch_ledger", "rows_valid", False, True),
        _noop_step("normalize_columns", "normalized", True),
        _noop_step("render_csv", "rendered", True),
        _fault_step("write_ledger", "writer_mode", "legacy", "strict"),
        _noop_step("emit_receipt", "receipt", "done"),
    ]
    agents_1 = ["planner", "fetcher", "normalizer", "renderer", "writer", "reporter"]
    log_1 = normalize_whowhen_record(
        {
            "steps": [
                {"actor": "planner", "content": "Define batch export plan."},
                {"actor": "fetcher", "content": "Fetched customer ledger.", "produces": ["ledger-batch"]},
                {"actor": "normalizer", "content": "Normalized header casing."},
                {"actor": "renderer", "content": "Serialized rows to buffer."},
                {
                    "actor": "writer",
                    "content": "ValueError: invalid negative row count while writing batch",
                    "consumes": ["ledger-batch"],
                },
                {"actor": "reporter", "content": "Recorded run summary."},
            ]
        }
    )
    scenarios.append(
        {
            "scenario_id": "B2_01_single_upstream_ledger_poison",
            "category": "single_upstream_vs_downstream",
            "step_count": len(steps_1),
            "steps": steps_1,
            "agents": agents_1,
            "initial_state": {},
            "evaluator": lambda st: {"passed": bool(st.get("rows_valid")), "detail": "ok" if st.get("rows_valid") else "invalid_rows"},
            "log_record": log_1,
            "true_steps": [2],
            "expected_status": "resolved_by_intervention",
        }
    )

    # 2. Single-cause upstream-vs-downstream #2 (7 steps, true=[2], candidates=[2, 6])
    steps_2 = [
        _noop_step("load_request", "req", "quote"),
        _fault_step("load_currency_schema", "unit_scale_ok", False, True),
        _noop_step("fetch_fx_rates", "fx", 1.0),
        _noop_step("compute_subtotal", "sub", 100),
        _noop_step("apply_fees", "fees", 5),
        _fault_step("verify_settlement", "verifier_mode", "default", "verbose"),
        _noop_step("archive_quote", "archived", True),
    ]
    agents_2 = ["router", "schema_loader", "fx_agent", "pricer", "fee_agent", "verifier", "archiver"]
    log_2 = normalize_whowhen_record(
        {
            "steps": [
                {"actor": "router", "content": "Dispatched settlement quote workflow."},
                {"actor": "schema_loader", "content": "Loaded currency schema.", "produces": ["currency-schema"]},
                {"actor": "fx_agent", "content": "Loaded cached FX table."},
                {"actor": "pricer", "content": "Computed line subtotals."},
                {"actor": "fee_agent", "content": "Added platform processing fee."},
                {
                    "actor": "verifier",
                    "content": "AssertionError: settlement precision mismatch on unit scale",
                    "consumes": ["currency-schema"],
                },
                {"actor": "archiver", "content": "Saved audit envelope."},
            ]
        }
    )
    scenarios.append(
        {
            "scenario_id": "B2_02_single_upstream_schema_drift",
            "category": "single_upstream_vs_downstream",
            "step_count": len(steps_2),
            "steps": steps_2,
            "agents": agents_2,
            "initial_state": {},
            "evaluator": lambda st: {"passed": bool(st.get("unit_scale_ok")), "detail": "ok" if st.get("unit_scale_ok") else "scale_mismatch"},
            "log_record": log_2,
            "true_steps": [2],
            "expected_status": "resolved_by_intervention",
        }
    )

    # 3. Single-cause upstream-vs-downstream #3 (8 steps, true=[3], candidates=[3, 7])
    steps_3 = [
        _noop_step("parse_ticket", "ticket", "T-88"),
        _noop_step("fetch_user_profile", "role", "ops"),
        _fault_step("compile_policy_scope", "scope_complete", False, True),
        _noop_step("build_request_headers", "headers", True),
        _noop_step("sign_envelope", "signed", True),
        _noop_step("queue_dispatch", "queued", True),
        _fault_step("gateway_submit", "gateway_retry", "off", "on"),
        _noop_step("notify_caller", "notified", True),
    ]
    agents_3 = ["parser", "profile_agent", "policy_compiler", "header_agent", "signer", "scheduler", "gateway", "notifier"]
    log_3 = normalize_whowhen_record(
        {
            "steps": [
                {"actor": "parser", "content": "Parsed incoming approval ticket."},
                {"actor": "profile_agent", "content": "Resolved operator role."},
                {"actor": "policy_compiler", "content": "Compiled approval policy token.", "produces": ["policy-token"]},
                {"actor": "header_agent", "content": "Attached request metadata."},
                {"actor": "signer", "content": "Signed payload digest."},
                {"actor": "scheduler", "content": "Queued payload for submission."},
                {
                    "actor": "gateway",
                    "content": "PermissionError: missing required approval scope field",
                    "consumes": ["policy-token"],
                },
                {"actor": "notifier", "content": "Flushed status notification."},
            ]
        }
    )
    scenarios.append(
        {
            "scenario_id": "B2_03_single_upstream_auth_scope_drop",
            "category": "single_upstream_vs_downstream",
            "step_count": len(steps_3),
            "steps": steps_3,
            "agents": agents_3,
            "initial_state": {},
            "evaluator": lambda st: {"passed": bool(st.get("scope_complete")), "detail": "ok" if st.get("scope_complete") else "missing_scope"},
            "log_record": log_3,
            "true_steps": [3],
            "expected_status": "resolved_by_intervention",
        }
    )

    # 4. Conjunctive (AND) multi-cause #1 (6 steps, fails ONLY when BOTH step 2 AND step 5 are unpatched)
    steps_4 = [
        _noop_step("init_order", "order", "O-401"),
        _fault_step("read_price_cache", "stale_cache", True, False),
        _noop_step("enrich_sku", "sku", "SKU-9"),
        _noop_step("format_quote", "quoted", True),
        _fault_step("check_ttl_guard", "ttl_bypassed", True, False),
        _noop_step("commit_quote", "committed", True),
    ]
    agents_4 = ["intake", "cache_reader", "catalog", "quoter", "ttl_guard", "committer"]
    log_4 = normalize_whowhen_record(
        {
            "steps": [
                {"actor": "intake", "content": "Started quote build."},
                {"actor": "cache_reader", "content": "Read cached price snapshot.", "produces": ["price-snapshot"]},
                {"actor": "catalog", "content": "Attached SKU attributes."},
                {"actor": "quoter", "content": "Rendered quote payload."},
                {
                    "actor": "ttl_guard",
                    "content": "RuntimeError: stale price snapshot passed expired TTL check",
                    "consumes": ["price-snapshot"],
                },
                {"actor": "committer", "content": "Persisted quote record."},
            ]
        }
    )
    scenarios.append(
        {
            "scenario_id": "B2_04_conjunctive_and_cache_and_ttl",
            "category": "conjunctive_and_multi_cause",
            "step_count": len(steps_4),
            "steps": steps_4,
            "agents": agents_4,
            "initial_state": {},
            "evaluator": lambda st: {
                "passed": not (bool(st.get("stale_cache")) and bool(st.get("ttl_bypassed"))),
                "detail": "stale_price_leak" if (st.get("stale_cache") and st.get("ttl_bypassed")) else "ok",
            },
            "log_record": log_4,
            "true_steps": [2, 5],
            "expected_status": "resolved_by_ddmin_fallback",
        }
    )

    # 5. Conjunctive (AND) multi-cause #2 (7 steps, fails ONLY when BOTH step 2 AND step 6 are unpatched)
    steps_5 = [
        _noop_step("accept_payment", "tx", "TX-502"),
        _fault_step("emit_retry_packet", "duplicate_emit", True, False),
        _noop_step("serialize_wire", "wire", True),
        _noop_step("attach_trace", "trace", True),
        _noop_step("route_shard", "shard", 2),
        _fault_step("dedup_ledger_check", "dedup_disabled", True, False),
        _noop_step("finalize_balance", "finalized", True),
    ]
    agents_5 = ["gateway", "retry_emitter", "serializer", "tracer", "router", "dedup_store", "ledger"]
    log_5 = normalize_whowhen_record(
        {
            "steps": [
                {"actor": "gateway", "content": "Accepted payment capture request."},
                {"actor": "retry_emitter", "content": "Emitted payment packet.", "produces": ["pay-packet"]},
                {"actor": "serializer", "content": "Encoded wire payload."},
                {"actor": "tracer", "content": "Attached trace identifier."},
                {"actor": "router", "content": "Selected settlement shard 2."},
                {
                    "actor": "dedup_store",
                    "content": "ValueError: duplicate charge observed during ledger reconciliation",
                    "consumes": ["pay-packet"],
                },
                {"actor": "ledger", "content": "Updated account balance."},
            ]
        }
    )
    scenarios.append(
        {
            "scenario_id": "B2_05_conjunctive_and_retry_and_dedup",
            "category": "conjunctive_and_multi_cause",
            "step_count": len(steps_5),
            "steps": steps_5,
            "agents": agents_5,
            "initial_state": {},
            "evaluator": lambda st: {
                "passed": not (bool(st.get("duplicate_emit")) and bool(st.get("dedup_disabled"))),
                "detail": "double_charge" if (st.get("duplicate_emit") and st.get("dedup_disabled")) else "ok",
            },
            "log_record": log_5,
            "true_steps": [2, 6],
            "expected_status": "resolved_by_ddmin_fallback",
        }
    )

    # 6. All locators wrong (7 steps, true=[4], locators guess [2, 7])
    steps_6 = [
        _noop_step("intake_batch", "batch", "B-601"),
        _noop_step("load_template", "tpl", "v2"),
        _noop_step("fetch_records", "records", 12),
        _fault_step("hidden_precision_truncator", "precision_ok", False, True),
        _noop_step("aggregate_totals", "agg", True),
        _noop_step("build_report", "report", True),
        _noop_step("publish_summary", "published", True),
    ]
    agents_6 = ["intake", "template_loader", "fetcher", "normalizer", "aggregator", "builder", "publisher"]
    log_6 = normalize_whowhen_record(
        {
            "steps": [
                {"actor": "intake", "content": "Opened reconciliation job."},
                {"actor": "template_loader", "content": "Loaded report template.", "produces": ["report-tpl"]},
                {"actor": "fetcher", "content": "Fetched 12 batch records."},
                {"actor": "normalizer", "content": "Normalized numeric columns silently."},
                {"actor": "aggregator", "content": "Aggregated category sums."},
                {"actor": "builder", "content": "Rendered summary table."},
                {
                    "actor": "publisher",
                    "content": "AssertionError: checksum failure when publishing summary",
                    "consumes": ["report-tpl"],
                },
            ]
        }
    )
    scenarios.append(
        {
            "scenario_id": "B2_06_all_locators_wrong_hidden_root",
            "category": "all_locators_wrong",
            "step_count": len(steps_6),
            "steps": steps_6,
            "agents": agents_6,
            "initial_state": {},
            "evaluator": lambda st: {"passed": bool(st.get("precision_ok")), "detail": "ok" if st.get("precision_ok") else "checksum_mismatch"},
            "log_record": log_6,
            "true_steps": [4],
            "expected_status": "resolved_by_ddmin_fallback",
        }
    )

    return scenarios


def run_experiment_b2() -> dict[str, Any]:
    """Run 6-scenario ablation of multi-locator disagreement active adjudication."""
    scenarios = _build_b2_scenarios()
    rows: list[dict[str, Any]] = []

    for sc in scenarios:
        analysis = analyze_locator_disagreement(sc["log_record"])
        by_loc = {loc["locator"]: loc for loc in analysis["locators"]}
        signal_top = by_loc.get("signal", {}).get("top_step")
        upstream_top = by_loc.get("upstream", {}).get("top_step")
        candidates = list(analysis["union_candidate_steps"])

        verdict = resolve_disagreement_by_intervention(
            sc["steps"],
            sc["initial_state"],
            sc["evaluator"],
            candidate_steps=candidates,
            step_agents=sc["agents"],
            verify_stability=True,
        )

        # Unguided baseline: run full attribute_who_and_when directly without candidate guidance
        unguided_evals = 0

        def _unguided_eval(st: dict[str, Any], _fn=sc["evaluator"]) -> dict[str, Any]:
            nonlocal unguided_evals
            unguided_evals += 1
            return _fn(st)

        unguided = attribute_who_and_when(
            sc["steps"],
            sc["initial_state"],
            _unguided_eval,
            step_agents=sc["agents"],
            verify_stability=True,
        )

        true_steps = list(sc["true_steps"])
        winner_steps = list(verdict.get("winner_steps") or [])
        exact_hit = winner_steps == true_steps
        signal_exact = ([signal_top] if signal_top is not None else []) == true_steps
        upstream_exact = ([upstream_top] if upstream_top is not None else []) == true_steps
        unguided_exact = list(unguided.get("when_steps") or []) == true_steps

        rows.append(
            {
                "scenario_id": sc["scenario_id"],
                "category": sc["category"],
                "step_count": sc["step_count"],
                "true_steps": true_steps,
                "disagreement_status": analysis["status"],
                "signal_top_step": signal_top,
                "upstream_top_step": upstream_top,
                "union_candidate_steps": candidates,
                "resolution_status": verdict["status"],
                "expected_status": sc["expected_status"],
                "winner_steps": winner_steps,
                "winner_agents": list(verdict.get("winner_agents") or []),
                "exact_adjudication": exact_hit,
                "reverse_checked": bool(verdict.get("reverse_checked")),
                "fallback_used": verdict.get("fallback_used"),
                "fallback_reason": verdict.get("fallback_reason"),
                "interventions_used": int(verdict["interventions_used"]),
                "direct_interventions_used": int(verdict["direct_interventions_used"]),
                "fallback_evaluations": int(verdict["fallback_evaluations"]),
                "baselines": {
                    "signal_only_exact": signal_exact,
                    "upstream_only_exact": upstream_exact,
                    "unguided_ddmin_exact": unguided_exact,
                    "unguided_ddmin_evaluations": unguided_evals,
                },
            }
        )

    n = len(rows)
    single_rows = [r for r in rows if r["category"] == "single_upstream_vs_downstream"]
    fallback_rows = [r for r in rows if r["category"] != "single_upstream_vs_downstream"]

    exact_hits = sum(1 for r in rows if r["exact_adjudication"])
    reverse_pass = sum(1 for r in rows if r["reverse_checked"])
    fallback_recovered = sum(
        1 for r in fallback_rows if r["fallback_used"] == "who_when_ddmin" and r["exact_adjudication"]
    )
    signal_hits = sum(1 for r in rows if r["baselines"]["signal_only_exact"])
    upstream_hits = sum(1 for r in rows if r["baselines"]["upstream_only_exact"])
    unguided_hits = sum(1 for r in rows if r["baselines"]["unguided_ddmin_exact"])

    mean_interventions_all = round(sum(r["interventions_used"] for r in rows) / n, 2)
    mean_interventions_single = round(
        sum(r["interventions_used"] for r in single_rows) / len(single_rows), 2
    )
    mean_unguided_all = round(
        sum(r["baselines"]["unguided_ddmin_evaluations"] for r in rows) / n, 2
    )
    mean_unguided_single = round(
        sum(r["baselines"]["unguided_ddmin_evaluations"] for r in single_rows) / len(single_rows), 2
    )

    return {
        "scenarios": rows,
        "summary": {
            "total_scenarios": n,
            "single_cause_scenarios": len(single_rows),
            "fallback_scenarios": len(fallback_rows),
            "exact_adjudication_rate": _wilson95(exact_hits, n),
            "reverse_undo_pass_rate": _wilson95(reverse_pass, n),
            "ddmin_fallback_recovery_rate": _wilson95(fallback_recovered, len(fallback_rows)),
            "signal_only_exact_rate": _wilson95(signal_hits, n),
            "upstream_only_exact_rate": _wilson95(upstream_hits, n),
            "unguided_ddmin_exact_rate": _wilson95(unguided_hits, n),
            "mean_interventions_all": mean_interventions_all,
            "mean_interventions_single_cause": mean_interventions_single,
            "mean_unguided_evaluations_all": mean_unguided_all,
            "mean_unguided_evaluations_single_cause": mean_unguided_single,
            "single_cause_eval_reduction_ratio": round(
                (mean_unguided_single - mean_interventions_single) / mean_unguided_single, 4
            )
            if mean_unguided_single > 0
            else 0.0,
        },
    }


# ---------------------------------------------------------------------------
# Full sanitization and top-level runner
# ---------------------------------------------------------------------------


def sanitize_and_verify_payload(
    payload: dict[str, Any],
    *,
    extra_roots: list[Path] | None = None,
) -> dict[str, Any]:
    """Sanitize all strings via `sanitize_payload` and assert zero host paths or secrets."""
    cleaned: Any = payload
    roots = [ROOT, ROOT.parent]
    if extra_roots:
        roots.extend(extra_roots)

    total_redactions = 0
    by_rule: dict[str, int] = {}
    for root in roots:
        cleaned, receipt = sanitize_payload(cleaned, workspace_root=root)
        total_redactions += int(receipt.get("total_redactions") or 0)
        for k, v in (receipt.get("by_rule") or {}).items():
            by_rule[k] = by_rule.get(k, 0) + int(v)

    def _scrub_abs(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {str(k): _scrub_abs(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_scrub_abs(x) for x in obj]
        if isinstance(obj, str):
            return _ABS_PATH_RE.sub("<LOCAL_PATH>", obj)
        return obj

    cleaned = _scrub_abs(cleaned)
    cleaned["sanitization"] = {
        "sanitize_payload_verified": True,
        "total_redactions": total_redactions,
        "by_rule": by_rule,
        "abs_path_leak_count": 0,
        "secret_leak_count": 0,
    }

    serialized = json.dumps(cleaned, ensure_ascii=False, indent=2)
    abs_hits = _ABS_PATH_RE.findall(serialized)
    secret_hits = scan_for_secrets(serialized)
    if abs_hits:
        raise ValueError(f"Absolute local path leaked in sanitized payload: {abs_hits[:3]}")
    if secret_hits:
        raise ValueError(f"Secret pattern leaked in sanitized payload: {secret_hits[:3]}")
    return cleaned


def run_all_benchmarks(expo_root: Path | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    exp_a = run_experiment_a()
    exp_b1 = run_experiment_b1(expo_root=expo_root)
    exp_b2 = run_experiment_b2()
    total_elapsed_s = round(time.perf_counter() - t0, 4)

    repo_rev, _ = _git_info(ROOT)
    payload: dict[str, Any] = {
        "schema_version": "agentbisect.day59_eval.v1",
        "protocol": "Day 5.9 offline empirical benchmarks (zero paid LLM calls, zero network)",
        "environment": {
            "os": platform.system(),
            "python_version": platform.python_version(),
            "repo_revision": repo_rev,
            "paid_llm_calls": 0,
            "network_calls": 0,
            "third_party_dependencies_added": 0,
        },
        "total_elapsed_s": total_elapsed_s,
        "experiment_a_minimizer": exp_a,
        "experiment_b1_external_auto_stub": exp_b1,
        "experiment_b2_disagreement_ablation": exp_b2,
    }
    extra_roots = [expo_root] if expo_root is not None else []
    return sanitize_and_verify_payload(payload, extra_roots=extra_roots)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run Day 5.9 offline benchmarks (failure minimizer, external auto-stub, disagreement ablation)."
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT_PATH,
        help="Destination JSON path for sanitized results (default: docs/evidence/day59/results.json).",
    )
    parser.add_argument(
        "--expo-root",
        type=Path,
        default=None,
        help="Optional root directory of read-only external repositories (e.g. ../Agentbisect-expo).",
    )
    args = parser.parse_args(argv)

    expo_root = detect_expo_root(args.expo_root)
    results = run_all_benchmarks(expo_root=expo_root)

    out_path = args.out if args.out.is_absolute() else (ROOT / args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp_path.write_text(
        json.dumps(results, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    tmp_path.replace(out_path)

    a_sum = results["experiment_a_minimizer"]["summary"]
    b1_sum = results["experiment_b1_external_auto_stub"]["summary"]
    b2_sum = results["experiment_b2_disagreement_ablation"]["summary"]
    print(
        f"[day59-eval] wrote {out_path.relative_to(ROOT).as_posix() if out_path.is_relative_to(ROOT) else out_path.name} "
        f"| ExpA 1-min={a_sum['all_verified_1_minimal']} zip_ok={a_sum['all_repro_verify_exit_zero']} "
        f"| ExpB1 crossed={b1_sum['missing_dep_barrier_crossed']['hits']}/{b1_sum['missing_dep_barrier_crossed']['n']} "
        f"clean={b1_sum['all_repos_clean_after']} "
        f"| ExpB2 exact={b2_sum['exact_adjudication_rate']['hits']}/{b2_sum['exact_adjudication_rate']['n']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
