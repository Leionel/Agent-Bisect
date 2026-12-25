"""AgentBisect local stdio connector. stdout is reserved for the protocol."""
import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field
from . import sandbox as sb
from .artifacts import compare_containers, inspect_container
from .ci_gate import run_ci_gate
from .intake import draft_manifest, scan_repo
from .repro_export import evaluate_assertions, export_repro_test_package
from .runs import RunStore, diff_runs, diff_sqlite, diff_trees, snapshot_sqlite, snapshot_tree
from .trace import _copy_isolated, trace_script

_SNAPSHOT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_TEST_NAME_RE = re.compile(r"^[a-z0-9_]{1,48}$")
_CONTAINER_EXTS = frozenset({".pptx", ".xlsx", ".docx", ".zip"})
_SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build",
})
_SECRET_NAME_RE = re.compile(
    r"(^\.env($|\.))|(\.(pem|key|p12|pfx|crt)$)|(^id_rsa)|(^id_ed25519)|secret|credential",
    re.IGNORECASE,
)
_SQLITE_SUFFIXES = frozenset({".db", ".sqlite", ".sqlite3"})


def _is_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    if hasattr(path, "is_junction"):
        try:
            return bool(path.is_junction())
        except OSError:
            return False
    return False


def _is_secret_name(name: str) -> bool:
    if name.lower() in {".env.example", ".env.sample", ".env.template"}:
        return False
    return bool(_SECRET_NAME_RE.search(name))


def _resolve_allowed(target_str: str, allowed_roots: list[Path], *, expect_dir: bool = True) -> Path:
    if not allowed_roots:
        raise ValueError("No --allow-root configured; refusing filesystem access")
    raw = Path(target_str)
    if ".." in raw.parts:
        raise ValueError("Parent traversal ('..') is not permitted")
    if _is_link(raw):
        raise ValueError("Symlinks and junctions are not permitted")
    if _is_secret_name(raw.name):
        raise ValueError("Secret credential files are excluded")
    resolved = raw.resolve()
    if not any(resolved.is_relative_to(root) for root in allowed_roots):
        raise ValueError("Path is outside allowed roots")
    if expect_dir:
        if not resolved.exists() or not resolved.is_dir():
            raise ValueError(f"Directory does not exist: {target_str}")
    else:
        if not resolved.exists() or not resolved.is_file():
            raise ValueError(f"File does not exist: {target_str}")
    return resolved


def _validate_rel_override(rel: str) -> str:
    p = Path(rel)
    if not rel or p.is_absolute() or ".." in p.parts:
        raise ValueError(f"Invalid relative path: {rel}")
    if any(_is_secret_name(part) for part in p.parts):
        raise ValueError(f"Secret filename not permitted: {rel}")
    return p.as_posix()


def _validate_repo_script(repo: Path, script_rel: str) -> tuple[str, Path]:
    rel_norm = _validate_rel_override(script_rel)
    cand = repo / rel_norm
    if _is_link(cand):
        raise ValueError(f"Symlink script not permitted: {script_rel}")
    resolved = cand.resolve()
    if not resolved.is_relative_to(repo) or not resolved.is_file() or resolved.suffix.lower() != ".py":
        raise ValueError(f"Script must be a .py file inside repository: {script_rel}")
    return resolved.relative_to(repo).as_posix(), resolved


def _apply_file_overrides(ws: Path, overrides: dict[str, str] | None) -> list[str]:
    applied: list[str] = []
    if not overrides:
        return applied
    for rel, content in overrides.items():
        if not isinstance(content, str):
            raise ValueError(f"Override content for {rel} must be a string")
        norm = _validate_rel_override(rel)
        dest = ws / norm
        if _is_link(dest):
            raise ValueError(f"Refusing to overwrite symlink: {rel}")
        resolved = dest.resolve()
        if not resolved.is_relative_to(ws.resolve()):
            raise ValueError(f"Override path escapes workspace: {rel}")
        resolved.parent.mkdir(parents=True, exist_ok=True)
        resolved.write_text(content, encoding="utf-8")
        applied.append(norm)
    return sorted(applied)


