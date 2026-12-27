"""Pure-stdlib layered Causal DAG builder and SVG renderer.

Supports OpenTelemetry GenAI (gen_ai.*) spans and Who&When step_crs payloads.
All XML text/attribute content is strictly truncated BEFORE html.escape() so
XML entities are never split. Zero third-party or JavaScript dependencies.
"""
from __future__ import annotations

from collections import deque
import html
import re
from typing import Any

_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_ERROR_STATUS_STRINGS = frozenset({"STATUS_CODE_ERROR", "ERROR", "2"})
_ROLE_STYLES = {
    # Chinese label, accent, badge text, badge background
    "origin": ("错误引入", "#ef4444", "#991b1b", "#fee2e2"),
    "propagator": ("被动传播", "#f59e0b", "#92400e", "#fef3c7"),
    "missed_guard": ("防线漏检", "#a855f7", "#6b21a8", "#f3e8ff"),
    "clean": ("正常节点", "#10b981", "#065f46", "#d1fae5"),
    "unresolved": ("证据不足", "#64748b", "#334155", "#e2e8f0"),
}


def _causal_role(node: dict[str, Any]) -> str:
    role = node.get("causal_role", node.get("role"))
    return role if isinstance(role, str) and role in _ROLE_STYLES else ""


def _clean_text(value: Any) -> str:
    text = str(value if value is not None else "")
    return _XML_CTRL_RE.sub("", text)


def _truncate_escape(value: Any, max_len: int) -> str:
    """Strip control chars, truncate plain text FIRST, then XML/HTML-escape."""
    raw = _clean_text(value)
    if max_len > 0 and len(raw) > max_len:
        if max_len > 3:
            raw = raw[: max_len - 3] + "..."
        else:
            raw = raw[:max_len]
    return html.escape(raw, quote=True)


def _extract_otlp_attr_value(val_obj: Any) -> Any:
    if not isinstance(val_obj, dict):
        return val_obj
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in val_obj:
            return val_obj[key]
    if "arrayValue" in val_obj and isinstance(val_obj["arrayValue"], dict):
        return [_extract_otlp_attr_value(v) for v in (val_obj["arrayValue"].get("values") or [])]
    return val_obj


def _parse_attrs(raw_attrs: Any) -> dict[str, Any]:
    if isinstance(raw_attrs, dict):
        return {str(k): v for k, v in raw_attrs.items()}
    out: dict[str, Any] = {}
    if isinstance(raw_attrs, list):
        for item in raw_attrs:
            if isinstance(item, dict) and item.get("key") is not None:
                out[str(item["key"])] = _extract_otlp_attr_value(item.get("value"))
    return out


def _is_error_span(span: dict[str, Any]) -> bool:
    if bool(span.get("is_error")):
        return True
    status = span.get("status")
    if isinstance(status, dict):
        code = status.get("code")
        if isinstance(code, bool):
            return False
        if code == 2:
            return True
        if isinstance(code, str) and code.strip().upper() in _ERROR_STATUS_STRINGS:
            return True
    elif isinstance(status, str) and status.strip().upper() in _ERROR_STATUS_STRINGS:
        return True
    return False


def _parse_timestamp_key(span: dict[str, Any], fallback_idx: int) -> tuple[int, int, int]:
    """Return a sortable key honoring explicit numeric timestamps when present."""
    for key in ("startTimeUnixNano", "start_time_unix_nano", "start_time", "timestamp"):
        val = span.get(key)
        if val is None or isinstance(val, bool):
            continue
        if isinstance(val, (int, float)):
            return (0, int(val), fallback_idx)
        if isinstance(val, str):
            text = val.strip()
            if text.isdigit():
                return (0, int(text), fallback_idx)
    return (1, fallback_idx, fallback_idx)


