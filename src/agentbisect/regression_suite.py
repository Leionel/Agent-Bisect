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


def compute_incident_fingerprint(inv_meta: dict[str, Any]) -> str:
    """Compute a deterministic 12-hex fingerprint to detect recurring incidents across investigations."""
    project = str(inv_meta.get("project") or "default").strip().lower()
    hyps = inv_meta.get("hypotheses") or []
    lead_hyp = next((h for h in hyps if h.get("status") == "confirmed"), None) or (hyps[0] if hyps else {})
    stmt = " ".join(str(lead_hyp.get("statement") or inv_meta.get("question") or "").lower().split())[:100]
    drift_list = (inv_meta.get("intake_brief") or {}).get("drift_suspects") or []
    top_drift = drift_list[0] if drift_list else {}
    sig = f"{project}|{top_drift.get('kind', '')}|{top_drift.get('file', '')}|{stmt}"
    return hashlib.sha256(sig.encode("utf-8")).hexdigest()[:12]


def build_postmortem_markdown(
    inv_detail: dict[str, Any],
    *,
    all_investigations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Generate a sanitized, Git-Issue-ready Markdown incident postmortem with recurrence stats."""
    meta = inv_detail.get("meta") if isinstance(inv_detail.get("meta"), dict) else inv_detail
    inv_id = str(meta.get("inv_id") or "unknown")
    project = str(meta.get("project") or "default")
    fingerprint = compute_incident_fingerprint(meta)

    related: list[str] = []
    for other in all_investigations or []:
        oid = str(other.get("inv_id") or "")
        if not oid or oid == inv_id:
            continue
        if compute_incident_fingerprint(other) == fingerprint:
            related.append(oid)

    recurrence_count = len(related)
    hyps = meta.get("hypotheses") or []
    exports = meta.get("exports") or []
    rules = meta.get("rule_refs") or []
    bisect = meta.get("bisect_result") or {}
    sb = meta.get("step_bisect_result") or {}
    verdict = meta.get("verdict") or {}

    lines = [
        f"# 事故复盘单 · {project} (`{inv_id[:8]}`)",
        "",
        f"- **故障指纹 (Fingerprint)**：`{fingerprint}`",
        f"- **历史同类复发次数**：`{recurrence_count}`" + (f"（关联：{', '.join(x[:8] for x in related[:5])}）" if related else ""),
        f"- **当前状态**：`{meta.get('status', 'open')}`",
        f"- **发布建议**：`{(verdict.get('release') if isinstance(verdict, dict) else None) or 'pending'}`",
        f"- **生成时间**：`{_utc_now()}`",
        "",
        "## 1. 现象摘要",
        "",
        str(meta.get("question") or "未记录问题描述"),
        "",
        "## 2. 假设与反事实证据",
        "",
    ]
    if hyps:
        lines.append("| ID | 状态 | 假设描述 | 关联证据 | 反向核验 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for h in hyps:
            ev = str(h.get("evidence_ref") or "-")[:12]
            rev = "是" if h.get("reverse_checked") else "否"
            stmt = str(h.get("statement") or "").replace("|", "\\|")
            lines.append(f"| `{h.get('hyp_id', '-')}` | `{h.get('status', '-')}` | {stmt} | `{ev}` | {rev} |")
    else:
        lines.append("暂无假设账本记录。")
    lines.append("")

    if bisect or sb:
        lines.append("## 3. 双层 $O(\\log N)$ 二分定位")
        lines.append("")
        if bisect:
            lines.append(
                f"- **Git 提交二分**：状态 `{bisect.get('status')}` · 首个回归提交 `{bisect.get('first_bad_commit') or '-'}` · 探测步数 `{len(bisect.get('probes') or [])}`"
            )
        if sb:
            lines.append(
                f"- **轨迹步级二分**：状态 `{sb.get('status')}` · 污染起点 `第 {sb.get('culprit_step') or '-'} 步 ({sb.get('culprit_label') or ''})` · 分叉次数 `{sb.get('binary_search_forks', 0)}`"
            )
        lines.append("")

    lines.append("## 4. 已导出回归测试与复现命令")
    lines.append("")
    if exports:
        for ex in exports:
            tf = Path(str(ex.get("test_file") or "test_repro.py")).name
            sc = ex.get("self_check") or {}
            lines.append(f"- `{tf}`（空目录自检：`{'通过' if sc.get('passed') else '未通过/未运行'}`）")
        lines.append("")
        lines.append("```powershell")
        lines.append(f"python -m pytest -q {Path(str(exports[-1].get('test_file') or 'test_repro.py')).name}")
        lines.append("```")
    else:
        lines.append("尚未导出独立回归 `pytest`。")
    lines.append("")

    lines.append("## 5. 已沉淀规则条款 (RuleRef)")
    lines.append("")
    if rules:
        for r in rules:
            lines.append(f"- `{r.get('rule_id', '-')}`：{r.get('text', '')}")
    else:
        lines.append("暂无新增人工裁决规则。")
    lines.append("")

    raw_md = "\n".join(lines).strip() + "\n"
    clean_md, _counts = sanitize_text(raw_md, workspace_root=meta.get("repo_root"))
    return {
        "inv_id": inv_id,
        "fingerprint": fingerprint,
        "recurrence_count": recurrence_count,
        "related_inv_ids": related,
        "filename": f"postmortem-{inv_id[:8]}.md",
        "markdown": clean_md,
    }
