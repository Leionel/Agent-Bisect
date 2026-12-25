"""Forensic Postmortem Card generator (PR-ready Markdown + self-contained HTML/SVG).

Pure Python 3.12 standard library. Automatically redacts secrets via DLP patterns
and strips host absolute paths before rendering.
"""
from __future__ import annotations

import html
import re
from typing import Any

from .mcp_audit import redact_dlp_payload

_WIN_ABS_PATH_RE = re.compile(r"[A-Za-z]:\\(?:[^\s\"'`<>|*?]+\\)+([^\s\"'`<>|*?\\]+)")
_POSIX_HOME_RE = re.compile(r"(?:/home/[^/\s\"']+|/Users/[^/\s\"']+)/([^\s\"']*)")


def _scrub_paths(obj: Any) -> Any:
    if isinstance(obj, str):
        s = _WIN_ABS_PATH_RE.sub(r"<repo>/\1", obj)
        s = _POSIX_HOME_RE.sub(r"<home>/\1", s)
        return s
    if isinstance(obj, dict):
        return {k: _scrub_paths(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub_paths(x) for x in obj]
    return obj


def build_postmortem_payload(
    inv_meta: dict[str, Any],
    *,
    who_when: dict[str, Any] | None = None,
    compete_result: dict[str, Any] | None = None,
    dna_matches: list[dict[str, Any]] | None = None,
    memory_forgetting: dict[str, Any] | None = None,
    rsi_cases_count: int = 0,
) -> dict[str, Any]:
    """Assemble a sanitized, shareable Forensic Postmortem payload."""
    hyps = list(inv_meta.get("hypotheses") or [])
    confirmed = [h for h in hyps if h.get("status") == "confirmed"]
    refuted = [h for h in hyps if h.get("status") == "refuted"]
    exports = list(inv_meta.get("exports") or [])

    raw_payload: dict[str, Any] = {
        "inv_id": str(inv_meta.get("inv_id") or "unknown"),
        "project": str(inv_meta.get("project") or "unknown"),
        "question": str(inv_meta.get("question") or ""),
        "execution_mode": str(inv_meta.get("execution_mode") or "sequential_single_agent"),
        "verdict": dict(inv_meta.get("verdict") or {}),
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
                "name": e.get("name"),
                "mode": e.get("mode", "continuous_regression"),
                "intent": e.get("intent", "reproduce_bug"),
                "zero_agentbisect_import": bool(e.get("zero_agentbisect_import", True)),
            }
            for e in exports
        ],
        "rsi_cases_count": int(rsi_cases_count or len(inv_meta.get("rsi_exports") or [])),
        "who_when": who_when,
        "compete_result": compete_result,
        "dna_matches": list(dna_matches or [])[:10],
        "memory_forgetting": memory_forgetting,
        "writes_original_repo": False,
    }
    redacted, _hits = redact_dlp_payload(raw_payload)
    return _scrub_paths(redacted)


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
    if cr or mf or dna:
        lines.extend(["", "## 3. Verification, Memory Hygiene & Incident DNA", ""])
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
            lbl = esc(f"#{row.get('step')} {row.get('agent')}:{row.get('label')}")
            parts.append(f'<text x="8" y="{y + 17}" font-size="12" fill="#e2e8f0" font-family="monospace">{lbl[:30]}</text>')
            parts.append(f'<rect x="260" y="{y}" width="320" height="{bar_h - 4}" rx="4" fill="#1e293b"/>')
            parts.append(f'<rect x="260" y="{y}" width="{w}" height="{bar_h - 4}" rx="4" fill="{fill}"/>')
            parts.append(f'<text x="590" y="{y + 17}" font-size="12" fill="#f8fafc" font-family="monospace">{crs:.2f}</text>')
        parts.append("</svg>")
        svg_bars = "\n".join(parts)

    conf_items = "".join(
        f'<li><span class="tag ok">confirmed</span> <strong>{esc(str(h.get("hyp_id") or ""))}</strong>: {esc(str(h.get("statement") or ""))}</li>'
        for h in (payload.get("confirmed_hypotheses") or [])
    )
    ref_items = "".join(
        f'<li><span class="tag ref">refuted</span> <strong>{esc(str(h.get("hyp_id") or ""))}</strong>: {esc(str(h.get("statement") or ""))}</li>'
        for h in (payload.get("refuted_hypotheses") or [])
    )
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
</style>
</head>
<body>
  <main class="card">
    <header class="head">
      <div>
        <h1>AgentBisect Forensic Postmortem · {esc(str(payload.get("project") or ""))}</h1>
        <div class="meta">ID: {esc(str(payload.get("inv_id") or ""))} · Mode: {esc(str(payload.get("execution_mode") or ""))} · Original Repo Writes: 0</div>
      </div>
      <span class="badge">Gate: {esc(release)}</span>
    </header>
    <p>{esc(str(payload.get("question") or ""))}</p>
    <h2>1. Counterfactual Hypotheses</h2>
    <ul>{conf_items}{ref_items or ("<li>No refuted hypotheses recorded.</li>" if not conf_items else "")}</ul>
    {"<h2>2. Who&amp;When Causal Responsibility (CRS)</h2>" + svg_bars if svg_bars else ""}
    <h2>3. Long-Term Regression &amp; Evolution Outputs</h2>
    <div class="meta">Exported pytest guards: {len(payload.get("exports") or [])} · RSI cases: {int(payload.get("rsi_cases_count") or 0)}</div>
  </main>
</body>
</html>
"""
