"""Self-contained offline HTML Incident Bundle exporter.

Pure Python standard library (zero openJiuwen import, zero external CDN/JS).
Packages an investigation record, shadow dry-run ledger, bisect trace,
patch-compete matrix, and standalone pytest code into one double-click HTML file
with automatic secret/path redaction enabled by default.
"""
from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .sanitize import sanitize_payload


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""), quote=True)


def _safe_json_for_script(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2).replace("</", "<\\/")


def render_incident_html(
    bundle_data: dict[str, Any],
    *,
    title: str = "AgentBisect Incident Bundle",
    sanitize: bool = True,
    workspace_root: Path | str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Render a zero-dependency interactive HTML incident bundle and return (html_str, receipt)."""
    if sanitize:
        clean_data, receipt = sanitize_payload(bundle_data, workspace_root=workspace_root)
    else:
        clean_data = bundle_data
        receipt = {"total_redactions": 0, "by_rule": {}, "clean_verified": False}

    meta = clean_data.get("meta") if isinstance(clean_data.get("meta"), dict) else {}
    verdict = clean_data.get("verdict") or meta.get("verdict") or {}
    hypotheses = clean_data.get("hypotheses") or meta.get("hypotheses") or []
    shadow_events = clean_data.get("shadow_events") or []
    bisect_res = clean_data.get("bisect_result") or meta.get("bisect_result") or {}
    compete_res = clean_data.get("patch_compete") or {}
    repro_code = str(clean_data.get("repro_test_code") or "")
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    delivery = verdict.get("delivery", "inconclusive")
    explanation = verdict.get("explanation", "pending_evidence")
    release = verdict.get("release", "hold")
    badge_cls = "pass" if release == "allow" else ("fail" if release == "block" else "hold")

    hyp_rows = "".join(
        f"<tr><td><code>{_esc(h.get('hyp_id'))}</code></td>"
        f"<td><span class='pill {_esc(h.get('status'))}'>{_esc(h.get('status'))}</span></td>"
        f"<td>{_esc(h.get('statement'))}</td>"
        f"<td><code>{_esc(h.get('evidence_ref') or '-')}</code>"
        f"{' · 反向核验' if h.get('reverse_checked') else ''}</td></tr>"
        for h in hypotheses
    ) or "<tr><td colspan='4' class='muted'>暂无假设记录</td></tr>"

    shadow_html = ""
    if shadow_events:
        items = "".join(
            f"<li><code>{_esc(ev.get('tool_name'))}</code>"
            f"<pre>{_esc(json.dumps(ev.get('tool_args', {}), ensure_ascii=False, indent=2))}</pre></li>"
            for ev in shadow_events
        )
        shadow_html = (
            f"<section class='card shadow-card'><h2>Shadow Dry-Run 副作用护栏</h2>"
            f"<p class='ok'>真实外部写入：<strong>0 次</strong> · Shadow 截获载荷：<strong>{len(shadow_events)} 条</strong></p>"
            f"<details><summary>展开查看截获的外发载荷</summary><ol>{items}</ol></details></section>"
        )

    bisect_html = ""
    if bisect_res:
        probes = bisect_res.get("probes") or []
        dots = "".join(
            f"<span class='dot {'pass' if p.get('passed') else 'fail'}' "
            f"title='{_esc(p.get('commit') or p.get('diverge_after_step'))}'>"
            f"{_esc(str(p.get('commit') or p.get('diverge_after_step'))[:7])}</span>"
            for p in probes
        )
        culprit = bisect_res.get("first_bad_commit") or bisect_res.get("culprit_label") or bisect_res.get("culprit_step") or "-"
        bisect_html = (
            f"<section class='card'><h2>二分定位轨迹（O(log N)）</h2>"
            f"<p>状态：<code>{_esc(bisect_res.get('status'))}</code> · 罪魁祸首：<strong><code>{_esc(culprit)}</code></strong></p>"
            f"<div class='strip'>{dots}</div></section>"
        )

    compete_html = ""
    if compete_res and isinstance(compete_res.get("candidates"), list):
        c_rows = "".join(
            f"<tr><td><strong>{_esc(c.get('name'))}</strong></td>"
            f"<td><code>{_esc(c.get('kind'))}</code></td>"
            f"<td><span class='pill {_esc(c.get('release'))}'>{_esc(c.get('release'))}</span></td>"
            f"<td>{_esc(c.get('summary') or '')}</td></tr>"
            for c in compete_res["candidates"]
        )
        compete_html = (
            f"<section class='card'><h2>L4 四关补丁对撞结果</h2>"
            f"<table><thead><tr><th>候选</th><th>类型</th><th>发布建议</th><th>摘要</th></tr></thead>"
            f"<tbody>{c_rows}</tbody></table></section>"
        )

    repro_html = ""
    if repro_code.strip():
        repro_html = (
            f"<section class='card'><h2>独立零依赖 pytest 复现代码</h2>"
            f"<pre class='code'>{_esc(repro_code)}</pre></section>"
        )

    raw_json = _safe_json_for_script({"bundle": clean_data, "redaction_receipt": receipt})

    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(title)}</title>
<style>
:root{{--bg:#f7f8fa;--card:#fff;--ink:#161922;--muted:#5c6475;--edge:#dfe3ec;--accent:#1255ef;--ok:#0f7a43;--bad:#c62828;--hold:#b26a00}}
*{{box-sizing:border-box}}
body{{margin:0;padding:24px;background:var(--bg);color:var(--ink);font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}}
.wrap{{max-width:980px;margin:0 auto;display:grid;gap:16px}}
header{{background:#0f1930;color:#eef3ff;padding:20px 24px;border-radius:12px;display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px}}
header h1{{margin:0;font-size:20px}}
header small{{color:#a9b8d9}}
.card{{background:var(--card);border:1px solid var(--edge);border-radius:12px;padding:18px 20px}}
.card h2{{margin:0 0 10px;font-size:16px}}
.shadow-card{{border-left:4px solid var(--ok)}}
.grid3{{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}}
.kv{{background:var(--bg);padding:12px;border-radius:8px;border:1px solid var(--edge)}}
.kv span{{display:block;font-size:12px;color:var(--muted)}}
.kv strong{{font-size:15px}}
.pill{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:600;background:#e8eefc;color:var(--accent)}}
.pill.pass,.pill.confirmed,.pill.allow{{background:#e4f6ec;color:var(--ok)}}
.pill.fail,.pill.refuted,.pill.block{{background:#fdeaea;color:var(--bad)}}
.pill.hold,.pill.pending,.pill.needs_rule,.pill.missing_fact{{background:#fff4df;color:var(--hold)}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{text-align:left;padding:8px 10px;border-bottom:1px solid var(--edge);vertical-align:top}}
th{{color:var(--muted);font-weight:600}}
.strip{{display:flex;flex-wrap:wrap;gap:8px;margin-top:8px}}
.dot{{padding:4px 10px;border-radius:6px;font-family:monospace;font-size:12px;font-weight:600}}
.dot.pass{{background:#e4f6ec;color:var(--ok)}}
.dot.fail{{background:#fdeaea;color:var(--bad)}}
pre{{background:#f4f6fa;padding:12px;border-radius:8px;overflow:auto;max-height:360px;font-size:12px}}
.ok{{color:var(--ok)}}
.muted{{color:var(--muted)}}
footer{{font-size:12px;color:var(--muted);text-align:center;padding:8px}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>{_esc(title)}</h1>
      <small>AgentBisect 离线自包含事故证据包 · 生成时间 {_esc(generated_at)} · 自动脱敏 {receipt['total_redactions']} 处</small>
    </div>
    <span class="pill {badge_cls}">发布建议：{_esc(release)}</span>
  </header>

  <section class="card">
    <h2>三轴确定性裁决</h2>
    <div class="grid3">
      <div class="kv"><span>交付检查 (Delivery)</span><strong>{_esc(delivery)}</strong></div>
      <div class="kv"><span>根因解释 (Explanation)</span><strong>{_esc(explanation)}</strong></div>
      <div class="kv"><span>发布建议 (Release)</span><strong>{_esc(release)}</strong></div>
    </div>
  </section>

  {shadow_html}
  {bisect_html}
  {compete_html}

  <section class="card">
    <h2>假设账本</h2>
    <table>
      <thead><tr><th>编号</th><th>状态</th><th>假设陈述</th><th>隔离运行证据</th></tr></thead>
      <tbody>{hyp_rows}</tbody>
    </table>
  </section>

  {repro_html}

  <section class="card">
    <details>
      <summary>原始结构化 JSON（已脱敏，离线可审）</summary>
      <pre id="raw-json"></pre>
    </details>
  </section>
  <footer>由 AgentBisect 纯标准库导出 · 零服务端与外部网络依赖</footer>
</div>
<script id="bundle-data" type="application/json">{raw_json}</script>
<script>
const el = document.getElementById("raw-json");
if (el) el.textContent = document.getElementById("bundle-data").textContent;
</script>
</body>
</html>
"""
    return doc, receipt


def export_html_bundle(
    bundle_data: dict[str, Any],
    output_path: Path | str,
    *,
    title: str = "AgentBisect Incident Bundle",
    sanitize: bool = True,
    workspace_root: Path | str | None = None,
) -> dict[str, Any]:
    """Write a self-contained offline HTML incident bundle to disk."""
    html_str, receipt = render_incident_html(
        bundle_data,
        title=title,
        sanitize=sanitize,
        workspace_root=workspace_root,
    )
    out = Path(output_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_str, encoding="utf-8")
    return {
        "bundle_path": str(out),
        "size_bytes": out.stat().st_size,
        "sanitized": bool(sanitize),
        "redaction_receipt": receipt,
    }
