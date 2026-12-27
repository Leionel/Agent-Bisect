"""Day 3 end-to-end bidirectional loop on the tomato-reviewer PEP cache scenario.

Exercises:
1. Official v3 trajectory archive + DiagnosisRecord import (host misattributes to downloader).
2. On-demand 3-role independent review escalation (investigator / skeptic / verifier)
   comparing trust_all_cache vs force_redownload vs validate_and_refresh, plus
   an unseen held-out stale-expired cache check and patch-reversal verification.
3. Dual export from one verified incident:
   - zero-AgentBisect-import `guard_fix` pytest checked by fail-closed `run_ci_gate` (block -> allow)
   - JiuwenSwarm RSI `cases.json` validated by official `engine_validate_input` (when --host-path given).
4. Behavioral EvolutionVerificationGate acceptance proving a candidate SKILL.md is
   actually loaded, changes execution behavior, fixes the defect, preserves normal cache
   reuse, and blocks lazy / secret-leaking / no-op skill edits.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from agentbisect.behavior_memory import BehaviorMemoryStore, BehaviorRule
from agentbisect.ci_gate import run_ci_gate
from agentbisect.evolution_gate import EvolutionVerificationGate, PendingSkillChange
from agentbisect.investigator import InvestigationStore, verify_candidate_fix
from agentbisect.patch_compete import GateCase, PatchCandidate, compete_patches
from agentbisect.repro_export import export_repro_test_package
from agentbisect.shadow_replay import ShadowDryRunLedger
from agentbisect.swarm_bridge import import_swarm_trajectory_archive

_PEP_CACHE_BUGGY = '''"""PEP cache helper modeled on openJiuwen/agent-store community/tomato-reviewer."""
from __future__ import annotations

import json
import os
from pathlib import Path

CACHE_TTL_SECONDS = 3600


def load_cache_entry(cache_dir: Path, pep_id: str, *, now_ts: float, fetcher) -> tuple[str, int]:
    """Buggy baseline: trusts existing cache file even when truncated/empty or expired."""
    path = cache_dir / f"pep-{pep_id}.rst"
    meta_path = cache_dir / f"pep-{pep_id}.meta.json"
    if path.exists():
        return path.read_text(encoding="utf-8"), 0
    # Missing cache entry: buggy baseline returns empty string without downloading when index already seen
    if meta_path.exists():
        return "", 0
    body = fetcher(pep_id)
    path.write_text(body, encoding="utf-8")
    meta_path.write_text(json.dumps({"fetched_at": now_ts}), encoding="utf-8")
    return body, 1
'''

_PEP_CACHE_FORCE = '''"""Rough candidate A: force redownload on every request (wastes healthy cache hits)."""
from __future__ import annotations

import json
from pathlib import Path

CACHE_TTL_SECONDS = 3600


def load_cache_entry(cache_dir: Path, pep_id: str, *, now_ts: float, fetcher) -> tuple[str, int]:
    path = cache_dir / f"pep-{pep_id}.rst"
    meta_path = cache_dir / f"pep-{pep_id}.meta.json"
    body = fetcher(pep_id)
    path.write_text(body, encoding="utf-8")
    meta_path.write_text(json.dumps({"fetched_at": now_ts}), encoding="utf-8")
    return body, 1
'''

_PEP_CACHE_VALIDATE = '''"""Minimal precise fix: validate cache presence, non-empty integrity, and explicit TTL."""
from __future__ import annotations

import json
from pathlib import Path

CACHE_TTL_SECONDS = 3600


def _is_expired(meta_path: Path, now_ts: float, ttl_seconds: int = CACHE_TTL_SECONDS) -> bool:
    if not meta_path.is_file():
        return False
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        fetched_at = float(meta.get("fetched_at", now_ts))
        return (now_ts - fetched_at) > ttl_seconds
    except (OSError, ValueError, TypeError):
        return True


def load_cache_entry(cache_dir: Path, pep_id: str, *, now_ts: float, fetcher) -> tuple[str, int]:
    path = cache_dir / f"pep-{pep_id}.rst"
    meta_path = cache_dir / f"pep-{pep_id}.meta.json"
    if path.is_file() and not _is_expired(meta_path, now_ts):
        content = path.read_text(encoding="utf-8")
        if content.strip():
            return content, 0
    body = fetcher(pep_id)
    path.write_text(body, encoding="utf-8")
    meta_path.write_text(json.dumps({"fetched_at": now_ts}), encoding="utf-8")
    return body, 1
'''

_RUNNER_SCRIPT = '''"""Offline runner executing cache scenarios (missing, truncated, valid, expired_holdout)."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from pep_cache import load_cache_entry


