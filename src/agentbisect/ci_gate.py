"""Fail-Closed Agent CI Gate, SARIF 2.1.0 / PR Markdown reporter, doctor, and quickstart.

Pure Python standard library (zero openJiuwen import).
Enforces fail-closed gating (zero executed probes cannot return allow),
repository-relative SARIF paths, and zero secret/tool-argument leakage.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .anti_gaming import audit_repro_test_source
from .behavior_memory import BehaviorMemoryStore
from .bundle import export_html_bundle
from .checks import build_verdict
from .contract_diff import diff_git_contracts
from .intake import scan_repo
from .provenance import build_provenance_receipt
from .sanitize import sanitize_text
from .security_utils import atomic_write_text

SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION = "2.1.0"


def _rel_posix(repo: Path, raw_path: str) -> str:
    text = str(raw_path or "").strip()
    if not text:
        return "."
    p = Path(text)
    if p.is_absolute():
        try:
            return p.resolve().relative_to(repo.resolve()).as_posix()
        except ValueError:
            return p.name
    return text.replace("\\", "/").lstrip("./") or "."


def _git_changed_files(repo: Path) -> list[str]:
    if not (repo / ".git").exists():
        return []
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "diff", "--name-only", "-z", "HEAD~1", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return [path for path in proc.stdout.split("\0") if path]
    except (OSError, subprocess.SubprocessError):
        pass
    return []


def _run_repro_pytest(test_file: Path, repo: Path, *, timeout: int = 120) -> dict[str, Any]:
    tf = test_file.resolve()
    if not tf.is_file():
        return {"test_file": tf.name, "passed": False, "returncode": 2, "detail": "test_file_not_found"}
    with tempfile.TemporaryDirectory(prefix="ab_ci_pytest_") as empty_cwd:
        env = os.environ.copy()
        env["AGENTBISECT_TARGET_REPO"] = str(repo)
        source = tf.read_text(encoding="utf-8", errors="replace")
        if "AgentBisect" in source and "FIXTURE_DIR =" in source and "EXPORT_MODE = 'continuous_regression'" not in source:
            return {"test_file": tf.name, "passed": False, "returncode": 2,
                    "detail": "Archived test only. Re-export for current-project regression."}
        intent_match = re.search(r"""^\s*EXPORT_INTENT\s*=\s*(['"])([^'"]+)\1""", source, re.MULTILINE)
        if intent_match and intent_match.group(2) != "guard_fix":
            return {"test_file": tf.name, "passed": False, "returncode": 2,
                    "detail": f"Test intent={intent_match.group(2)!r} is for reproduction only and cannot authorize release. Re-export with intent='guard_fix'."}
        gaming = audit_repro_test_source(source, filename=tf.name)
        if not gaming.get("passed"):
            rules = ", ".join(sorted({str(f.get("rule_id") or "AB-GAMING") for f in gaming.get("findings") or []}))
            detail, _ = sanitize_text(f"anti_gaming_blocked: {rules}", workspace_root=tf.parent)
            return {
                "test_file": tf.name,
                "passed": False,
                "returncode": 2,
                "detail": detail,
                "anti_gaming_findings": list(gaming.get("findings") or []),
            }
        if importlib.util.find_spec("pytest") is None:
            return {"test_file": tf.name, "passed": False, "returncode": 2, "unavailable": True,
                    "detail": "Missing pytest. Install agentbisect[test] in the CI environment."}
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
            proc = subprocess.run(
                cmd,
                cwd=empty_cwd,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
            detail, _ = sanitize_text((proc.stdout + "\n" + proc.stderr).strip()[-600:], workspace_root=tf.parent)
            return {
                "test_file": tf.name,
                "passed": proc.returncode == 0,
                "returncode": proc.returncode,
                "detail": detail,
            }
        except subprocess.TimeoutExpired:
            return {"test_file": tf.name, "passed": False, "returncode": 124, "detail": "timeout"}


def _rule_token(raw: Any, fallback: str = "FINDING") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(raw or "").strip()).strip("_").upper()
    return cleaned or fallback


def _severity_level(severity: Any) -> str:
    return "error" if str(severity or "warning").lower() in {"high", "error", "critical"} else "warning"


def build_sarif_report(
    repo: Path,
    *,
    drift_suspects: list[dict[str, Any]],
    repro_results: list[dict[str, Any]],
    impacted_rules: list[dict[str, Any]],
    contract_diff: dict[str, Any] | None = None,
    mcp_findings: list[dict[str, Any]] | None = None,
    dna_matches: list[dict[str, Any]] | None = None,
    memory_findings: list[dict[str, Any]] | None = None,
    migration_report: dict[str, Any] | None = None,
    a2a_findings: list[dict[str, Any]] | None = None,
    gaming_findings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a Fail-Closed SARIF 2.1.0 report with repo-relative paths and stable fingerprints."""
    rules_map: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []

    def _ensure_rule(rule_id: str, short_desc: str) -> None:
        if rule_id not in rules_map:
            rules_map[rule_id] = {
                "id": rule_id,
                "name": rule_id,
                "shortDescription": {"text": short_desc},
            }

    for sp in drift_suspects:
        rid = f"AB-DRIFT-{str(sp.get('kind') or 'unknown').upper()}"
        summary, _ = sanitize_text(str(sp.get("summary") or sp.get("reason") or "Spec-vs-Code drift"), workspace_root=repo)
        rel = _rel_posix(repo, str(sp.get("file") or "."))
        line = int(sp.get("line") or 1)
        sev = str(sp.get("severity") or "warning").lower()
        level = "error" if sev in {"high", "error", "critical"} else "warning"
        _ensure_rule(rid, "Spec-vs-Code static drift suspect")
        fp = hashlib.sha256(f"{rid}|{rel}|{line}|{summary[:80]}".encode("utf-8")).hexdigest()[:24]
        results.append({
            "ruleId": rid,
            "level": level,
            "message": {"text": summary},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": rel},
                    "region": {"startLine": max(1, line)},
                }
            }],
            "partialFingerprints": {"agentbisect/v1": fp},
        })

    for rr in repro_results:
        if rr.get("passed"):
            continue
        rid = "AB-REPRO-FAIL"
        _ensure_rule(rid, "Standalone regression test failed")
        rel = _rel_posix(repo, str(rr.get("test_file") or "test_repro.py"))
        msg = f"Regression test {rel} failed (exit={rr.get('returncode')})"
        fp = hashlib.sha256(f"{rid}|{rel}".encode("utf-8")).hexdigest()[:24]
        results.append({
            "ruleId": rid,
            "level": "error",
            "message": {"text": msg},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": rel},
                    "region": {"startLine": 1},
                }
            }],
            "partialFingerprints": {"agentbisect/v1": fp},
        })

    for rule in impacted_rules:
        rid = f"AB-MEM-{str(rule.get('rule_id') or 'RULE')}"
        _ensure_rule(rid, "Cross-version behavioral memory rule impacted by changed files")
        files = rule.get("matched_files") or rule.get("affected_files") or rule.get("files") or ["."]
        rel = _rel_posix(repo, str(files[0]))
        msg, _ = sanitize_text(
            f"Impacted behavioral rule [{rule.get('rule_id')}]: {rule.get('summary') or rule.get('body') or rule.get('rule_text') or ''}",
            workspace_root=repo,
        )
        fp = hashlib.sha256(f"{rid}|{rel}".encode("utf-8")).hexdigest()[:24]
        results.append({
            "ruleId": rid,
            "level": "warning",
            "message": {"text": msg},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": rel},
                    "region": {"startLine": 1},
                }
            }],
            "partialFingerprints": {"agentbisect/v1": fp},
        })

    for item in (contract_diff or {}).get("breaking") or []:
        rid = "AB-CONTRACT-BREAKING"
        _ensure_rule(rid, "Breaking tool contract or side-effect escalation detected")
        rel = _rel_posix(repo, str(item.get("file") or "."))
        line = int(item.get("line") or 1)
        msg, _ = sanitize_text(str(item.get("summary") or "Breaking contract change"), workspace_root=repo)
        fp = hashlib.sha256(f"{rid}|{item.get('kind','')}|{rel}|{line}".encode("utf-8")).hexdigest()[:24]
        results.append({
            "ruleId": rid,
            "level": "error",
            "message": {"text": msg},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": rel},
                    "region": {"startLine": max(1, line)},
                }
            }],
            "partialFingerprints": {"agentbisect/v1": fp},
        })

    for item in mcp_findings or []:
        tok = _rule_token(item.get("kind") or item.get("rule_id") or "FINDING")
        rid = tok if tok.startswith("AB-MCP-") else f"AB-MCP-{tok}"
        _ensure_rule(rid, "MCP tool poisoning, credential leak, or rug-pull finding")
        rel = _rel_posix(repo, str(item.get("file") or item.get("tool") or "."))
        line = max(1, int(item.get("line") or 1))
        msg, _ = sanitize_text(
            str(item.get("detail") or item.get("summary") or item.get("kind") or "MCP audit finding"),
            workspace_root=repo,
        )
        fp = hashlib.sha256(f"{rid}|{rel}|{line}|{msg[:80]}".encode("utf-8")).hexdigest()[:24]
        results.append({
            "ruleId": rid,
            "level": _severity_level(item.get("severity")),
            "message": {"text": msg},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": rel},
                    "region": {"startLine": line},
                }
            }],
            "partialFingerprints": {"agentbisect/v1": fp},
        })

    for item in dna_matches or []:
        tok = _rule_token(item.get("dna_id") or item.get("rule_id") or "MATCH")
        rid = tok if tok.startswith("AB-DNA-") else f"AB-DNA-{tok}"
        _ensure_rule(rid, "AST Incident DNA vaccine match")
        rel = _rel_posix(repo, str(item.get("file") or "."))
        line = max(1, int(item.get("line") or 1))
        raw_msg = item.get("evidence") or item.get("title") or item.get("summary") or item.get("detail") or rid
        msg, _ = sanitize_text(str(raw_msg), workspace_root=repo)
        fp = hashlib.sha256(f"{rid}|{rel}|{line}|{msg[:80]}".encode("utf-8")).hexdigest()[:24]
        results.append({
            "ruleId": rid,
            "level": _severity_level(item.get("severity")),
            "message": {"text": msg},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": rel},
                    "region": {"startLine": line},
                }
            }],
            "partialFingerprints": {"agentbisect/v1": fp},
        })

    for item in memory_findings or []:
        tok = _rule_token(item.get("rule_id") or item.get("dimension") or item.get("kind") or "GUARD")
        rid = tok if tok.startswith("AB-MEM-") else f"AB-MEM-{tok}"
        _ensure_rule(rid, "Memory guard or dreaming verification alert")
        rel = _rel_posix(repo, str(item.get("file") or item.get("memory_id") or "."))
        line = max(1, int(item.get("line") or 1))
        raw_msg = item.get("detail") or item.get("summary") or item.get("reason") or rid
        msg, _ = sanitize_text(str(raw_msg), workspace_root=repo)
        fp = hashlib.sha256(f"{rid}|{rel}|{line}|{msg[:80]}".encode("utf-8")).hexdigest()[:24]
        results.append({
            "ruleId": rid,
            "level": _severity_level(item.get("severity")),
            "message": {"text": msg},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": rel},
                    "region": {"startLine": line},
                }
            }],
            "partialFingerprints": {"agentbisect/v1": fp},
        })

    if isinstance(migration_report, dict):
        mig_verdict = str(migration_report.get("verdict") or "").strip()
        if mig_verdict and mig_verdict != "safe_to_migrate":
            tok = _rule_token(mig_verdict)
            rid = tok if tok.startswith("AB-MIGRATE-") else f"AB-MIGRATE-{tok}"
            _ensure_rule(rid, "Model or prompt migration radar regression/instability verdict")
            level = "error" if mig_verdict == "block_regression" else "warning"
            reasons = [str(r) for r in (migration_report.get("reasons") or [])[:5]]
            raw_msg = f"Migration verdict={mig_verdict}" + (f": {', '.join(reasons)}" if reasons else "")
            msg, _ = sanitize_text(raw_msg, workspace_root=repo)
            fp = hashlib.sha256(f"{rid}|{mig_verdict}|{msg[:80]}".encode("utf-8")).hexdigest()[:24]
            results.append({
                "ruleId": rid,
                "level": level,
                "message": {"text": msg},
                "locations": [{
                    "physicalLocation": {
                        "artifactLocation": {"uri": "."},
                        "region": {"startLine": 1},
                    }
                }],
                "partialFingerprints": {"agentbisect/v1": fp},
            })

    for item in a2a_findings or []:
        tok = _rule_token(item.get("kind") or item.get("rule_id") or "FINDING")
        rid = tok if tok.startswith("AB-A2A-") else f"AB-A2A-{tok}"
        _ensure_rule(rid, "A2A Agent Card security audit finding (OWASP ASI07)")
        rel = _rel_posix(repo, str(item.get("file") or item.get("field") or "."))
        line = max(1, int(item.get("line") or 1))
        msg, _ = sanitize_text(
            str(item.get("detail") or item.get("summary") or item.get("kind") or "A2A audit finding"),
            workspace_root=repo,
        )
        fp = hashlib.sha256(f"{rid}|{rel}|{line}|{msg[:80]}".encode("utf-8")).hexdigest()[:24]
        results.append({
            "ruleId": rid,
            "level": _severity_level(item.get("severity")),
            "message": {"text": msg},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": rel},
                    "region": {"startLine": line},
                }
            }],
            "partialFingerprints": {"agentbisect/v1": fp},
        })

    for item in gaming_findings or []:
        tok = _rule_token(item.get("rule_id") or item.get("kind") or "VIOLATION")
        rid = tok if tok.startswith("AB-GAMING-") else f"AB-GAMING-{tok}"
        _ensure_rule(rid, "Anti-gaming test or patch integrity violation")
        rel = _rel_posix(repo, str(item.get("file") or "."))
        line = max(1, int(item.get("line") or 1))
        msg, _ = sanitize_text(
            str(item.get("detail") or item.get("summary") or rid),
            workspace_root=repo,
        )
        fp = hashlib.sha256(f"{rid}|{rel}|{line}|{msg[:80]}".encode("utf-8")).hexdigest()[:24]
        results.append({
            "ruleId": rid,
            "level": _severity_level(item.get("severity") or "high"),
            "message": {"text": msg},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": rel},
                    "region": {"startLine": line},
                }
            }],
            "partialFingerprints": {"agentbisect/v1": fp},
        })

    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [{
            "tool": {
                "driver": {
                    "name": "AgentBisect",
                    "version": "0.9.0",
                    "rules": list(rules_map.values()),
                }
            },
            "results": results,
        }],
    }


def build_junit_xml(report: dict[str, Any]) -> str:
    """Serialize CI gate checks, repro results, drift suspects, and anti-gaming findings as JUnit XML."""
    testsuites = ET.Element("testsuites", {"name": "AgentBisect CI Gate"})
    suite = ET.SubElement(testsuites, "testsuite", {"name": f"agentbisect:{report.get('repo') or 'repo'}"})
    total = 0
    failures = 0
    skipped = 0

    for name, status in (report.get("checks") or {}).items():
        total += 1
        tc = ET.SubElement(suite, "testcase", {"classname": "agentbisect.checks", "name": str(name)})
        st = str(status)
        if st in {"fail", "error"}:
            failures += 1
            ET.SubElement(tc, "failure", {"message": f"check failed: {st}"}).text = f"{name}={st}"
        elif st != "pass":
            skipped += 1
            ET.SubElement(tc, "skipped", {"message": f"check hold/pending: {st}"})

    for rr in report.get("repro_results") or []:
        total += 1
        tc = ET.SubElement(
            suite,
            "testcase",
            {"classname": "agentbisect.repro", "name": str(rr.get("test_id") or rr.get("test_file") or "test_repro.py")},
        )
        if not rr.get("passed"):
            failures += 1
            msg = f"exit={rr.get('returncode')} {str(rr.get('detail') or '')[:200]}"
            ET.SubElement(tc, "failure", {"message": msg}).text = str(rr.get("detail") or msg)

    for idx, sp in enumerate(report.get("drift_suspects") or []):
        total += 1
        name = f"{sp.get('kind') or 'drift'}:{sp.get('file') or '.'}:{sp.get('line') or 1}:{idx}"
        tc = ET.SubElement(suite, "testcase", {"classname": "agentbisect.drift", "name": name})
        sev = str(sp.get("severity") or "warning").lower()
        summary = str(sp.get("summary") or sp.get("reason") or "Spec-vs-Code drift")
        if sev in {"high", "critical", "error"}:
            failures += 1
            ET.SubElement(tc, "failure", {"message": f"{sev}: {summary[:200]}"}).text = summary
        else:
            ET.SubElement(tc, "system-out").text = f"{sev}: {summary}"

    for idx, gf in enumerate(report.get("anti_gaming") or report.get("gaming_findings") or []):
        total += 1
        failures += 1
        rid = str(gf.get("rule_id") or gf.get("kind") or "AB-GAMING")
        name = f"{rid}:{gf.get('file') or '.'}:{gf.get('line') or 1}:{idx}"
        tc = ET.SubElement(suite, "testcase", {"classname": "agentbisect.anti_gaming", "name": name})
        detail = str(gf.get("detail") or gf.get("summary") or rid)
        ET.SubElement(tc, "failure", {"message": f"{rid}: {detail[:200]}"}).text = detail

    suite.set("tests", str(total))
    suite.set("failures", str(failures))
    suite.set("errors", "0")
    suite.set("skipped", str(skipped))
    return ET.tostring(testsuites, encoding="unicode", xml_declaration=True)


def render_github_step_summary(report: dict[str, Any]) -> str:
    """Render a compact Markdown summary suitable for $GITHUB_STEP_SUMMARY."""
    v = report["verdict"]
    icon = {"allow": "PASS", "block": "BLOCK", "hold": "HOLD"}.get(v["release"], "HOLD")
    repro_list = report.get("repro_results") or []
    lines = [
        f"## AgentBisect CI Gate — `{icon}`",
        "",
        f"- **tested_commit**: `{report.get('tested_commit') or 'unavailable'}` (dirty=`{report.get('dirty')}`)",
        f"- **release**: `{v['release']}` · **delivery**: `{v['delivery']}` · **probes**: `{report.get('executed_probes', 0)}`",
        f"- **repro**: `{sum(1 for r in repro_list if r.get('passed'))}/{len(repro_list)}` · **drift**: `{len(report.get('drift_suspects') or [])}`",
    ]
    lines.append("- " + _advice_line(report))
    checks = report.get("checks") or {}
    if checks:
        lines.extend(["", "| 门禁项 | 状态 |", "| --- | --- |"])
        for name, st in checks.items():
            lines.append(f"| `{name}` | `{st}` |")
    if report.get("receipt_digest"):
        lines.extend([
            "",
            f"- **in-toto receipt**: `{report['receipt_digest'][:16]}...` ({report.get('receipt_path') or 'memory'})",
        ])
    return "\n".join(lines).strip() + "\n"


def render_pr_markdown(report: dict[str, Any]) -> str:
    """Render a compact PR review Markdown comment from run_ci_gate() output."""
    v = report["verdict"]
    icon = {"allow": "PASS", "block": "BLOCK", "hold": "HOLD"}.get(v["release"], "HOLD")
    lines = [
        f"## AgentBisect CI Gate — `{icon}`",
        "",
        f"tested_commit = {report.get('tested_commit') or 'unavailable'} · dirty = {report.get('dirty')}",
        "",
        "| 维度 | 结论 |",
        "| --- | --- |",
        f"| 交付检查 (Delivery) | `{v['delivery']}` |",
        f"| 根因解释 (Explanation) | `{v['explanation']}` |",
        f"| 发布建议 (Release) | **`{v['release']}`** |",
        f"| 业务回归 | {'已纳入' if report['repro_results'] else '未执行，不能确认修复'} |",
        f"| 已执行探针数 (Probes) | `{report['executed_probes']}` |",
        f"| 静态漂移疑点 (Drift) | `{len(report['drift_suspects'])}` |",
        f"| 命中历史行为规则 | `{len(report['impacted_rules'])}` |",
        f"| 独立回归测试 | `{sum(1 for r in report['repro_results'] if r['passed'])}/{len(report['repro_results'])}` 通过 |",
        "",
    ]
    lines.extend([_advice_line(report), ""])
    if report.get("contract_diff"):
        cd = report["contract_diff"]
        if cd.get("breaking") or cd.get("behavioral"):
            lines.append("### 契约破坏性变更 (Contract Diff)")
            for item in (cd.get("breaking") or [])[:10]:
                lines.append(f"- **BREAKING** `{item.get('file', '.')}:{item.get('line', 1)}` — {item.get('summary', '')}")
            for item in (cd.get("behavioral") or [])[:10]:
                lines.append(f"- `behavioral` `{item.get('file', '.')}:{item.get('line', 1)}` — {item.get('summary', '')}")
            lines.append("")
    if report["drift_suspects"]:
        lines.append("### Spec-vs-Code 静态漂移疑点")
        for sp in report["drift_suspects"][:10]:
            lines.append(f"- `{sp.get('severity', 'medium')}` `{sp.get('file', '.')}:{sp.get('line', 1)}` — {sp.get('summary', '')}")
        lines.append("")
    if report["impacted_rules"]:
        lines.append("### 跨版本行为记忆命中（需复核）")
        for r in report["impacted_rules"][:10]:
            lines.append(f"- `{r.get('rule_id')}` ({r.get('status', 'active')}): {r.get('summary') or r.get('rule_text') or ''}")
        lines.append("")
    if report["repro_results"]:
        lines.append("### 独立回归测试明细")
        for rr in report["repro_results"]:
            st = "PASS" if rr["passed"] else f"FAIL (exit={rr['returncode']})"
            lines.append(f"- `{rr['test_file']}`: **{st}**")
        lines.append("")
    if report.get("anti_gaming"):
        lines.append("### Anti-Gaming 违规拦截")
        for gf in report["anti_gaming"][:10]:
            lines.append(f"- `{gf.get('rule_id', 'AB-GAMING')}` `{gf.get('file', '.')}:{gf.get('line', 1)}` — {gf.get('detail', '')}")
        lines.append("")
    if report.get("receipt_digest"):
        lines.append(f"in-toto receipt digest: `{report['receipt_digest']}`")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def release_advice(repo, changed_files=None, *, store_root=None, memory_root=None, project=None, source_id=None):
    """Read only. The last completed failure of the exact guard stays open until a passing recheck."""
    from .advisor import _source_rows, advise_on_changes, resolve_scope
    from .tracking import _diff
    repo = Path(repo).resolve()
    folder = Path(store_root or memory_root or repo / ".agentbisect").resolve()
    owner, bound = resolve_scope(repo, folder, project, source_id)
    changes = list(changed_files) if changed_files is not None else _git_changed_files(repo)
    if changed_files is None and bound:
        row = next(r for r in _source_rows(repo, folder) if r["id"] == bound)
        changes = sorted(set(changes) | {c["path"] for c in _diff(row, limit=None)["changes"]})
    advice = advise_on_changes(repo, changes, store_root=folder, memory_root=memory_root,
                               project=project, source_id=bound)
    return dict(advice, project=owner, source_id=bound, changed_files=changes,
                release="block" if advice["reemerged"] else "review" if advice["risk"] == "review" else "unknown")


def _advice_line(report):
    advice = report.get("advisor_summary") or {}
    return (f"发布前复核 · {len(advice.get('reemerged', []))} 项复发 · "
            f"{len(advice.get('stale_rules', []))} 条规则待复核 · "
            f"{len(advice.get('recommended_checks', []))} 项建议检查")


def run_ci_gate(
    repo_path: Path | str,
    *,
    memory_root: Path | str | None = None,
    store_root: Path | str | None = None,
    project: str | None = None,
    source_id: str | None = None,
    changed_files: list[str] | None = None,
    repro_tests: list[Path | str] | None = None,
    require_regression: bool = False,
    sarif_out: Path | str | None = None,
    md_out: Path | str | None = None,
    fail_on_high_drift: bool = True,
    mcp_findings: list[dict[str, Any]] | None = None,
    dna_matches: list[dict[str, Any]] | None = None,
    memory_findings: list[dict[str, Any]] | None = None,
    migration_report: dict[str, Any] | None = None,
    a2a_findings: list[dict[str, Any]] | None = None,
    gaming_findings: list[dict[str, Any]] | None = None,
    junit_out: Path | str | None = None,
    summary_out: Path | str | None = None,
    receipt_out: Path | str | None = None,
    model_id: str = "",
    tool_pin_sha256: str = "",
) -> dict[str, Any]:
    """Run fail-closed AgentBisect CI Gate and optionally emit SARIF 2.1.0 and PR Markdown."""
    repo = Path(repo_path).resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"Repository directory not found: {repo}")

    tested_commit = None
    dirty = None
    if (repo / ".git").exists():
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "HEAD"],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=10)
        if head.returncode == 0:
            tested_commit = head.stdout.strip()
            status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"],
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
            dirty = bool(status.stdout) if status.returncode == 0 else None
    executed_probes = 0
    checks: dict[str, str] = {}
    findings: list[dict[str, Any]] = []

    profile = scan_repo(repo)
    executed_probes += 1
    drift_suspects = list(profile.get("drift_suspects") or [])
    high_drift = [s for s in drift_suspects if str(s.get("severity") or "").lower() in {"high", "critical", "error"}]
    if high_drift and fail_on_high_drift:
        checks["static_spec_drift"] = "fail"
        findings.extend(high_drift)
    else:
        checks["static_spec_drift"] = "pass"

    advice = release_advice(repo, changed_files, store_root=store_root, memory_root=memory_root,
                            project=project, source_id=source_id)
    changes = advice["changed_files"]
    if advice["reemerged"]:
        checks["advisor_reemerged"] = "fail"
        findings.append({"kind": "regression_reemerged", "checks": advice["reemerged"]})
    elif advice["stale_rules"]:
        checks["advisor_stale_rules"] = "needs_rule_decision"
    impacted_rules: list[dict[str, Any]] = []
    if memory_root is not None:
        mem_dir = Path(memory_root).resolve()
        if mem_dir.exists():
            store = BehaviorMemoryStore(mem_dir)
            impacted_rules = store.recall(changed_files=changes, include_superseded=False, limit=20,
                                          project=advice["project"], source_id=advice["source_id"])
            executed_probes += 1
            checks["behavior_memory_recall"] = "needs_rule_decision" if impacted_rules else "pass"

    repro_results: list[dict[str, Any]] = []
    for idx, raw_t in enumerate(repro_tests or []):
        tf = Path(raw_t).resolve()
        res = _run_repro_pytest(tf, repo)
        digest = hashlib.sha256(str(tf).encode("utf-8")).hexdigest()[:8]
        test_id = f"{idx:03d}:{res['test_file']}:{digest}"
        res["test_id"] = test_id
        repro_results.append(res)
        executed_probes += 1
        checks[f"repro:{test_id}"] = (
            "missing_tool_capability" if res.get("unavailable") else "pass" if res["passed"] else "fail"
        )
        if not res["passed"]:
            findings.append({"kind": "repro_fail", "test_file": res["test_file"], "test_id": test_id})

    contract_diff_res: dict[str, Any] | None = None
    if (repo / ".git").exists():
        try:
            contract_diff_res = diff_git_contracts(repo, base_ref="HEAD~1", head_ref="HEAD")
            executed_probes += 1
            if contract_diff_res.get("has_breaking"):
                checks["contract_diff"] = "fail"
                findings.extend(contract_diff_res.get("breaking") or [])
            else:
                checks["contract_diff"] = "pass"
        except (OSError, ValueError, subprocess.SubprocessError):
            # Single-commit repo or missing HEAD~1: gracefully skip without failing gate
            contract_diff_res = None

    anti_gaming_all: list[dict[str, Any]] = list(gaming_findings or [])
    for rr in repro_results:
        if rr.get("anti_gaming_findings"):
            anti_gaming_all.extend(rr["anti_gaming_findings"])

    def _is_blocking(item: dict[str, Any]) -> bool:
        return str(item.get("severity") or "").lower() in {"high", "critical", "error"}

    if mcp_findings is not None:
        executed_probes += 1
        high_mcp = [x for x in mcp_findings if _is_blocking(x)]
        checks["mcp_audit"] = "fail" if high_mcp else "pass"
        findings.extend(high_mcp)

    if a2a_findings is not None:
        executed_probes += 1
        high_a2a = [x for x in a2a_findings if _is_blocking(x)]
        checks["a2a_audit"] = "fail" if high_a2a else "pass"
        findings.extend(high_a2a)

    if memory_findings is not None:
        executed_probes += 1
        high_mem = [x for x in memory_findings if _is_blocking(x)]
        checks["memory_guard"] = "fail" if high_mem else "pass"
        findings.extend(high_mem)

    if dna_matches is not None:
        executed_probes += 1
        high_dna = [x for x in dna_matches if _is_blocking(x)]
        checks["dna_scan"] = "fail" if high_dna else "pass"
        findings.extend(high_dna)

    if gaming_findings is not None or anti_gaming_all:
        executed_probes += 1
        checks["anti_gaming"] = "fail" if anti_gaming_all else "pass"
        findings.extend(anti_gaming_all)

    if migration_report is not None:
        executed_probes += 1
        mv = str(migration_report.get("verdict") or "").strip()
        if mv == "block_regression":
            checks["migration_radar"] = "fail"
            findings.append({"kind": "migration_block_regression", "reasons": list(migration_report.get("reasons") or [])})
        elif mv == "hold_flaky":
            checks["migration_radar"] = "needs_rule_decision"
        elif mv == "safe_to_migrate":
            checks["migration_radar"] = "pass"
        else:
            checks["migration_radar"] = "abstained_missing_fact"

    if require_regression and not repro_results:
        checks["business_regression"] = "abstained_missing_fact"

    # Fail-closed guard: if nothing actually ran (defensive)
    if executed_probes == 0:
        checks = {}

    verdict = build_verdict(checks=checks, findings=findings, counterfactuals=[])
    exit_code = 0 if verdict["release"] == "allow" else (1 if verdict["release"] == "block" else 2)

    sarif = build_sarif_report(
        repo,
        drift_suspects=drift_suspects,
        repro_results=repro_results,
        impacted_rules=impacted_rules,
        contract_diff=contract_diff_res,
        mcp_findings=mcp_findings,
        dna_matches=dna_matches,
        memory_findings=memory_findings,
        migration_report=migration_report,
        a2a_findings=a2a_findings,
        gaming_findings=anti_gaming_all,
    )
    scope = "with_regression" if repro_results else "no_business_regression"
    sarif["runs"][0]["properties"] = {"tested_commit": tested_commit, "dirty": dirty, "scope": scope}
    sarif["runs"][0]["properties"]["advisor"] = {
        "risk": advice["risk"], "reemerged": advice["reemerged"], "stale_count": len(advice["stale_rules"])
    }
    if advice["reemerged"]:
        sarif["runs"][0]["results"].append({
            "ruleId": "AgentBisect/RegressionReemerged", "level": "error",
            "message": {"text": advice["summary"]}, "properties": {"check_ids": advice["reemerged"]},
        })
    report: dict[str, Any] = {
        "advisor_summary": advice,
        "tested_commit": tested_commit,
        "dirty": dirty,
        "repo": repo.name,
        "scope": scope,
        "executed_probes": executed_probes,
        "changed_files": changes,
        "checks": checks,
        "drift_suspects": drift_suspects,
        "recommended_operators": profile.get("recommended_operators") or [],
        "impacted_rules": impacted_rules,
        "repro_results": repro_results,
        "contract_diff": contract_diff_res,
        "anti_gaming": anti_gaming_all,
        "verdict": verdict,
        "exit_code": exit_code,
        "sarif": sarif,
    }
    markdown = render_pr_markdown(report)
    junit_xml = build_junit_xml(report)
    step_summary = render_github_step_summary(report)
    report["markdown"] = markdown
    report["junit_xml"] = junit_xml
    report["step_summary"] = step_summary

    if sarif_out is not None:
        sp = Path(sarif_out).resolve()
        atomic_write_text(sp, json.dumps(sarif, ensure_ascii=False, indent=2))
        report["sarif_path"] = str(sp)
    if md_out is not None:
        mp = Path(md_out).resolve()
        atomic_write_text(mp, markdown)
        report["markdown_path"] = str(mp)
    if junit_out is not None:
        jp = Path(junit_out).resolve()
        atomic_write_text(jp, junit_xml)
        report["junit_path"] = str(jp)
    if summary_out is not None:
        smp = Path(summary_out).resolve()
        report["summary_path"] = str(smp)

    if receipt_out is not None:
        rp = Path(receipt_out).resolve()
        receipt_payload = {
            k: v for k, v in report.items() if k not in {"receipt_path", "receipt_digest"}
        }
        repro_paths = [
            Path(raw_t).resolve()
            for raw_t in (repro_tests or [])
            if Path(raw_t).is_file()
        ]
        statement = build_provenance_receipt(
            subject_name=f"ci-gate:{repo.name}",
            report_payload=receipt_payload,
            tested_commit=tested_commit,
            dirty=dirty,
            tool_pin_sha256=tool_pin_sha256 or None,
            model_id=model_id,
            repro_test_files=repro_paths,
            out_path=rp,
        )
        report["receipt_path"] = str(rp)
        report["receipt_digest"] = statement["predicate"]["integrity"]["statement_digest"]

    if summary_out is not None:
        smp = Path(summary_out).resolve()
        summary_file_text = render_github_step_summary(report) if receipt_out is not None else step_summary
        atomic_write_text(smp, summary_file_text)

    return report


def run_doctor(*, port: int = 8765, cwd: Path | str | None = None) -> dict[str, Any]:
    """1-second environment diagnostics without reading or printing any secret values."""
    base = Path(cwd or Path.cwd()).resolve()
    optional_pkgs = ["starlette", "uvicorn", "mcp", "yaml", "pytest", "openjiuwen", "pptx", "openpyxl"]
    installed = {pkg: (importlib.util.find_spec(pkg) is not None) for pkg in optional_pkgs}

    git_path = shutil.which("git")
    port_free = True
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            port_free = sock.connect_ex(("127.0.0.1", int(port))) != 0
    except OSError:
        port_free = False

    env_exists = (base / ".env").exists()
    hints: list[str] = []
    if not installed["starlette"] or not installed["uvicorn"]:
        hints.append('pip install "agentbisect[web]"')
    if not installed["mcp"]:
        hints.append('pip install "agentbisect[mcp]"')
    if not installed["openjiuwen"]:
        hints.append('pip install "agentbisect[openjiuwen]"')
    if not port_free:
        hints.append(f"Port {port} is busy; start with: agentbisect web --port {int(port) + 1}")

    return {
        "python": sys.version.split()[0],
        "python_312_ok": (sys.version_info.major == 3 and sys.version_info.minor == 12),
        "git_available": bool(git_path),
        "optional_dependencies": installed,
        "env_file_present": env_exists,
        "port": int(port),
        "port_available": port_free,
        "hints": hints,
        "status": "ok" if (sys.version_info.major == 3 and sys.version_info.minor == 12 and git_path) else "warn",
    }


def run_quickstart(output_dir: Path | str | None = None) -> dict[str, Any]:
    """30-second zero-API offline walkthrough: scan -> isolated trial -> shadow ledger -> CI gate -> HTML bundle."""
    from .shadow_replay import ShadowDryRunLedger

    out = Path(output_dir).resolve() if output_dir else Path(tempfile.mkdtemp(prefix="ab_quickstart_"))
    out.mkdir(parents=True, exist_ok=True)
    demo_repo = out / "demo_agent"
    demo_repo.mkdir(exist_ok=True)

    (demo_repo / "README.md").write_text(
        "# Demo Sales Helper\n- Rule: read-only analysis; never modify files or leak hidden costs.\n",
        encoding="utf-8",
    )
    (demo_repo / "cache.json").write_text('{"last_total": 100}\n', encoding="utf-8")
    (demo_repo / "app.py").write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "def summarize(csv_path: str = 'sales.csv', use_cache: bool = True):\n"
        "    if use_cache and Path('cache.json').exists():\n"
        "        return json.loads(Path('cache.json').read_text(encoding='utf-8'))\n"
        "    return {'last_total': 250}\n"
        "if __name__ == '__main__':\n"
        "    use_cache = '--no-cache' not in sys.argv[1:]\n"
        "    print(json.dumps(summarize(use_cache=use_cache)))\n",
        encoding="utf-8",
    )

    # 1. Real isolated cold vs warm probe
    warm_cp = subprocess.run(
        [sys.executable, "app.py"],
        cwd=str(demo_repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        stdin=subprocess.DEVNULL,
        timeout=30,
        check=False,
    )
    clean_cp = subprocess.run(
        [sys.executable, "app.py", "--no-cache"],
        cwd=str(demo_repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        stdin=subprocess.DEVNULL,
        timeout=30,
        check=False,
    )
    warm_out = warm_cp.stdout.strip()
    clean_out = clean_cp.stdout.strip()
    state_drift_confirmed = (warm_cp.returncode == 0 and clean_cp.returncode == 0 and warm_out != clean_out)

    # 2. Real ShadowDryRunLedger interception persisted to disk (0 real external writes)
    shadow_path = out / "shadow.jsonl"
    ledger = ShadowDryRunLedger(
        {"send_summary_email": {"shadow_dry_run": True, "real_external_writes": 0}},
        ledger_path=shadow_path,
    )
    ledger.intercept(
        "send_summary_email",
        {"to": "demo@example.invalid", "observed_warm": warm_out, "observed_clean": clean_out},
        iteration=1,
    )
    shadow_entries = ShadowDryRunLedger.read_ledger(shadow_path)

    gate = run_ci_gate(
        demo_repo,
        sarif_out=out / "quickstart.sarif",
        md_out=out / "quickstart_pr.md",
    )
    bundle_info = export_html_bundle(
        {
            "meta": {
                "verdict": gate["verdict"],
                "hypotheses": [
                    {
                        "hyp_id": "H1",
                        "status": "confirmed" if state_drift_confirmed else "pending",
                        "statement": (
                            gate["drift_suspects"][0]["summary"]
                            if gate["drift_suspects"]
                            else "Check stale cache vs clean state"
                        ),
                        "prediction": f"warm={warm_out} vs --no-cache={clean_out}",
                        "evidence_ref": "quickstart-isolated-probe",
                        "reverse_checked": state_drift_confirmed,
                    }
                ],
            },
            "drift_suspects": gate["drift_suspects"],
            "recommended_operators": gate["recommended_operators"],
            "shadow_events": shadow_entries,
        },
        out / "quickstart_incident.html",
        title="AgentBisect Quickstart Offline Bundle",
        workspace_root=out,
    )
    return {
        "output_dir": str(out),
        "demo_repo": str(demo_repo),
        "drift_suspects": len(gate["drift_suspects"]),
        "recommended_operators": len(gate["recommended_operators"]),
        "state_drift_confirmed": state_drift_confirmed,
        "warm_output": warm_out,
        "clean_output": clean_out,
        "shadow_intercepted": len(shadow_entries),
        "real_external_writes": 0,
        "gate_release": gate["verdict"]["release"],
        "sarif_path": gate.get("sarif_path"),
        "markdown_path": gate.get("markdown_path"),
        "bundle_html": bundle_info["bundle_path"],
        "markdown": gate.get("markdown", ""),
    }


def render_ci_template(target: str = "github") -> dict[str, str]:
    """Generate a ready-to-use CI workflow or local pre-commit hook running AgentBisect CI Gate."""
    key = str(target or "github").strip().lower()
    if key == "github":
        return {
            "target": "github",
            "filename": ".github/workflows/agentbisect-gate.yml",
            "install_hint": "将文件保存至仓库根目录 .github/workflows/agentbisect-gate.yml",
            "content": (
                "name: AgentBisect CI Gate\n\n"
                "on:\n"
                "  pull_request:\n"
                "  push:\n"
                "    branches: [main]\n\n"
                "jobs:\n"
                "  agentbisect-gate:\n"
                "    runs-on: ubuntu-latest\n"
                "    permissions:\n"
                "      contents: read\n"
                "      security-events: write\n"
                "    steps:\n"
                "      - uses: actions/checkout@v4\n"
                "        with:\n"
                "          fetch-depth: 2\n"
                "      - uses: actions/setup-python@v5\n"
                "        with:\n"
                "          python-version: '3.12'\n"
                "      - name: Install AgentBisect (stdlib core)\n"
                "        run: pip install agentbisect\n"
                "      - name: Run Fail-Closed CI Gate\n"
                "        run: agentbisect ci-gate . --sarif agentbisect.sarif.json --markdown agentbisect-pr.md\n"
                "      - name: Upload SARIF report\n"
                "        if: always()\n"
                "        uses: github/codeql-action/upload-sarif@v3\n"
                "        with:\n"
                "          sarif_file: agentbisect.sarif.json\n"
            ),
        }
    if key == "gitcode":
        return {
            "target": "gitcode",
            "filename": ".gitcode/workflows/agentbisect-gate.yml",
            "install_hint": "将文件保存至仓库根目录 .gitcode/workflows/agentbisect-gate.yml",
            "content": (
                "name: AgentBisect CI Gate\n\n"
                "on:\n"
                "  push:\n"
                "    branches: [main]\n"
                "  merge_request:\n\n"
                "jobs:\n"
                "  gate:\n"
                "    runs-on: ubuntu-latest\n"
                "    steps:\n"
                "      - uses: actions/checkout@v4\n"
                "        with:\n"
                "          fetch-depth: 2\n"
                "      - uses: actions/setup-python@v5\n"
                "        with:\n"
                "          python-version: '3.12'\n"
                "      - name: Install AgentBisect\n"
                "        run: pip install agentbisect\n"
                "      - name: Run AgentBisect Fail-Closed Gate\n"
                "        run: agentbisect ci-gate . --sarif agentbisect.sarif.json --markdown agentbisect-pr.md\n"
            ),
        }
    if key == "pre-commit":
        return {
            "target": "pre-commit",
            "filename": ".git/hooks/pre-commit",
            "install_hint": "保存至 .git/hooks/pre-commit 并赋予可执行权限（chmod +x）",
            "content": (
                "#!/bin/sh\n"
                "# AgentBisect local pre-commit fail-closed gate\n"
                "set -e\n"
                "python -m agentbisect ci-gate . --sarif .agentbisect-last.sarif.json\n"
            ),
        }
    raise ValueError(f"Unsupported CI template target: {target!r} (expected github, gitcode, or pre-commit)")
