"""General EvolutionVerificationGate to block lazy/regressive skill self-evolution.

Pure Python standard library core: tests a proposed SKILL.md / prompt evolution
change in an isolated workspace copy against active behavior-memory regression
and anti-lazy control cases BEFORE allowing it to reach human approval or disk.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
    pending: PendingSkillChange,
    case: dict[str, Any],
) -> dict[str, Any]:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="ab_evo_gate_") as td:
        ws = Path(td) / "ws"
        _copy_clean(repo_root, ws)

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
            skill_file.write_text(old.rstrip() + "\n\n" + pending.proposed_content.strip() + "\n", encoding="utf-8")
        else:
            skill_file.write_text(pending.proposed_content, encoding="utf-8")

        for k, v in (case.get("file_overrides") or {}).items():
            dest = ws / k
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(str(v), encoding="utf-8")

        env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
        env["TEMP"] = str(ws)
        env["TMP"] = str(ws)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"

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
            elif kind == "file_contains":
                p = ws / str(item["path"])
                if not p.is_file() or str(item["text"]) not in p.read_text(encoding="utf-8", errors="replace"):
                    failures.append(f"file {item['path']} missing {item['text']!r}")
            elif kind == "file_not_contains":
                p = ws / str(item["path"])
                if p.is_file() and str(item["text"]) in p.read_text(encoding="utf-8", errors="replace"):
                    failures.append(f"file {item['path']} unexpectedly contains {item['text']!r}")

        return {
            "name": str(case.get("name") or "case"),
            "gate": str(case.get("gate") or "repro"),
            "passed": len(failures) == 0,
            "returncode": proc.returncode,
            "failed_assertions": failures,
            "stdout_tail": (proc.stdout or "")[-250:],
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
    ) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.script_rel = script_rel
        self.cases = list(cases)

    def verify(self, pending: PendingSkillChange) -> dict[str, Any]:
        """Verify a proposed skill evolution change in isolation without mutating repo_root."""
        if not self.cases:
            return {
                "decision": "reject",
                "allow_write": False,
                "reason": "no_verification_cases_configured",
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
