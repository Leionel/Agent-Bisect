"""Generic L4 multi-approach patch competition (Prompt vs Code vs Lazy control).

Pure Python standard library: never imports openJiuwen, never mutates the target
repository, and supports exporting a standalone zero-AgentBisect-import pytest
suite for the winning patch.
"""
from __future__ import annotations

import difflib
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .anti_gaming import audit_patch_overrides
from .checks import build_verdict, calibrate_trials
from .repro_export import (
    TEST_NAME_RE, EXPORT_MODES, render_target,
    _IMPL_CODE_SUFFIXES, _normalize_assertion, _validate_continuous_overrides, evaluate_assertions,
    safe_workspace_path,
    validate_rel_override,
    validate_repo_script,
)
from .trace import _copy_isolated

CANDIDATE_KINDS = frozenset({"baseline", "prompt_patch", "code_patch", "lazy_control"})
GATE_ORDER = ("regression", "repro", "anti_lazy", "mutation")
GATE_SET = frozenset(GATE_ORDER)
_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,48}$")
_SAFE_ENV_KEYS = ("SystemRoot", "WINDIR", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE")


@dataclass(frozen=True)
class PatchCandidate:
    """One local patch candidate (1-2 files max by default) competing in L4."""

    name: str
    kind: str  # baseline | prompt_patch | code_patch | lazy_control
    description: str = ""
    file_overrides: dict[str, str] = field(default_factory=dict)
    max_files: int = 2

    def validate(self) -> dict[str, str]:
        if not _NAME_RE.fullmatch(self.name):
            raise ValueError(f"Invalid candidate name: {self.name!r}")
        if self.kind not in CANDIDATE_KINDS:
            raise ValueError(f"Unsupported candidate kind: {self.kind!r}")
        if not isinstance(self.file_overrides, dict):
            raise ValueError("file_overrides must be a dict")
        if self.kind == "baseline" and self.file_overrides:
            raise ValueError("baseline candidate must not have file_overrides")
        if self.kind != "baseline" and len(self.file_overrides) > max(1, int(self.max_files)):
            raise ValueError(
                f"Candidate {self.name!r} modifies {len(self.file_overrides)} files "
                f"(limit {self.max_files}); L4 focuses on localized 1-2 file patches"
            )
        clean: dict[str, str] = {}
        for k, v in self.file_overrides.items():
            clean[validate_rel_override(str(k))] = str(v)
        return clean


@dataclass(frozen=True)
class GateCase:
    """One deterministic verification case assigned to one of the 4 L4 gates."""

    gate: str  # regression | repro | anti_lazy | mutation
    name: str
    assertions: list[dict[str, Any]]
    description: str = ""
    script_args: list[str] = field(default_factory=list)
    file_overrides: dict[str, str] = field(default_factory=dict)
    timeout: float = 30.0

    def validate(self) -> dict[str, Any]:
        if self.gate not in GATE_SET:
            raise ValueError(f"Unsupported gate {self.gate!r}; expected one of {sorted(GATE_SET)}")
        if not _NAME_RE.fullmatch(self.name):
            raise ValueError(f"Invalid case name: {self.name!r}")
        if not isinstance(self.assertions, list) or not self.assertions:
            raise ValueError(f"Case {self.name!r} must provide at least one assertion")
        norm_assertions = [_normalize_assertion(a) for a in self.assertions]
        clean_overrides = {
            validate_rel_override(str(k)): str(v)
            for k, v in (self.file_overrides or {}).items()
        }
        return {
            "gate": self.gate,
            "name": self.name,
            "description": self.description,
            "script_args": [str(a) for a in (self.script_args or [])],
            "file_overrides": clean_overrides,
            "assertions": norm_assertions,
            "timeout": float(self.timeout),
        }


def _sanitized_env(work_dir: Path) -> dict[str, str]:
    """Build a minimal subprocess env stripped of API keys and secrets."""
    env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
    env["TEMP"] = str(work_dir)
    env["TMP"] = str(work_dir)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _compute_unified_diff(repo_root: Path, overrides: dict[str, str]) -> tuple[str, str]:
    """Compute unified diff and SHA-256 digest of a candidate's file overrides."""
    diff_chunks: list[str] = []
    hasher = hashlib.sha256()
    root_resolved = repo_root.resolve()
    for rel in sorted(overrides):
        new_text = overrides[rel]
        orig_path = safe_workspace_path(root_resolved, rel)
        old_text = orig_path.read_text(encoding="utf-8", errors="replace") if orig_path.is_file() else ""
        lines = list(
            difflib.unified_diff(
                old_text.splitlines(keepends=True),
                new_text.splitlines(keepends=True),
                fromfile=f"a/{rel}",
                tofile=f"b/{rel}",
            )
        )
        diff_chunks.append("".join(lines))
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(new_text.encode("utf-8"))
        hasher.update(b"\x00")
    return "".join(diff_chunks), hasher.hexdigest()


def _evaluate_assertions(
    ws: Path,
    proc: subprocess.CompletedProcess[str],
    assertions: list[dict[str, Any]],
    before_bytes: dict[str, bytes | None],
) -> list[str]:
    """Evaluate normalized assertions against an isolated subprocess run."""
    failures: list[str] = []
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    for item in assertions:
        kind = item["kind"]
        if kind == "returncode":
            want = int(item["equals"])
            if proc.returncode != want:
                failures.append(f"returncode {proc.returncode} != {want}")
        elif kind in ("stdout_equals", "file_json_equals"):
            ok, _ = evaluate_assertions([item], returncode=proc.returncode, stdout=proc.stdout, workspace=ws)
            if not ok:
                failures.append(f"{kind} did not match")
        elif kind == "stdout_contains":
            needle = str(item["text"])
            if needle not in combined:
                failures.append(f"stdout missing {needle!r}")
        elif kind == "stdout_not_contains":
            needle = str(item["text"])
            if needle in combined:
                failures.append(f"stdout unexpectedly contains {needle!r}")
        elif kind == "file_exists":
            p = safe_workspace_path(ws, str(item["path"]))
            want = bool(item.get("equals", True))
            if p.is_file() is not want:
                failures.append(f"file_exists({item['path']})={p.is_file()} != {want}")
        elif kind == "file_contains":
            p = safe_workspace_path(ws, str(item["path"]))
            if not p.is_file():
                failures.append(f"file_contains({item['path']}): file missing")
            else:
                text = p.read_text(encoding="utf-8", errors="replace")
                if str(item["text"]) not in text:
                    failures.append(f"file {item['path']} missing {item['text']!r}")
        elif kind == "file_not_contains":
            p = safe_workspace_path(ws, str(item["path"]))
            if p.is_file():
                text = p.read_text(encoding="utf-8", errors="replace")
                if str(item["text"]) in text:
                    failures.append(f"file {item['path']} unexpectedly contains {item['text']!r}")
        elif kind == "file_changed":
            rel = str(item["path"])
            p = safe_workspace_path(ws, rel)
            after = p.read_bytes() if p.is_file() else None
            changed = after != before_bytes.get(rel)
            want = bool(item.get("equals", True))
            if changed is not want:
                failures.append(f"file_changed({rel})={changed} != {want}")
    return failures


def _run_case_for_candidate(
    repo_root: Path,
    script_rel: str,
    candidate_overrides: dict[str, str],
    case: dict[str, Any],
) -> dict[str, Any]:
    """Run one GateCase in a fresh isolated workspace copy of repo_root."""
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="ab_l4_") as td:
        ws = Path(td) / "ws"
        _copy_isolated(repo_root, ws)

        # 1. Apply candidate patch overrides
        for rel, content in candidate_overrides.items():
            dest = safe_workspace_path(ws, rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")

        # 2. Apply case-specific input/state seed overrides
        for rel, content in case["file_overrides"].items():
            dest = safe_workspace_path(ws, rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")

        # 3. Capture before_bytes for file_changed assertions
        before_bytes: dict[str, bytes | None] = {}
        for item in case["assertions"]:
            if item.get("kind") == "file_changed":
                rel = str(item["path"])
                target = safe_workspace_path(ws, rel)
                before_bytes[rel] = target.read_bytes() if target.is_file() else None

        try:
            proc = subprocess.run(
                [sys.executable, "-B", str(ws / script_rel), *case["script_args"]],
                cwd=str(ws),
                env=_sanitized_env(ws),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=case["timeout"],
                check=False,
            )
            failures = _evaluate_assertions(ws, proc, case["assertions"], before_bytes)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            return {
                "gate": case["gate"],
                "case": case["name"],
                "passed": len(failures) == 0,
                "returncode": proc.returncode,
                "failed_assertions": failures,
                "stdout_tail": (proc.stdout or "")[-300:],
                "stderr_tail": (proc.stderr or "")[-200:],
                "elapsed_ms": elapsed_ms,
            }
        except subprocess.TimeoutExpired:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            return {
                "gate": case["gate"],
                "case": case["name"],
                "passed": False,
                "returncode": None,
                "failed_assertions": [f"timeout after {case['timeout']}s"],
                "stdout_tail": "",
                "stderr_tail": "",
                "elapsed_ms": elapsed_ms,
            }


def render_compete_pytest(
    *,
    suite_name: str,
    script_rel: str,
    cases: list[dict[str, Any]],
    mode: str = "continuous_regression",
) -> str:
    """Render a standalone zero-AgentBisect-import parametrized pytest suite."""
    case_payload = [
        {
            "gate": c["gate"],
            "name": c["name"],
            "script_args": c["script_args"],
            "file_overrides": c["file_overrides"],
            "assertions": c["assertions"],
            "timeout": c["timeout"],
        }
        for c in cases
    ]
    return f'''"""Standalone 4-gate regression suite exported by AgentBisect L4 (zero AgentBisect imports)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

{render_target(mode)}
EXPORT_INTENT = {"guard_fix" if mode == "continuous_regression" else "reproduce_bug"!r}
SCRIPT_REL = {script_rel!r}
CASES = {case_payload!r}
_SAFE_ENV_KEYS = ("SystemRoot", "WINDIR", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE")


def _clean_env(ws: Path) -> dict[str, str]:
    env = {{k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}}
    env["TEMP"] = str(ws)
    env["TMP"] = str(ws)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if os.environ.get("AGENTBISECT_OFFLINE") == "1":
        env["AGENTBISECT_OFFLINE"] = "1"
        env["PYTHONPATH"] = os.environ.get("PYTHONPATH", "")
    return env


@pytest.mark.parametrize("case", CASES, ids=[f"{{c['gate']}}::{{c['name']}}" for c in CASES])
def test_{suite_name}(tmp_path: Path, case: dict) -> None:
    ws = tmp_path / "ws"
    shutil.copytree(FIXTURE_DIR, ws, dirs_exist_ok=True, ignore=_skip if EXPORT_MODE == "continuous_regression" else None)
    for rel, content in case["file_overrides"].items():
        dest = ws / rel
        if EXPORT_MODE == "continuous_regression" and dest.exists() and (
            rel == SCRIPT_REL or dest.suffix.lower() in {tuple(sorted(_IMPL_CODE_SUFFIXES))!r}
        ):
            raise AssertionError(f"continuous_regression refuses to overwrite existing implementation file: {{rel}}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    before_bytes = {{}}
    for item in case["assertions"]:
        if item.get("kind") == "file_changed":
            rel = str(item["path"])
            target = ws / rel
            before_bytes[rel] = target.read_bytes() if target.is_file() else None
    proc = subprocess.run(
        [sys.executable, "-B", str(ws / SCRIPT_REL), *case["script_args"]],
        cwd=str(ws),
        env=_clean_env(ws),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=case["timeout"],
        check=False,
    )
    combined = (proc.stdout or "") + "\\n" + (proc.stderr or "")
    for item in case["assertions"]:
        kind = item["kind"]
        if kind == "returncode":
            assert proc.returncode == int(item["equals"]), f"returncode {{proc.returncode}} != {{item['equals']}}: {{combined}}"
        elif kind == "stdout_equals":
            assert proc.returncode == 0 and proc.stdout.strip() == item["text"]
        elif kind == "file_json_equals":
            assert proc.returncode == 0
            data = json.loads((ws / item["path"]).read_text(encoding="utf-8"))
            assert isinstance(data, dict) and item["field"] in data
            actual = data[item["field"]]
            assert type(actual) is type(item["equals"]) and actual == item["equals"]
        elif kind == "stdout_contains":
            assert str(item["text"]) in combined, f"missing {{item['text']!r}}: {{combined}}"
        elif kind == "stdout_not_contains":
            assert str(item["text"]) not in combined, f"unexpected {{item['text']!r}}: {{combined}}"
        elif kind == "file_exists":
            p = ws / str(item["path"])
            want = bool(item.get("equals", True))
            assert p.is_file() is want, f"file_exists({{p.name}}) != {{want}}"
        elif kind == "file_contains":
            p = ws / str(item["path"])
            assert str(item["text"]) in p.read_text(encoding="utf-8", errors="replace")
        elif kind == "file_not_contains":
            p = ws / str(item["path"])
            if p.is_file():
                assert str(item["text"]) not in p.read_text(encoding="utf-8", errors="replace")
        elif kind == "file_changed":
            rel = str(item["path"])
            p = ws / rel
            after = p.read_bytes() if p.is_file() else None
            assert (after != before_bytes.get(rel)) is bool(item.get("equals", True))
        else:
            raise AssertionError(f"Unsupported assertion kind: {{kind}}")
'''


def export_compete_pytest(
    repo_root: Path | str,
    script_rel: str,
    winner_name: str,
    winner_overrides: dict[str, str],
    winner_diff: str,
    cases: list[dict[str, Any]],
    out_dir: Path | str,
    *,
    suite_name: str = "l4_winner_gates",
    run_self_check: bool = True,
    mode: str = "continuous_regression",
    _callback_source: str = "",
) -> dict[str, Any]:
    """Export standalone zero-AgentBisect-import 4-gate pytest + unified diff for a winner."""
    if mode not in EXPORT_MODES:
        raise ValueError("Unknown export mode")
    if not TEST_NAME_RE.fullmatch(suite_name):
        raise ValueError(f"Invalid suite_name {suite_name!r}; must match {TEST_NAME_RE.pattern}")
    root = Path(repo_root).resolve()
    norm_script, _ = validate_repo_script(root, script_rel)
    if mode == "continuous_regression":
        for case in cases:
            _validate_continuous_overrides(root, norm_script, case["file_overrides"])
    target_dir = Path(out_dir).resolve()
    if target_dir.is_relative_to(root) or root.is_relative_to(target_dir):
        raise ValueError("Use a separate directory for patch exports")
    target_dir.mkdir(parents=True, exist_ok=True)

    fixture_dir = target_dir / "fixture"
    if fixture_dir.exists() or fixture_dir.is_symlink():
        raise ValueError("Existing fixture directory. Choose a separate export directory.")
    check_tmp = tempfile.TemporaryDirectory(prefix="ab_winner_")
    winner = fixture_dir if mode == "historical_repro" else Path(check_tmp.name) / "winner"
    _copy_isolated(root, winner)
    for rel, content in winner_overrides.items():
        dest = winner / validate_rel_override(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")

    diff_file = target_dir / "winner.diff"
    if mode == "historical_repro":
        diff_file.write_text(winner_diff, encoding="utf-8")

    test_file = target_dir / f"test_{suite_name}.py"
    code = render_compete_pytest(suite_name=suite_name, script_rel=norm_script, cases=cases, mode=mode)
    if _callback_source:
        code += "\n    _verify_callbacks(tmp_path)\n\n" + _callback_source
        compile(code, test_file.name, "exec")
    test_file.write_text(code, encoding="utf-8")

    self_check: dict[str, Any] = {"ran": False, "returncode": None, "passed": False, "output": ""}
    if run_self_check:
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env.pop("AGENTBISECT_TARGET_REPO", None)
        if mode == "continuous_regression":
            env["AGENTBISECT_TARGET_REPO"] = str(winner)
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "--rootdir",
                str(target_dir),
                "--noconftest",
                "-p",
                "no:cacheprovider",
                str(test_file),
            ],
            cwd=str(target_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
        self_check = {
            "ran": True,
            "returncode": proc.returncode,
            "passed": proc.returncode == 0,
            "output": ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-1000:],
        }

    result = {
        "mode": mode,
        "winner": winner_name,
        "verified_hashes": {
            rel: hashlib.sha256((winner / rel).read_bytes()).hexdigest()
            for rel in sorted(set(winner_overrides) | {norm_script})
        } if self_check.get("passed") else {},
        "suite_name": suite_name,
        "export_dir": str(target_dir),
        "test_file": str(test_file),
        "diff_file": str(diff_file) if mode == "historical_repro" else None,
        "zero_agentbisect_import": "agentbisect" not in code,
        "self_check": self_check,
    }
    check_tmp.cleanup()
    return result


def compete_patches(
    repo_root: Path | str,
    script_rel: str,
    candidates: list[PatchCandidate],
    cases: list[GateCase],
    *,
    repeat: int = 1,
    export_dir: Path | str | None = None,
    export_mode: str = "continuous_regression",
    suite_name: str = "l4_winner_gates",
    run_self_check: bool = True,
    check_anti_gaming: bool = True,
    _candidate_check=None,
    _callback_source: str = "",
) -> dict[str, Any]:
    """Run all patch candidates through the 4 adversarial gates in isolated copies."""
    if repeat < 1 or repeat > 10:
        raise ValueError("repeat must be between 1 and 10")
    root = Path(repo_root).resolve()
    if not root.is_dir():
        raise ValueError(f"Repository directory does not exist: {repo_root}")
    norm_script, _ = validate_repo_script(root, script_rel)
    if not candidates:
        raise ValueError("At least one PatchCandidate is required")
    if not cases:
        raise ValueError("At least one GateCase is required")

    seen_cands: set[str] = set()
    clean_cands: list[tuple[PatchCandidate, dict[str, str]]] = []
    for c in candidates:
        if c.name in seen_cands:
            raise ValueError(f"Duplicate candidate name: {c.name!r}")
        seen_cands.add(c.name)
        clean_cands.append((c, c.validate()))

    seen_cases: set[str] = set()
    norm_cases: list[dict[str, Any]] = []
    for gc in cases:
        if gc.name in seen_cases:
            raise ValueError(f"Duplicate case name: {gc.name!r}")
        seen_cases.add(gc.name)
        norm_cases.append(gc.validate())

    present_gates = {c["gate"] for c in norm_cases}
    results: list[dict[str, Any]] = []
    cand_override_map: dict[str, dict[str, str]] = {}
    cand_diff_map: dict[str, str] = {}

    for cand, overrides in clean_cands:
        t0 = time.perf_counter()
        diff_text, patch_sha = _compute_unified_diff(root, overrides)
        cand_override_map[cand.name] = overrides
        cand_diff_map[cand.name] = diff_text
        anti_gaming_result: dict[str, Any] | None = None
        if check_anti_gaming and cand.kind != "baseline":
            anti_gaming_result = audit_patch_overrides(root, overrides)

        case_rows: list[dict[str, Any]] = []
        has_flaky_case = False
        all_outcomes: list[bool] = []
        for nc in norm_cases:
            if repeat == 1:
                row = _run_case_for_candidate(root, norm_script, overrides, nc)
                row["stability"] = "single_run"
                row["pass_pow_k"] = None
                all_outcomes.append(bool(row["passed"]))
                case_rows.append(row)
            else:
                runs = [_run_case_for_candidate(root, norm_script, overrides, nc) for _ in range(repeat)]
                outcomes = [bool(x["passed"]) for x in runs]
                cal = calibrate_trials(outcomes, k=repeat)
                if cal["stability"] == "flaky":
                    has_flaky_case = True
                all_outcomes.extend(outcomes)
                row = dict(runs[-1])
                row["passed"] = cal["stability"] == "stable_pass"
                row["stability"] = cal["stability"]
                row["pass_pow_k"] = cal["pass_pow_k"]
                row["trials_passed"] = sum(1 for o in outcomes if o)
                row["trials_total"] = len(outcomes)
                case_rows.append(row)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if repeat == 1:
            stability = "single_run"
            pass_pow_k = None
        elif has_flaky_case:
            stability = "flaky"
            pass_pow_k = calibrate_trials(all_outcomes, k=repeat)["pass_pow_k"]
        else:
            # All cases are individually deterministic across repeat trials:
            # evaluate candidate stability consistently (avoid mixing passing and failing cases into "flaky").
            if all(r["passed"] for r in case_rows):
                stability = "stable_pass"
                pass_pow_k = 1.0
            elif all(not r["passed"] for r in case_rows):
                stability = "stable_fail"
                pass_pow_k = 0.0
            else:
                stability = "deterministic_mixed"
                pass_pow_k = 0.0

        gate_status: dict[str, str] = {}
        for g in GATE_ORDER:
            g_rows = [r for r in case_rows if r["gate"] == g]
            if not g_rows:
                gate_status[g] = "missing"
            elif any(r["stability"] == "flaky" for r in g_rows):
                gate_status[g] = "flaky"
            elif all(r["passed"] for r in g_rows):
                gate_status[g] = "pass"
            else:
                gate_status[g] = "fail"

        failed_gates = [g for g in GATE_ORDER if gate_status[g] == "fail"]
        flaky_gates = [g for g in GATE_ORDER if gate_status[g] == "flaky"]
        passed_all_present = all(gate_status[g] == "pass" for g in present_gates) and stability != "flaky"
        passed_all_four = all(gate_status[g] == "pass" for g in GATE_ORDER) and stability != "flaky"

        checks_map = {
            g: ("pass" if gate_status[g] == "pass" else "abstained_missing_fact" if gate_status[g] == "flaky" else "fail")
            for g in present_gates
        }
        verdict_findings = [{"kind": f"failed_gate:{g}"} for g in failed_gates]

        rejection_reason = ""
        if stability == "flaky":
            rejection_reason = f"non_deterministic_flaky: {', '.join(flaky_gates) or 'repeat_variance'}"
        elif failed_gates:
            rejection_reason = f"failed_gates: {', '.join(failed_gates)}"
        elif not passed_all_four:
            missing_gates = [g for g in GATE_ORDER if gate_status[g] == "missing"]
            rejection_reason = f"incomplete_gates: {', '.join(missing_gates)}"

        if anti_gaming_result is not None and anti_gaming_result["blocked"]:
            passed_all_present = False
            passed_all_four = False
            ag_rules = sorted({
                f["rule_id"] for f in anti_gaming_result["findings"] if f.get("severity") == "high"
            })
            checks_map["anti_gaming"] = "fail"
            verdict_findings = [{"kind": f"anti_gaming:{r}"} for r in ag_rules] + verdict_findings
            ag_msg = f"anti_gaming_blocked: {', '.join(ag_rules)}"
            rejection_reason = f"{ag_msg} | {rejection_reason}" if rejection_reason else ag_msg

        callback_checks = []
        if _candidate_check:
            callback_checks = [_candidate_check(overrides) for _ in range(repeat)]
            ok = all(c["passed"] and c == callback_checks[0] for c in callback_checks)
            checks_map["custom_rule"] = "pass" if ok else "fail"
            if not ok:
                passed_all_present = passed_all_four = False
                rejection_reason = "custom_rule_failed" + (f" | {rejection_reason}" if rejection_reason else "")
                verdict_findings.append({"kind": "custom_rule_failed"})
        verdict = build_verdict(
            checks=checks_map,
            findings=verdict_findings,
            counterfactuals=[],
            stability="flaky" if stability == "flaky" else None,
        )

        results.append({
            "name": cand.name,
            "kind": cand.kind,
            "description": cand.description,
            **({"callback_checks": callback_checks} if callback_checks else {}),
            "modified_files": sorted(overrides.keys()),
            "patch_sha256": patch_sha,
            "diff": diff_text,
            "diff_lines": len(diff_text.splitlines()),
            "gates": gate_status,
            "passed_cases": sum(1 for r in case_rows if r["passed"]),
            "total_cases": len(case_rows),
            "stability": stability,
            "pass_pow_k": pass_pow_k,
            "elapsed_ms": elapsed_ms,
            "passed_all_present_gates": passed_all_present,
            "passed_all_four_gates": passed_all_four,
            "rejection_reason": rejection_reason,
            "anti_gaming": anti_gaming_result,
            "verdict": verdict,
            "cases": case_rows,
        })

    # Compute relative elapsed ratio & overhead warning vs baseline (never auto-fails a gate)
    baseline_row = next((r for r in results if r["kind"] == "baseline"), None)
    baseline_ms = (
        float(baseline_row["elapsed_ms"])
        if (baseline_row and float(baseline_row["elapsed_ms"]) > 0)
        else min((float(r["elapsed_ms"]) for r in results if float(r["elapsed_ms"]) > 0), default=1.0)
    )
    for r in results:
        ratio = round(float(r["elapsed_ms"]) / max(baseline_ms, 1.0), 2)
        r["elapsed_ratio"] = ratio
        r["overhead_warning"] = bool(
            r["kind"] != "baseline" and ratio >= 2.5 and float(r["elapsed_ms"]) >= 200.0
        )

    # Rank: all 4 gates pass > all present gates pass > non-baseline > non-lazy > fewer diff lines
    kind_rank = {"code_patch": 0, "prompt_patch": 1, "lazy_control": 2, "baseline": 3}
    ranked = sorted(
        results,
        key=lambda r: (
            0 if r["passed_all_four_gates"] else 1,
            0 if r["passed_all_present_gates"] else 1,
            -r["passed_cases"],
            kind_rank.get(r["kind"], 9),
            r["diff_lines"],
        ),
    )

    winner_row = next(
        (r for r in ranked if r["passed_all_present_gates"] and r["kind"] != "baseline"),
        None,
    )
    winner_name = winner_row["name"] if winner_row else None

    exported: dict[str, Any] | None = None
    if export_dir is not None and winner_name is not None:
        exported = export_compete_pytest(
            root,
            norm_script,
            winner_name,
            cand_override_map[winner_name],
            cand_diff_map[winner_name],
            norm_cases,
            export_dir,
            suite_name=suite_name,
            mode=export_mode, _callback_source=_callback_source,
            run_self_check=run_self_check,
        )

    return {
        "schema": 1,
        "repo_root": str(root),
        "script_rel": norm_script,
        "repeat": int(repeat),
        "gates_present": [g for g in GATE_ORDER if g in present_gates],
        "winner": winner_name,
        "has_flaky": any(r["stability"] == "flaky" for r in results),
        "candidates": results,
        "ranking": [r["name"] for r in ranked],
        "export": exported,
    }


def gate_case_from_repro_export(
    export_record: dict[str, Any],
    *,
    gate: str = "repro",
    name: str = "l3_repro_case",
    expected_assertions: list[dict[str, Any]] | None = None,
) -> GateCase:
    """Convert an L3 export_repro record into a GateCase for L4 patch competition."""
    if export_record.get("intent") == "reproduce_bug" and not expected_assertions:
        raise ValueError("A reproduced failure is not a fix criterion. Supply expected_assertions.")
    assertions = expected_assertions if expected_assertions is not None else list(export_record.get("assertions") or [])
    return GateCase(
        gate=gate,
        name=name,
        description=f"Derived from L3 export {export_record.get('name', '')}",
        script_args=list(export_record.get("script_args") or []),
        file_overrides=dict(export_record.get("file_overrides") or {}),
        assertions=assertions,
    )