def _break_cycles_and_layer(
    node_ids: list[str],
    raw_edges: list[dict[str, Any]],
) -> tuple[list[list[str]], list[dict[str, Any]], bool]:
    """Break any cycles deterministically (DFS 3-color) and compute Kahn BFS layers."""
    node_set = set(node_ids)
    order_idx = {nid: i for i, nid in enumerate(node_ids)}
    cycle_broken = False

    # Deduplicate edges and remove self-loops
    seen_pairs: set[tuple[str, str]] = set()
    cleaned_edges: list[dict[str, Any]] = []
    for edge in raw_edges:
        src = str(edge.get("source") or "")
        dst = str(edge.get("target") or "")
        if src not in node_set or dst not in node_set:
            continue
        if src == dst:
            cycle_broken = True
            continue
        pair = (src, dst)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        cleaned_edges.append(edge)

    # Build adjacency & in-degree to pick roots first for DFS
    adj_all: dict[str, list[str]] = {nid: [] for nid in node_ids}
    indeg_all: dict[str, int] = {nid: 0 for nid in node_ids}
    for edge in cleaned_edges:
        src, dst = edge["source"], edge["target"]
        adj_all[src].append(dst)
        indeg_all[dst] += 1

    # 3-color iterative DFS: 0=unvisited, 1=visiting, 2=done
    color: dict[str, int] = {nid: 0 for nid in node_ids}
    back_edges: set[tuple[str, str]] = set()

    roots_first = [nid for nid in node_ids if indeg_all[nid] == 0]
    start_order = roots_first + [nid for nid in node_ids if indeg_all[nid] > 0]

    for start in start_order:
        if color[start] != 0:
            continue
        color[start] = 1
        stack: list[tuple[str, int]] = [(start, 0)]
        while stack:
            u, idx = stack[-1]
            nbrs = adj_all[u]
            if idx < len(nbrs):
                stack[-1] = (u, idx + 1)
                v = nbrs[idx]
                c = color[v]
                if c == 1:
                    back_edges.add((u, v))
                    cycle_broken = True
                elif c == 0:
                    color[v] = 1
                    stack.append((v, 0))
            else:
                color[u] = 2
                stack.pop()

    kept_edges = [e for e in cleaned_edges if (e["source"], e["target"]) not in back_edges]

    # Kahn topological BFS layering
    adj: dict[str, list[str]] = {nid: [] for nid in node_ids}
    indeg: dict[str, int] = {nid: 0 for nid in node_ids}
    for edge in kept_edges:
        src, dst = edge["source"], edge["target"]
        adj[src].append(dst)
        indeg[dst] += 1

    depth: dict[str, int] = {nid: 0 for nid in node_ids}
    queue: deque[str] = deque(nid for nid in node_ids if indeg[nid] == 0)
    processed: list[str] = []

    while queue:
        u = queue.popleft()
        processed.append(u)
        for v in adj[u]:
            if depth[u] + 1 > depth[v]:
                depth[v] = depth[u] + 1
            indeg[v] -= 1
            if indeg[v] == 0:
                queue.append(v)

    # Belt-and-suspenders guard in case any node remained unprocessed
    if len(processed) < len(node_ids):
        cycle_broken = True
        processed_set = set(processed)
        for nid in node_ids:
            if nid not in processed_set:
                processed.append(nid)
        kept_edges = [e for e in kept_edges if depth[e["source"]] < depth[e["target"]]]

    if not node_ids:
        return [], [], cycle_broken

    max_depth = max(depth.values()) if depth else 0
    layers: list[list[str]] = [[] for _ in range(max_depth + 1)]
    for nid in sorted(node_ids, key=lambda x: order_idx[x]):
        layers[depth[nid]].append(nid)
    layers = [layer for layer in layers if layer]
    return layers, kept_edges, cycle_broken


def _parse_step_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val if val >= 1 else None
    if isinstance(val, str) and val.strip().isdigit():
        num = int(val.strip())
        return num if num >= 1 else None
    return None


