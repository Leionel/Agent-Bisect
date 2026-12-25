"""Bidirectional OpenTelemetry GenAI (gen_ai.*) OTLP JSON adapter.

Pure Python 3.12 standard library (zero external telemetry SDK dependencies).
Enables interoperability with LangGraph, CrewAI, AutoGen, OpenAI Agents SDK,
and any OTLP-emitting framework while preserving DLP/secret redaction.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .mcp_audit import redact_dlp_payload
from .runs import RunStore


def _unpack_otlp_value(val: Any) -> Any:
    if not isinstance(val, dict):
        return val
    for k in ("stringValue", "boolValue", "doubleValue"):
        if k in val:
            return val[k]
    if "intValue" in val:
        try:
            return int(val["intValue"])
        except (TypeError, ValueError):
            return val["intValue"]
    if "arrayValue" in val and isinstance(val["arrayValue"], dict):
        return [_unpack_otlp_value(x) for x in (val["arrayValue"].get("values") or [])]
    if "kvlistValue" in val and isinstance(val["kvlistValue"], dict):
        return _parse_attrs(val["kvlistValue"].get("values") or [])
    return val


def _parse_attrs(raw_attrs: Any) -> dict[str, Any]:
    if isinstance(raw_attrs, dict):
        return dict(raw_attrs)
    out: dict[str, Any] = {}
    if isinstance(raw_attrs, list):
        for item in raw_attrs:
            if isinstance(item, dict) and item.get("key") is not None:
                out[str(item["key"])] = _unpack_otlp_value(item.get("value"))
    return out


def _pack_otlp_value(val: Any) -> dict[str, Any]:
    if isinstance(val, bool):
        return {"boolValue": val}
    if isinstance(val, int):
        return {"intValue": str(val)}
    if isinstance(val, float):
        return {"doubleValue": val}
    if isinstance(val, (dict, list)):
        return {"stringValue": json.dumps(val, ensure_ascii=False)}
    return {"stringValue": str(val)}


def _pack_attrs(attrs: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": str(k), "value": _pack_otlp_value(v)} for k, v in attrs.items() if v is not None]


def _extract_spans(doc: dict[str, Any]) -> list[dict[str, Any]]:
    spans: list[dict[str, Any]] = []
    for rs in doc.get("resourceSpans") or []:
        if not isinstance(rs, dict):
            continue
        for ss in rs.get("scopeSpans") or rs.get("instrumentationLibrarySpans") or []:
            if not isinstance(ss, dict):
                continue
            for sp in ss.get("spans") or []:
                if isinstance(sp, dict):
                    spans.append(sp)
    if not spans and isinstance(doc.get("spans"), list):
        spans = [sp for sp in doc["spans"] if isinstance(sp, dict)]
    return spans


def _map_kind(op_name: str, fallback: str = "lifecycle") -> str:
    op = (op_name or "").lower()
    if op in ("chat", "text_completion", "embeddings", "model"):
        return "model"
    if op in ("execute_tool", "mcp.call", "tool"):
        return "tool"
    if op in ("invoke_agent", "agent", "lifecycle"):
        return "lifecycle"
    return fallback


def import_otel_genai_trace(
    source: Path | str | dict[str, Any],
    store: RunStore,
    *,
    project: str = "otel-import",
    redact: bool = True,
) -> dict[str, Any]:
    """Import an OTel GenAI (gen_ai.*) OTLP JSON trace into an AgentBisect RunStore."""
    if isinstance(source, dict):
        doc = source
    else:
        doc = json.loads(Path(source).read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("OTel trace payload must be a JSON object")

    spans = _extract_spans(doc)
    spans.sort(key=lambda sp: int(sp.get("startTimeUnixNano") or 0))

    trace_id = ""
    agents_detected: set[str] = set()
    tools_detected: set[str] = set()
    models_detected: set[str] = set()
    in_tokens = 0
    out_tokens = 0
    error_count = 0
    dlp_hits_total = 0

    run_id = store.start_run(
        project=project,
        agent_id="otel-genai-import",
        origin="otel_import",
        metadata={"source_schema": "opentelemetry.genai.v1"},
    )

    for sp in spans:
        attrs = _parse_attrs(sp.get("attributes"))
        if not trace_id and sp.get("traceId"):
            trace_id = str(sp["traceId"])
        op_name = str(attrs.get("gen_ai.operation.name") or attrs.get("agentbisect.event_kind") or "")
        agent_name = str(attrs.get("gen_ai.agent.name") or "agent")
        tool_name = str(attrs.get("gen_ai.tool.name") or "")
        model_name = str(attrs.get("gen_ai.request.model") or "")
        if attrs.get("gen_ai.agent.name"):
            agents_detected.add(agent_name)
        if tool_name:
            tools_detected.add(tool_name)
        if model_name:
            models_detected.add(model_name)

        try:
            in_tokens += int(attrs.get("gen_ai.usage.input_tokens") or 0)
        except (TypeError, ValueError):
            pass
        try:
            out_tokens += int(attrs.get("gen_ai.usage.output_tokens") or 0)
        except (TypeError, ValueError):
            pass

        status_obj = sp.get("status") if isinstance(sp.get("status"), dict) else {}
        status_code = status_obj.get("code")
        is_err = status_code in (2, "STATUS_CODE_ERROR", "ERROR")
        if is_err:
            error_count += 1

        payload: dict[str, Any] = {
            "span_id": str(sp.get("spanId") or ""),
            "parent_span_id": str(sp.get("parentSpanId") or ""),
            "trace_id": str(sp.get("traceId") or trace_id),
            "operation": op_name or str(sp.get("name") or ""),
            "start_ns": int(sp.get("startTimeUnixNano") or 0),
            "end_ns": int(sp.get("endTimeUnixNano") or 0),
            "attributes": attrs,
            "is_error": is_err,
        }
        if redact:
            payload, hits = redact_dlp_payload(payload)
            dlp_hits_total += len(hits)

        kind = _map_kind(op_name, fallback=str(attrs.get("agentbisect.event_kind") or "lifecycle"))
        event_name = tool_name or str(sp.get("name") or op_name or "span")
        store.append_event(run_id, kind=kind, name=event_name, actor=agent_name, payload=payload)

    store.finish_run(
        run_id,
        status="failed" if error_count > 0 else "completed",
        error_count=error_count,
        output={
            "trace_id": trace_id,
            "span_count": len(spans),
            "token_usage": {"input": in_tokens, "output": out_tokens, "total": in_tokens + out_tokens},
        },
    )

    return {
        "run_id": run_id,
        "trace_id": trace_id,
        "span_count": len(spans),
        "agents_detected": sorted(agents_detected),
        "tools_detected": sorted(tools_detected),
        "models_detected": sorted(models_detected),
        "token_usage": {"input": in_tokens, "output": out_tokens, "total": in_tokens + out_tokens},
        "error_count": error_count,
        "redacted": bool(redact),
        "dlp_redactions": dlp_hits_total,
    }


def export_run_to_otel_genai(
    store: RunStore,
    run_id: str,
    *,
    out_path: Path | None = None,
    redact: bool = True,
) -> dict[str, Any]:
    """Export an AgentBisect RunStore execution as standard OTel GenAI (gen_ai.*) OTLP JSON."""
    run_dir = store._run_dir(run_id)
    run_meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    events_path = run_dir / "events.jsonl"
    raw_events: list[dict[str, Any]] = []
    if events_path.is_file():
        for ln in events_path.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                raw_events.append(json.loads(ln))

    trace_id = run_id[:32].ljust(32, "0")
    base_ns = int(time.time() * 1_000_000_000)
    spans: list[dict[str, Any]] = []
    for idx, ev in enumerate(raw_events, start=1):
        kind = str(ev.get("kind") or "lifecycle")
        name = str(ev.get("name") or f"event_{idx}")
        actor = str(ev.get("actor") or run_meta.get("agent_id") or "agent")
        payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
        orig_attrs = payload.get("attributes") if isinstance(payload.get("attributes"), dict) else {}

        op_name = orig_attrs.get("gen_ai.operation.name")
        if not op_name:
            if kind == "model":
                op_name = "chat"
            elif kind == "tool":
                op_name = "execute_tool"
            else:
                op_name = "invoke_agent"

        attrs: dict[str, Any] = {
            **orig_attrs,
            "gen_ai.operation.name": op_name,
            "gen_ai.agent.name": orig_attrs.get("gen_ai.agent.name") or actor,
            "agentbisect.run_id": run_id,
            "agentbisect.event_kind": kind,
        }
        if kind == "tool" and not attrs.get("gen_ai.tool.name"):
            attrs["gen_ai.tool.name"] = name
        if redact:
            attrs, _ = redact_dlp_payload(attrs)

        span_id = str(payload.get("span_id") or f"{idx:016x}")[:16]
        start_ns = int(payload.get("start_ns") or (base_ns + idx * 1_000_000))
        end_ns = int(payload.get("end_ns") or (start_ns + 500_000))
        is_err = bool(payload.get("is_error"))
        spans.append({
            "traceId": str(payload.get("trace_id") or trace_id),
            "spanId": span_id,
            "parentSpanId": str(payload.get("parent_span_id") or ""),
            "name": name,
            "kind": 1,
            "startTimeUnixNano": str(start_ns),
            "endTimeUnixNano": str(end_ns),
            "attributes": _pack_attrs(attrs),
            "status": {"code": 2 if is_err else 1},
        })

    otlp = {
        "resourceSpans": [{
            "resource": {
                "attributes": _pack_attrs({
                    "service.name": "agentbisect",
                    "agentbisect.project": str(run_meta.get("project") or ""),
                    "agentbisect.run_id": run_id,
                })
            },
            "scopeSpans": [{
                "scope": {"name": "agentbisect.otel_adapter", "version": "0.9.0"},
                "spans": spans,
            }],
        }]
    }
    if out_path is not None:
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(otlp, ensure_ascii=False, indent=2), encoding="utf-8")
    return otlp
