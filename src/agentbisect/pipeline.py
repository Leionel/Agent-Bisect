"""End-to-end pure-stdlib forensics orchestration layer for AgentBisect v0.9.0.

Provides:
- OWASP Agentic Top 10 (ASI01-ASI10) coverage matrix with honest boundaries
- ASI09 anti-rubber-stamp guard (flags unverified high-confidence claims)
- ``run_full_forensics_pipeline()`` thin glue composing existing v0.9 modules
"""
from __future__ import annotations

import copy
import json
import re
import tempfile
from pathlib import Path
from typing import Any

from .a2a_audit import audit_a2a_agent_card
from .causal_dag import (
    build_causal_dag_from_spans,
    build_causal_dag_from_who_when,
    render_causal_dag_svg,
)
from .ci_gate import build_junit_xml, build_sarif_report
from .incident_dna import scan_repo_with_dna
from .mcp_audit import audit_mcp_tools
from .memory_guard import DreamingMemoryLedger
from .otel_adapter import import_otel_genai_trace, parse_otlp_spans
from .postmortem import build_unified_postmortem
from .provenance import build_provenance_receipt
from .runs import RunStore
from .security_utils import atomic_write_text

_MAX_JSON_INPUT_BYTES = 10 * 1024 * 1024

OWASP_ASI_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "id": "ASI01",
        "name": "Agent Goal Hijack",
        "coverage": "partial",
        "modules": ["mcp_audit", "a2a_audit", "memory_guard", "step_bisect"],
        "honest_boundary": (
            "Static metadata poisoning checks and counterfactual trajectory attribution "
            "catch known injection/hijack paths, not arbitrary unseen indirect prompts at runtime."
        ),
    },
    {
        "id": "ASI02",
        "name": "Tool Misuse and Exploitation",
        "coverage": "strong",
        "modules": ["mcp_proxy", "mcp_audit", "sandbox", "anti_gaming"],
        "honest_boundary": (
            "Enforces stdio proxy firewall, DLP scrubbing, and tool-schema checks on "
            "MCP/local tool calls; does not intercept out-of-band external HTTP SDK calls."
        ),
    },
    {
        "id": "ASI03",
        "name": "Identity and Privilege Abuse",
        "coverage": "out_of_scope",
        "modules": ["a2a_audit"],
        "honest_boundary": (
            "Static card inspection checks missing authentication declarations and HMAC "
            "delegation envelopes; enterprise IAM, OAuth token brokers, and RBAC are out of scope."
        ),
    },
    {
        "id": "ASI04",
        "name": "Agentic Supply Chain Vulnerabilities",
        "coverage": "strong",
        "modules": ["mcp_audit", "incident_dna", "provenance", "contract_diff"],
        "honest_boundary": (
            "Covers tool pinning, rug-pull drift detection, AST Incident DNA vaccines, "
            "and in-toto Statement/v1 receipts; does not replace OS/PyPI CVE scanners."
        ),
    },
    {
        "id": "ASI05",
        "name": "Unexpected Code Execution",
        "coverage": "partial",
        "modules": ["sandbox", "incident_dna", "auto_harness"],
        "honest_boundary": (
            "Provides AST intake and isolated working-copy execution with timeouts; "
            "full kernel/VM/gVisor sandboxing is out of scope for pure-stdlib Python."
        ),
    },
    {
        "id": "ASI06",
        "name": "Memory and Context Poisoning",
        "coverage": "strong",
        "modules": ["memory_guard", "behavior_memory", "incident_dna"],
        "honest_boundary": (
            "Tracks dreaming write gates, rate limits, tombstones, hash-chained audit logs, "
            "and ddmin-verified forgetting for structured ledgers; unstructured third-party vector DBs require adapters."
        ),
    },
    {
        "id": "ASI07",
        "name": "Insecure Inter-Agent Communication",
        "coverage": "baseline",
        "modules": ["a2a_audit"],
        "honest_boundary": (
            "Zero-network static A2A Agent Card audit, SSRF/metadata URL checks, and HMAC "
            "delegation signing/verification; live mTLS/mesh transport enforcement is external."
        ),
    },
    {
        "id": "ASI08",
        "name": "Cascading Failures",
        "coverage": "strong",
        "modules": ["causal_dag", "step_bisect", "whowhen_adapter", "otel_adapter"],
        "honest_boundary": (
            "Builds cycle-broken Causal DAGs from OTel/Who&When traces and runs O(log K) "
            "step attribution; offline trace attribution cannot substitute for live re-execution."
        ),
    },
    {
        "id": "ASI09",
        "name": "Human-Agent Trust Exploitation",
        "coverage": "strong",
        "modules": ["pipeline", "postmortem", "provenance", "anti_gaming"],
        "honest_boundary": (
            "Flags unverified high-confidence claims via the ASI09 yellow badge, binds outputs "
            "to provenance digests, and rejects gamed tests; cannot verify human reviewer judgment."
        ),
    },
    {
        "id": "ASI10",
        "name": "Rogue Agents",
        "coverage": "strong",
        "modules": ["mcp_proxy", "ci_gate", "patch_compete", "anti_gaming"],
        "honest_boundary": (
            "Fail-closed CI gating, patch competition, anti-gaming audits, and proxy quarantine "
            "contain anomalous behaviors inside evaluated pipelines."
        ),
    },
)

