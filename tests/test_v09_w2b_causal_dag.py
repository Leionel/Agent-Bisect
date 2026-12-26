"""Tests for Wave 2B #5: pure-stdlib layered Causal DAG builder and SVG renderer."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from agentbisect.causal_dag import (
    build_causal_dag_from_spans,
    build_causal_dag_from_who_when,
    render_causal_dag_svg,
)
from agentbisect.postmortem import (
    build_postmortem_payload,
    build_unified_postmortem,
    render_postmortem_html,
)


def _extract_all_svgs(html_doc: str) -> list[str]:
    return re.findall(r"(<svg\b.*?</svg>)", html_doc, flags=re.DOTALL)


def test_build_causal_dag_multibranch_cross_agent_and_who_when_alignment() -> None:
    spans = [
        {
            "spanId": "s-root",
            "name": "plan_task",
            "attributes": {"gen_ai.agent.name": "planner"},
            "status": {"code": "OK"},
        },
        {
            "span_id": "s-branch-a",
            "parent_span_id": "s-root",
            "name": "fetch_docs",
            "attributes": [
                {"key": "gen_ai.agent.name", "value": {"stringValue": "researcher"}},
                {"key": "gen_ai.tool.name", "value": {"stringValue": "web_search"}},
            ],
            "status": {"code": 1},
        },
        {
            "spanId": "s-branch-b",
            "parentSpanId": "s-root",
            "name": "mutate_cache",
            "attributes": {
                "gen_ai.agent.name": "cache_worker",
                "gen_ai.tool.name": "cache_put",
            },
            "status": {"code": "STATUS_CODE_ERROR"},
        },
        {
            "spanId": "s-leaf",
            "parentSpanId": "s-branch-b",
            "name": "emit_answer",
            "attributes": {"gen_ai.agent.name": "reviewer"},
            "is_error": True,
        },
    ]
    who_when = {
        "when_steps": [3],
        "step_crs": [
            {"step": 1, "agent": "planner", "label": "plan_task", "crs": 0.0, "is_culprit": False},
            {"step": 2, "agent": "researcher", "label": "fetch_docs", "crs": 0.1, "is_culprit": False},
            {"step": 3, "agent": "cache_worker", "label": "mutate_cache", "crs": 0.9, "is_culprit": True},
            {"step": 4, "agent": "reviewer", "label": "emit_answer", "crs": 0.0, "is_culprit": False},
        ],
    }

    dag = build_causal_dag_from_spans(spans, who_when=who_when)
    assert dag["node_count"] == 4
    assert dag["edge_count"] == 3
    assert dag["cycle_broken"] is False
    assert dag["culprit_ids"] == ["s-branch-b"]
    assert dag["layers"] == [["s-root"], ["s-branch-a", "s-branch-b"], ["s-leaf"]]

    nodes = {n["id"]: n for n in dag["nodes"]}
    assert nodes["s-branch-a"]["agent"] == "researcher"
    assert nodes["s-branch-a"]["tool"] == "web_search"
    assert nodes["s-branch-a"]["crs"] == 0.1
    assert nodes["s-branch-b"]["is_culprit"] is True
    assert nodes["s-branch-b"]["is_error"] is True
    assert nodes["s-branch-b"]["crs"] == 0.9
    assert nodes["s-leaf"]["is_error"] is True
    assert nodes["s-leaf"]["is_culprit"] is False

    edges = {(e["source"], e["target"]): e for e in dag["edges"]}
    assert edges[("s-root", "s-branch-b")]["is_critical"] is True
    assert edges[("s-branch-b", "s-leaf")]["is_critical"] is True
    assert edges[("s-root", "s-branch-a")]["is_critical"] is False


def test_build_causal_dag_who_when_step_index_alignment() -> None:
    spans = [
        {"spanId": "a1", "name": "alpha_op", "attributes": {"gen_ai.agent.name": "ag1"}},
        {"spanId": "a2", "parentSpanId": "a1", "name": "beta_op", "attributes": {"gen_ai.agent.name": "ag2"}},
    ]
    who_when = {
        "when_steps": [2],
        "step_crs": [
            {"step": 1, "agent": "ag1", "label": "different_name_1", "crs": 0.2, "is_culprit": False},
            {"step": 2, "agent": "ag2", "label": "different_name_2", "crs": 0.8, "is_culprit": True},
        ],
    }
    dag = build_causal_dag_from_spans(spans, who_when=who_when)
    assert dag["culprit_ids"] == ["a2"]
    node_map = {n["id"]: n for n in dag["nodes"]}
    assert node_map["a1"]["crs"] == 0.2
    assert node_map["a2"]["crs"] == 0.8


def test_build_causal_dag_breaks_cycles_and_self_loops_safely() -> None:
    spans = [
        {"spanId": "n1", "parentSpanId": "n3", "name": "step_1"},
        {"spanId": "n2", "parentSpanId": "n1", "name": "step_2"},
        {"spanId": "n3", "parentSpanId": "n2", "name": "step_3"},
        {"spanId": "self", "parentSpanId": "self", "name": "self_loop"},
    ]
    dag = build_causal_dag_from_spans(spans)
    assert dag["cycle_broken"] is True
    assert dag["node_count"] == 4
    flattened = [nid for layer in dag["layers"] for nid in layer]
    assert set(flattened) == {"n1", "n2", "n3", "self"}
    # Every retained edge must go strictly forward across layers
    layer_of = {nid: li for li, layer in enumerate(dag["layers"]) for nid in layer}
    for edge in dag["edges"]:
        assert layer_of[edge["source"]] < layer_of[edge["target"]]


def test_build_causal_dag_no_parent_chains_by_input_or_timestamp() -> None:
    spans_no_ts = [
        {"spanId": "first", "name": "s1"},
        {"spanId": "second", "name": "s2"},
        {"spanId": "third", "name": "s3"},
    ]
    dag1 = build_causal_dag_from_spans(spans_no_ts)
    assert dag1["edge_count"] == 2
    assert [(e["source"], e["target"]) for e in dag1["edges"]] == [
        ("first", "second"),
        ("second", "third"),
    ]
    assert dag1["layers"] == [["first"], ["second"], ["third"]]

    spans_ts = [
        {"spanId": "late", "name": "s_late", "startTimeUnixNano": 300},
        {"spanId": "early", "name": "s_early", "startTimeUnixNano": 100},
        {"spanId": "mid", "name": "s_mid", "startTimeUnixNano": 200},
    ]
    dag2 = build_causal_dag_from_spans(spans_ts)
    assert [(e["source"], e["target"]) for e in dag2["edges"]] == [
        ("early", "mid"),
        ("mid", "late"),
    ]


def test_build_causal_dag_from_who_when_and_high_crs_propagation() -> None:
    ww = {
        "mode": "ddmin_conjunctive",
        "who_agents": ["planner", "executor"],
        "when_steps": [2, 3],
        "step_crs": [
            {"step": 1, "agent": "intake", "label": "parse", "crs": 0.0, "is_culprit": False},
            {"step": 2, "agent": "planner", "label": "plan", "crs": 0.75, "is_culprit": True},
            {"step": 3, "agent": "executor", "label": "apply", "crs": 0.75, "is_culprit": True},
            {"step": 4, "agent": "reporter", "label": "summarize", "crs": 0.0, "is_culprit": False},
        ],
    }
    dag = build_causal_dag_from_who_when(ww)
    assert dag["node_count"] == 4
    assert dag["edge_count"] == 3
    assert dag["culprit_ids"] == ["step-2", "step-3"]
    assert dag["cycle_broken"] is False
    assert [e["is_critical"] for e in dag["edges"]] == [True, True, True]
    assert [n["agent"] for n in dag["nodes"]] == ["intake", "planner", "executor", "reporter"]


def test_render_causal_dag_svg_xml_safety_and_styling() -> None:
    ww = {
        "when_steps": [1],
        "step_crs": [
            {
                "step": 1,
                "agent": "agt<1>&\"'very_long_agent_name",
                "label": "check<tag>&\"'extra_long_label_tail_999999",
                "crs": 0.95,
                "is_culprit": True,
            },
            {
                "step": 2,
                "agent": "err_agent",
                "label": "bad<output>&\"'",
                "crs": 0.2,
                "is_culprit": False,
                "is_error": True,
            },
            {
                "step": 3,
                "agent": "ok_agent",
                "label": "finish",
                "crs": 0.0,
                "is_culprit": False,
            },
        ],
    }
    dag = build_causal_dag_from_who_when(ww)
    svg = render_causal_dag_svg(dag)
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")

    markers = [el.attrib.get("id") for el in root.iter() if el.tag.endswith("marker")]
    assert "ab-arrow" in markers
    assert "ab-arrow-crit" in markers

    titles = [el.text or "" for el in root.iter() if el.tag.endswith("title")]
    assert len(titles) == 3
    assert any("check<tag>&\"'" in t for t in titles)

    # Highlight styles: culprit red border + light red fill; error orange border; normal dark gray
    assert 'fill="#fee2e2"' in svg and 'stroke="#ef4444"' in svg
    assert 'stroke="#f97316"' in svg
    assert 'stroke="#475569"' in svg


def test_render_causal_dag_svg_max_nodes_truncation_and_empty() -> None:
    empty_svg = render_causal_dag_svg({"nodes": []})
    assert ET.fromstring(empty_svg).tag.endswith("svg")

    ww = {
        "when_steps": [45],
        "step_crs": [
            {
                "step": i,
                "agent": f"agent_{i}",
                "label": f"op_{i}",
                "crs": 1.0 if i == 45 else 0.0,
                "is_culprit": i == 45,
            }
            for i in range(1, 51)
        ],
    }
    dag = build_causal_dag_from_who_when(ww)
    svg = render_causal_dag_svg(dag, max_nodes=12)
    root = ET.fromstring(svg)
    node_groups = [el for el in root.iter() if el.tag.endswith("}g")]
    assert len(node_groups) == 12
    titles = [el.text or "" for el in root.iter() if el.tag.endswith("title")]
    assert any("#45 " in t and "culprit=True" in t for t in titles)
    assert "12/50" in svg


def test_postmortem_embeds_causal_dag_svg_and_all_svgs_parse() -> None:
    inv_meta = {
        "inv_id": "inv-dag-embed-001",
        "project": "dag-demo",
        "question": "Verify embedded DAG SVG and CRS bar SVG both parse as valid XML.",
        "verdict": {"release": "block"},
    }
    who_when = {
        "mode": "single_step_bisect",
        "who_agents": ["cache_worker"],
        "when_steps": [2],
        "verified_1_minimal": True,
        "task_recovered": True,
        "step_crs": [
            {"step": 1, "agent": "planner", "label": "plan<A>&\"'", "crs": 0.0, "is_culprit": False},
            {"step": 2, "agent": "cache_worker", "label": "corrupt<B>&\"'tail", "crs": 1.0, "is_culprit": True},
        ],
    }
    payload = build_postmortem_payload(inv_meta, who_when=who_when)
    assert payload["causal_dag"]["node_count"] == 2
    html_doc = render_postmortem_html(payload)
    svgs = _extract_all_svgs(html_doc)
    assert len(svgs) == 2
    for svg in svgs:
        root = ET.fromstring(svg)
        assert root.tag.endswith("svg")
    assert "CULPRIT" in svgs[1]
    assert 'stroke="#ef4444"' in svgs[1]

    # Unified postmortem passthrough with explicit OTel causal_dag (no who_when)
    explicit_dag = build_causal_dag_from_spans([
        {"spanId": "sp1", "name": "entry", "attributes": {"gen_ai.agent.name": "router"}},
        {"spanId": "sp2", "parentSpanId": "sp1", "name": "boom", "status": {"code": "ERROR"}, "is_culprit": True},
    ])
    unified = build_unified_postmortem(inv_meta, causal_dag=explicit_dag)
    assert unified["payload"]["causal_dag"]["node_count"] == 2
    u_svgs = _extract_all_svgs(unified["html"])
    assert len(u_svgs) == 1
    assert ET.fromstring(u_svgs[0]).tag.endswith("svg")
    assert "CULPRIT" in u_svgs[0]