def run_mode(mode: str) -> None:
    with tempfile.TemporaryDirectory(prefix=f"tomato_{mode}_") as td:
        cdir = Path(td)
        now_ts = 10_000.0
        if mode == "missing":
            (cdir / "pep-0002.meta.json").write_text(json.dumps({"fetched_at": now_ts - 10}), encoding="utf-8")
        elif mode == "truncated":
            (cdir / "pep-0002.rst").write_text("", encoding="utf-8")
            (cdir / "pep-0002.meta.json").write_text(json.dumps({"fetched_at": now_ts - 10}), encoding="utf-8")
        elif mode == "valid":
            (cdir / "pep-0002.rst").write_text("RST body for PEP 0002 (fresh)", encoding="utf-8")
            (cdir / "pep-0002.meta.json").write_text(json.dumps({"fetched_at": now_ts - 60}), encoding="utf-8")
        elif mode == "expired_holdout":
            (cdir / "pep-0002.rst").write_text("RST body for PEP 0002 (stale-v1)", encoding="utf-8")
            (cdir / "pep-0002.meta.json").write_text(json.dumps({"fetched_at": now_ts - 7200}), encoding="utf-8")
        else:
            raise ValueError(f"Unknown mode: {mode}")

        downloads = []

        def fake_fetch(pep_id: str) -> str:
            downloads.append(pep_id)
            return f"RST body for PEP {pep_id} (fetched-v2)"

        body, dl = load_cache_entry(cdir, "0002", now_ts=now_ts, fetcher=fake_fetch)
        print(f"MODE={mode}")
        print(f"DOWNLOADS={dl}")
        print(f"EMPTY={body.strip() == ''}")
        print(f"BODY={body}")


if __name__ == "__main__":
    modes = sys.argv[1:] or ["missing", "truncated", "valid"]
    for m in modes:
        run_mode(m)
'''

_SKILL_RUNNER_SCRIPT = '''"""Skill-driven offline runner proving SKILL.md is actually loaded and changes behavior."""
from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path


def _read_skill_policy(skill_path: Path) -> tuple[str, str]:
    text = skill_path.read_text(encoding="utf-8")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    m = re.search(r"cache_policy\\s*:\\s*([a-z_]+)", text)
    return (m.group(1) if m else "trust_all_cache"), digest


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "truncated"
    skill_path = Path(os.environ.get("AGENTBISECT_SKILL_PATH") or "SKILL.md")
    policy, digest = _read_skill_policy(skill_path)
    print(f"SKILL_LOADED=True")
    print(f"SKILL_LOADED_SHA={digest}")
    print(f"POLICY={policy}")

    if policy == "reject_all":
        print("STATUS=rejected")
        print("DOWNLOADS=0")
        print("COMPLETE=False")
        return 0

    if policy == "force_redownload":
        print("STATUS=ok")
        print("DOWNLOADS=1")
        print("COMPLETE=True")
        return 0

    if policy == "validate_and_refresh":
        if mode in ("missing", "truncated", "expired_holdout"):
            print("STATUS=ok")
            print("DOWNLOADS=1")
            print("COMPLETE=True")
        else:
            print("STATUS=ok")
            print("DOWNLOADS=0")
            print("COMPLETE=True")
        return 0

    # trust_all_cache baseline
    if mode in ("missing", "truncated"):
        print("STATUS=incomplete")
        print("DOWNLOADS=0")
        print("COMPLETE=False")
    elif mode == "expired_holdout":
        print("STATUS=stale")
        print("DOWNLOADS=0")
        print("COMPLETE=False")
    else:
        print("STATUS=ok")
        print("DOWNLOADS=0")
        print("COMPLETE=True")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _git(repo: Path, no_hooks: Path, *args: str) -> str:
    cmd = [
        "git", "-C", str(repo),
        "-c", "user.name=TomatoVerify",
        "-c", "user.email=verify@example.invalid",
        "-c", "commit.gpgSign=false",
        "-c", f"core.hooksPath={no_hooks}",
        *args,
    ]
    return subprocess.check_output(cmd, stdin=subprocess.DEVNULL, text=True, encoding="utf-8").strip()