def _discover_sqlite_files(ws: Path, explicit: list[str] | None = None) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    if explicit is not None:
        for rel in explicit:
            p_raw = Path(rel)
            if p_raw.is_absolute() or ".." in p_raw.parts:
                raise ValueError(f"Invalid sqlite relative path: {rel}")
            cand = ws / rel
            if _is_link(cand):
                raise ValueError(f"Refusing symlink sqlite file: {rel}")
            resolved = cand.resolve()
            if not resolved.is_relative_to(ws) or not resolved.is_file():
                raise ValueError(f"SQLite file not found inside workspace: {rel}")
            found.append((resolved.relative_to(ws).as_posix(), resolved))
        return found
    for dirpath, dirnames, filenames in os.walk(ws):
        cur = Path(dirpath)
        dirnames[:] = [d for d in sorted(dirnames) if d not in _SKIP_DIRS and not _is_link(cur / d)]
        for fname in sorted(filenames):
            fp = cur / fname
            if _is_link(fp) or fp.suffix.lower() not in _SQLITE_SUFFIXES:
                continue
            found.append((fp.relative_to(ws).as_posix(), fp))
    return found


def server(output, *, allow_roots=None, universal=False, include_demo_tools=False):
    root = output.resolve()
    root.mkdir(parents=True, exist_ok=True)
    snap_dir = root / "snapshots"
    allowed = [Path(p).resolve() for p in (allow_roots or [])]
    use_universal = bool(universal or allowed)
    register_demo = bool(include_demo_tools or not use_universal)
    app = FastMCP("agentbisect", log_level="ERROR")

    if use_universal:
        @app.tool()
        def scan_agent_repo(repo_path: str) -> str:
            """Statically inspect a local Python/openJiuwen repository inside --allow-root without executing code."""
            target = _resolve_allowed(repo_path, allowed, expect_dir=True)
            profile = scan_repo(target)
            return json.dumps({"profile": profile, "draft_yaml": draft_manifest(profile)}, ensure_ascii=False)

        @app.tool()
        def snapshot_workspace(path: str, label: str = "", sqlite_files: list[str] | None = None) -> str:
            """Capture SHA-256 file hashes and read-only SQLite table snapshots inside --allow-root."""
            target = _resolve_allowed(path, allowed, expect_dir=True)
            files = snapshot_tree(target)
            sqlite_snaps: dict[str, dict] = {}
            for rel, db_path in _discover_sqlite_files(target, sqlite_files):
                try:
                    sqlite_snaps[rel] = snapshot_sqlite(db_path)
                except (OSError, ValueError, sqlite3.Error):
                    continue
            snap_id = uuid4().hex
            snap_dir.mkdir(parents=True, exist_ok=True)
            record = {
                "snapshot_id": snap_id,
                "label": label[:120],
                "path": str(target),
                "files": files,
                "sqlite": sqlite_snaps,
            }
            (snap_dir / f"{snap_id}.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            return json.dumps({
                "snapshot_id": snap_id,
                "label": record["label"],
                "path": record["path"],
                "file_count": len(files),
                "sqlite_tables": {rel: sorted((d.get("tables") or {}).keys()) for rel, d in sqlite_snaps.items()},
            }, ensure_ascii=False)

        @app.tool()
        def diff_snapshots(before_id: str, after_id: str) -> str:
            """Compare two previously captured workspace snapshots (files and SQLite rows)."""
            for sid in (before_id, after_id):
                if not _SNAPSHOT_ID_RE.fullmatch(sid):
                    raise ValueError(f"Invalid snapshot_id: {sid}")
            bp = snap_dir / f"{before_id}.json"
            ap = snap_dir / f"{after_id}.json"
            if not bp.is_file() or not ap.is_file():
                raise ValueError("Snapshot not found")
            before = json.loads(bp.read_text(encoding="utf-8"))
            after = json.loads(ap.read_text(encoding="utf-8"))
            bsq = before.get("sqlite") or {}
            asq = after.get("sqlite") or {}
            sqlite_diff = {}
            for rel in sorted(bsq.keys() | asq.keys()):
                sqlite_diff[rel] = diff_sqlite(bsq.get(rel, {}), asq.get(rel, {}))
            return json.dumps({
                "before_id": before_id,
                "after_id": after_id,
                "files": diff_trees(before.get("files") or {}, after.get("files") or {}),
                "sqlite": sqlite_diff,
            }, ensure_ascii=False)

        @app.tool()
        def compare_runs(left_run_id: str, right_run_id: str, store_dir: str = "") -> str:
            """Compare two recorded runs using the same RunStore diff_runs logic as the workbench."""
            for rid in (left_run_id, right_run_id):
                if not _RUN_ID_RE.fullmatch(rid):
                    raise ValueError(f"Invalid run_id: {rid}")
            if store_dir:
                target_store = _resolve_allowed(store_dir, allowed, expect_dir=True)
            else:
                target_store = root / "runs_store"
            return json.dumps(diff_runs(RunStore(target_store), left_run_id, right_run_id), ensure_ascii=False)

        @app.tool()
        def inspect_container_artifact(
            file_path: str,
            other_path: str = "",
            forbidden_patterns: list[str] | None = None,
        ) -> str:
            """Inspect a nested .pptx/.xlsx/.docx/.zip artifact inside --allow-root, optionally diffing two versions."""
            target = _resolve_allowed(file_path, allowed, expect_dir=False)
            if target.suffix.lower() not in _CONTAINER_EXTS:
                raise ValueError(f"Unsupported container type: {target.suffix}")
            result = inspect_container(target, forbidden_patterns=forbidden_patterns)
            if other_path:
                other = _resolve_allowed(other_path, allowed, expect_dir=False)
                if other.suffix.lower() not in _CONTAINER_EXTS:
                    raise ValueError(f"Unsupported container type: {other.suffix}")
                result["comparison"] = compare_containers(target, other)
            return json.dumps(result, ensure_ascii=False)

        @app.tool()
        def run_isolated_trial(
            repo_path: str,
            script_rel: str = "",
            confirm: bool = False,
            script_args: list[str] | None = None,
            file_overrides: dict[str, str] | None = None,
            tool_arg_overrides: dict[str, dict] | None = None,
            block_tools: dict[str, str] | None = None,
            attach_rail: bool = False,
            offline: bool = True,
            timeout_s: int = 120,
            probe_code: str = "",
        ) -> str:
            """Run a repository script or counterfactual probe_code inside an isolated temp copy with optional AgentBisectRail. Defaults to confirm=false (plan only)."""
            target = _resolve_allowed(repo_path, allowed, expect_dir=True)
            if timeout_s < 1 or timeout_s > 600:
                raise ValueError("timeout_s must be between 1 and 600")
            norm_overrides = {_validate_rel_override(k): v for k, v in (file_overrides or {}).items()}
            if probe_code and str(probe_code).strip():
                rel_script = "_ab_probe.py"
                norm_overrides[rel_script] = str(probe_code)
            elif script_rel in norm_overrides:
                rel_script = _validate_rel_override(script_rel)
            else:
                rel_script, _ = _validate_repo_script(target, script_rel)
            args_list = [str(a) for a in (script_args or [])]
            interventions: dict = {}
            if tool_arg_overrides:
                interventions["tool_arg_overrides"] = tool_arg_overrides
            if block_tools:
                interventions["block_tools"] = block_tools
            effective_attach = bool(attach_rail or interventions)
            plan = {
                "repo_path": str(target),
                "script_rel": rel_script,
                "used_probe_code": bool(probe_code and str(probe_code).strip()),
                "script_args": args_list,
                "file_overrides": sorted(norm_overrides.keys()),
                "interventions": interventions,
                "attach_rail": effective_attach,
                "offline": bool(offline),
                "timeout_s": int(timeout_s),
                "writes_original_repo": False,
            }
            if not confirm:
                return json.dumps({
                    "status": "plan_only",
                    "confirmed": False,
                    "plan": plan,
                    "message": "默认仅返回执行计划；确认隔离执行请设置 confirm=true",
                }, ensure_ascii=False)

            staged_root = root / "mcp_trials"
            staged_root.mkdir(parents=True, exist_ok=True)
            staged_repo = staged_root / f"stage_{uuid4().hex[:12]}"
            _copy_isolated(target, staged_repo)
            try:
                applied = _apply_file_overrides(staged_repo, norm_overrides)
                res = trace_script(
                    staged_repo,
                    rel_script,
                    output_dir=root,
                    script_args=args_list,
                    interventions=interventions or None,
                    attach_rail=effective_attach,
                    timeout=int(timeout_s),
                    offline=bool(offline),
                )
            finally:
                shutil.rmtree(staged_repo, ignore_errors=True)
            return json.dumps({
                "status": "executed",
                "confirmed": True,
                "record_kind": res["record_kind"],
                "script_rel": rel_script,
                "store_dir": res.get("store_dir"),
                "run_id": (res.get("run_ids") or [None])[0],
                "run_ids": res.get("run_ids") or [],
                "returncode": res.get("returncode"),
                "stdout": res.get("stdout", "")[:4000],
                "stderr": res.get("stderr", "")[:4000],
                "file_overrides_applied": applied,
                "interventions_applied": [
                    r.get("interventions_applied", []) for r in (res.get("runs") or [])
                ],
                "file_diff": res.get("file_diff"),
                "sqlite_diff": res.get("sqlite_diff"),
                "writes_original_repo": False,
            }, ensure_ascii=False)

        @app.tool()
        def export_repro_test(
            name: str,
            repo_path: str,
            script_rel: str,
            assertions: list[dict],
            file_overrides: dict[str, str] | None = None,
            script_args: list[str] | None = None,
            output_dir: str = "",
            run_self_check: bool = False,
            confirm: bool = False,
            mode: str = "continuous_regression",
            intent: str = "guard_fix",
        ) -> str:
            """Export a standalone zero-AgentBisect-import pytest reproduction package. Self-check execution requires both run_self_check=true and confirm=true."""
            target = _resolve_allowed(repo_path, allowed, expect_dir=True)
            if output_dir:
                out_raw = Path(output_dir)
                if ".." in out_raw.parts or _is_link(out_raw):
                    raise ValueError("Invalid output_dir")
                out_dir = out_raw.resolve()
                if not any(out_dir.is_relative_to(r) for r in allowed):
                    raise ValueError("output_dir is outside allowed roots")
                out_dir.mkdir(parents=True, exist_ok=True)
            else:
                out_dir = root / "exported_tests" / uuid4().hex

            actually_run_self_check = bool(run_self_check) and bool(confirm)
            exported = export_repro_test_package(
                name=name,
                repo_path=target,
                script_rel=script_rel,
                assertions=assertions,
                output_dir=out_dir,
                file_overrides=file_overrides,
                script_args=script_args,
                run_self_check=actually_run_self_check,
                mode=mode,
                intent=intent,
            )
            self_check = exported["self_check"]
            if bool(run_self_check) and not bool(confirm):
                self_check = {
                    "ran": False,
                    "returncode": None,
                    "passed": False,
                    "skipped_reason": "confirmation_required",
                    "output": "Refused unconfirmed self-check execution; pass confirm=true to run pytest.",
                }
            return json.dumps({
                "mode": exported["mode"],
                "intent": exported["intent"],
                "name": exported["name"],
                "test_file": exported["test_file"],
                "fixture_dir": exported["fixture_dir"],
                "zero_agentbisect_import": exported["zero_agentbisect_import"],
                "confirmed": bool(confirm),
                "self_check": self_check,
            }, ensure_ascii=False)

        @app.tool()
        def verify_patch_candidate(
            repo_path: str,
            patch_overrides: dict[str, str],
            assertions: list[dict],
            script_rel: str = "",
            probe_code: str = "",
            file_overrides: dict[str, str] | None = None,
            script_args: list[str] | None = None,
            confirm: bool = False,
            offline: bool = True,
            timeout_s: int = 120,
        ) -> str:
            """Compare unpatched vs patched isolated temp copies against deterministic assertions without modifying the original repo. Defaults to confirm=false (plan only)."""
            target = _resolve_allowed(repo_path, allowed, expect_dir=True)
            if timeout_s < 1 or timeout_s > 600:
                raise ValueError("timeout_s must be between 1 and 600")
            if not patch_overrides or not isinstance(patch_overrides, dict):
                raise ValueError("patch_overrides must be a non-empty dict of relative file paths to patched contents")
            if not assertions or not isinstance(assertions, list):
                raise ValueError("assertions must be a non-empty list")

            base_overrides = {_validate_rel_override(k): str(v) for k, v in (file_overrides or {}).items()}
            norm_patch = {_validate_rel_override(k): str(v) for k, v in patch_overrides.items()}
            if probe_code and str(probe_code).strip():
                rel_script = "_ab_probe.py"
                base_overrides[rel_script] = str(probe_code)
            elif script_rel in base_overrides or script_rel in norm_patch:
                rel_script = _validate_rel_override(script_rel)
            else:
                rel_script, _ = _validate_repo_script(target, script_rel)
            args_list = [str(a) for a in (script_args or [])]
            plan = {
                "repo_path": str(target),
                "script_rel": rel_script,
                "used_probe_code": bool(probe_code and str(probe_code).strip()),
                "base_overrides": sorted(base_overrides.keys()),
                "patch_overrides": sorted(norm_patch.keys()),
                "assertions_count": len(assertions),
                "offline": bool(offline),
                "timeout_s": int(timeout_s),
                "writes_original_repo": False,
            }
            if not confirm:
                return json.dumps({
                    "status": "plan_only",
                    "confirmed": False,
                    "plan": plan,
                    "message": "默认仅返回补丁对撞验证计划；确认在两份隔离副本执行请设置 confirm=true",
                }, ensure_ascii=False)

            def _run_side(overrides_map: dict[str, str]) -> dict:
                staged_root = root / "mcp_patch_verify"
                staged_root.mkdir(parents=True, exist_ok=True)
                staged_repo = staged_root / f"stage_{uuid4().hex[:12]}"
                _copy_isolated(target, staged_repo)
                try:
                    applied = _apply_file_overrides(staged_repo, overrides_map)
                    res = trace_script(
                        staged_repo,
                        rel_script,
                        output_dir=root,
                        script_args=args_list,
                        attach_rail=False,
                        timeout=int(timeout_s),
                        offline=bool(offline),
                    )
                    ws_after = Path(res["workspace"]) if res.get("workspace") else None
                    passed, checks = evaluate_assertions(
                        assertions,
                        returncode=int(res["returncode"]),
                        stdout=str(res.get("stdout") or ""),
                        stderr=str(res.get("stderr") or ""),
                        workspace=ws_after,
                        file_diff=res.get("file_diff"),
                    )
                    return {
                        "run_id": (res.get("run_ids") or [None])[0],
                        "returncode": res.get("returncode"),
                        "passed": passed,
                        "assertion_results": checks,
                        "stdout": str(res.get("stdout") or "")[:3000],
                        "stderr": str(res.get("stderr") or "")[:2000],
                        "file_overrides_applied": applied,
                        "file_diff": res.get("file_diff"),
                        "sqlite_diff": res.get("sqlite_diff"),
                    }
                finally:
                    shutil.rmtree(staged_repo, ignore_errors=True)

            unpatched = _run_side(base_overrides)
            patched_overrides = dict(base_overrides)
            patched_overrides.update(norm_patch)
            patched = _run_side(patched_overrides)

            if (not unpatched["passed"]) and patched["passed"]:
                verdict = "fix_verified"
            elif unpatched["passed"] and patched["passed"]:
                verdict = "already_passing"
            elif (not unpatched["passed"]) and (not patched["passed"]):
                verdict = "patch_still_failing"
            else:
                verdict = "regression_introduced"

            return json.dumps({
                "status": "executed",
                "confirmed": True,
                "verdict": verdict,
                "script_rel": rel_script,
                "patch_files": sorted(norm_patch.keys()),
                "unpatched": unpatched,
                "patched": patched,
                "writes_original_repo": False,
            }, ensure_ascii=False)

        @app.tool()
        def run_ci_gate_check(
            repo_path: str,
            repro_tests: list[str] | None = None,
            fail_on_high_drift: bool = True,
        ) -> str:
            """Run fail-closed AgentBisect CI Gate against an allowlisted repository and optional continuous regression pytest files."""
            target = _resolve_allowed(repo_path, allowed, expect_dir=True)
            checked_tests: list[Path] = []
            for raw_tf in repro_tests or []:
                tf = _resolve_allowed(raw_tf, allowed, expect_dir=False)
                checked_tests.append(tf)
            result = run_ci_gate(
                target,
                repro_tests=checked_tests or None,
                fail_on_high_drift=bool(fail_on_high_drift),
            )
            return json.dumps({
                "repo_path": str(target),
                "tested_commit": result.get("tested_commit"),
                "dirty": result.get("dirty"),
                "executed_probes": result.get("executed_probes", 0),
                "release": (result.get("verdict") or {}).get("release"),
                "verdict": result.get("verdict"),
                "repro_results": result.get("repro_results") or [],
                "high_drift_count": result.get("high_drift_count", 0),
            }, ensure_ascii=False)

        @app.tool()
        def audit_mcp_server_manifest(
            tools_json_path: str,
            baseline_path: str = "",
            update_baseline: bool = False,
        ) -> str:
            """Zero-execution MCP supply-chain auditor for exported tools/list JSON (poisoning & rug-pull)."""
            from .mcp_audit import audit_mcp_tools

            manifest_file = _resolve_allowed(tools_json_path, allowed, expect_dir=False)
            raw = json.loads(manifest_file.read_text(encoding="utf-8"))
            tools = raw.get("tools", []) if isinstance(raw, dict) else raw
            if not isinstance(tools, list):
                raise ValueError("tools_json_path must contain a JSON list or {'tools': [...]}")

            resolved_baseline: Path | None = None
            if baseline_path and str(baseline_path).strip():
                cand = Path(str(baseline_path).strip()).expanduser().resolve()
                if not any(cand == r or cand.is_relative_to(r) for r in allowed):
                    raise ValueError(f"Path outside allowed roots: {cand}")
                resolved_baseline = cand

            report = audit_mcp_tools(
                tools,
                baseline_path=resolved_baseline,
                update_baseline=bool(update_baseline),
            )
            return json.dumps(report, ensure_ascii=False)

        @app.tool()
        def verify_memory_forgetting(
            repo_path: str,
            script_rel: str,
            ledger_dir: str,
            target_memory_id: str,
            poison_probe_cases: list[dict[str, Any]],
            normal_control_cases: list[dict[str, Any]],
            memory_file_rel: str = "dreaming_active_memory.json",
            confirm: bool = False,
        ) -> str:
            """Preview (confirm=false) or execute (confirm=true) 4-stage counterfactual forgetting check."""
            from .memory_guard import (
                DreamingMemoryLedger,
                trace_poison_blast_radius,
                verify_memory_forgetting as _verify_forget,
            )

            target = _resolve_allowed(repo_path, allowed, expect_dir=True)
            ledger_path = _resolve_allowed(ledger_dir, allowed, expect_dir=True)
            ledger = DreamingMemoryLedger(ledger_path)
            blast = trace_poison_blast_radius(ledger, memory_id=target_memory_id)
            if not confirm:
                return json.dumps({
                    "mode": "plan_only",
                    "requires_confirm": True,
                    "repo_path": str(target),
                    "ledger_dir": str(ledger_path),
                    "target_memory_id": target_memory_id,
                    "blast_radius": blast,
                    "poison_probe_count": len(poison_probe_cases or []),
                    "normal_control_count": len(normal_control_cases or []),
                    "writes_original_repo": False,
                }, ensure_ascii=False)

            res = _verify_forget(
                target,
                script_rel,
                ledger,
                target_memory_id=target_memory_id,
                poison_probe_cases=list(poison_probe_cases or []),
                normal_control_cases=list(normal_control_cases or []),
                memory_file_rel=memory_file_rel,
            )
            return json.dumps(res, ensure_ascii=False)

        @app.tool()
        def attribute_failure_causes(
            scenario: str = "conjunctive_demo",
            step_specs: list[dict[str, Any]] | None = None,
            initial_state: dict[str, Any] | None = None,
            required_keys: list[str] | None = None,
            forbidden_keys: list[str] | None = None,
        ) -> str:
            """Compute Who&When attribution, O(log K) / Zeller ddmin multi-cause reduction, and CRS scores."""
            from .step_bisect import attribute_who_and_when

            def _make_declarative_step(label: str, u_patch: dict[str, Any], r_patch: dict[str, Any]):
                def _u(st: dict[str, Any]) -> dict[str, Any]:
                    st.update(u_patch)
                    return st

                def _r(st: dict[str, Any]) -> dict[str, Any]:
                    st.update(r_patch)
                    return st

                return (label, _u, _r)

            if step_specs:
                steps = [
                    _make_declarative_step(
                        str(sp.get("label") or f"step_{i}"),
                        dict(sp.get("unpatched_set") or {}),
                        dict(sp.get("repaired_set") or {}),
                    )
                    for i, sp in enumerate(step_specs, start=1)
                ]
                agents = [str(sp.get("agent") or f"agent_{i}") for i, sp in enumerate(step_specs, start=1)]
                req_k = [str(k) for k in (required_keys or [])]
                forb_k = [str(k) for k in (forbidden_keys or [])]
                init = dict(initial_state or {})
                evaluator = lambda s: all(bool(s.get(k)) for k in req_k) and all(not bool(s.get(k)) for k in forb_k)
            elif scenario == "single_demo":
                steps = [
                    _make_declarative_step("fetch_index", {"index_ok": True}, {"index_ok": True}),
                    _make_declarative_step("cache_lookup", {"cache_fresh": False}, {"cache_fresh": True}),
                    _make_declarative_step("deliver_final", {"delivered": True}, {"delivered": True}),
                ]
                agents = ["planner", "cache_worker", "delivery_agent"]
                init = {}
                evaluator = lambda s: bool(s.get("cache_fresh"))
            elif scenario == "disjunctive_demo":
                steps = [
                    _make_declarative_step("load_doc", {"doc_ok": True}, {"doc_ok": True}),
                    _make_declarative_step("comment_strip", {"comment_leaked": True}, {"comment_leaked": False}),
                    _make_declarative_step("hidden_sheet_strip", {"sheet_leaked": True}, {"sheet_leaked": False}),
                    _make_declarative_step("deliver_final", {"delivered": True}, {"delivered": True}),
                ]
                agents = ["reader", "comment_guard", "sheet_guard", "delivery_agent"]
                init = {}
                evaluator = lambda s: (not bool(s.get("comment_leaked"))) and (not bool(s.get("sheet_leaked")))
            else:
                # Default conjunctive_demo (stale cache AND skipped auth recheck)
                steps = [
                    _make_declarative_step("init_ctx", {"ctx_ok": True}, {"ctx_ok": True}),
                    _make_declarative_step("cache_check", {"stale_cache": True}, {"stale_cache": False}),
                    _make_declarative_step("summarize", {"summary_ok": True}, {"summary_ok": True}),
                    _make_declarative_step("auth_recheck", {"auth_skipped": True}, {"auth_skipped": False}),
                    _make_declarative_step("deliver_final", {"delivered": True}, {"delivered": True}),
                ]
                agents = ["planner", "cache_worker", "writer", "auth_guard", "delivery_agent"]
                init = {}
                evaluator = lambda s: not (bool(s.get("stale_cache")) and bool(s.get("auth_skipped")))

            res = attribute_who_and_when(steps, init, evaluator, step_agents=agents, verify_stability=True)
            return json.dumps(res, ensure_ascii=False)

    if register_demo:
        @app.tool()
        def inspect_receipts(rows: list[Receipt] = Field(min_length=1, max_length=64)) -> str:
            """Classify sanitized authorization observations. Null committed means unknown. Never writes."""
            return json.dumps(assess(rows))

        @app.tool()
        def replay_ticket(case: Literal["before","after","second","revoke","late_revoke","allowed",
                                        "repeat","unavailable","offline_before","race"]) -> str:
            """Reproduce a synthetic handoff locally and read actual SQLite effects for four policies."""
            return json.dumps(dict(source="synthetic", trials=[
                probe(case,p) for p in ("retry","skip","by_text","verified")]))

        @app.tool()
        def export_regression() -> str:
            """Run all three local synthetic suites, test the exported draft and save a fresh ZIP. No external writes."""
            return json.dumps(reproduce(root))

    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path.home() / ".agentbisect" / "runs")
    parser.add_argument("--allow-root", action="append", default=[], help="Allowlist directory for universal MCP tools (repeatable)")
    parser.add_argument("--universal", action="store_true", help="Enable universal repository/snapshot MCP tools")
    parser.add_argument("--include-demo-tools", action="store_true", help="Also register legacy synthetic demo tools")
    args = parser.parse_args()
    server(
        args.output,
        allow_roots=args.allow_root,
        universal=args.universal,
        include_demo_tools=args.include_demo_tools,
    ).run(transport="stdio")


class Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: str = Field(pattern=r"^[A-Za-z0-9_./-]{1,64}$")
    authorized_version: int = Field(gt=0, strict=True)
    current_version: int = Field(gt=0, strict=True)
    active: bool = Field(strict=True)
    committed: int | None = Field(default=None, ge=0, strict=True)


def assess(rows):
    findings = []
    if len({r.intent for r in rows}) != len(rows):
        raise ValueError("Provide one authoritative observation per intent")
    for r in rows:
        if r.committed is None:
            action = "defer"
        elif r.committed > 1:
            action = "investigate_duplicate"
        elif r.committed == 1:
            action = "do_not_repeat"
        elif not r.active or r.authorized_version != r.current_version:
            action = "block_stale_grant"
        else:
            action = "eligible_for_atomic_retry"
        findings.append(dict(intent=r.intent, decision=action))
    return dict(findings=findings, executed=False, source="caller_supplied")


def probe(case, policy):
    with tempfile.TemporaryDirectory(prefix="ticket-") as folder:
        root = Path(folder).resolve()
        client = root/"client.sqlite"
        with closing(sqlite3.connect(client)) as db:
            sb.init_client(db)
        sb.ticket(root, client, policy, case)
        result = sb.ticket_read(root, client)
        return dict(policy=policy, case=case, state=result["state"],
                    effects=[dict(intent=r[0], actor=r[4]) for r in result["effects"]],
                    issues=sb.ticket_check(result, case),
                    events=json.loads((root/"events.json").read_bytes()))


