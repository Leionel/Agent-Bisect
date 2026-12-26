"""Batch regression suite runner, health trend history, and incident postmortem generator.

Pure Python standard library (zero openJiuwen import).
Discovers exported standalone zero-AgentBisect-import pytest suites across investigations
and L4 patch competitions, tracks pass-rate history in `suite_runs.jsonl`, and produces
sanitized Markdown postmortems with deterministic recurrence fingerprints.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .postmortem import build_unified_postmortem, compute_incident_fingerprint
from .sanitize import sanitize_text


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class RegressionSuiteRunner:
    """Discovers and executes standalone exported pytest regression suites in isolation."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()
        self.history_path = self.root / "suite_runs.jsonl"

    def discover_tests(self, extra_tests: list[Path | str] | None = None) -> list[Path]:
        """Read-only discovery of exported standalone pytest files."""
        found: list[Path] = []
        seen: set[Path] = set()
        patterns = (
            "sdk_store/investigations/*/exports/test_*.py",
            "sdk_store/investigations/*/exports/*/test_*.py",
            "patch_competes/*_export/test_*.py",
            "exports/test_*.py",
        )
        for pat in patterns:
            for fp in sorted(self.root.glob(pat)):
                rp = fp.resolve()
                if rp.is_file() and rp not in seen:
                    if "EXPORT_MODE = 'continuous_regression'" in rp.read_text(encoding="utf-8", errors="replace"):
                        continue
                    seen.add(rp)
                    found.append(rp)
        for raw in extra_tests or []:
            rp = Path(raw).resolve()
            if rp.is_file() and rp not in seen:
                seen.add(rp)
                found.append(rp)
        return found

    def list_history(self, limit: int = 12) -> list[dict[str, Any]]:
        """Read-only history load; never creates files or directories."""
        if not self.history_path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        try:
            for line in self.history_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
        except OSError:
            return []
        return rows[-max(1, int(limit)) :]

    def run_suite(
        self,
        *,
        extra_tests: list[Path | str] | None = None,
        timeout_per_test: int = 90,
    ) -> dict[str, Any]:
        tests = self.discover_tests(extra_tests)
        prior_hist = self.list_history(limit=1)
        prev_status: dict[str, bool] = {}
        if prior_hist:
            for row in prior_hist[-1].get("tests") or []:
                if isinstance(row, dict) and row.get("name"):
                    prev_status[str(row["name"])] = bool(row.get("passed"))

        t0 = time.perf_counter()
        results: list[dict[str, Any]] = []
        for tf in tests:
            item_t0 = time.perf_counter()
            with tempfile.TemporaryDirectory(prefix="ab_suite_") as empty_cwd:
                cmd = [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "--rootdir",
                    str(tf.parent),
                    "--noconftest",
                    "-o",
                    f"cache_dir={Path(empty_cwd) / '.pytest_cache'}",
                    str(tf),
                ]
                try:
                    cp = subprocess.run(
                        cmd,
                        cwd=empty_cwd,
                        env={k: v for k, v in os.environ.items() if k != "AGENTBISECT_TARGET_REPO"},
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        stdin=subprocess.DEVNULL,
                        timeout=timeout_per_test,
                        check=False,
                    )
                    rc = cp.returncode
                    tail, _ = sanitize_text((cp.stdout + "\n" + cp.stderr).strip()[-400:], workspace_root=tf.parent)
                except subprocess.TimeoutExpired:
                    rc = 124
                    tail = f"timeout after {timeout_per_test}s"
            results.append({
                "name": tf.name,
                "label": f"{tf.parent.parent.name}/{tf.name}",
                "passed": rc == 0,
                "returncode": rc,
                "elapsed_ms": round((time.perf_counter() - item_t0) * 1000.0, 1),
                "detail": tail,
            })

        total = len(results)
        passed = sum(1 for r in results if r["passed"])
        failed = total - passed
        pass_rate = round(passed / total, 4) if total else None
        total_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        newly_failed = sorted(r["name"] for r in results if not r["passed"] and prev_status.get(r["name"]) is True)
        newly_fixed = sorted(r["name"] for r in results if r["passed"] and prev_status.get(r["name"]) is False)

        record = {
            "run_at": _utc_now(),
            "total": total,
            "passed": passed,
            "failed": failed,
            "pass_rate": pass_rate,
            "elapsed_ms": total_ms,
            "newly_failed": newly_failed,
            "newly_fixed": newly_fixed,
            "tests": results,
        }
        self.root.mkdir(parents=True, exist_ok=True)
        with self.history_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

        return {
            "current": record,
            "discovered_tests": [str(t.name) for t in tests],
            "history": self.list_history(limit=12),
        }


def build_postmortem_markdown(
    inv_detail: dict[str, Any],
    *,
    all_investigations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Generate a sanitized, Git-Issue-ready Markdown incident postmortem with recurrence stats."""
    return build_unified_postmortem(inv_detail, all_investigations=all_investigations)
