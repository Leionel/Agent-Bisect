"""Forensic Postmortem Card generator (PR-ready Markdown + self-contained HTML/SVG).

Pure Python 3.12 standard library. Automatically redacts secrets via DLP patterns
and strips host absolute paths before rendering.
"""
from __future__ import annotations

import hashlib
import html
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .causal_dag import build_causal_dag_from_who_when, render_causal_dag_svg
from .mcp_audit import redact_dlp_payload
from .sanitize import sanitize_payload

_WIN_ABS_PATH_RE = re.compile(r"[A-Za-z]:\\(?:[^\s\"'`<>|*?]+\\)+([^\s\"'`<>|*?\\]+)")
_WIN_UNC_PATH_RE = re.compile(r"\\\\[^\\\s\"'`<>|*?]+\\[^\\\s\"'`<>|*?]+(?:\\[^\s\"'`<>|*?]+)*")
_POSIX_HOME_RE = re.compile(r"(?:/home/[^/\s\"']+|/Users/[^/\s\"']+)/([^\s\"']*)")
_POSIX_SYS_PATH_RE = re.compile(r"(?<![A-Za-z0-9_>.-])/(?:tmp|opt|var|private)/(?:[^\s\"'`<>|*?]+)")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _scrub_unc_match(match: re.Match[str]) -> str:
    parts = [p for p in match.group(0).lstrip("\\").split("\\") if p]
    if len(parts) > 2:
        return f"<unc>/{parts[-1]}"
    return "<unc>"


def _scrub_posix_sys_match(match: re.Match[str]) -> str:
    raw = match.group(0)
    prefix = raw.split("/", 2)[1]
    parts = [p for p in raw.split("/") if p]
    if len(parts) >= 2:
        return f"<{prefix}>/{parts[-1]}"
    return f"<{prefix}>"


