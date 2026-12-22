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
from pathlib import Path
from typing import Any

from .behavior_memory import BehaviorMemoryStore
from .bundle import export_html_bundle
from .checks import build_verdict
from .contract_diff import diff_git_contracts
from .intake import scan_repo
from .sanitize import sanitize_text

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
            ["git", "-C", str(repo), "diff", "--name-only", "HEAD~1", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return [line.strip().replace("\\", "/") for line in proc.stdout.splitlines() if line.strip()]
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


def build_sarif_report(
    repo: Path,
    *,
    drift_suspects: list[dict[str, Any]],
    repro_results: list[dict[str, Any]],
    impacted_rules: list[dict[str, Any]],
    contract_diff: dict[str, Any] | None = None,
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

    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [{
            "tool": {
                "driver": {
                    "name": "AgentBisect",
                    "version": "0.7.0",
                    "rules": list(rules_map.values()),
                }
            },
            "results": results,
        }],
    }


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
        f"| 已执行探针数 (Probes) | `{report['executed_probes']}` |",
        f"| 静态漂移疑点 (Drift) | `{len(report['drift_suspects'])}` |",
        f"| 命中历史行为规则 | `{len(report['impacted_rules'])}` |",
        f"| 独立回归测试 | `{sum(1 for r in report['repro_results'] if r['passed'])}/{len(report['repro_results'])}` 通过 |",
        "",
    ]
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
    return "\n".join(lines).strip() + "\n"


def run_ci_gate(
    repo_path: Path | str,
    *,
    memory_root: Path | str | None = None,
    changed_files: list[str] | None = None,
    repro_tests: list[Path | str] | None = None,
    sarif_out: Path | str | None = None,
    md_out: Path | str | None = None,
    fail_on_high_drift: bool = True,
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

    changes = list(changed_files) if changed_files is not None else _git_changed_files(repo)
    impacted_rules: list[dict[str, Any]] = []
    if memory_root is not None:
        mem_dir = Path(memory_root).resolve()
        if mem_dir.exists():
            store = BehaviorMemoryStore(mem_dir)
            impacted_rules = store.recall(changed_files=changes, include_superseded=False, limit=20)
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
        checks[f"repro:{test_id}"] = "pass" if res["passed"] else "fail"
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
    )
    sarif["runs"][0]["properties"] = {"tested_commit": tested_commit, "dirty": dirty}
    report: dict[str, Any] = {
        "tested_commit": tested_commit,
        "dirty": dirty,
        "repo": repo.name,
        "executed_probes": executed_probes,
        "changed_files": changes,
        "drift_suspects": drift_suspects,
        "recommended_operators": profile.get("recommended_operators") or [],
        "impacted_rules": impacted_rules,
        "repro_results": repro_results,
        "contract_diff": contract_diff_res,
        "verdict": verdict,
        "exit_code": exit_code,
        "sarif": sarif,
    }
    markdown = render_pr_markdown(report)
    report["markdown"] = markdown

    if sarif_out is not None:
        sp = Path(sarif_out).resolve()
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps(sarif, ensure_ascii=False, indent=2), encoding="utf-8")
        report["sarif_path"] = str(sp)
    if md_out is not None:
        mp = Path(md_out).resolve()
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(markdown, encoding="utf-8")
        report["markdown_path"] = str(mp)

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