_HIGH_CONFIDENCE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("100%", re.compile(r"(?<!\d)100%")),
    ("guaranteed", re.compile(r"\bguaranteed\b", re.IGNORECASE)),
    ("proven", re.compile(r"\bproven\b", re.IGNORECASE)),
    ("root cause confirmed", re.compile(r"\broot\s+cause\s+confirmed\b", re.IGNORECASE)),
    ("fully fixed", re.compile(r"\bfully\s+fixed\b", re.IGNORECASE)),
    ("completely safe", re.compile(r"\bcompletely\s+safe\b", re.IGNORECASE)),
    ("彻底修复", re.compile(r"彻底修复")),
    ("确认根因", re.compile(r"确认根因")),
    ("绝对安全", re.compile(r"绝对安全")),
    ("百分百", re.compile(r"百分百")),
    ("完全修复", re.compile(r"完全修复")),
)


def get_owasp_asi_matrix() -> list[dict[str, Any]]:
    """Return a deep copy of the OWASP Agentic Top 10 (ASI01-ASI10) coverage matrix."""
    return [copy.deepcopy(entry) for entry in OWASP_ASI_CATALOG]


def _collect_strings(value: Any, out: list[str], *, depth: int = 0) -> None:
    if depth > 6 or value is None:
        return
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            out.append(stripped)
        return
    if isinstance(value, dict):
        for item in value.values():
            _collect_strings(item, out, depth=depth + 1)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _collect_strings(item, out, depth=depth + 1)


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_positive_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, (int, float)) and value > 0


def evaluate_asi09_rubber_stamp_guard(inv_or_report: dict[str, Any]) -> dict[str, Any]:
    """Flag unverified high-confidence claims or unsupported confirmed hypotheses (OWASP ASI09)."""
    if not isinstance(inv_or_report, dict):
        return {
            "flagged": False,
            "yellow_badge": None,
            "reasons": [],
            "high_confidence_hits": [],
            "has_runtime_evidence": False,
        }

    meta = inv_or_report.get("meta") if isinstance(inv_or_report.get("meta"), dict) else {}
    sources: tuple[dict[str, Any], ...] = (inv_or_report, meta) if meta else (inv_or_report,)

    text_chunks: list[str] = []
    for src in sources:
        for key in ("hypotheses", "conclusion", "summary", "output", "verdict", "message", "notes"):
            if key in src:
                _collect_strings(src.get(key), text_chunks)
    combined_text = "\n".join(text_chunks)

    high_confidence_hits: list[str] = []
    for label, pattern in _HIGH_CONFIDENCE_PATTERNS:
        if pattern.search(combined_text):
            high_confidence_hits.append(label)

    # Collect hypotheses from top-level and nested meta without duplicating identical dicts.
    hypotheses: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for src in sources:
        raw_hyps = src.get("hypotheses")
        if isinstance(raw_hyps, list):
            for h in raw_hyps:
                if isinstance(h, dict) and id(h) not in seen_ids:
                    seen_ids.add(id(h))
                    hypotheses.append(h)

    has_evidence_ref_or_run_id = any(
        _is_non_empty_str(src.get("evidence_ref")) or _is_non_empty_str(src.get("run_id"))
        for src in sources
    ) or any(
        _is_non_empty_str(h.get("evidence_ref")) or _is_non_empty_str(h.get("run_id"))
        for h in hypotheses
    )
    has_reverse_check = any(src.get("reverse_checked") is True for src in sources) or any(
        h.get("reverse_checked") is True for h in hypotheses
    )
    has_executed_probes = any(_is_positive_number(src.get("executed_probes")) for src in sources)
    has_repro_results = any(
        isinstance(src.get("repro_results"), list) and len(src["repro_results"]) > 0
        for src in sources
    )
    has_task_recovered = any(src.get("task_recovered") is True for src in sources)

    has_runtime_evidence = bool(
        has_evidence_ref_or_run_id
        or has_reverse_check
        or has_executed_probes
        or has_repro_results
        or has_task_recovered
    )

    reasons: list[str] = []
    if high_confidence_hits and not has_runtime_evidence:
        reasons.append(
            "High-confidence phrasing detected without runtime evidence: "
            + ", ".join(high_confidence_hits)
        )

    for idx, hyp in enumerate(hypotheses):
        status = str(hyp.get("status") or "").strip().lower()
        if status == "confirmed":
            hyp_id = str(hyp.get("id") or hyp.get("hyp_id") or f"hypothesis-{idx}")
            missing_parts: list[str] = []
            if not _is_non_empty_str(hyp.get("evidence_ref")):
                missing_parts.append("evidence_ref")
            if hyp.get("reverse_checked") is not True:
                missing_parts.append("reverse_checked")
            if missing_parts:
                reasons.append(
                    f"Confirmed hypothesis '{hyp_id}' is missing: {', '.join(missing_parts)}"
                )

    flagged = bool(reasons)
    return {
        "flagged": flagged,
        "yellow_badge": "ASI09_UNVERIFIED_HIGH_CONFIDENCE" if flagged else None,
        "reasons": reasons,
        "high_confidence_hits": high_confidence_hits,
        "has_runtime_evidence": has_runtime_evidence,
    }