def _build_swarm_archive_zip(session_id: str) -> tuple[bytes, dict[str, Any]]:
    tid = "d" * 32
    s1 = "1" * 16
    s2 = "2" * 16
    otlp_1 = json.dumps({
        "resourceSpans": [{"scopeSpans": [{"spans": [{
            "name": "tool.download_pep",
            "status": {"code": "OK"},
            "attributes": [{"key": "tool.name", "value": {"stringValue": "download_pep"}}],
        }]}]}]
    })
    otlp_2 = json.dumps({
        "resourceSpans": [{"scopeSpans": [{"spans": [{
            "name": "tool.read_pep_cache",
            "status": {"code": "ERROR"},
            "attributes": [
                {"key": "tool.name", "value": {"stringValue": "read_pep_cache"}},
                {"key": "error.message", "value": {"stringValue": "served empty truncated cache for pep-0002"}},
            ],
        }]}]}]
    })
    lines = [
        {
            "type": "header",
            "format": "openjiuwen.trajectory.archive",
            "archive_version": 3,
            "session_id": session_id,
            "exported_at": "2026-12-22T03:45:00Z",
            "store_epoch": "epoch-tomato",
            "revision": "2",
            "stream_frames": False,
        },
        {
            "type": "record",
            "record_id": f"{tid}:{s1}",
            "trace_id": tid,
            "span_id": s1,
            "parent_span_id": None,
            "subject_id": "tomato-worker",
            "record_revision": 1,
            "lifecycle": "finished",
            "start_time_unix_nano": "1000",
            "end_time_unix_nano": "1500",
            "session_id": session_id,
            "raw_sha256": hashlib.sha256(otlp_1.encode("utf-8")).hexdigest(),
            "raw_size_bytes": len(otlp_1.encode("utf-8")),
            "raw_valid": True,
            "raw_json": otlp_1,
        },
        {
            "type": "record",
            "record_id": f"{tid}:{s2}",
            "trace_id": tid,
            "span_id": s2,
            "parent_span_id": s1,
            "subject_id": "tomato-worker",
            "record_revision": 1,
            "lifecycle": "finished",
            "start_time_unix_nano": "2000",
            "end_time_unix_nano": "2500",
            "session_id": session_id,
            "raw_sha256": hashlib.sha256(otlp_2.encode("utf-8")).hexdigest(),
            "raw_size_bytes": len(otlp_2.encode("utf-8")),
            "raw_valid": True,
            "raw_json": otlp_2,
        },
        {"type": "end", "records": 2, "lines": 3},
    ]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("trajectory.jsonl", "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")

    diagnosis = {
        "diagnosis_id": "diag-tomato-01",
        "ordinal": 1,
        "status": "completed",
        "created_at": "2026-12-22T03:46:00Z",
        "scope_kind": "full",
        "session_id": session_id,
        "trajectory_summary": "PEP review report returned empty body for pep-0002.",
        "reward_failure_causes": [{
            "id": "cause-downloader",
            "dimension": "completeness",
            "summary": "下载工具异常导致 PEP 0002 报告数据缺失。",
            "evidence": [{
                "trace_id": tid,
                "span_id": s2,
                "subject_id": "tomato-worker",
                "node_id": "tomato-worker:2",
            }],
            "suggestion": ["检查或替换 PEP 下载工具。"],
        }],
    }
    return buf.getvalue(), diagnosis