def _finalize_edges(
    edges: list[dict[str, Any]],
    node_map: dict[str, dict[str, Any]],
    culprit_set: set[str],
) -> list[dict[str, Any]]:
    finalized: list[dict[str, Any]] = []
    for edge in edges:
        src = edge["source"]
        dst = edge["target"]
        src_node = node_map[src]
        dst_node = node_map[dst]
        src_crs = float(src_node.get("crs") or 0.0)
        dst_crs = float(dst_node.get("crs") or 0.0)
        is_crit = (
            src in culprit_set
            or dst in culprit_set
            or (src_crs >= 0.5 and dst_crs >= 0.5)
        )
        finalized.append({
            "source": src,
            "target": dst,
            "kind": str(edge.get("kind") or "causal"),
            "is_critical": bool(is_crit),
            "weight": round(max(src_crs, dst_crs), 4),
        })
    return finalized


def build_causal_dag_from_spans(
    spans: list[dict[str, Any]],
    *,
    who_when: dict[str, Any] | None = None,
    infer_sequence: bool = True,
) -> dict[str, Any]:
    """Build a layered Causal DAG dictionary from OTel GenAI span dicts.

    Automatically breaks reference cycles (marking ``cycle_broken=True``) and
    chains spans sequentially when no valid parent-child links are present
    unless infer_sequence=False (independent recorded spans stay disconnected).
    When ``who_when`` is provided, aligns ``crs`` and ``is_culprit`` by explicit
    1-based step, normalized label, or 1-based input order.
    """
    if not spans:
        return {
            "nodes": [],
            "edges": [],
            "layers": [],
            "culprit_ids": [],
            "cycle_broken": False,
            "node_count": 0,
            "edge_count": 0,
        }

    # Build temporary node records
    nodes: list[dict[str, Any]] = []
    node_map: dict[str, dict[str, Any]] = {}
    parent_refs: list[tuple[str, str]] = []
    sort_keys: dict[str, tuple[int, int, int]] = {}
    explicit_steps: dict[str, int] = {}

    for idx, sp in enumerate(spans, start=1):
        if not isinstance(sp, dict):
            continue
        attrs = _parse_attrs(sp.get("attributes"))
        raw_id = str(sp.get("spanId") or sp.get("span_id") or "").strip()
        node_id = raw_id or f"span-{idx}"
        # Ensure uniqueness on duplicate span IDs
        if node_id in node_map:
            suffix = 2
            while f"{node_id}-{suffix}" in node_map:
                suffix += 1
            node_id = f"{node_id}-{suffix}"

        parent_id = str(sp.get("parentSpanId") or sp.get("parent_span_id") or "").strip()
        tool = str(attrs.get("gen_ai.tool.name") or sp.get("tool") or "").strip()
        agent = str(
            attrs.get("gen_ai.agent.name")
            or sp.get("agent")
            or attrs.get("agentbisect.actor")
            or "agent"
        ).strip() or "agent"
        label = str(sp.get("name") or tool or attrs.get("gen_ai.operation.name") or node_id).strip() or node_id
        is_err = _is_error_span(sp)

        raw_step = sp.get("step")
        if raw_step is None:
            raw_step = attrs.get("agentbisect.step")
        parsed_step = _parse_step_int(raw_step)
        if parsed_step is not None:
            explicit_steps[node_id] = parsed_step

        node = {
            "id": node_id,
            "step": parsed_step if parsed_step is not None else idx,
            "label": label,
            "agent": agent,
            "tool": tool,
            "is_error": is_err,
            "crs": float(sp.get("crs") or 0.0),
            "is_culprit": bool(sp.get("is_culprit")),
            "layer": 0,
        }
        if role := _causal_role(sp):
            node["causal_role"] = role
        nodes.append(node)
        node_map[node_id] = node
        sort_keys[node_id] = _parse_timestamp_key(sp, idx)
        if parent_id:
            parent_refs.append((parent_id, node_id))

    # Align who_when CRS and culprit flags if provided
    if isinstance(who_when, dict):
        step_crs_rows = list(who_when.get("step_crs") or [])
        by_step: dict[int, dict[str, Any]] = {}
        by_label: dict[str, dict[str, Any]] = {}
        for row in step_crs_rows:
            if not isinstance(row, dict):
                continue
            rs = _parse_step_int(row.get("step"))
            if rs is not None:
                by_step[rs] = row
            rl = str(row.get("label") or "").strip().lower()
            if rl and rl not in by_label:
                by_label[rl] = row

        when_set = {
            s
            for s in (_parse_step_int(w) for w in (who_when.get("when_steps") or []))
            if s is not None
        }

        for idx, node in enumerate(nodes, start=1):
            nid = node["id"]
            matched: dict[str, Any] | None = None
            if nid in explicit_steps and explicit_steps[nid] in by_step:
                matched = by_step[explicit_steps[nid]]
            else:
                lbl_key = node["label"].strip().lower()
                tool_key = node["tool"].strip().lower()
                if lbl_key and lbl_key in by_label:
                    matched = by_label[lbl_key]
                elif tool_key and tool_key in by_label:
                    matched = by_label[tool_key]
                elif idx in by_step:
                    matched = by_step[idx]

            if matched is not None:
                if role := _causal_role(matched):
                    node["causal_role"] = role
                node["crs"] = float(matched.get("crs") or 0.0)
                node["is_culprit"] = bool(matched.get("is_culprit")) or node["is_culprit"]
                ms = _parse_step_int(matched.get("step"))
                if ms is not None:
                    node["step"] = ms
                    if ms in when_set:
                        node["is_culprit"] = True
            elif node["step"] in when_set:
                node["is_culprit"] = True

    # Build raw edges from parent-child links, or sequential chain if none resolve
    raw_edges: list[dict[str, Any]] = []
    for parent_id, child_id in parent_refs:
        if parent_id in node_map:
            raw_edges.append({
                "source": parent_id,
                "target": child_id,
                "kind": "parent_child",
            })

    if infer_sequence and not raw_edges and len(nodes) > 1:
        ordered_ids = sorted((n["id"] for n in nodes), key=lambda nid: sort_keys[nid])
        for i in range(len(ordered_ids) - 1):
            raw_edges.append({
                "source": ordered_ids[i],
                "target": ordered_ids[i + 1],
                "kind": "sequential",
            })

    node_ids = [n["id"] for n in nodes]
    layers, kept_edges, cycle_broken = _break_cycles_and_layer(node_ids, raw_edges)

    for layer_idx, layer_nodes in enumerate(layers):
        for nid in layer_nodes:
            node_map[nid]["layer"] = layer_idx

    culprit_ids = [n["id"] for n in nodes if n["is_culprit"]]
    final_edges = _finalize_edges(kept_edges, node_map, set(culprit_ids))

    return {
        "nodes": nodes,
        "edges": final_edges,
        "layers": layers,
        "culprit_ids": culprit_ids,
        "cycle_broken": cycle_broken,
        "node_count": len(nodes),
        "edge_count": len(final_edges),
    }