def _scrub_paths(obj: Any) -> Any:
    if isinstance(obj, str):
        s = _WIN_UNC_PATH_RE.sub(_scrub_unc_match, obj)
        s = _WIN_ABS_PATH_RE.sub(r"<repo>/\1", s)
        s = _POSIX_HOME_RE.sub(r"<home>/\1", s)
        s = _POSIX_SYS_PATH_RE.sub(_scrub_posix_sys_match, s)
        return s
    if isinstance(obj, dict):
        return {k: _scrub_paths(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub_paths(x) for x in obj]
    return obj


def _sanitize_obj(obj: Any, *, workspace_root: Path | str | None = None) -> Any:
    redacted, _hits = redact_dlp_payload(obj)
    sanitized, _receipt = sanitize_payload(redacted, workspace_root=workspace_root)
    return _scrub_paths(sanitized)


def compute_incident_fingerprint(inv_meta: dict[str, Any]) -> str:
    """Compute a deterministic 12-hex fingerprint to detect recurring incidents across investigations."""
    meta = inv_meta.get("meta") if isinstance(inv_meta.get("meta"), dict) else inv_meta
    project = str(meta.get("project") or "default").strip().lower()
    hyps = meta.get("hypotheses") or []
    lead_hyp = next((h for h in hyps if h.get("status") == "confirmed"), None) or (hyps[0] if hyps else {})
    stmt = " ".join(str(lead_hyp.get("statement") or meta.get("question") or "").lower().split())[:100]
    drift_list = (meta.get("intake_brief") or {}).get("drift_suspects") or []
    top_drift = drift_list[0] if drift_list else {}
    sig = f"{project}|{top_drift.get('kind', '')}|{top_drift.get('file', '')}|{stmt}"
    return hashlib.sha256(sig.encode("utf-8")).hexdigest()[:12]


def build_postmortem_payload(
    inv_meta: dict[str, Any],
    *,
    who_when: dict[str, Any] | None = None,
    causal_dag: dict[str, Any] | None = None,
    compete_result: dict[str, Any] | None = None,
    dna_matches: list[dict[str, Any]] | None = None,
    memory_forgetting: dict[str, Any] | None = None,
    rsi_cases_count: int = 0,
    tested_commit: str | None = None,
    patch_sha256: str | None = None,
    repro_command: str | None = None,
) -> dict[str, Any]:
    """Assemble a sanitized, shareable Forensic Postmortem payload."""
    hyps = list(inv_meta.get("hypotheses") or [])
    confirmed = [h for h in hyps if h.get("status") == "confirmed"]
    refuted = [h for h in hyps if h.get("status") == "refuted"]
    exports = list(inv_meta.get("exports") or [])
    bisect = inv_meta.get("bisect_result") if isinstance(inv_meta.get("bisect_result"), dict) else {}

    eff_who_when = who_when if who_when is not None else inv_meta.get("who_when")
    eff_causal_dag = causal_dag if causal_dag is not None else inv_meta.get("causal_dag")
    if eff_causal_dag is None and isinstance(eff_who_when, dict) and eff_who_when.get("step_crs"):
        eff_causal_dag = build_causal_dag_from_who_when(eff_who_when)
    eff_compete = compete_result if compete_result is not None else inv_meta.get("compete_result")
    eff_dna = dna_matches if dna_matches is not None else inv_meta.get("dna_matches")
    eff_mf = memory_forgetting if memory_forgetting is not None else inv_meta.get("memory_forgetting")

    resolved_commit = str(tested_commit or inv_meta.get("tested_commit") or bisect.get("first_bad_commit") or "")
    resolved_patch_sha = str(
        patch_sha256
        or inv_meta.get("patch_sha256")
        or (eff_compete.get("patch_sha256") if isinstance(eff_compete, dict) else "")
        or ""
    )
    resolved_repro = str(repro_command or inv_meta.get("repro_command") or "")
    if not resolved_repro and exports:
        last_export = exports[-1]
        raw_target = str(last_export.get("test_file") or last_export.get("name") or "")
        if raw_target:
            resolved_repro = f"python -m pytest -q {Path(raw_target).name}"

    raw_payload: dict[str, Any] = {
        "inv_id": str(inv_meta.get("inv_id") or "unknown"),
        "project": str(inv_meta.get("project") or "unknown"),
        "question": str(inv_meta.get("question") or ""),
        "execution_mode": str(inv_meta.get("execution_mode") or "sequential_single_agent"),
        "verdict": dict(inv_meta.get("verdict") or {}),
        "tested_commit": resolved_commit,
        "patch_sha256": resolved_patch_sha,
        "repro_command": resolved_repro,
        "confirmed_hypotheses": [
            {
                "hyp_id": h.get("hyp_id"),
                "statement": h.get("statement"),
                "evidence_ref": h.get("evidence_ref"),
                "reverse_checked": bool(h.get("reverse_checked")),
                "claim_minimal": bool(h.get("claim_minimal")),
            }
            for h in confirmed
        ],
        "refuted_hypotheses": [
            {"hyp_id": h.get("hyp_id"), "statement": h.get("statement")}
            for h in refuted
        ],
        "exports": [
            {
                "name": e.get("name") or Path(str(e.get("test_file") or "")).name,
                "mode": e.get("mode", "continuous_regression"),
                "intent": e.get("intent", "reproduce_bug"),
                "zero_agentbisect_import": bool(e.get("zero_agentbisect_import", True)),
            }
            for e in exports
        ],
        "rsi_cases_count": int(rsi_cases_count or len(inv_meta.get("rsi_exports") or [])),
        "who_when": eff_who_when,
        "causal_dag": eff_causal_dag,
        "compete_result": eff_compete,
        "dna_matches": list(eff_dna or [])[:10],
        "memory_forgetting": eff_mf,
        "writes_original_repo": False,
    }
    return _sanitize_obj(raw_payload, workspace_root=inv_meta.get("repo_root"))


def render_postmortem_markdown(payload: dict[str, Any]) -> str:
    """Render a PR/Issue-ready Forensic Postmortem Markdown card."""
    v = payload.get("verdict") or {}
    lines = [
        f"# AgentBisect Forensic Postmortem — `{payload.get('project')}` (`{payload.get('inv_id')}`)",
        "",
        f"> **Delivery**: `{v.get('delivery', 'inconclusive')}` · "
        f"**Explanation**: `{v.get('explanation', 'pending')}` · "
        f"**Release Gate**: `{v.get('release', 'hold')}` · "
        f"**Mode**: `{payload.get('execution_mode', 'sequential_single_agent')}` · "
        f"**Original Repo Writes**: `0`",
        "",
        f"**Question**: {payload.get('question') or '-'}",
        "",
        "## 1. Hypotheses Ledger (Confirmed vs Refuted)",
        "",
        "| Status | ID | Finding | Evidence `run_id` | Reverse Check |",
        "| --- | --- | --- | --- | --- |",
    ]
    for h in payload.get("confirmed_hypotheses") or []:
        lines.append(
            f"| ✅ `confirmed` | `{h.get('hyp_id')}` | {h.get('statement')} | "
            f"`{h.get('evidence_ref') or '-'}` | `{h.get('reverse_checked')}` |"
        )
    for h in payload.get("refuted_hypotheses") or []:
        lines.append(f"| ❌ `refuted` | `{h.get('hyp_id')}` | {h.get('statement')} | `-` | `-` |")
    if not (payload.get("confirmed_hypotheses") or payload.get("refuted_hypotheses")):
        lines.append("| ⏳ `pending` | `-` | No confirmed or refuted hypotheses yet | `-` | `-` |")

    ww = payload.get("who_when")
    if isinstance(ww, dict):
        lines.extend([
            "",
            "## 2. Who&When Attribution & CRS",
            "",
            f"- **Mode**: `{ww.get('mode')}` | **Who**: `{', '.join(ww.get('who_agents') or [])}` | "
            f"**When**: `{ww.get('when_steps')}` | **1-Minimal**: `{ww.get('verified_1_minimal')}` | "
            f"**Task Recovered**: `{ww.get('task_recovered')}`",
            "",
            "| Step | Agent | Label | CRS | Culprit |",
            "| ---: | --- | --- | ---: | --- |",
        ])
        for row in ww.get("step_crs") or []:
            lines.append(
                f"| {row.get('step')} | `{row.get('agent')}` | `{row.get('label')}` | "
                f"{row.get('crs')} | {'YES' if row.get('is_culprit') else '-'} |"
            )

    dna = payload.get("dna_matches") or []
    mf = payload.get("memory_forgetting")
    cr = payload.get("compete_result")
    if cr or mf or dna or payload.get("tested_commit") or payload.get("patch_sha256") or payload.get("repro_command"):
        lines.extend(["", "## 3. Verification, Memory Hygiene & Incident DNA", ""])
        if payload.get("tested_commit"):
            lines.append(f"- **Tested Commit**: `{payload.get('tested_commit')}`")
        if payload.get("patch_sha256"):
            lines.append(f"- **Patch SHA-256**: `{payload.get('patch_sha256')}`")
        if payload.get("repro_command"):
            lines.append(f"- **Repro Command**: `{payload.get('repro_command')}`")
        if isinstance(cr, dict):
            lines.append(f"- **Patch Compete Winner**: `{cr.get('winner') or cr.get('selected') or '-'}`")
        if isinstance(mf, dict):
            lines.append(
                f"- **Memory Forgetting Verdict**: `{mf.get('verdict')}` "
                f"(naive forget deficit: `{mf.get('naive_delete_had_forget_deficit')}`)"
            )
        if dna:
            dna_tags = ", ".join(f"`{d.get('dna_id')}`" for d in dna[:6])
            lines.append(f"- **Matched Incident DNA**: {dna_tags}")

    lines.extend([
        "",
        "## 4. Long-Term Artifacts",
        "",
        f"- **Exported Standalone Pytest Guards**: `{len(payload.get('exports') or [])}`",
        f"- **RSI Evaluation Cases**: `{payload.get('rsi_cases_count', 0)}`",
    ])
    for ex in payload.get("exports") or []:
        lines.append(
            f"  - `{ex.get('name')}` (`mode={ex.get('mode')}`, `intent={ex.get('intent')}`, "
            f"`zero_agentbisect_import={ex.get('zero_agentbisect_import')}`)"
        )
    lines.append("")
    return "\n".join(lines)


def render_postmortem_html(payload: dict[str, Any]) -> str:
    """Render a self-contained single-file HTML/SVG Forensic Postmortem Card (XSS-safe)."""
    esc = html.escape
    v = payload.get("verdict") or {}
    release = str(v.get("release") or "hold")
    badge_color = "#10b981" if release == "allow" else ("#ef4444" if release == "block" else "#f59e0b")

    ww = payload.get("who_when") if isinstance(payload.get("who_when"), dict) else {}
    crs_rows = list(ww.get("step_crs") or [])
    svg_bars = ""
    if crs_rows:
        bar_h = 26
        svg_h = max(60, len(crs_rows) * 34 + 16)
        parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="100%" viewBox="0 0 640 {svg_h}" role="img" aria-label="CRS Attribution Chart">']
        for i, row in enumerate(crs_rows):
            y = 10 + i * 34
            crs = max(0.0, min(1.0, float(row.get("crs") or 0.0)))
            w = int(round(crs * 320))
            fill = "#ef4444" if row.get("is_culprit") else "#94a3b8"
            raw_lbl = f"#{row.get('step')} {row.get('agent')}:{row.get('label')}"
            lbl = esc(raw_lbl[:30])
            parts.append(f'<text x="8" y="{y + 17}" font-size="12" fill="#e2e8f0" font-family="monospace">{lbl}</text>')
            parts.append(f'<rect x="260" y="{y}" width="320" height="{bar_h - 4}" rx="4" fill="#1e293b"/>')
            parts.append(f'<rect x="260" y="{y}" width="{w}" height="{bar_h - 4}" rx="4" fill="{fill}"/>')
            parts.append(f'<text x="590" y="{y + 17}" font-size="12" fill="#f8fafc" font-family="monospace">{crs:.2f}</text>')
        parts.append("</svg>")
        svg_bars = "\n".join(parts)

    dag = payload.get("causal_dag")
    dag_svg = ""
    if isinstance(dag, dict) and (dag.get("nodes") or []):
        dag_svg = render_causal_dag_svg(dag)
    sec2_body = ""
    if svg_bars and dag_svg:
        sec2_body = (
            "<h2>2. Who&amp;When Causal Responsibility (CRS)</h2>"
            + svg_bars
            + '<div style="margin-top:12px">'
            + dag_svg
            + "</div>"
        )
    elif svg_bars:
        sec2_body = "<h2>2. Who&amp;When Causal Responsibility (CRS)</h2>" + svg_bars
    elif dag_svg:
        sec2_body = "<h2>2. Who&amp;When Causal Responsibility (CRS)</h2>" + dag_svg

    conf_items = "".join(
        f'<li><span class="tag ok">confirmed</span> <strong>{esc(str(h.get("hyp_id") or ""))}</strong>: {esc(str(h.get("statement") or ""))}</li>'
        for h in (payload.get("confirmed_hypotheses") or [])
    )
    ref_items = "".join(
        f'<li><span class="tag ref">refuted</span> <strong>{esc(str(h.get("hyp_id") or ""))}</strong>: {esc(str(h.get("statement") or ""))}</li>'
        for h in (payload.get("refuted_hypotheses") or [])
    )
    cr = payload.get("compete_result") if isinstance(payload.get("compete_result"), dict) else None
    mf = payload.get("memory_forgetting") if isinstance(payload.get("memory_forgetting"), dict) else None
    dna = list(payload.get("dna_matches") or [])
    tested_commit = str(payload.get("tested_commit") or "")
    patch_sha256 = str(payload.get("patch_sha256") or "")
    repro_command = str(payload.get("repro_command") or "")

    sec3_items: list[str] = []
    if tested_commit:
        sec3_items.append(f"<li><strong>Tested Commit</strong>: <code>{esc(tested_commit)}</code></li>")
    if patch_sha256:
        sec3_items.append(f"<li><strong>Patch SHA-256</strong>: <code>{esc(patch_sha256)}</code></li>")
    if repro_command:
        sec3_items.append(f"<li><strong>Repro Command</strong>: <code>{esc(repro_command)}</code></li>")
    if cr is not None:
        winner = str(cr.get("winner") or cr.get("selected") or "-")
        sec3_items.append(f"<li><strong>Patch Compete Winner</strong>: <code>{esc(winner)}</code></li>")
    if mf is not None:
        verdict_txt = str(mf.get("verdict") or "-")
        deficit_txt = str(mf.get("naive_delete_had_forget_deficit"))
        sec3_items.append(
            f"<li><strong>Memory Forgetting Verdict</strong>: <code>{esc(verdict_txt)}</code> "
            f"(naive forget deficit: <code>{esc(deficit_txt)}</code>)</li>"
        )
    if dna:
        dna_html = ", ".join(f"<code>{esc(str(d.get('dna_id') or ''))}</code>" for d in dna[:6])
        sec3_items.append(f"<li><strong>Matched Incident DNA</strong>: {dna_html}</li>")
    sec3_block = (
        f"<h2>3. Verification, Memory Hygiene &amp; Incident DNA</h2>\n    <ul>{''.join(sec3_items)}</ul>"
        if sec3_items
        else ""
    )
    commit_meta = f" · Commit: {esc(tested_commit)}" if tested_commit else ""

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>AgentBisect Postmortem — {esc(str(payload.get("project") or ""))}</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; background: #0b1120; color: #e2e8f0; margin: 0; padding: 32px; }}
  .card {{ max-width: 920px; margin: 0 auto; background: #111827; border: 1px solid #1f2937; border-radius: 16px; padding: 28px 32px; box-shadow: 0 20px 50px rgba(0,0,0,.45); }}
  .head {{ display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #1f2937; padding-bottom: 16px; margin-bottom: 20px; }}
  .badge {{ background: {badge_color}; color: #0b1120; font-weight: 700; padding: 6px 14px; border-radius: 999px; text-transform: uppercase; font-size: 13px; }}
  h1 {{ font-size: 22px; margin: 0; }}
  h2 {{ font-size: 16px; color: #93c5fd; margin: 22px 0 10px; }}
  ul {{ padding-left: 18px; line-height: 1.7; }}
  .tag {{ font-size: 11px; padding: 2px 8px; border-radius: 4px; font-weight: 600; margin-right: 6px; }}
  .tag.ok {{ background: rgba(16,185,129,.2); color: #34d399; }}
  .tag.ref {{ background: rgba(239,68,68,.2); color: #f87171; }}
  .meta {{ color: #94a3b8; font-size: 13px; margin-top: 6px; }}
  code {{ background: #1e293b; color: #f8fafc; padding: 1px 6px; border-radius: 4px; font-size: 12px; }}
</style>
</head>
<body>
  <main class="card">
    <header class="head">
      <div>
        <h1>AgentBisect Forensic Postmortem · {esc(str(payload.get("project") or ""))}</h1>
        <div class="meta">ID: {esc(str(payload.get("inv_id") or ""))} · Mode: {esc(str(payload.get("execution_mode") or ""))} · Original Repo Writes: 0{commit_meta}</div>
      </div>
      <span class="badge">Gate: {esc(release)}</span>
    </header>
    <p>{esc(str(payload.get("question") or ""))}</p>
    <h2>1. Counterfactual Hypotheses</h2>
    <ul>{conf_items}{ref_items or ("<li>No refuted hypotheses recorded.</li>" if not conf_items else "")}</ul>
    {sec2_body}
    {sec3_block}
    <h2>4. Long-Term Regression &amp; Evolution Outputs</h2>
    <div class="meta">Exported pytest guards: {len(payload.get("exports") or [])} · RSI cases: {int(payload.get("rsi_cases_count") or 0)}</div>
  </main>
</body>
</html>
"""


def build_unified_postmortem(
    inv_or_loaded: dict[str, Any],
    *,
    all_investigations: list[dict[str, Any]] | None = None,
    who_when: dict[str, Any] | None = None,
    causal_dag: dict[str, Any] | None = None,
    compete_result: dict[str, Any] | None = None,
    dna_matches: list[dict[str, Any]] | None = None,
    memory_forgetting: dict[str, Any] | None = None,
    rsi_cases_count: int = 0,
    tested_commit: str | None = None,
    patch_sha256: str | None = None,
    repro_command: str | None = None,
) -> dict[str, Any]:
    """Unified sanitized postmortem builder returning Markdown, HTML/SVG, payload, and recurrence stats."""
    is_loaded = isinstance(inv_or_loaded.get("meta"), dict)
    meta = inv_or_loaded["meta"] if is_loaded else inv_or_loaded
    inv_id = str(meta.get("inv_id") or "unknown")
    project = str(meta.get("project") or "default")
    fingerprint = compute_incident_fingerprint(meta)

    related: list[str] = []
    for other in all_investigations or []:
        other_meta = other["meta"] if isinstance(other.get("meta"), dict) else other
        oid = str(other_meta.get("inv_id") or "")
        if not oid or oid == inv_id:
            continue
        if compute_incident_fingerprint(other_meta) == fingerprint:
            related.append(oid)

    recurrence_count = len(related)
    payload = build_postmortem_payload(
        meta,
        who_when=who_when,
        causal_dag=causal_dag,
        compete_result=compete_result,
        dna_matches=dna_matches,
        memory_forgetting=memory_forgetting,
        rsi_cases_count=rsi_cases_count,
        tested_commit=tested_commit,
        patch_sha256=patch_sha256,
        repro_command=repro_command,
    )

    ws_root = meta.get("repo_root")
    hyps = _sanitize_obj(list(meta.get("hypotheses") or []), workspace_root=ws_root)
    exports = list(meta.get("exports") or [])
    raw_rules = inv_or_loaded.get("rules") if is_loaded and inv_or_loaded.get("rules") is not None else meta.get("rule_refs")
    rules = _sanitize_obj(list(raw_rules or []), workspace_root=ws_root)
    bisect = _sanitize_obj(dict(meta.get("bisect_result") or {}), workspace_root=ws_root)
    sb = _sanitize_obj(dict(meta.get("step_bisect_result") or {}), workspace_root=ws_root)
    verdict = payload.get("verdict") or {}

    lines = [
        f"# 事故复盘单 · {payload.get('project') or project} (`{inv_id[:8]}`)",
        "",
        f"- **故障指纹 (Fingerprint)**：`{fingerprint}`",
        f"- **历史同类复发次数**：`{recurrence_count}`" + (f"（关联：{', '.join(x[:8] for x in related[:5])}）" if related else ""),
        f"- **当前状态**：`{meta.get('status', 'open')}`",
        f"- **发布建议**：`{(verdict.get('release') if isinstance(verdict, dict) else None) or 'pending'}`",
        f"- **生成时间**：`{_utc_now()}`",
    ]
    if payload.get("tested_commit"):
        lines.append(f"- **Tested Commit**：`{payload.get('tested_commit')}`")
    if payload.get("patch_sha256"):
        lines.append(f"- **Patch SHA-256**：`{payload.get('patch_sha256')}`")

    lines.extend([
        "",
        "## 1. 现象摘要",
        "",
        str(payload.get("question") or "未记录问题描述"),
        "",
        "## 2. 假设与反事实证据",
        "",
    ])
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

    if payload.get("who_when") or payload.get("compete_result") or payload.get("memory_forgetting") or payload.get("dna_matches"):
        lines.append("## 3b. 归因、补丁验证与 Incident DNA")
        lines.append("")
        ww = payload.get("who_when")
        if isinstance(ww, dict):
            lines.append(
                f"- **Who&When**：`{ww.get('mode')}` · Who: `{', '.join(ww.get('who_agents') or [])}` · "
                f"When: `{ww.get('when_steps')}` · 1-Minimal: `{ww.get('verified_1_minimal')}`"
            )
        cr = payload.get("compete_result")
        if isinstance(cr, dict):
            lines.append(f"- **Patch Compete Winner**：`{cr.get('winner') or cr.get('selected') or '-'}`")
        mf = payload.get("memory_forgetting")
        if isinstance(mf, dict):
            lines.append(
                f"- **Memory Forgetting Verdict**：`{mf.get('verdict')}` "
                f"(naive forget deficit: `{mf.get('naive_delete_had_forget_deficit')}`)"
            )
        dna = payload.get("dna_matches") or []
        if dna:
            dna_tags = ", ".join(f"`{d.get('dna_id')}`" for d in dna[:6])
            lines.append(f"- **Matched Incident DNA**：{dna_tags}")
        lines.append("")

    lines.append("## 4. 已导出回归测试与复现命令")
    lines.append("")
    if exports:
        for ex in exports:
            tf = Path(str(ex.get("test_file") or ex.get("name") or "test_repro.py")).name
            sc = ex.get("self_check") or {}
            lines.append(f"- `{tf}`（空目录自检：`{'通过' if sc.get('passed') else '未通过/未运行'}`）")
        lines.append("")
        lines.append("```powershell")
        lines.append(str(payload.get("repro_command") or f"python -m pytest -q {Path(str(exports[-1].get('test_file') or 'test_repro.py')).name}"))
        lines.append("```")
    elif payload.get("repro_command"):
        lines.append("```powershell")
        lines.append(str(payload.get("repro_command")))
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

    clean_md = str(_sanitize_obj("\n".join(lines).strip() + "\n", workspace_root=ws_root))
    html_doc = render_postmortem_html(payload)
    return {
        "inv_id": inv_id,
        "fingerprint": fingerprint,
        "recurrence_count": recurrence_count,
        "related_inv_ids": related,
        "filename": f"postmortem-{inv_id[:8]}.md",
        "markdown": clean_md,
        "html": html_doc,
        "payload": payload,
    }