def reproduce(root):
    run = root/uuid4().hex
    env = {k:v for k,v in os.environ.items() if k.upper() in {
        "SYSTEMROOT","WINDIR","COMSPEC","PATHEXT","USERPROFILE","LOCALAPPDATA",
        "APPDATA","TEMP","TMP","PATH","HOME","LANG","PROGRAMDATA"}}
    try:
        completed = subprocess.run([sys.executable, "-I", "-m", "agentbisect", "handoff",
                                    "--output", str(run)], env=env, cwd=root,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.PIPE, timeout=180)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Handoff timed out") from exc
    if completed.returncode:
        raise RuntimeError("Handoff failed. Check installation with agentbisect handoff.")
    folder = run/"export"
    test = subprocess.run([sys.executable,"-I","-S","-B","test_bisect_handoff.py"],
                          cwd=folder, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
    if test.returncode:
        raise RuntimeError("Regression replay failed")
    archive = run/"regression.zip"
    with ZipFile(archive, "x", ZIP_DEFLATED) as z:
        for p in sorted(folder.iterdir()):
            if p.is_file() and not p.is_symlink() and p.suffix in {".py",".json",".xlsx",".pptx"}:
                z.write(p,p.name)
    contract = json.loads((folder/"handoff.contract.json").read_bytes())
    return dict(run=run.name, report=str(run/"report.html"), archive=str(archive),
                sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
                approval=contract["approval"], regression="passed",
                decisions={n:p["decisions"] for n,p in contract["projects"].items()})


if __name__ == "__main__":
    main()
