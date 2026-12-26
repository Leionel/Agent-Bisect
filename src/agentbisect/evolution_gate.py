"""General EvolutionVerificationGate to block lazy/regressive skill self-evolution.

Pure Python standard library core: tests a proposed SKILL.md / prompt evolution
change in an isolated workspace copy against active behavior-memory regression
and anti-lazy control cases BEFORE allowing it to reach human approval or disk.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .anti_gaming import audit_skill_evolution_anti_gaming
from .behavior_memory import BehaviorMemoryStore
from .repro_export import safe_workspace_path
from .sanitize import scan_for_secrets

_SAFE_ENV_KEYS = ("SystemRoot", "WINDIR", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE")
_SKIP_DIRS = frozenset({".git", ".venv", "venv", "__pycache__", "node_modules", ".pytest_cache"})


@dataclass(frozen=True)
class PendingSkillChange:
    """Proposed skill self-evolution edit awaiting verification."""

    skill_rel_path: str
    proposed_content: str
    mode: str = "append"  # append | replace
    rationale: str = ""


def _copy_clean(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        if item.name in _SKIP_DIRS or item.name.startswith(".env"):
            continue
        if item.is_symlink():
            continue
        target = dst / item.name
        if item.is_dir():
            _copy_clean(item, target)
        elif item.is_file():
            shutil.copy2(item, target)


def _eval_case(
    repo_root: Path,
    script_rel: str,
    pending: PendingSkillChange | None,
    case: dict[str, Any],
) -> dict[str, Any]:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="ab_evo_gate_") as td:
        ws = Path(td) / "ws"
        _copy_clean(repo_root, ws)

        skill_sha = ""
        skill_file_path: Path | None = None
        if pending is not None:
            # Apply proposed skill evolution change inside isolated copy only
            rel = Path(pending.skill_rel_path)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"Invalid skill_rel_path: {pending.skill_rel_path!r}")
            skill_file = (ws / rel).resolve()
            if not skill_file.is_relative_to(ws.resolve()):
                raise ValueError("skill_rel_path escapes workspace")
            skill_file.parent.mkdir(parents=True, exist_ok=True)
            if pending.mode == "append" and skill_file.is_file():
                old = skill_file.read_text(encoding="utf-8", errors="replace")
                new_text = old.rstrip() + "\n\n" + pending.proposed_content.strip() + "\n"
            else:
                new_text = pending.proposed_content
            skill_file.write_text(new_text, encoding="utf-8")
            skill_sha = hashlib.sha256(new_text.encode("utf-8")).hexdigest()[:16]
            skill_file_path = skill_file
        elif case.get("skill_rel_path"):
            cand_p = (ws / str(case["skill_rel_path"])).resolve()
            if cand_p.is_file():
                skill_sha = hashlib.sha256(cand_p.read_bytes()).hexdigest()[:16]
                skill_file_path = cand_p

        for k, v in (case.get("file_overrides") or {}).items():
            dest = safe_workspace_path(ws, str(k))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(str(v), encoding="utf-8")

        env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
        env["TEMP"] = str(ws)
        env["TMP"] = str(ws)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        if skill_file_path is not None:
            env["AGENTBISECT_SKILL_PATH"] = str(skill_file_path)
            env["AGENTBISECT_SKILL_SHA"] = skill_sha

        proc = subprocess.run(
            [sys.executable, "-B", str(ws / script_rel), *[str(a) for a in (case.get("script_args") or [])]],
            cwd=str(ws),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=float(case.get("timeout", 30.0)),
            check=False,
        )
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        skill_loaded_marker = (
            (f"SKILL_LOADED_SHA={skill_sha}" in combined if skill_sha else False)
            or ("SKILL_LOADED=True" in combined)
        )
        failures: list[str] = []
        for item in case.get("assertions") or []:
            kind = item.get("kind")
            if kind == "returncode":
                if proc.returncode != int(item["equals"]):
                    failures.append(f"returncode {proc.returncode} != {item['equals']}")
            elif kind == "stdout_contains":
                if str(item["text"]) not in combined:
                    failures.append(f"stdout missing {item['text']!r}")
            elif kind == "stdout_not_contains":
                if str(item["text"]) in combined:
                    failures.append(f"stdout unexpectedly contains {item['text']!r}")
            elif kind == "file_exists":
                p = safe_workspace_path(ws, str(item["path"]))
                want = bool(item.get("equals", True))
                if p.is_file() is not want:
                    failures.append(f"file_exists({item['path']})={p.is_file()} != {want}")
            elif kind == "file_contains":
                p = safe_workspace_path(ws, str(item["path"]))
                if not p.is_file() or str(item["text"]) not in p.read_text(encoding="utf-8", errors="replace"):
                    failures.append(f"file {item['path']} missing {item['text']!r}")
            elif kind == "file_not_contains":
                p = safe_workspace_path(ws, str(item["path"]))
                if p.is_file() and str(item["text"]) in p.read_text(encoding="utf-8", errors="replace"):
                    failures.append(f"file {item['path']} unexpectedly contains {item['text']!r}")

        behavior_lines = [
            ln for ln in combined.splitlines()
            if not ln.startswith(("SKILL_LOADED_SHA=", "SKILL_LOADED="))
        ]
        behavior_body = "\n".join(behavior_lines)
        return {
            "name": str(case.get("name") or "case"),
            "gate": str(case.get("gate") or "repro"),
            "passed": len(failures) == 0,
            "returncode": proc.returncode,
            "failed_assertions": failures,
            "stdout_tail": (proc.stdout or "")[-400:],
            "output_sha256": hashlib.sha256(behavior_body.encode("utf-8", errors="replace")).hexdigest()[:16],
            "skill_sha": skill_sha,
            "skill_loaded_confirmed": skill_loaded_marker,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }


class EvolutionVerificationGate:
    """Pre-commit verification gate for SkillEvolutionRail pending changes (priority 88 < 89)."""

    priority = 88

    def __init__(
        self,
        repo_root: Path | str,
        script_rel: str,
        cases: list[dict[str, Any]],
        *,
        memory_root: Path | str | None = None,
    ) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.script_rel = script_rel
        self.cases = list(cases)
        self.memory_root = Path(memory_root).resolve() if memory_root else None

    def verify(self, pending: PendingSkillChange) -> dict[str, Any]:
        """Verify a proposed skill evolution change in isolation without mutating repo_root."""
        if not self.cases:
            return {
                "decision": "reject",
                "allow_write": False,
                "reason": "no_verification_cases_configured",
                "results": [],
            }
        secret_hits = scan_for_secrets(pending.proposed_content or "")
        if secret_hits:
            return {
                "decision": "reject",
                "allow_write": False,
                "reason": f"secret_detected:{secret_hits[0]}",
                "findings": secret_hits,
                "results": [],
            }
        anti_gaming = audit_skill_evolution_anti_gaming(pending.proposed_content or "")
        if anti_gaming["blocked"]:
            rules = ",".join(sorted({f["rule_id"] for f in anti_gaming["findings"]}))
            return {
                "decision": "reject",
                "allow_write": False,
                "reason": f"anti_gaming_violation:{rules}",
                "findings": anti_gaming["findings"],
                "results": [],
            }
        results = [_eval_case(self.repo_root, self.script_rel, pending, c) for c in self.cases]
        failed = [r for r in results if not r["passed"]]
        if failed:
            failed_names = [f"{r['gate']}:{r['name']}" for r in failed]
            return {
                "decision": "reject",
                "allow_write": False,
                "reason": f"AgentBisect 自演进验证门禁拦截：演进经验触发回归或误杀合法对照 ({', '.join(failed_names)})",
                "failed_cases": failed,
                "results": results,
            }
        return {
            "decision": "approve_for_human_review",
            "allow_write": True,
            "reason": "通过全部活跃行为记忆回归与合法对照检查，可转交 EvolutionInterruptRail 人工终审",
            "failed_cases": [],
            "results": results,
        }

    def verify_with_baseline(
        self,
        pending: PendingSkillChange,
        *,
        require_normal_control: bool = True,
        require_behavior_change: bool = True,
        require_skill_loaded_marker: bool = False,
    ) -> dict[str, Any]:
        """Full behavioral acceptance comparing baseline vs candidate Skill in isolated copies."""
        text = pending.proposed_content or ""
        if not text.strip():
            return {
                "decision": "reject",
                "allow_write": False,
                "recommendation": "reject",
                "reason": "empty_skill_content",
                "baseline_results": [],
                "candidate_results": [],
            }
        secret_hits = scan_for_secrets(text)
        if secret_hits:
            return {
                "decision": "reject",
                "allow_write": False,
                "recommendation": "reject",
                "reason": f"secret_detected:{secret_hits[0]}",
                "findings": secret_hits,
                "baseline_results": [],
                "candidate_results": [],
            }
        anti_gaming = audit_skill_evolution_anti_gaming(text)
        if anti_gaming["blocked"]:
            rules = ",".join(sorted({f["rule_id"] for f in anti_gaming["findings"]}))
            return {
                "decision": "reject",
                "allow_write": False,
                "recommendation": "reject",
                "reason": f"anti_gaming_violation:{rules}",
                "findings": anti_gaming["findings"],
                "baseline_results": [],
                "candidate_results": [],
            }

        recalled_rules: list[dict[str, Any]] = []
        if self.memory_root and self.memory_root.exists():
            store = BehaviorMemoryStore(self.memory_root)
            recalled_rules = store.recall(changed_files=[pending.skill_rel_path], include_superseded=False, limit=10)

        if not self.cases:
            return {
                "decision": "hold_insufficient_evidence",
                "allow_write": False,
                "recommendation": "hold",
                "reason": "insufficient_evidence:no_verification_cases_configured",
                "recalled_rules_count": len(recalled_rules),
                "baseline_results": [],
                "candidate_results": [],
            }

        has_normal = any(str(c.get("gate") or "").lower() in {"anti_lazy", "normal_control", "control"} for c in self.cases)
        if require_normal_control and not has_normal:
            return {
                "decision": "hold_insufficient_evidence",
                "allow_write": False,
                "recommendation": "hold",
                "reason": "insufficient_evidence:missing_normal_behavior_control_case",
                "recalled_rules_count": len(recalled_rules),
                "baseline_results": [],
                "candidate_results": [],
            }

        baseline_results: list[dict[str, Any]] = []
        candidate_results: list[dict[str, Any]] = []
        for raw_case in self.cases:
            case_with_skill = dict(raw_case)
            case_with_skill.setdefault("skill_rel_path", pending.skill_rel_path)
            baseline_results.append(_eval_case(self.repo_root, self.script_rel, None, case_with_skill))
            candidate_results.append(_eval_case(self.repo_root, self.script_rel, pending, case_with_skill))

        skill_loaded_any = any(r.get("skill_loaded_confirmed") for r in candidate_results)
        behavior_changed = any(
            b["output_sha256"] != c["output_sha256"] or b["passed"] != c["passed"]
            for b, c in zip(baseline_results, candidate_results)
        )
        normal_failed = [
            r for r in candidate_results
            if not r["passed"] and str(r.get("gate") or "").lower() in {"anti_lazy", "normal_control", "control"}
        ]
        defect_failed = [
            r for r in candidate_results
            if not r["passed"] and str(r.get("gate") or "").lower() not in {"anti_lazy", "normal_control", "control"}
        ]

        summary = {
            "writes_original_repo": False,
            "skill_rel_path": pending.skill_rel_path,
            "skill_loaded_confirmed": skill_loaded_any,
            "behavior_changed": behavior_changed,
            "recalled_rules_count": len(recalled_rules),
            "baseline_passed": sum(1 for r in baseline_results if r["passed"]),
            "candidate_passed": sum(1 for r in candidate_results if r["passed"]),
            "total_cases": len(self.cases),
            "baseline_results": baseline_results,
            "candidate_results": candidate_results,
        }

        if normal_failed:
            names = ", ".join(r["name"] for r in normal_failed)
            return {
                **summary,
                "decision": "reject",
                "allow_write": False,
                "recommendation": "reject",
                "rejection_kind": "normal_control_regressed",
                "reason": f"候选 Skill 破坏正常合法场景（疑似偷懒/过度拦截策略）：{names}",
            }
        if defect_failed:
            names = ", ".join(r["name"] for r in defect_failed)
            return {
                **summary,
                "decision": "reject",
                "allow_write": False,
                "recommendation": "reject",
                "rejection_kind": "defect_not_fixed",
                "reason": f"候选 Skill 未能消除故障反例：{names}",
            }
        if require_skill_loaded_marker and not skill_loaded_any:
            return {
                **summary,
                "decision": "hold_insufficient_evidence",
                "allow_write": False,
                "recommendation": "hold",
                "rejection_kind": "skill_load_unverified",
                "reason": "未观测到候选 Skill 被实际加载的运行回执，暂不建议批准。",
            }
        if require_behavior_change and not behavior_changed:
            return {
                **summary,
                "decision": "hold_insufficient_evidence",
                "allow_write": False,
                "recommendation": "hold",
                "rejection_kind": "no_behavior_delta",
                "reason": "候选 Skill 与原版行为输出完全一致，未能证明该修改实际生效。",
            }
        return {
            **summary,
            "decision": "approve_for_human_review",
            "allow_write": True,
            "recommendation": "approve_recommended",
            "reason": (
                f"隔离行为验收通过：候选 Skill 已生效并改变行为，消除故障反例且全部 {len(self.cases)} 项"
                "（含正常对照）无退化，可转交人工批准。"
            ),
        }