def build_causal_dag_from_who_when(who_when: dict[str, Any]) -> dict[str, Any]:
    """Build a sequential Causal DAG from ``attribute_who_and_when()`` output."""
    if not isinstance(who_when, dict):
        return {
            "nodes": [],
            "edges": [],
            "layers": [],
            "culprit_ids": [],
            "cycle_broken": False,
            "node_count": 0,
            "edge_count": 0,
        }

    step_crs_rows = [r for r in (who_when.get("step_crs") or []) if isinstance(r, dict)]
    if not step_crs_rows:
        return {
            "nodes": [],
            "edges": [],
            "layers": [],
            "culprit_ids": [],
            "cycle_broken": False,
            "node_count": 0,
            "edge_count": 0,
        }

    when_set = {
        s
        for s in (_parse_step_int(w) for w in (who_when.get("when_steps") or []))
        if s is not None
    }

    nodes: list[dict[str, Any]] = []
    node_map: dict[str, dict[str, Any]] = {}
    for idx, row in enumerate(step_crs_rows, start=1):
        step_num = _parse_step_int(row.get("step")) or idx
        node_id = f"step-{step_num}"
        if node_id in node_map:
            suffix = 2
            while f"{node_id}-{suffix}" in node_map:
                suffix += 1
            node_id = f"{node_id}-{suffix}"
        is_culprit = bool(row.get("is_culprit")) or (step_num in when_set)
        node = {
            "id": node_id,
            "step": step_num,
            "label": str(row.get("label") or f"step_{step_num}"),
            "agent": str(row.get("agent") or "agent"),
            "tool": str(row.get("tool") or ""),
            "is_error": bool(row.get("is_error")) or is_culprit,
            "crs": float(row.get("crs") or 0.0),
            "is_culprit": is_culprit,
            "layer": idx - 1,
        }
        if role := _causal_role(row):
            node["causal_role"] = role
        nodes.append(node)
        node_map[node_id] = node

    raw_edges = [
        {"source": nodes[i]["id"], "target": nodes[i + 1]["id"], "kind": "causal"}
        for i in range(len(nodes) - 1)
    ]
    layers = [[n["id"]] for n in nodes]
    culprit_ids = [n["id"] for n in nodes if n["is_culprit"]]
    final_edges = _finalize_edges(raw_edges, node_map, set(culprit_ids))

    return {
        "nodes": nodes,
        "edges": final_edges,
        "layers": layers,
        "culprit_ids": culprit_ids,
        "cycle_broken": False,
        "node_count": len(nodes),
        "edge_count": len(final_edges),
    }