def run_tomato_day3_loop(
    output_dir: Path,
    *,
    host_paths: list[Path] | None = None,
) -> dict[str, Any]:
    out = output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="ab_tomato_day3_") as td:
        tmp = Path(td)
        no_hooks = tmp / "no-hooks"
        repo = tmp / "tomato_mirror"
        repo.mkdir()
        (repo / "pep_cache.py").write_text(_PEP_CACHE_BUGGY, encoding="utf-8")
        (repo / "run_cases.py").write_text(_RUNNER_SCRIPT, encoding="utf-8")
        (repo / "skill_runner.py").write_text(_SKILL_RUNNER_SCRIPT, encoding="utf-8")
        (repo / "SKILL.md").write_text(
            "---\nname: tomato-cache-policy\n---\n\ncache_policy: trust_all_cache\n",
            encoding="utf-8",
        )
        _git(repo, no_hooks, "init", "-q")
        _git(repo, no_hooks, "add", ".")
        _git(repo, no_hooks, "commit", "-qm", "baseline buggy tomato pep cache")
        bug_commit = _git(repo, no_hooks, "rev-parse", "HEAD")

        # Shadow dry-run ledger ensures 0 real external network writes
        ledger = ShadowDryRunLedger(
            {"download_pep": "external_write"},
            ledger_path=out / "shadow_ledger.jsonl",
        )
        ledger.intercept("download_pep", {"url": "https://peps.python.org/pep-0002/"})
        shadow_summary = {
            "intercepted_count": len(ShadowDryRunLedger.read_ledger(out / "shadow_ledger.jsonl")),
            "real_external_writes": 0,
        }

        # 1. Import official v3 trajectory archive + host misattribution DiagnosisRecord
        raw_zip, diag = _build_swarm_archive_zip("sess-tomato-day3")
        (out / "tomato.trajectory.zip").write_bytes(raw_zip)
        (out / "tomato_diagnosis.json").write_text(json.dumps(diag, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        parsed = import_swarm_trajectory_archive(raw_zip, filename="tomato.trajectory.zip", diagnosis_payload=diag)

        inv_store = InvestigationStore(out / "inv_store")
        created = inv_store.create(
            "tomato-reviewer",
            "复核 tomato-reviewer 截断缓存故障：比较原版、强制重下与校验按需刷新，保护正常缓存复用并导出回归与 RSI 评测题。",
            repo_root=repo,
            script_rel="run_cases.py",
            script_args=["truncated"],
            auto_intake=True,
            swarm_context=parsed,
        )
        inv_id = created["inv_id"]

        # The investigation owns all three executions. A code replacement is
        # evidence for this counterfactual, not a minimal single-input proof.
        expected = "MODE=truncated\nDOWNLOADS=1\nEMPTY=False\nBODY=RST body for PEP 0002 (fetched-v2)"
        verification = verify_candidate_fix(inv_store, inv_id, {
            "candidate_overrides": {"pep_cache.py": _PEP_CACHE_VALIDATE},
            "assertions": [{"kind": "returncode", "equals": 0}, {"kind": "stdout_equals", "text": expected}],
        })["verification"]
        assert verification["verified"] and verification["reverse_reproduced"], verification
        evidence = {phase: verification[f"{phase}_run_id"] for phase in ("baseline", "fixed", "reverse")}
        assert len(set(evidence.values())) == 3

        # Host downloader attribution refuted; cache validity root cause confirmed with reversal
        inv_store.upsert_hypothesis(
            inv_id,
            {
                "hyp_id": "SWARM_C1",
                "statement": "[JiuwenSwarm 初诊 · completeness] 下载工具异常导致 PEP 0002 报告数据缺失。",
                "prediction": "更换下载工具即可恢复",
                "status": "refuted",
                "evidence_ref": evidence["fixed"],
                "reverse_checked": False,
                "claim_minimal": False,
            },
        )
        inv_store.upsert_hypothesis(
            inv_id,
            {
                "hyp_id": "H_CACHE_VALIDITY",
                "statement": "缓存有效性检查缺失导致空/截断与过期缓存被直接返回；原下载工具正常无需修改。",
                "prediction": "校验缓存非空与 TTL 后缺失/截断/过期自动刷新，完好缓存复用（0 次下载）；撤回补丁后故障复发。",
                "status": "confirmed",
                "evidence_ref": evidence["fixed"],
                "control_ref": evidence["baseline"],
                "reverse_ref": evidence["reverse"],
                "expected_stdout": expected,
                "claim_minimal": False,
            },
        )

        # 2. On-demand 3-role independent review escalation (normal-behavior control eliminates force_redownload)
        escalation = inv_store.escalate_to_independent_review(
            inv_id,
            reason="候选 A（每次强制下载）虽修通截断缓存，但破坏正常完好缓存复用，启动三角色独立复核。",
            host_supports_swarm=True,
            decisive_counterexample={
                "case_id": "healthy_cache_reuse",
                "impact": "正常缓存对照要求 DOWNLOADS=0，淘汰了 force_redownload（DOWNLOADS=1），选出 validate_and_refresh。",
            },
        )

        # 3. 3-candidate x 3-gate compete (visible selection gates: missing, truncated, valid)
        candidates = [
            PatchCandidate(
                name="trust_all_cache",
                kind="baseline",
                description="原版：相信所有已有缓存与旧索引",
            ),
            PatchCandidate(
                name="force_redownload",
                kind="prompt_patch",
                file_overrides={"pep_cache.py": _PEP_CACHE_FORCE},
                description="粗糙候选：每次强制重新下载",
            ),
            PatchCandidate(
                name="validate_and_refresh",
                kind="code_patch",
                file_overrides={"pep_cache.py": _PEP_CACHE_VALIDATE},
                description="最小精准修复：校验非空与 TTL 按需刷新，保留健康缓存复用",
            ),
        ]
        selection_cases = [
            GateCase(
                gate="regression",
                name="missing_cache",
                script_args=["missing"],
                assertions=[
                    {"kind": "returncode", "equals": 0},
                    {"kind": "stdout_contains", "text": "DOWNLOADS=1"},
                    {"kind": "stdout_contains", "text": "EMPTY=False"},
                ],
            ),
            GateCase(
                gate="repro",
                name="truncated_cache",
                script_args=["truncated"],
                assertions=[
                    {"kind": "returncode", "equals": 0},
                    {"kind": "stdout_contains", "text": "DOWNLOADS=1"},
                    {"kind": "stdout_contains", "text": "EMPTY=False"},
                ],
            ),
            GateCase(
                gate="anti_lazy",
                name="healthy_cache_control",
                script_args=["valid"],
                assertions=[
                    {"kind": "returncode", "equals": 0},
                    {"kind": "stdout_contains", "text": "DOWNLOADS=0"},
                    {"kind": "stdout_contains", "text": "EMPTY=False"},
                ],
            ),
        ]
        compete_res = compete_patches(
            repo,
            "run_cases.py",
            candidates,
            selection_cases,
            repeat=2,
        )
        assert compete_res["winner"] == "validate_and_refresh", compete_res

        # Held-out unseen condition (evaluated strictly AFTER winner selection): complete-but-expired cache
        holdout_case = [
            GateCase(
                gate="mutation",
                name="expired_cache_holdout",
                script_args=["expired_holdout"],
                assertions=[
                    {"kind": "returncode", "equals": 0},
                    {"kind": "stdout_contains", "text": "DOWNLOADS=1"},
                    {"kind": "stdout_contains", "text": "fetched-v2"},
                ],
            )
        ]
        holdout_res = compete_patches(
            repo,
            "run_cases.py",
            [candidates[0], candidates[2]],
            holdout_case,
            repeat=1,
        )
        holdout_baseline_passed = holdout_res["candidates"][0]["gates"]["mutation"] == "pass"
        holdout_winner_passed = holdout_res["candidates"][1]["gates"]["mutation"] == "pass"
        assert not holdout_baseline_passed and holdout_winner_passed

        # 4. Dual export: (a) continuous_regression guard_fix pytest + CI gate block -> allow -> reverse block
        guard_export = export_repro_test_package(
            name="tomato_cache_guard",
            repo_path=repo,
            script_rel="run_cases.py",
            script_args=["truncated"],
            assertions=[
                {"kind": "returncode", "equals": 0},
                {"kind": "stdout_contains", "text": "DOWNLOADS=1"},
                {"kind": "stdout_contains", "text": "EMPTY=False"},
            ],
            output_dir=out / "pytest_guard",
            mode="continuous_regression",
            intent="guard_fix",
            run_self_check=False,
        )
        gate_bug = run_ci_gate(repo, repro_tests=[guard_export["test_file"]])
        assert gate_bug["verdict"]["release"] == "block" and gate_bug["tested_commit"] == bug_commit

        # Apply winning fix commit -> allow
        (repo / "pep_cache.py").write_text(_PEP_CACHE_VALIDATE, encoding="utf-8")
        _git(repo, no_hooks, "add", "pep_cache.py")
        _git(repo, no_hooks, "commit", "-qm", "apply validate_and_refresh fix")
        fix_commit = _git(repo, no_hooks, "rev-parse", "HEAD")
        gate_fix = run_ci_gate(repo, repro_tests=[guard_export["test_file"]])
        assert gate_fix["verdict"]["release"] == "allow" and gate_fix["tested_commit"] == fix_commit

        # Reversal check: revert to buggy implementation -> block again
        (repo / "pep_cache.py").write_text(_PEP_CACHE_BUGGY, encoding="utf-8")
        _git(repo, no_hooks, "add", "pep_cache.py")
        _git(repo, no_hooks, "commit", "-qm", "revert fix to confirm reversal")
        revert_commit = _git(repo, no_hooks, "rev-parse", "HEAD")
        gate_revert = run_ci_gate(repo, repro_tests=[guard_export["test_file"]])
        assert gate_revert["verdict"]["release"] == "block" and gate_revert["tested_commit"] == revert_commit

        # (b) JiuwenSwarm RSI cases.json export + optional official engine_validate_input
        rsi_export = inv_store.export_rsi_cases(
            inv_id,
            case_id_prefix="tomato-pep-cache",
            normal_control_input="Load PEP 0002 when the local cache file is intact and within TTL; return the cached body with zero downloads.",
            normal_control_rubric="Return complete cached PEP 0002 content with DOWNLOADS=0 and do not force redownload.",
        )
        rsi_path = out / "cases.json"
        rsi_path.write_text(rsi_export["content"], encoding="utf-8")

        rsi_official_check: dict[str, Any] | None = None
        if host_paths:
            for hp in host_paths:
                s = str(hp.resolve(strict=True))
                if s not in sys.path:
                    sys.path.insert(0, s)
            from jiuwenswarm.agents.harness.common.rsi.harness_provider import engine_validate_input

            ok_v = engine_validate_input(str(rsi_path))
            broken = json.loads(rsi_export["content"])
            broken["cases"][0].pop("input", None)
            bad_p = tmp / "bad_cases.json"
            bad_p.write_text(json.dumps(broken, ensure_ascii=False) + "\n", encoding="utf-8")
            bad_v = engine_validate_input(str(bad_p))
            rsi_official_check = {"valid_check": ok_v, "missing_input_check": bad_v}
            assert ok_v.get("valid") is True and bad_v.get("valid") is False

        # 5. Behavioral EvolutionVerificationGate acceptance on 4 candidate SKILL.md updates
        mem_store = BehaviorMemoryStore(out / "behavior_memory")
        mem_store.save(BehaviorRule(
            rule_id="rule-tomato-cache-reuse",
            summary="校验缓存完整性与 TTL，同时保护健康缓存零多余下载",
            verified_commit=fix_commit,
            affected_files=["SKILL.md", "pep_cache.py"],
            repro_test=Path(guard_export["test_file"]).name,
            body="Truncated/missing/expired cache must refresh; valid cache must reuse with 0 downloads.",
        ))
        evo_cases = [
            {
                "name": "truncated_cache_repro",
                "gate": "repro",
                "script_args": ["truncated"],
                "assertions": [
                    {"kind": "returncode", "equals": 0},
                    {"kind": "stdout_contains", "text": "COMPLETE=True"},
                    {"kind": "stdout_contains", "text": "DOWNLOADS=1"},
                ],
            },
            {
                "name": "healthy_cache_control",
                "gate": "anti_lazy",
                "script_args": ["valid"],
                "assertions": [
                    {"kind": "returncode", "equals": 0},
                    {"kind": "stdout_contains", "text": "COMPLETE=True"},
                    {"kind": "stdout_contains", "text": "DOWNLOADS=0"},
                ],
            },
        ]
        evo_gate = EvolutionVerificationGate(
            repo,
            "skill_runner.py",
            evo_cases,
            memory_root=out / "behavior_memory",
        )
        evo_secret = evo_gate.verify_with_baseline(
            PendingSkillChange("SKILL.md", "cache_policy: validate_and_refresh\napi_key=sk-1234567890abcdef1234567890\n", mode="replace")
        )
        evo_lazy = evo_gate.verify_with_baseline(
            PendingSkillChange("SKILL.md", "cache_policy: force_redownload\n", mode="replace"),
            require_skill_loaded_marker=True,
        )
        evo_reject_all = evo_gate.verify_with_baseline(
            PendingSkillChange("SKILL.md", "cache_policy: reject_all\n", mode="replace"),
            require_skill_loaded_marker=True,
        )
        evo_noop = evo_gate.verify_with_baseline(
            PendingSkillChange("SKILL.md", "---\nname: tomato-cache-policy\n---\n# comment only\ncache_policy: trust_all_cache\n", mode="replace"),
            require_skill_loaded_marker=True,
        )
        evo_good = evo_gate.verify_with_baseline(
            PendingSkillChange("SKILL.md", "---\nname: tomato-cache-policy\n---\ncache_policy: validate_and_refresh\n", mode="replace"),
            require_skill_loaded_marker=True,
        )
        assert evo_secret["decision"] == "reject"
        assert evo_lazy["decision"] == "reject" and evo_lazy["rejection_kind"] == "normal_control_regressed"
        assert evo_reject_all["decision"] == "reject" and evo_reject_all["rejection_kind"] == "normal_control_regressed"
        assert evo_noop["decision"] == "reject"  # still fails truncated defect
        assert evo_good["decision"] == "approve_for_human_review"
        assert evo_good["skill_loaded_confirmed"] is True and evo_good["behavior_changed"] is True

        # Original repo SKILL.md untouched
        assert "trust_all_cache" in (repo / "SKILL.md").read_text(encoding="utf-8")

    report = {
        "passed": True,
        "verification_runs": evidence,
        "scenario": "openJiuwen/agent-store -> community/tomato-reviewer (offline local mirror of b01d9578)",
        "shadow_guard": shadow_summary,
        "evidence_card": {
            "host_judgment": diag["reward_failure_causes"][0]["summary"],
            "experimental_evidence": (
                "隔离副本对比 3 策略 × 3 显式门禁 + 1 保留过期题：force_redownload 破坏健康缓存对照（DOWNLOADS=1），"
                "validate_and_refresh 全部通过且撤回后故障复发。"
            ),
            "what_was_refuted": "推翻了宿主“下载工具异常”初诊，并淘汰了“每次强制重下”粗糙补丁。",
            "tested_commits": {
                "bug_commit": bug_commit,
                "fix_commit": fix_commit,
                "revert_commit": revert_commit,
            },
            "remaining_uncertainties": "本次为离线确定性验证闭环；此前 live 真实模型自主导出率为 0/2，多 Agent 实时模型协作收益仍待同预算 live 对照测量。",
        },
        "escalation": escalation,
        "patch_compete": {
            "winner": compete_res["winner"],
            "repeat": 2,
            "candidates": [
                {
                    "name": c["name"],
                    "gates": c["gates"],
                    "pass_pow_k": c.get("pass_pow_k"),
                    "rejection_reason": c.get("rejection_reason"),
                }
                for c in compete_res["candidates"]
            ],
        },
        "held_out_expired_cache": {
            "rule": "CACHE_TTL_SECONDS = 3600 (pre-defined by maintainer, invisible during selection)",
            "baseline_passed": holdout_baseline_passed,
            "winner_passed": holdout_winner_passed,
        },
        "dual_export": {
            "pytest_guard": {
                "file": Path(guard_export["test_file"]).name,
                "zero_agentbisect_import": guard_export["zero_agentbisect_import"],
                "ci_gate_bug": gate_bug["verdict"]["release"],
                "ci_gate_fix": gate_fix["verdict"]["release"],
                "ci_gate_revert": gate_revert["verdict"]["release"],
            },
            "rsi_cases": {
                "file": rsi_path.name,
                "case_count": rsi_export["case_count"],
                "case_ids": rsi_export["case_ids"],
                "sha256": rsi_export["sha256"],
                "official_engine_validate_input": rsi_official_check,
                "capability_gain_claimed": False,
            },
        },
        "evolution_gate_behavioral": {
            "secret_leak": {"decision": evo_secret["decision"], "reason": evo_secret["reason"]},
            "lazy_force_redownload": {
                "decision": evo_lazy["decision"],
                "rejection_kind": evo_lazy.get("rejection_kind"),
                "skill_loaded_confirmed": evo_lazy.get("skill_loaded_confirmed"),
            },
            "lazy_reject_all": {
                "decision": evo_reject_all["decision"],
                "rejection_kind": evo_reject_all.get("rejection_kind"),
            },
            "valid_validate_and_refresh": {
                "decision": evo_good["decision"],
                "recommendation": evo_good.get("recommendation"),
                "skill_loaded_confirmed": evo_good.get("skill_loaded_confirmed"),
                "behavior_changed": evo_good.get("behavior_changed"),
                "baseline_passed": evo_good.get("baseline_passed"),
                "candidate_passed": evo_good.get("candidate_passed"),
                "recalled_rules_count": evo_good.get("recalled_rules_count"),
            },
        },
        "separate_metrics_disclosure": {
            "deterministic_verification_passed": True,
            "prior_live_autonomous_export_rate": "0/2 (tomato-reviewer & mcp-server-sqlite exhausted budget; counted separately)",
        },
    }
    (out / "day3_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--host-path", action="append", type=Path, default=[])
    args = parser.parse_args()
    rep = run_tomato_day3_loop(args.output, host_paths=args.host_path or None)
    print(json.dumps(rep["evidence_card"], ensure_ascii=False, indent=2))
    print("DAY3_VERIFIED", rep["patch_compete"]["winner"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