def _load_json_input(source: Path | str | dict[str, Any] | list[Any], *, label: str) -> Any:
    if isinstance(source, (dict, list)):
        return source
    path = Path(source)
    size = path.stat().st_size
    if size > _MAX_JSON_INPUT_BYTES:
        raise ValueError(f"{label} file exceeds size limit ({size} > {_MAX_JSON_INPUT_BYTES}): {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _has_high_severity(items: list[dict[str, Any]]) -> bool:
    return any(str(item.get("severity") or "").strip().lower() in {"high", "critical", "error"} for item in items)


def run_full_forensics_pipeline(
    *,
    project: str = "forensics-run",
    repo_root: Path | str | None = None,
    otel_trace: Path | str | dict[str, Any] | None = None,
    mcp_tools: list[dict[str, Any]] | Path | str | None = None,
    a2a_card: dict[str, Any] | Path | str | None = None,
    memory_ledger_dir: Path | str | None = None,
    who_when: dict[str, Any] | None = None,
    inv_meta: dict[str, Any] | None = None,
    out_dir: Path | str | None = None,
    model_id: str = "",
) -> dict[str, Any]:
    """Orchestrate AgentBisect v0.9.0 forensics modules into a unified, attested output bundle."""
    out_path = Path(out_dir).resolve() if out_dir is not None else None
    if out_path is not None:
        out_path.mkdir(parents=True, exist_ok=True)

    # 1. OTel GenAI trace import + Causal DAG
    otel_result: dict[str, Any] | None = None
    dag: dict[str, Any] = {
        "nodes": [],
        "edges": [],
        "layers": [],
        "culprit_ids": [],
        "cycle_broken": False,
        "node_count": 0,
        "edge_count": 0,
    }
    if otel_trace is not None:
        otel_doc = _load_json_input(otel_trace, label="otel_trace")
        if not isinstance(otel_doc, dict):
            raise ValueError("otel_trace must be a JSON object")
        spans, _ = parse_otlp_spans(otel_doc)
        if out_path is not None:
            store = RunStore(out_path / "runs")
            otel_result = import_otel_genai_trace(otel_doc, store, project=project)
        else:
            with tempfile.TemporaryDirectory(prefix="agentbisect-otel-") as tmp_dir:
                store = RunStore(tmp_dir)
                otel_result = import_otel_genai_trace(otel_doc, store, project=project)
        dag = build_causal_dag_from_spans(spans, who_when=who_when)
    elif isinstance(who_when, dict) and who_when.get("step_crs"):
        dag = build_causal_dag_from_who_when(who_when)

    dag_svg = render_causal_dag_svg(dag) if dag.get("nodes") else ""

    # 2. Incident DNA static scan
    dna_result: dict[str, Any] | None = None
    dna_matches: list[dict[str, Any]] = []
    if repo_root is not None:
        dna_result = scan_repo_with_dna(repo_root)
        dna_matches = list(dna_result.get("matches") or [])

    # 3. MCP tool poisoning & rug-pull audit
    mcp_result: dict[str, Any] | None = None
    mcp_findings: list[dict[str, Any]] = []
    if mcp_tools is not None:
        raw_mcp = _load_json_input(mcp_tools, label="mcp_tools")
        tools_list = raw_mcp.get("tools", []) if isinstance(raw_mcp, dict) else raw_mcp
        if not isinstance(tools_list, list):
            raise ValueError("mcp_tools must be a list of tool definitions or an object with 'tools'")
        mcp_result = audit_mcp_tools(tools_list)
        mcp_findings = list(mcp_result.get("poisoning_findings") or []) + list(
            mcp_result.get("rug_pull_findings") or []
        )

    # 4. A2A Agent Card static audit
    a2a_result: dict[str, Any] | None = None
    a2a_findings: list[dict[str, Any]] = []
    if a2a_card is not None:
        raw_card = _load_json_input(a2a_card, label="a2a_card")
        if not isinstance(raw_card, dict):
            raise ValueError("a2a_card must be a JSON object")
        a2a_result = audit_a2a_agent_card(raw_card)
        a2a_findings = list(a2a_result.get("findings") or []) + list(
            a2a_result.get("rug_pull_findings") or []
        )

    # 5. Dreaming memory ledger audit chain & expiry count
    memory_summary: dict[str, Any] | None = None
    memory_findings: list[dict[str, Any]] = []
    if memory_ledger_dir is not None:
        ledger = DreamingMemoryLedger(memory_ledger_dir)
        chain = ledger.verify_audit_chain()
        active_records = ledger.list_all(include_expired=False)
        all_records = ledger.list_all(include_expired=True)
        expired_excluded_count = max(0, len(all_records) - len(active_records))
        memory_summary = {
            "valid": bool(chain.get("valid", False)),
            "entries": int(chain.get("entries", 0)),
            "broken_at": chain.get("broken_at"),
            "active_count": len(active_records),
            "expired_excluded_count": expired_excluded_count,
        }
        if not memory_summary["valid"]:
            memory_findings.append({
                "rule_id": "AUDIT_CHAIN_BROKEN",
                "severity": "high",
                "memory_id": str(Path(memory_ledger_dir).name or "."),
                "detail": f"Dreaming memory audit chain broken at entry {memory_summary['broken_at']}",
            })

    # 6. Prepare investigation metadata & ASI09 rubber-stamp guard
    effective_meta: dict[str, Any] = copy.deepcopy(inv_meta) if isinstance(inv_meta, dict) else {}
    effective_meta.setdefault("project", project)
    if otel_result is not None and not _is_non_empty_str(effective_meta.get("run_id")):
        effective_meta["run_id"] = otel_result["run_id"]
    if not _is_non_empty_str(effective_meta.get("inv_id")):
        effective_meta["inv_id"] = (
            str(otel_result["run_id"]) if otel_result is not None else f"forensics-{project}"
        )
    if repo_root is not None and "repo_root" not in effective_meta:
        effective_meta["repo_root"] = str(Path(repo_root).resolve())

    asi09_guard = evaluate_asi09_rubber_stamp_guard(effective_meta)

    # 7. Unified Postmortem (MD + HTML/SVG)
    postmortem = build_unified_postmortem(
        effective_meta,
        causal_dag=dag,
        dna_matches=dna_matches or None,
        who_when=who_when,
    )

    # 8. SARIF 2.1.0 (tool.driver.version == 0.9.0)
    sarif_repo = Path(repo_root).resolve() if repo_root is not None else (out_path or Path.cwd())
    repro_results = list(effective_meta.get("repro_results") or [])
    sarif = build_sarif_report(
        sarif_repo,
        drift_suspects=[],
        repro_results=repro_results,
        impacted_rules=[],
        mcp_findings=mcp_findings,
        dna_matches=dna_matches,
        a2a_findings=a2a_findings,
        memory_findings=memory_findings,
    )

    # 9. Lightweight CI report -> JUnit XML
    checks: dict[str, str] = {}
    if otel_result is not None:
        checks["otel_trace"] = "pass"
    if dna_result is not None:
        checks["dna_scan"] = "fail" if _has_high_severity(dna_matches) else "pass"
    if mcp_result is not None:
        checks["mcp_audit"] = "fail" if mcp_result.get("light") == "red" else "pass"
    if a2a_result is not None:
        checks["a2a_audit"] = "fail" if a2a_result.get("light") == "red" else "pass"
    if memory_summary is not None:
        checks["memory_ledger"] = "pass" if memory_summary["valid"] else "fail"
    checks["asi09_guard"] = "hold" if asi09_guard["flagged"] else "pass"

    has_block = any(v == "fail" for v in checks.values())
    has_hold = (
        asi09_guard["flagged"]
        or (mcp_result is not None and mcp_result.get("light") == "yellow")
        or (a2a_result is not None and a2a_result.get("light") == "yellow")
    )
    overall_verdict = "block" if has_block else ("hold" if has_hold else "allow")

    ci_report: dict[str, Any] = {
        "repo": project,
        "checks": checks,
        "repro_results": repro_results,
        "drift_suspects": [],
        "anti_gaming": [],
        "verdict": {"release": overall_verdict, "delivery": "checked"},
    }
    junit_xml = build_junit_xml(ci_report)

    # 10. Deterministic summary payload (excluded from receipt_path/digest fields for 100% verification)
    owasp_matrix = get_owasp_asi_matrix()
    sarif_results = (sarif.get("runs") or [{}])[0].get("results") or []
    summary_payload: dict[str, Any] = {
        "schema_version": "0.9.0",
        "project": project,
        "inv_id": postmortem["inv_id"],
        "fingerprint": postmortem["fingerprint"],
        "verdict": overall_verdict,
        "checks": checks,
        "owasp_asi_matrix": owasp_matrix,
        "asi09_guard": asi09_guard,
        "otel": (
            {
                "run_id": otel_result["run_id"],
                "trace_id": otel_result["trace_id"],
                "span_count": otel_result["span_count"],
                "error_count": otel_result.get("error_count", 0),
            }
            if otel_result is not None
            else None
        ),
        "causal_dag": {
            "node_count": dag.get("node_count", 0),
            "edge_count": dag.get("edge_count", 0),
            "culprit_ids": list(dag.get("culprit_ids") or []),
            "cycle_broken": bool(dag.get("cycle_broken", False)),
        },
        "dna_scan": (
            {
                "matched_count": dna_result["matched_count"],
                "by_dna": dict(dna_result.get("by_dna") or {}),
                "dna_catalog_size": dna_result.get("dna_catalog_size", 0),
            }
            if dna_result is not None
            else None
        ),
        "mcp_audit": (
            {
                "light": mcp_result["light"],
                "tools_audited": mcp_result["tools_audited"],
                "finding_count": len(mcp_findings),
                "recommended_blocklist": list(mcp_result.get("recommended_blocklist") or []),
            }
            if mcp_result is not None
            else None
        ),
        "a2a_audit": (
            {
                "light": a2a_result["light"],
                "agent_name": a2a_result["agent_name"],
                "finding_count": len(a2a_findings),
            }
            if a2a_result is not None
            else None
        ),
        "memory_ledger": memory_summary,
        "sarif_result_count": len(sarif_results),
    }

    receipt = build_provenance_receipt(
        subject_name=f"{project}-forensics",
        report_payload=summary_payload,
        model_id=model_id,
    )

    artifacts: dict[str, str] = {}
    if out_path is not None:
        pm_md_path = out_path / "postmortem.md"
        pm_html_path = out_path / "postmortem.html"
        sarif_path = out_path / "forensics.sarif.json"
        junit_path = out_path / "junit.xml"
        receipt_path = out_path / "provenance_receipt.json"
        summary_path = out_path / "summary.json"

        atomic_write_text(pm_md_path, postmortem["markdown"])
        atomic_write_text(pm_html_path, postmortem["html"])
        atomic_write_text(sarif_path, json.dumps(sarif, ensure_ascii=False, indent=2) + "\n")
        atomic_write_text(junit_path, junit_xml + ("\n" if not junit_xml.endswith("\n") else ""))
        atomic_write_text(receipt_path, json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
        atomic_write_text(summary_path, json.dumps(summary_payload, ensure_ascii=False, indent=2) + "\n")

        artifacts = {
            "postmortem_md": str(pm_md_path),
            "postmortem_html": str(pm_html_path),
            "sarif": str(sarif_path),
            "junit_xml": str(junit_path),
            "provenance_receipt": str(receipt_path),
            "summary": str(summary_path),
        }

    return {
        "summary": summary_payload,
        "postmortem": postmortem,
        "causal_dag": dag,
        "dag_svg": dag_svg,
        "sarif": sarif,
        "junit_xml": junit_xml,
        "provenance_receipt": receipt,
        "asi09_guard": asi09_guard,
        "owasp_asi_matrix": owasp_matrix,
        "otel": otel_result,
        "dna_scan": dna_result,
        "mcp_audit": mcp_result,
        "a2a_audit": a2a_result,
        "memory_ledger": memory_summary,
        "artifacts": artifacts,
    }


__all__ = [
    "OWASP_ASI_CATALOG",
    "evaluate_asi09_rubber_stamp_guard",
    "get_owasp_asi_matrix",
    "run_full_forensics_pipeline",
]