def render_causal_dag_svg(
    dag: dict[str, Any],
    *,
    width: int = 760,
    max_nodes: int = 40,
) -> str:
    """Render a deterministic, standalone, XML-valid SVG for a Causal DAG."""
    min_w = max(360, int(width or 760))
    limit = max(1, int(max_nodes or 40))

    raw_nodes = [n for n in ((dag or {}).get("nodes") or []) if isinstance(n, dict) and n.get("id")]
    if not raw_nodes:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="100%" '
            f'viewBox="0 0 {min_w} 80" role="img" aria-label="Causal DAG">'
            f'<rect x="0" y="0" width="{min_w}" height="80" rx="8" fill="#0f172a" stroke="#1e293b"/>'
            f'<text x="{min_w // 2}" y="44" text-anchor="middle" font-size="12" '
            f'fill="#94a3b8" font-family="monospace">No causal DAG nodes</text>'
            f"</svg>"
        )

    # Enforce max_nodes while prioritizing culprits and error nodes
    node_by_id: dict[str, dict[str, Any]] = {str(n["id"]): n for n in raw_nodes}
    ordered_all = [str(n["id"]) for n in raw_nodes]
    truncated_count = 0
    if len(ordered_all) > limit:
        priority = [
            nid
            for nid in ordered_all
            if node_by_id[nid].get("is_culprit")
        ]
        priority_set = set(priority)
        for nid in ordered_all:
            if nid not in priority_set and node_by_id[nid].get("is_error"):
                priority.append(nid)
                priority_set.add(nid)
        for nid in ordered_all:
            if nid not in priority_set:
                priority.append(nid)
                priority_set.add(nid)
        keep_set = set(priority[:limit])
        truncated_count = len(ordered_all) - len(keep_set)
    else:
        keep_set = set(ordered_all)

    # Resolve layers preserving order
    raw_layers = (dag or {}).get("layers") or []
    layers: list[list[str]] = []
    seen_in_layers: set[str] = set()
    for layer in raw_layers:
        if not isinstance(layer, list):
            continue
        filtered = [str(nid) for nid in layer if str(nid) in keep_set and str(nid) not in seen_in_layers]
        if filtered:
            layers.append(filtered)
            seen_in_layers.update(filtered)
    leftover = [nid for nid in ordered_all if nid in keep_set and nid not in seen_in_layers]
    if leftover:
        layers.append(leftover)
    if not layers:
        layers = [[nid for nid in ordered_all if nid in keep_set]]

    edges = [
        e
        for e in ((dag or {}).get("edges") or [])
        if isinstance(e, dict) and str(e.get("source")) in keep_set and str(e.get("target")) in keep_set
    ]

    # Deterministic layered layout
    num_layers = len(layers)
    max_rows = max(len(layer) for layer in layers)
    pad_x = 24
    pad_y = 26
    footer_h = 26 if (truncated_count > 0 or bool((dag or {}).get("cycle_broken"))) else 12
    node_w = 152
    role_graph = any(_causal_role(node_by_id[nid]) for nid in keep_set)
    node_h = 84 if role_graph else 62
    background, border = ("#f4f8ff", "#dbe6f5") if role_graph else ("#0f172a", "#1e293b")
    gap_y = 20

    if num_layers <= 1:
        gap_x = 0
        view_w = max(min_w, pad_x * 2 + node_w)
    else:
        avail_gap = (min_w - pad_x * 2 - num_layers * node_w) // (num_layers - 1)
        if avail_gap >= 36:
            gap_x = min(72, avail_gap)
            view_w = min_w
        else:
            gap_x = 40
            view_w = pad_x * 2 + num_layers * node_w + (num_layers - 1) * gap_x

    content_w = num_layers * node_w + max(0, num_layers - 1) * gap_x
    start_x = (view_w - content_w) // 2
    content_h = max_rows * node_h + max(0, max_rows - 1) * gap_y
    view_h = max(120, pad_y * 2 + content_h + footer_h)

    pos: dict[str, tuple[int, int]] = {}
    for li, layer in enumerate(layers):
        lx = start_x + li * (node_w + gap_x)
        layer_h = len(layer) * node_h + max(0, len(layer) - 1) * gap_y
        ly0 = pad_y + (content_h - layer_h) // 2
        for ri, nid in enumerate(layer):
            pos[nid] = (lx, ly0 + ri * (node_h + gap_y))

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="100%" '
        f'viewBox="0 0 {view_w} {view_h}" role="img" aria-label="Causal DAG">',
        "<defs>",
        '<marker id="ab-arrow" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
        '<path d="M 0 0 L 10 5 L 0 10 z" fill="#64748b"/></marker>',
        '<marker id="ab-arrow-crit" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
        '<path d="M 0 0 L 10 5 L 0 10 z" fill="#ef4444"/></marker>',
        "</defs>",
        f'<rect x="0" y="0" width="{view_w}" height="{view_h}" rx="10" fill="{background}" stroke="{border}"/>',
    ]

    # Render edges first (under nodes)
    for edge in edges:
        src = str(edge["source"])
        dst = str(edge["target"])
        sx, sy = pos[src]
        tx, ty = pos[dst]
        if tx >= sx + node_w:
            x1, y1 = sx + node_w, sy + node_h // 2
            x2, y2 = tx, ty + node_h // 2
            cx = (x1 + x2) // 2
            cy = (y1 + y2) // 2
            if y1 == y2 and (tx - sx) > (node_w + gap_x + 20):
                cy = max(10, y1 - 24)
        else:
            x1, y1 = sx + node_w // 2, sy
            x2, y2 = tx + node_w // 2, ty
            cx = (x1 + x2) // 2
            cy = max(8, min(y1, y2) - 24)

        is_crit = bool(edge.get("is_critical"))
        stroke = "#ef4444" if is_crit else "#64748b"
        stroke_w = "2.2" if is_crit else "1.5"
        marker_id = "ab-arrow-crit" if is_crit else "ab-arrow"
        parts.append(
            f'<path d="M {x1} {y1} Q {cx} {cy} {x2} {y2}" fill="none" '
            f'stroke="{stroke}" stroke-width="{stroke_w}" marker-end="url(#{marker_id})"/>'
        )

    # Render nodes
    for layer in layers:
        for nid in layer:
            node = node_by_id[nid]
            nx, ny = pos[nid]
            is_culprit = bool(node.get("is_culprit"))
            is_error = bool(node.get("is_error"))
            crs = float(node.get("crs") or 0.0)
            step = node.get("step", "")
            agent = node.get("agent") or "agent"
            label = node.get("label") or nid
            tool = node.get("tool") or ""

            if role := _causal_role(node):
                caption, accent, ink, tint = _ROLE_STYLES[role]
                center = nx + node_w // 2
                title = _truncate_escape(f"#{step} {agent} | {label} | {caption} ({role})", 240)
                heading = _truncate_escape(f"{step}. {label}", 16)
                parts.extend([
                    f'<g data-causal-role="{role}" text-anchor="middle" font-family="system-ui, sans-serif">',
                    f"<title>{title}</title>",
                    f'<rect x="{nx}" y="{ny}" width="{node_w}" height="{node_h}" rx="10" '
                    f'fill="#fff" stroke="{accent}" stroke-width="2"/>',
                    f'<text x="{center}" y="{ny + 22}" font-size="15" font-weight="650" fill="#122744">{heading}</text>',
                    f'<rect x="{center - 42}" y="{ny + 30}" width="84" height="23" rx="7" fill="{tint}"/>',
                    f'<text x="{center}" y="{ny + 46}" font-size="13" font-weight="600" fill="{ink}">{caption}</text>',
                    f'<text x="{center}" y="{ny + 71}" font-size="13" fill="#475569">{role}</text>',
                    "</g>",
                ])
                continue

            if is_culprit:
                fill = "#fee2e2"
                stroke = "#ef4444"
                stroke_w = "2.2"
                fg_main = "#7f1d1d"
                fg_sub = "#991b1b"
                status_tag = f"CRS {crs:.2f} [CULPRIT]"
            elif is_error:
                fill = "#431407"
                stroke = "#f97316"
                stroke_w = "2.0"
                fg_main = "#ffedd5"
                fg_sub = "#fdba74"
                status_tag = f"CRS {crs:.2f} [ERR]" if crs > 0 else "ERROR"
            else:
                fill = "#1e293b"
                stroke = "#475569"
                stroke_w = "1.4"
                fg_main = "#f8fafc"
                fg_sub = "#94a3b8"
                status_tag = f"CRS {crs:.2f}" if crs > 0 else "OK"

            title_raw = f"#{step} {agent} | {label}"
            if tool:
                title_raw += f" | tool={tool}"
            title_raw += f" | CRS={crs:.2f} | culprit={is_culprit} | error={is_error}"
            title_txt = _truncate_escape(title_raw, 240)

            head_txt = _truncate_escape(f"#{step} {agent}", 21)
            body_txt = _truncate_escape(label, 21)
            foot_txt = _truncate_escape(status_tag, 21)

            parts.append("<g>")
            parts.append(f"<title>{title_txt}</title>")
            parts.append(
                f'<rect x="{nx}" y="{ny}" width="{node_w}" height="{node_h}" rx="8" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="{stroke_w}"/>'
            )
            parts.append(
                f'<text x="{nx + 10}" y="{ny + 19}" font-size="11" font-weight="700" '
                f'fill="{fg_main}" font-family="monospace">{head_txt}</text>'
            )
            parts.append(
                f'<text x="{nx + 10}" y="{ny + 36}" font-size="11" '
                f'fill="{fg_main}" font-family="monospace">{body_txt}</text>'
            )
            parts.append(
                f'<text x="{nx + 10}" y="{ny + 52}" font-size="10" font-weight="600" '
                f'fill="{fg_sub}" font-family="monospace">{foot_txt}</text>'
            )
            parts.append("</g>")

    # Optional status footer note
    notes: list[str] = []
    if truncated_count > 0:
        notes.append(f"Showing {len(keep_set)}/{len(ordered_all)} nodes (+{truncated_count} truncated)")
    if bool((dag or {}).get("cycle_broken")):
        notes.append("cycle_broken=true")
    if notes:
        note_txt = _truncate_escape(" · ".join(notes), 96)
        parts.append(
            f'<text x="{pad_x}" y="{view_h - 10}" font-size="10" '
            f'fill="#94a3b8" font-family="monospace">{note_txt}</text>'
        )

    parts.append("</svg>")
    return "\n".join(parts)
