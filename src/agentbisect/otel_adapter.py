"""Bidirectional OpenTelemetry GenAI (gen_ai.*) OTLP JSON adapter.

Pure Python 3.12 standard library (zero external telemetry SDK dependencies).
Enables interoperability with LangGraph, CrewAI, AutoGen, OpenAI Agents SDK,
and any OTLP-emitting framework while preserving DLP/secret redaction.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .mcp_audit import redact_dlp_payload
from .runs import RunStore
from .sanitize import sanitize_payload
from .security_utils import atomic_write_text

_HEX_CHARS = frozenset("0123456789abcdefABCDEF")
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)

_LLM_OPERATIONS = frozenset({
    "chat",
    "text_completion",
    "embeddings",
    "generate_content",
    "realtime_inference",
    "model",
})

_CONTENT_ATTRIBUTES = frozenset({
    "gen_ai.input.messages",
    "gen_ai.output.messages",
    "gen_ai.system_instructions",
    "gen_ai.prompt",
    "gen_ai.completion",
    "gen_ai.tool.call.arguments",
    "gen_ai.tool.call.result",
})


def unpack_otlp_value(val: Any) -> Any:
    """Recursively unpack an OTLP JSON AnyValue into plain Python data."""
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
        return [unpack_otlp_value(x) for x in (val["arrayValue"].get("values") or [])]
    if "kvlistValue" in val and isinstance(val["kvlistValue"], dict):
        return parse_attrs(val["kvlistValue"].get("values") or [])
    return val


def parse_attrs(raw_attrs: Any) -> dict[str, Any]:
    """Parse OTLP key/value attribute lists or plain dicts into a Python dict."""
    if isinstance(raw_attrs, dict):
        return dict(raw_attrs)
    out: dict[str, Any] = {}
    if isinstance(raw_attrs, list):
        for item in raw_attrs:
            if isinstance(item, dict) and item.get("key") is not None:
                out[str(item["key"])] = unpack_otlp_value(item.get("value"))
    return out


# Backward-compatible private aliases
_unpack_otlp_value = unpack_otlp_value
_parse_attrs = parse_attrs


def _pack_otlp_value(val: Any) -> dict[str, Any]:
    if isinstance(val, bool):
        return {"boolValue": val}
    if isinstance(val, int):
        return {"intValue": str(val)}
    if isinstance(val, float):
        return {"doubleValue": val}
    if isinstance(val, list):
        return {"arrayValue": {"values": [_pack_otlp_value(x) for x in val]}}
    if isinstance(val, dict):
        return {"kvlistValue": {"values": _pack_attrs(val)}}
    if val is None:
        return {}
    return {"stringValue": str(val)}


def _pack_attrs(attrs: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": str(k), "value": _pack_otlp_value(v)} for k, v in attrs.items() if v is not None]


def _parse_unix_nano(val: Any) -> int:
    """Parse int, numeric string, float string, or ISO-8601 timestamp into Unix nanoseconds."""
    if val is None or isinstance(val, bool):
        return 0
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val) if math.isfinite(val) else 0
    if isinstance(val, str):
        text = val.strip()
        if not text:
            return 0
        try:
            return int(text)
        except ValueError:
            pass
        try:
            fval = float(text)
            return int(fval) if math.isfinite(fval) else 0
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            else:
                dt = dt.astimezone(timezone.utc)
            delta = dt - _EPOCH_UTC
            return (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000
        except (TypeError, ValueError, OverflowError):
            return 0
    return 0


def _parse_int(val: Any) -> int:
    if val is None or isinstance(val, bool):
        return 0
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val) if math.isfinite(val) else 0
    try:
        return int(str(val).strip())
    except (TypeError, ValueError):
        return 0


def is_error_status(status_obj: Any) -> bool:
    """Return True if an OTLP span status represents an error."""
    if not isinstance(status_obj, dict):
        return False
    code = status_obj.get("code")
    if isinstance(code, bool):
        return False
    if code == 2:
        return True
    if isinstance(code, str) and code.strip().upper() in ("STATUS_CODE_ERROR", "ERROR", "2"):
        return True
    return False


_is_error_status = is_error_status


def _normalize_hex_id(raw: Any, length: int) -> str:
    """Normalize an ID into a non-zero lowercase hex string of exact ``length``."""
    text = str(raw or "").strip()
    compact = text.replace("-", "")
    if len(compact) >= length and all(ch in _HEX_CHARS for ch in compact):
        candidate = compact[:length].lower()
    else:
        seed = text if text else "agentbisect-id"
        candidate = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:length]
    if set(candidate) == {"0"}:
        candidate = hashlib.sha256(f"nonzero:{text or 'empty'}".encode("utf-8")).hexdigest()[:length]
        if set(candidate) == {"0"}:
            candidate = "0" * (length - 1) + "1"
    return candidate


def _redact_two_layer(data: Any) -> tuple[Any, int, int]:
    """Run DLP redaction first (preserving DLP markers/count), then sanitize_payload."""
    cleaned, dlp_hits = redact_dlp_payload(data)
    cleaned, san_receipt = sanitize_payload(cleaned)
    return cleaned, len(dlp_hits), int(san_receipt.get("total_redactions") or 0)


def parse_otlp_spans(
    doc: dict[str, Any],
    *,
    max_spans: int = 2000,
) -> tuple[list[dict[str, Any]], bool]:
    """Extract up to ``max_spans`` span dicts from OTLP resourceSpans, spans list, or flat span."""
    if not isinstance(doc, dict):
        return [], False
    limit = max(0, int(max_spans))
    spans: list[dict[str, Any]] = []
    truncated = False

    def _push(sp: Any) -> bool:
        nonlocal truncated
        if not isinstance(sp, dict):
            return False
        if len(spans) >= limit:
            truncated = True
            return True
        spans.append(sp)
        return False

    resource_spans = doc.get("resourceSpans")
    if isinstance(resource_spans, list):
        for rs in resource_spans:
            if not isinstance(rs, dict):
                continue
            for ss in rs.get("scopeSpans") or rs.get("instrumentationLibrarySpans") or []:
                if not isinstance(ss, dict):
                    continue
                for sp in ss.get("spans") or []:
                    if _push(sp):
                        return spans, True
    if not spans and not truncated and isinstance(doc.get("spans"), list):
        for sp in doc["spans"]:
            if _push(sp):
                return spans, True
    if not spans and not truncated and "resourceSpans" not in doc and "spans" not in doc:
        if "name" in doc or "attributes" in doc:
            _push(doc)
    return spans, truncated


def _extract_spans(doc: dict[str, Any], *, max_spans: int = 2000) -> list[dict[str, Any]]:
    spans, _ = parse_otlp_spans(doc, max_spans=max_spans)
    return spans


def _map_kind(op_name: str, fallback: str = "lifecycle") -> str:
    op = (op_name or "").lower()
    if op in _LLM_OPERATIONS:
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
    max_spans: int = 2000,
    max_bytes: int = 10 * 1024 * 1024,
) -> dict[str, Any]:
    """Import an OTel GenAI (gen_ai.*) OTLP JSON trace into an AgentBisect RunStore."""
    if isinstance(source, dict):
        doc = source
    else:
        src_path = Path(source)
        file_size = src_path.stat().st_size
        if file_size > max_bytes:
            raise ValueError(
                f"OTel trace file exceeds max_bytes limit ({file_size} > {max_bytes}): {src_path}"
            )
        doc = json.loads(src_path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("OTel trace payload must be a JSON object")

    spans, spans_truncated = parse_otlp_spans(doc, max_spans=max_spans)
    spans.sort(key=lambda sp: _parse_unix_nano(sp.get("startTimeUnixNano")))

    trace_id = ""
    agents_detected: set[str] = set()
    agent_ids_detected: set[str] = set()
    tools_detected: set[str] = set()
    tool_types_detected: set[str] = set()
    tool_call_ids_detected: set[str] = set()
    models_detected: set[str] = set()
    providers_detected: set[str] = set()
    model_routes: set[tuple[str, str]] = set()
    finish_reasons_detected: set[str] = set()
    conversation_ids_detected: set[str] = set()
    in_tokens = 0
    out_tokens = 0
    cache_read_tokens = 0
    error_count = 0
    dlp_hits_total = 0
    san_hits_total = 0

    run_id = store.start_run(
        project=project,
        agent_id="otel-genai-import",
        origin="otel_import",
        metadata={"source_schema": "opentelemetry.genai.v1"},
    )

    for sp in spans:
        attrs = parse_attrs(sp.get("attributes"))
        if not trace_id and sp.get("traceId"):
            trace_id = str(sp["traceId"])
        op_name = str(attrs.get("gen_ai.operation.name") or attrs.get("agentbisect.event_kind") or "")
        agent_name = str(attrs.get("gen_ai.agent.name") or "agent")
        agent_id = str(attrs.get("gen_ai.agent.id") or "")
        tool_name = str(attrs.get("gen_ai.tool.name") or "")
        tool_type = str(attrs.get("gen_ai.tool.type") or "")
        tool_call_id = str(attrs.get("gen_ai.tool.call.id") or "")
        provider_name = str(attrs.get("gen_ai.provider.name") or attrs.get("gen_ai.system") or "")
        req_model = str(attrs.get("gen_ai.request.model") or "")
        resp_model = str(attrs.get("gen_ai.response.model") or "")
        conv_id = str(attrs.get("gen_ai.conversation.id") or "")
        raw_finish_reasons = attrs.get("gen_ai.response.finish_reasons")

        if attrs.get("gen_ai.agent.name"):
            agents_detected.add(agent_name)
        if agent_id:
            agent_ids_detected.add(agent_id)
        if tool_name:
            tools_detected.add(tool_name)
        if tool_type:
            tool_types_detected.add(tool_type)
        if tool_call_id:
            tool_call_ids_detected.add(tool_call_id)
        if provider_name:
            providers_detected.add(provider_name)
        if req_model:
            models_detected.add(req_model)
        if resp_model:
            models_detected.add(resp_model)
        if req_model and resp_model and req_model != resp_model:
            model_routes.add((req_model, resp_model))
        if conv_id:
            conversation_ids_detected.add(conv_id)
        if isinstance(raw_finish_reasons, list):
            for fr in raw_finish_reasons:
                if fr is not None and str(fr):
                    finish_reasons_detected.add(str(fr))
        elif raw_finish_reasons is not None and str(raw_finish_reasons):
            finish_reasons_detected.add(str(raw_finish_reasons))

        in_tokens += _parse_int(attrs.get("gen_ai.usage.input_tokens"))
        out_tokens += _parse_int(attrs.get("gen_ai.usage.output_tokens"))
        cache_read_tokens += _parse_int(attrs.get("gen_ai.usage.cache_read.input_tokens"))

        is_err = is_error_status(sp.get("status"))
        if is_err:
            error_count += 1

        payload: dict[str, Any] = {
            "span_id": str(sp.get("spanId") or ""),
            "parent_span_id": str(sp.get("parentSpanId") or ""),
            "trace_id": str(sp.get("traceId") or trace_id),
            "operation": op_name or str(sp.get("name") or ""),
            "start_ns": _parse_unix_nano(sp.get("startTimeUnixNano")),
            "end_ns": _parse_unix_nano(sp.get("endTimeUnixNano")),
            "attributes": attrs,
            "is_error": is_err,
        }
        if redact:
            payload, dlp_n, san_n = _redact_two_layer(payload)
            dlp_hits_total += dlp_n
            san_hits_total += san_n

        kind = _map_kind(op_name, fallback=str(attrs.get("agentbisect.event_kind") or "lifecycle"))
        event_name = tool_name or str(sp.get("name") or op_name or "span")
        store.append_event(run_id, kind=kind, name=event_name, actor=agent_name, payload=payload)

    token_usage: dict[str, int] = {
        "input": in_tokens,
        "output": out_tokens,
        "total": in_tokens + out_tokens,
    }
    if cache_read_tokens > 0:
        token_usage["cache_read_input"] = cache_read_tokens

    store.finish_run(
        run_id,
        status="failed" if error_count > 0 else "completed",
        error_count=error_count,
        output={
            "trace_id": trace_id,
            "span_count": len(spans),
            "spans_truncated": spans_truncated,
            "token_usage": token_usage,
        },
    )

    return {
        "run_id": run_id,
        "trace_id": trace_id,
        "span_count": len(spans),
        "spans_truncated": spans_truncated,
        "agents_detected": sorted(agents_detected),
        "agent_ids_detected": sorted(agent_ids_detected),
        "tools_detected": sorted(tools_detected),
        "tool_types_detected": sorted(tool_types_detected),
        "tool_call_ids": sorted(tool_call_ids_detected),
        "models_detected": sorted(models_detected),
        "providers_detected": sorted(providers_detected),
        "model_routes": [
            {"request_model": req, "response_model": resp}
            for req, resp in sorted(model_routes)
        ],
        "finish_reasons": sorted(finish_reasons_detected),
        "conversation_ids": sorted(conversation_ids_detected),
        "token_usage": token_usage,
        "error_count": error_count,
        "redacted": bool(redact),
        "dlp_redactions": dlp_hits_total,
        "sanitize_redactions": san_hits_total,
    }


def export_run_to_otel_genai(
    store: RunStore,
    run_id: str,
    *,
    out_path: Path | None = None,
    redact: bool = True,
    capture_content: bool = False,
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

    trace_id = _normalize_hex_id(run_id, 32)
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

        filtered_attrs = (
            dict(orig_attrs)
            if capture_content
            else {k: v for k, v in orig_attrs.items() if str(k).lower() not in _CONTENT_ATTRIBUTES}
        )
        attrs: dict[str, Any] = {
            **filtered_attrs,
            "gen_ai.operation.name": op_name,
            "gen_ai.agent.name": filtered_attrs.get("gen_ai.agent.name") or actor,
            "agentbisect.run_id": run_id,
            "agentbisect.event_kind": kind,
        }
        provider = orig_attrs.get("gen_ai.provider.name") or orig_attrs.get("gen_ai.system")
        if provider and not attrs.get("gen_ai.provider.name"):
            attrs["gen_ai.provider.name"] = provider
        if kind == "tool" and not attrs.get("gen_ai.tool.name"):
            attrs["gen_ai.tool.name"] = name
        if redact:
            attrs, _, _ = _redact_two_layer(attrs)

        span_trace_id = _normalize_hex_id(payload.get("trace_id") or trace_id, 32)
        span_id = _normalize_hex_id(payload.get("span_id") or f"{idx:016x}", 16)
        raw_parent = payload.get("parent_span_id")
        parent_span_id = _normalize_hex_id(raw_parent, 16) if raw_parent else ""
        parsed_start = _parse_unix_nano(payload.get("start_ns"))
        start_ns = parsed_start if parsed_start > 0 else (base_ns + idx * 1_000_000)
        parsed_end = _parse_unix_nano(payload.get("end_ns"))
        end_ns = parsed_end if parsed_end > 0 else (start_ns + 500_000)
        is_err = bool(payload.get("is_error"))
        span_kind = 3 if (str(op_name).lower() in _LLM_OPERATIONS or kind == "model") else 1

        spans.append({
            "traceId": span_trace_id,
            "spanId": span_id,
            "parentSpanId": parent_span_id,
            "name": name,
            "kind": span_kind,
            "startTimeUnixNano": str(start_ns),
            "endTimeUnixNano": str(end_ns),
            "attributes": _pack_attrs(attrs),
            "status": {"code": 2 if is_err else 1},
        })

    resource_attrs: dict[str, Any] = {
        "service.name": "agentbisect",
        "agentbisect.project": str(run_meta.get("project") or ""),
        "agentbisect.run_id": run_id,
    }
    if redact:
        resource_attrs, _, _ = _redact_two_layer(resource_attrs)

    otlp = {
        "resourceSpans": [{
            "resource": {
                "attributes": _pack_attrs(resource_attrs)
            },
            "scopeSpans": [{
                "scope": {"name": "agentbisect.otel_adapter", "version": "0.9.0"},
                "spans": spans,
            }],
        }]
    }
    if out_path is not None:
        atomic_write_text(
            Path(out_path),
            json.dumps(otlp, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return otlp
