"""Hardening tests for AgentBisect v0.9 §2.1 OTel GenAI adapter and swarm_bridge OTLP summary."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from agentbisect.otel_adapter import (
    _normalize_hex_id,
    _pack_otlp_value,
    _parse_unix_nano,
    export_run_to_otel_genai,
    import_otel_genai_trace,
    parse_attrs,
    parse_otlp_spans,
    unpack_otlp_value,
)
from agentbisect.runs import RunStore
from agentbisect.swarm_bridge import _extract_otlp_summary

_HEX32_RE = re.compile(r"^[0-9a-f]{32}$")
_HEX16_RE = re.compile(r"^[0-9a-f]{16}$")


def test_normalize_hex_id_and_non_hex_run_id_export(tmp_path: Path) -> None:
    tid = _normalize_hex_id("run-my-non-hex-id-2026", 32)
    assert _HEX32_RE.match(tid)
    assert set(tid) != {"0"}

    uuid_tid = _normalize_hex_id("11111111-2222-3333-4444-555555556666", 32)
    assert uuid_tid == "11111111222233334444555555556666"

    zero_tid = _normalize_hex_id("0" * 32, 32)
    assert _HEX32_RE.match(zero_tid)
    assert set(zero_tid) != {"0"}

    zero_sid = _normalize_hex_id("0" * 16, 16)
    assert _HEX16_RE.match(zero_sid)
    assert set(zero_sid) != {"0"}

    store = RunStore(tmp_path / "runs")
    run_id = store.start_run(project="hex-check", agent_id="agent-a")
    store.append_event(
        run_id,
        kind="model",
        name="llm_call",
        actor="agent-a",
        payload={"span_id": "non-hex-span", "parent_span_id": ""},
    )
    store.finish_run(run_id, status="completed", error_count=0, output={})

    otlp = export_run_to_otel_genai(store, run_id, redact=True)
    sp = otlp["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert _HEX32_RE.match(sp["traceId"])
    assert set(sp["traceId"]) != {"0"}
    assert _HEX16_RE.match(sp["spanId"])
    assert set(sp["spanId"]) != {"0"}
    assert sp["parentSpanId"] == ""


def test_structured_array_and_kvlist_roundtrip_and_span_kinds(tmp_path: Path) -> None:
    finish_reasons = ["stop", "tool_calls"]
    messages = [
        {"role": "user", "content": "check weather"},
        {"role": "assistant", "content": "calling tool", "step": 1, "ok": True},
    ]
    packed_fr = _pack_otlp_value(finish_reasons)
    assert "arrayValue" in packed_fr
    assert unpack_otlp_value(packed_fr) == finish_reasons

    packed_msgs = _pack_otlp_value(messages)
    assert "arrayValue" in packed_msgs
    assert "kvlistValue" in packed_msgs["arrayValue"]["values"][0]
    assert unpack_otlp_value(packed_msgs) == messages

    store = RunStore(tmp_path / "runs")
    run_id = store.start_run(project="rt", agent_id="planner")
    store.append_event(
        run_id,
        kind="model",
        name="gen_call",
        actor="planner",
        payload={
            "attributes": {
                "gen_ai.operation.name": "generate_content",
                "gen_ai.system": "google",
                "gen_ai.request.model": "gemini-fast",
                "gen_ai.response.model": "gemini-pro",
                "gen_ai.response.finish_reasons": finish_reasons,
                "gen_ai.input.messages": messages,
                "gen_ai.usage.input_tokens": 100,
                "gen_ai.usage.output_tokens": 50,
                "gen_ai.usage.cache_read.input_tokens": 40,
            }
        },
    )
    store.append_event(
        run_id,
        kind="lifecycle",
        name="rt_call",
        actor="planner",
        payload={"attributes": {"gen_ai.operation.name": "realtime_inference"}},
    )
    store.append_event(
        run_id,
        kind="tool",
        name="lookup_weather",
        actor="planner",
        payload={
            "attributes": {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "lookup_weather",
                "gen_ai.tool.type": "function",
                "gen_ai.tool.call.id": "call_123",
                "gen_ai.agent.id": "agent_01",
                "gen_ai.conversation.id": "conv_99",
            }
        },
    )
    store.finish_run(run_id, status="completed", error_count=0, output={})

    out_file = tmp_path / "out.otlp.json"
    otlp = export_run_to_otel_genai(store, run_id, out_path=out_file, capture_content=True, redact=True)
    assert out_file.is_file()
    disk_otlp = json.loads(out_file.read_text(encoding="utf-8"))
    spans = disk_otlp["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert spans[0]["kind"] == 3
    assert spans[1]["kind"] == 3
    assert spans[2]["kind"] == 1

    sp0_attrs = parse_attrs(spans[0]["attributes"])
    assert sp0_attrs["gen_ai.provider.name"] == "google"
    assert sp0_attrs["gen_ai.response.finish_reasons"] == finish_reasons
    assert sp0_attrs["gen_ai.input.messages"] == messages

    raw_fr = next(a["value"] for a in spans[0]["attributes"] if a["key"] == "gen_ai.response.finish_reasons")
    assert "arrayValue" in raw_fr
    raw_msgs = next(a["value"] for a in spans[0]["attributes"] if a["key"] == "gen_ai.input.messages")
    assert "kvlistValue" in raw_msgs["arrayValue"]["values"][0]

    imp = import_otel_genai_trace(otlp, store, project="rt-imp", redact=True)
    assert imp["providers_detected"] == ["google"]
    assert imp["models_detected"] == ["gemini-fast", "gemini-pro"]
    assert imp["model_routes"] == [{"request_model": "gemini-fast", "response_model": "gemini-pro"}]
    assert imp["finish_reasons"] == ["stop", "tool_calls"]
    assert imp["tool_types_detected"] == ["function"]
    assert imp["tool_call_ids"] == ["call_123"]
    assert imp["agent_ids_detected"] == ["agent_01"]
    assert imp["conversation_ids"] == ["conv_99"]
    assert imp["token_usage"] == {
        "input": 100,
        "output": 50,
        "total": 150,
        "cache_read_input": 40,
    }


def test_capture_content_gate_and_two_layer_redaction(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs")
    run_id = store.start_run(project="privacy", agent_id="bot")
    secret_openai = "sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890"
    secret_aws = "AKIAIOSFODNN7EXAMPLE"
    secret_gh = "ghp_1234567890abcdefghij1234567890"
    secret_email = "alice@acme.org"
    secret_bearer = "Bearer eyJhbGciOiJIUzI1NiJ9.payload12345"
    secret_path = r"C:\Users\Alice\private\notes.txt"

    store.append_event(
        run_id,
        kind="model",
        name="chat",
        actor="bot",
        payload={
            "attributes": {
                "gen_ai.operation.name": "chat",
                "gen_ai.input.messages": [
                    {
                        "role": "user",
                        "content": (
                            f"oai={secret_openai} aws={secret_aws} gh={secret_gh} "
                            f"mail={secret_email} auth={secret_bearer} path={secret_path}"
                        ),
                    }
                ],
                "gen_ai.output.messages": [{"role": "assistant", "content": "done"}],
                "gen_ai.system_instructions": "internal instructions",
                "gen_ai.prompt": "raw prompt",
                "gen_ai.completion": "raw completion",
                "gen_ai.tool.call.arguments": {"q": "secret"},
                "gen_ai.tool.call.result": {"r": "secret"},
                "gen_ai.provider.name": "openai",
            }
        },
    )
    store.finish_run(run_id, status="completed", error_count=0, output={})

    # Default capture_content=False strips all 7 content fields
    otlp_default = export_run_to_otel_genai(store, run_id, redact=True)
    attrs_default = parse_attrs(otlp_default["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"])
    for key in (
        "gen_ai.input.messages",
        "gen_ai.output.messages",
        "gen_ai.system_instructions",
        "gen_ai.prompt",
        "gen_ai.completion",
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.call.result",
    ):
        assert key not in attrs_default
    assert attrs_default["gen_ai.provider.name"] == "openai"

    # capture_content=True keeps content fields and applies DLP + sanitize_payload
    otlp_cap = export_run_to_otel_genai(store, run_id, capture_content=True, redact=True)
    attrs_cap = parse_attrs(otlp_cap["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"])
    content = attrs_cap["gen_ai.input.messages"][0]["content"]
    for leaked in (secret_openai, secret_aws, secret_gh, secret_email, "eyJhbGciOiJIUzI1NiJ9", r"C:\Users\Alice"):
        assert leaked not in content
    assert "[REDACTED_BY_AGENTBISECT_DLP]" in content
    assert "<REDACTED_EMAIL>" in content
    assert "<USER_HOME>" in content

    # Import also runs both redaction layers
    imp = import_otel_genai_trace(
        {
            "spans": [{
                "name": "s1",
                "attributes": {
                    "gen_ai.operation.name": "chat",
                    "gen_ai.input.messages": f"key={secret_openai} email={secret_email}",
                },
            }]
        },
        store,
        project="imp-redact",
        redact=True,
    )
    assert imp["dlp_redactions"] >= 1
    assert imp["sanitize_redactions"] >= 1
    ev_raw = (store._run_dir(imp["run_id"]) / "events.jsonl").read_text(encoding="utf-8")
    assert secret_openai not in ev_raw
    assert secret_email not in ev_raw
    assert "[REDACTED_BY_AGENTBISECT_DLP]" in ev_raw
    assert "<REDACTED_EMAIL>" in ev_raw


def test_timestamps_status_error_and_limits(tmp_path: Path) -> None:
    assert _parse_unix_nano(123) == 123
    assert _parse_unix_nano("456") == 456
    assert _parse_unix_nano("789.9") == 789
    assert _parse_unix_nano("2026-01-01T00:00:00Z") == 1_767_225_600_000_000_000
    assert _parse_unix_nano("2026-01-01T00:00:00.500000+00:00") == 1_767_225_600_500_000_000
    assert _parse_unix_nano("not-a-timestamp") == 0
    assert _parse_unix_nano(None) == 0
    assert _parse_unix_nano(True) == 0

    doc = {
        "spans": [
            {
                "name": "late",
                "startTimeUnixNano": "2026-01-02T00:00:00Z",
                "endTimeUnixNano": "invalid",
                "status": {"code": "error"},
                "attributes": {"gen_ai.operation.name": "chat", "gen_ai.provider.name": "anthropic"},
            },
            {
                "name": "early",
                "startTimeUnixNano": "1767225600000000000.0",
                "endTimeUnixNano": "bad",
                "status": {"code": "STATUS_CODE_ERROR"},
                "attributes": {"gen_ai.operation.name": "generate_content", "gen_ai.system": "google"},
            },
            {
                "name": "third",
                "startTimeUnixNano": "9999999999999999999",
                "status": {"code": 2},
                "attributes": {"gen_ai.operation.name": "realtime_inference"},
            },
        ]
    }
    spans, truncated = parse_otlp_spans(doc, max_spans=2)
    assert len(spans) == 2
    assert truncated is True

    store = RunStore(tmp_path / "runs")
    imp = import_otel_genai_trace(doc, store, project="limits", max_spans=2)
    assert imp["span_count"] == 2
    assert imp["spans_truncated"] is True
    assert imp["error_count"] == 2
    assert imp["providers_detected"] == ["anthropic", "google"]

    big_file = tmp_path / "big.json"
    big_file.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="max_bytes"):
        import_otel_genai_trace(big_file, store, max_bytes=16)


def test_swarm_bridge_extract_otlp_summary_consistency() -> None:
    otlp = {
        "resourceSpans": [{
            "scopeSpans": [{
                "spans": [{
                    "name": "tool_exec",
                    "status": {"code": "error"},
                    "attributes": [
                        {"key": "gen_ai.provider.name", "value": {"stringValue": "openai"}},
                        {"key": "gen_ai.tool.name", "value": {"stringValue": "web_search"}},
                        {
                            "key": "gen_ai.response.finish_reasons",
                            "value": {"arrayValue": {"values": [{"stringValue": "stop"}]}},
                        },
                        {
                            "key": "custom.meta",
                            "value": {"kvlistValue": {"values": [{"key": "region", "value": {"stringValue": "us"}}]}},
                        },
                        {"key": "output.truncated", "value": {"boolValue": True}},
                    ],
                }]
            }]
        }]
    }
    summary = _extract_otlp_summary(otlp, redact=True)
    assert summary["span_name"] == "tool_exec"
    assert summary["tool_name"] == "web_search"
    assert summary["has_error"] is True
    assert summary["truncated"] is True
    assert summary["attributes"]["gen_ai.provider.name"] == "openai"
    assert "stop" in summary["attributes"]["gen_ai.response.finish_reasons"]
    assert "region" in summary["attributes"]["custom.meta"]

    # Attr count (40) and value length (240) caps remain enforced
    many_attrs = [{"key": f"k{i}", "value": {"stringValue": "x" * 400}} for i in range(60)]
    capped = _extract_otlp_summary({"name": "big", "attributes": many_attrs}, redact=False)
    assert len(capped["attributes"]) == 40
    assert all(len(v) == 241 and v.endswith("…") for v in capped["attributes"].values())
