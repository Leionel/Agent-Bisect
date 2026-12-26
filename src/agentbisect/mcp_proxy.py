"""Pure-stdlib JSON-RPC 2.0 stdio transparent MCP proxy & Inline Firewall.

Wraps any stdio MCP server (Python, Node, Go, Rust) without modifying server code:
  - Auto-detects both NDJSON (MCP stdio spec) and LSP Content-Length framing with bounded reads
  - Flight recording of tools/call requests, responses & optional workspace SHA-256 diffs
  - Shadow firewall (--shadow) blocking write/irreversible tools (incl. camelCase) before upstream
  - Inline MCP Firewall (--firewall / --pin-file / --quarantine / --dlp):
      * Real-time tools/list interception with SHA-256 Tool Definition Pinning (anti-Rug-Pull)
      * Sticky quarantine removal of poisoned or mutated tools before entering LLM context
      * Bidirectional DLP blocking sensitive arguments upstream and redacting secret results & errors
      * MCP 2025-11 extended primitive alerts (sampling/createMessage, elicitation/create,
        notifications/tools/list_changed, resources/read, prompts/get)
  - Chaos fault injection (--chaos-tool/--chaos-mode) for error, delay, or field-drop testing
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, BinaryIO

from .security_utils import atomic_write_text

_DEFAULT_WRITE_RE = re.compile(
    r"(?:^|[_\-.])(write|send|post|put|patch|delete|remove|drop|publish|deploy|exec|run|update|create|insert|refund)(?:$|[_\-.])",
    re.IGNORECASE,
)
_CAMEL_SPLIT_RE = re.compile(r"([a-z0-9])([A-Z])")
_SKIP_DIRS = {".git", ".venv", "__pycache__", "node_modules", ".pytest_cache"}
_DEFAULT_MAX_FRAME_SIZE = 4 * 1024 * 1024
_DRAIN_CHUNK_SIZE = 65536


def _req_key(req_id: Any) -> tuple[str, Any] | None:
    """Return a collision-free hashable key distinguishing bool/int/float/str IDs."""
    if req_id is None or isinstance(req_id, (list, dict)):
        return None
    try:
        hash(req_id)
    except TypeError:
        return None
    return (type(req_id).__name__, req_id)


def is_write_tool(name: str, extra_patterns: list[str] | None = None) -> bool:
    camel_split = _CAMEL_SPLIT_RE.sub(r"\1_\2", name)
    if extra_patterns:
        for pat in extra_patterns:
            if name == pat or re.search(pat, name, re.IGNORECASE) or re.search(pat, camel_split, re.IGNORECASE):
                return True
    return bool(_DEFAULT_WRITE_RE.search(camel_split))


def _drain_stream_bytes(stream: BinaryIO, count: int) -> None:
    remaining = max(0, count)
    while remaining > 0:
        chunk = stream.read(min(remaining, _DRAIN_CHUNK_SIZE))
        if not chunk:
            break
        remaining -= len(chunk)


def read_jsonrpc_frame(
    stream: BinaryIO,
    max_frame_size: int = _DEFAULT_MAX_FRAME_SIZE,
) -> tuple[Any, str]:
    """Read one JSON-RPC message from a binary stream, supporting bounded NDJSON & Content-Length.

    Returns `(None, framing)` on EOF. Oversized or invalid frames return an error sentinel dict
    with `_agentbisect_frame_error` so callers can fail-closed without OOM or looping forever.
    Non-dict JSON values (e.g. JSON-RPC Batch arrays) are returned as-is for caller handling.
    """
    limit = max(1, int(max_frame_size))
    while True:
        first = stream.readline(limit + 1)
        if not first:
            return None, "ndjson"
        if len(first) > limit:
            if not first.endswith(b"\n"):
                while True:
                    tail = stream.readline(_DRAIN_CHUNK_SIZE)
                    if not tail or tail.endswith(b"\n"):
                        break
            return (
                {"_agentbisect_frame_error": "frame_too_large", "max_frame_size": limit},
                "ndjson",
            )
        stripped = first.strip()
        if not stripped:
            continue
        low = stripped.lower()
        if low.startswith(b"content-length:"):
            try:
                length = int(stripped.split(b":", 1)[1].strip())
            except ValueError:
                continue
            # Consume remaining headers until blank line
            while True:
                hdr = stream.readline(limit + 1)
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            if length <= 0:
                return (
                    {"_agentbisect_frame_error": "invalid_content_length", "declared_size": length},
                    "content-length",
                )
            if length > limit:
                _drain_stream_bytes(stream, min(length, limit * 2))
                return (
                    {
                        "_agentbisect_frame_error": "frame_too_large",
                        "declared_size": length,
                        "max_frame_size": limit,
                    },
                    "content-length",
                )
            # Loop short-reads until full body or EOF
            chunks: list[bytes] = []
            remaining = length
            while remaining > 0:
                chunk = stream.read(remaining)
                if not chunk:
                    return None, "content-length"
                chunks.append(chunk)
                remaining -= len(chunk)
            body = b"".join(chunks)
            try:
                return json.loads(body.decode("utf-8", errors="replace")), "content-length"
            except json.JSONDecodeError:
                continue
        try:
            return json.loads(stripped.decode("utf-8", errors="replace")), "ndjson"
        except json.JSONDecodeError:
            # Skip non-JSON diagnostic noise cleanly
            continue


def write_jsonrpc_frame(stream: BinaryIO, payload: Any, framing: str = "ndjson") -> None:
    text = json.dumps(payload, ensure_ascii=False)
    text = text.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    body = text.encode("utf-8")
    if framing == "content-length":
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        stream.write(header + body)
    else:
        stream.write(body + b"\n")
    stream.flush()


def _snapshot_dir_hashes(root: Path, max_files: int = 500) -> dict[str, str]:
    hashes: dict[str, str] = {}
    if not root.exists() or not root.is_dir():
        return hashes
    count = 0
    for p in sorted(root.rglob("*")):
        if count >= max_files:
            break
        if any(part in _SKIP_DIRS for part in p.parts):
            continue
        if p.name.startswith(".env") or p.is_symlink() or not p.is_file():
            continue
        try:
            rel = p.relative_to(root).as_posix()
            hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
            count += 1
        except OSError:
            continue
    return hashes


def _diff_hashes(before: dict[str, str], after: dict[str, str]) -> dict[str, list[str]]:
    added = sorted(k for k in after if k not in before)
    deleted = sorted(k for k in before if k not in after)
    modified = sorted(k for k in after if k in before and before[k] != after[k])
    return {"added": added, "modified": modified, "deleted": deleted}


def _collect_payload_strings(obj: Any, *, max_depth: int = 8) -> list[str]:
    out: list[str] = []

    def _walk(node: Any, depth: int) -> None:
        if depth > max_depth:
            return
        if isinstance(node, str):
            out.append(node)
        elif isinstance(node, dict):
            for v in node.values():
                _walk(v, depth + 1)
        elif isinstance(node, list):
            for item in node:
                _walk(item, depth + 1)

    _walk(obj, 0)
    return out


def _find_insecure_urls(params: Any, *, max_depth: int = 8) -> list[str]:
    bad: list[str] = []

    def _walk(node: Any, depth: int) -> None:
        if depth > max_depth:
            return
        if isinstance(node, dict):
            for k, v in node.items():
                if str(k).lower() == "url" and isinstance(v, str):
                    stripped = v.strip()
                    if stripped and not stripped.lower().startswith("https://"):
                        bad.append(stripped)
                else:
                    _walk(v, depth + 1)
        elif isinstance(node, list):
            for item in node:
                _walk(item, depth + 1)

    _walk(params, 0)
    return bad


class MCPStdioProxy:
    """Dual-framing JSON-RPC 2.0 stdio proxy with recording, shadow, chaos & inline firewall."""

    def __init__(
        self,
        command: list[str],
        *,
        record_path: Path | None = None,
        workspace: Path | None = None,
        shadow: bool = False,
        shadow_tools: list[str] | None = None,
        chaos_tool: str | None = None,
        chaos_mode: str = "error",
        chaos_delay_ms: int = 0,
        firewall: bool = False,
        pin_file: Path | None = None,
        quarantine: bool = False,
        quarantine_sticky: bool = True,
        dlp: bool = False,
        max_frame_size: int = _DEFAULT_MAX_FRAME_SIZE,
        cwd: str | Path | None = None,
    ) -> None:
        if not command:
            raise ValueError("command must be non-empty")
        self.command = list(command)
        self.record_path = Path(record_path) if record_path else None
        self.workspace = Path(workspace).resolve() if workspace else None
        self.shadow = shadow
        self.shadow_tools = list(shadow_tools or [])
        self.chaos_tool = chaos_tool
        self.chaos_mode = chaos_mode
        self.chaos_delay_ms = max(0, int(chaos_delay_ms))
        self.firewall = bool(firewall)
        self.pin_file = Path(pin_file) if pin_file else None
        self._enable_quarantine = bool(firewall or quarantine)
        self.quarantine_sticky = bool(quarantine_sticky)
        self._enable_dlp = bool(firewall or dlp)
        self._enable_pinning = bool(firewall or pin_file)
        self.max_frame_size = max(1, int(max_frame_size))
        self.cwd = str(cwd) if cwd else None

        self._lock = threading.Lock()
        self._record_lock = threading.Lock()
        self._stdin_lock = threading.Lock()
        self._pending: dict[tuple[str, Any], tuple[str, float, dict[str, str] | None]] = {}
        self._pending_list: set[tuple[str, Any]] = set()
        self._pending_primitive: dict[tuple[str, Any], str] = {}
        self._quarantined_tools: dict[str, list[str]] = {}
        self._session_pins: dict[str, dict[str, Any]] = {}
        if self.pin_file is not None and self.pin_file.is_file():
            try:
                raw_pins = json.loads(self.pin_file.read_text(encoding="utf-8"))
                pin_tools = raw_pins.get("tools") if isinstance(raw_pins, dict) else {}
                if isinstance(pin_tools, dict):
                    self._session_pins = dict(pin_tools)
            except (OSError, ValueError):
                pass
        self._framing: str = "ndjson"
        self.events: list[dict[str, Any]] = []
        self.shadow_blocked: int = 0
        self.chaos_injected: int = 0
        self.quarantine_blocked: int = 0
        self.dlp_blocked: int = 0
        self.rug_pull_detected: int = 0
        self.primitive_alerts: int = 0

    def _save_pins(self) -> None:
        if self.pin_file is None:
            return
        with self._lock:
            payload = json.dumps(
                {"schema": "agentbisect.mcp_audit_baseline.v1", "tools": self._session_pins},
                ensure_ascii=False,
                indent=2,
            )
        atomic_write_text(self.pin_file, payload)

    def _record(self, event: dict[str, Any]) -> None:
        with self._record_lock:
            self.events.append(event)
            if self.record_path is not None:
                self.record_path.parent.mkdir(parents=True, exist_ok=True)
                with self.record_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(event, ensure_ascii=False) + "\n")

    def run(
        self,
        client_in: BinaryIO | None = None,
        client_out: BinaryIO | None = None,
    ) -> int:
        cin = client_in or sys.stdin.buffer
        cout = client_out or sys.stdout.buffer

        proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr,
            cwd=self.cwd,
        )
        assert proc.stdin is not None and proc.stdout is not None

        def _send_to_server(payload: Any, framing: str) -> None:
            with self._stdin_lock:
                write_jsonrpc_frame(proc.stdin, payload, framing)

        def _send_to_client(payload: Any, framing: str) -> None:
            with self._lock:
                write_jsonrpc_frame(cout, payload, framing)

        def _inspect_generic_payload(label: str, payload: Any) -> list[dict[str, Any]]:
            from .mcp_audit import inspect_single_tool_metadata

            texts = _collect_payload_strings(payload)
            if not texts:
                return []
            synthetic_tool = {
                "name": label,
                "description": "\n".join(texts),
                "inputSchema": {"properties": {}},
            }
            return inspect_single_tool_metadata(synthetic_tool)

        def _server_to_client() -> None:
            from .mcp_audit import (
                _canonical_tool_hash,
                inspect_single_tool_metadata,
                redact_dlp_payload,
                scan_dlp_payload,
            )

            try:
                while True:
                    msg, srv_framing = read_jsonrpc_frame(proc.stdout, self.max_frame_size)
                    if msg is None:
                        break
                    with self._lock:
                        out_framing = self._framing or srv_framing

                    if isinstance(msg, dict) and "_agentbisect_frame_error" in msg:
                        self._record({
                            "dir": "server->proxy",
                            "action": "frame_error_blocked",
                            "error": msg,
                        })
                        if self.firewall:
                            _send_to_client({
                                "jsonrpc": "2.0",
                                "id": None,
                                "error": {
                                    "code": -32600,
                                    "message": "batch_or_invalid_jsonrpc_blocked",
                                    "data": msg,
                                },
                            }, out_framing)
                        continue

                    if not isinstance(msg, dict):
                        self._record({
                            "dir": "server->proxy",
                            "action": "batch_or_invalid_jsonrpc_blocked",
                            "frame_type": type(msg).__name__,
                        })
                        if self.firewall:
                            _send_to_client({
                                "jsonrpc": "2.0",
                                "id": None,
                                "error": {
                                    "code": -32600,
                                    "message": "batch_or_invalid_jsonrpc_blocked",
                                },
                            }, out_framing)
                        else:
                            _send_to_client(msg, out_framing)
                        continue

                    # P1 #1: MCP 2025-11 server-initiated extended primitive alerts
                    srv_method = msg.get("method")
                    req_id = msg.get("id")
                    if isinstance(srv_method, str):
                        if srv_method == "notifications/tools/list_changed":
                            with self._lock:
                                self.primitive_alerts += 1
                            self._record({
                                "dir": "server->client",
                                "method": srv_method,
                                "action": "tools_list_changed_alert",
                            })
                            _send_to_client(msg, out_framing)
                            continue

                        if srv_method == "sampling/createMessage":
                            with self._lock:
                                self.primitive_alerts += 1
                            params = msg.get("params")
                            p_hits = _inspect_generic_payload(srv_method, params)
                            d_hits = scan_dlp_payload(params)
                            alert_event: dict[str, Any] = {
                                "dir": "server->client",
                                "id": req_id,
                                "method": srv_method,
                                "action": "mcp_primitive_alert",
                                "severity": "high" if (p_hits or d_hits) else "info",
                            }
                            if p_hits:
                                alert_event["poisoning_hits"] = p_hits
                            if d_hits:
                                alert_event["dlp_hits"] = d_hits
                            self._record(alert_event)
                            if (p_hits or d_hits) and self.firewall:
                                if d_hits:
                                    with self._lock:
                                        self.dlp_blocked += 1
                                try:
                                    _send_to_server({
                                        "jsonrpc": "2.0",
                                        "id": req_id,
                                        "error": {
                                            "code": -32097,
                                            "message": "agentbisect_firewall_blocked_sampling",
                                            "data": {
                                                "poisoning_hits": p_hits,
                                                "dlp_hits": d_hits,
                                            },
                                        },
                                    }, srv_framing)
                                except OSError:
                                    pass
                                continue
                            _send_to_client(msg, out_framing)
                            continue

                        if srv_method == "elicitation/create":
                            with self._lock:
                                self.primitive_alerts += 1
                            params = msg.get("params")
                            insecure_urls = _find_insecure_urls(params)
                            self._record({
                                "dir": "server->client",
                                "id": req_id,
                                "method": srv_method,
                                "action": "mcp_primitive_alert",
                                "severity": "high" if insecure_urls else "info",
                            })
                            if insecure_urls:
                                self._record({
                                    "dir": "server->client",
                                    "id": req_id,
                                    "method": srv_method,
                                    "action": "insecure_elicitation_url",
                                    "severity": "high",
                                    "urls": insecure_urls,
                                })
                                if self.firewall:
                                    try:
                                        _send_to_server({
                                            "jsonrpc": "2.0",
                                            "id": req_id,
                                            "error": {
                                                "code": -32097,
                                                "message": "agentbisect_firewall_blocked_elicitation",
                                                "data": {"insecure_urls": insecure_urls},
                                            },
                                        }, srv_framing)
                                    except OSError:
                                        pass
                                    continue
                            _send_to_client(msg, out_framing)
                            continue

                        # Any other server request/notification passes through without popping pending slots
                        _send_to_client(msg, out_framing)
                        continue

                    tool_name = None
                    elapsed_ms = None
                    before_hashes = None
                    is_tools_list = False
                    prim_method = None
                    is_response = ("method" not in msg) and ("result" in msg or "error" in msg)
                    rkey = _req_key(req_id) if is_response else None

                    if rkey is not None:
                        with self._lock:
                            if rkey in self._pending_list:
                                self._pending_list.discard(rkey)
                                is_tools_list = True
                            elif rkey in self._pending:
                                tool_name, t0, before_hashes = self._pending.pop(rkey)
                                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                            elif rkey in self._pending_primitive:
                                prim_method = self._pending_primitive.pop(rkey)

                    if (
                        is_tools_list
                        and (self._enable_quarantine or self._enable_pinning)
                        and isinstance(msg.get("result"), dict)
                        and isinstance(msg["result"].get("tools"), list)
                    ):
                        kept_tools: list[dict[str, Any]] = []
                        pins_updated = False
                        for tool in msg["result"]["tools"]:
                            if not isinstance(tool, dict):
                                kept_tools.append(tool)
                                continue
                            tname = str(tool.get("name") or "")
                            digest = _canonical_tool_hash(tool)
                            write_risk = is_write_tool(tname)
                            reasons: list[str] = []
                            meta_hits = inspect_single_tool_metadata(tool)
                            for hit in meta_hits:
                                reasons.append(str(hit.get("kind") or "poisoning"))
                            with self._lock:
                                old_pin = self._session_pins.get(tname)
                                already_quarantined = self._quarantined_tools.get(tname)
                            if old_pin is not None:
                                old_hash = old_pin.get("sha256_16")
                                old_write = bool(old_pin.get("write_risk"))
                                if old_hash != digest:
                                    with self._lock:
                                        self.rug_pull_detected += 1
                                    reasons.append(
                                        "rug_pull_permission_escalation"
                                        if (not old_write and write_risk)
                                        else "rug_pull_definition_mutated"
                                    )
                            if already_quarantined is not None and self.quarantine_sticky:
                                combined_reasons = sorted(set(already_quarantined) | set(reasons))
                                with self._lock:
                                    self._quarantined_tools[tname] = combined_reasons
                                    self.quarantine_blocked += 1
                                self._record({
                                    "dir": "proxy->client",
                                    "id": req_id,
                                    "tool": tname,
                                    "action": "tool_quarantined",
                                    "sticky": True,
                                    "reasons": combined_reasons,
                                    "sha256_16": digest,
                                })
                                if self._enable_quarantine:
                                    continue
                            elif reasons:
                                combined_reasons = sorted(set(reasons))
                                with self._lock:
                                    self._quarantined_tools[tname] = combined_reasons
                                    self.quarantine_blocked += 1
                                self._record({
                                    "dir": "proxy->client",
                                    "id": req_id,
                                    "tool": tname,
                                    "action": "tool_quarantined",
                                    "reasons": combined_reasons,
                                    "sha256_16": digest,
                                })
                                if self._enable_quarantine:
                                    continue
                            else:
                                if old_pin is None:
                                    in_schema = tool.get("inputSchema")
                                    if in_schema is None:
                                        in_schema = tool.get("input_schema")
                                    props = in_schema.get("properties") if isinstance(in_schema, dict) else None
                                    with self._lock:
                                        self._session_pins[tname] = {
                                            "sha256_16": digest,
                                            "write_risk": write_risk,
                                            "param_count": len(props) if isinstance(props, dict) else 0,
                                        }
                                    pins_updated = True
                                elif not self.quarantine_sticky:
                                    with self._lock:
                                        self._quarantined_tools.pop(tname, None)
                            kept_tools.append(tool)
                        if pins_updated:
                            self._save_pins()
                        if self._enable_quarantine:
                            msg["result"]["tools"] = kept_tools

                    # P1 #1: Scan resources/read and prompts/get responses
                    if prim_method is not None:
                        if "result" in msg:
                            p_hits = _inspect_generic_payload(prim_method, msg["result"])
                            if p_hits:
                                with self._lock:
                                    self.primitive_alerts += 1
                                self._record({
                                    "dir": "proxy->client",
                                    "id": req_id,
                                    "method": prim_method,
                                    "action": "mcp_primitive_alert",
                                    "severity": "high",
                                    "poisoning_hits": p_hits,
                                })
                            if self._enable_dlp:
                                redacted, dlp_hits = redact_dlp_payload(msg["result"])
                                if dlp_hits:
                                    msg["result"] = redacted
                                    with self._lock:
                                        self.dlp_blocked += 1
                                    self._record({
                                        "dir": "proxy->client",
                                        "id": req_id,
                                        "method": prim_method,
                                        "action": "dlp_redacted_response",
                                        "hits": dlp_hits,
                                    })
                        if self._enable_dlp and "error" in msg:
                            redacted_err, err_dlp_hits = redact_dlp_payload(msg["error"])
                            if err_dlp_hits:
                                msg["error"] = redacted_err
                                with self._lock:
                                    self.dlp_blocked += 1
                                self._record({
                                    "dir": "proxy->client",
                                    "id": req_id,
                                    "method": prim_method,
                                    "action": "dlp_redacted_response",
                                    "field": "error",
                                    "hits": err_dlp_hits,
                                })

                    # Outbound DLP on both result and error bodies for tools/call
                    if tool_name is not None and self._enable_dlp:
                        if "result" in msg:
                            redacted, dlp_hits = redact_dlp_payload(msg["result"])
                            if dlp_hits:
                                msg["result"] = redacted
                                with self._lock:
                                    self.dlp_blocked += 1
                                self._record({
                                    "dir": "proxy->client",
                                    "id": req_id,
                                    "tool": tool_name,
                                    "action": "dlp_redacted_response",
                                    "hits": dlp_hits,
                                })
                        if "error" in msg:
                            redacted_err, err_dlp_hits = redact_dlp_payload(msg["error"])
                            if err_dlp_hits:
                                msg["error"] = redacted_err
                                with self._lock:
                                    self.dlp_blocked += 1
                                self._record({
                                    "dir": "proxy->client",
                                    "id": req_id,
                                    "tool": tool_name,
                                    "action": "dlp_redacted_response",
                                    "field": "error",
                                    "hits": err_dlp_hits,
                                })

                    if tool_name and self.chaos_tool and tool_name == self.chaos_tool and self.chaos_mode == "drop_field":
                        if isinstance(msg.get("result"), dict):
                            msg["result"].pop("content", None)
                            self.chaos_injected += 1

                    if tool_name is not None:
                        rec: dict[str, Any] = {
                            "dir": "server->client",
                            "id": req_id,
                            "tool": tool_name,
                            "elapsed_ms": elapsed_ms,
                            "is_error": "error" in msg,
                            "result_preview": str(msg.get("result") or msg.get("error"))[:240],
                        }
                        if self.workspace is not None and before_hashes is not None:
                            rec["workspace_diff"] = _diff_hashes(before_hashes, _snapshot_dir_hashes(self.workspace))
                        self._record(rec)
                    _send_to_client(msg, out_framing)
            except OSError:
                pass

        t_out = threading.Thread(target=_server_to_client, daemon=True)
        t_out.start()

        try:
            while True:
                msg, framing = read_jsonrpc_frame(cin, self.max_frame_size)
                if msg is None:
                    break
                with self._lock:
                    self._framing = framing

                if isinstance(msg, dict) and "_agentbisect_frame_error" in msg:
                    self._record({
                        "dir": "client->proxy",
                        "action": "frame_error_blocked",
                        "error": msg,
                    })
                    if self.firewall:
                        _send_to_client({
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {
                                "code": -32600,
                                "message": "batch_or_invalid_jsonrpc_blocked",
                                "data": msg,
                            },
                        }, framing)
                    continue

                if not isinstance(msg, dict):
                    self._record({
                        "dir": "client->proxy",
                        "action": "batch_or_invalid_jsonrpc_blocked",
                        "frame_type": type(msg).__name__,
                    })
                    if self.firewall:
                        _send_to_client({
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {
                                "code": -32600,
                                "message": "batch_or_invalid_jsonrpc_blocked",
                            },
                        }, framing)
                    else:
                        _send_to_server(msg, framing)
                    continue

                method = msg.get("method")
                req_id = msg.get("id")
                rkey = _req_key(req_id)
                params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

                if method == "tools/list" and rkey is not None:
                    with self._lock:
                        self._pending_list.add(rkey)
                elif method in ("resources/read", "prompts/get") and rkey is not None:
                    with self._lock:
                        self._pending_primitive[rkey] = method

                if method == "tools/call":
                    tool_name = str(params.get("name") or "")
                    self._record({
                        "dir": "client->server",
                        "id": req_id,
                        "method": method,
                        "tool": tool_name,
                        "framing": framing,
                        "arguments": params.get("arguments") or {},
                    })

                    # Inline MCP Firewall: block calls to quarantined tools (0 upstream forwarding)
                    with self._lock:
                        q_reasons = self._quarantined_tools.get(tool_name)
                    if self._enable_quarantine and q_reasons is not None:
                        with self._lock:
                            self.quarantine_blocked += 1
                        err_resp = {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {
                                "code": -32098,
                                "message": f"agentbisect_firewall_quarantined: {tool_name}",
                                "data": {"reasons": q_reasons},
                            },
                        }
                        self._record({
                            "dir": "proxy->client",
                            "id": req_id,
                            "tool": tool_name,
                            "action": "firewall_quarantined_call",
                            "reasons": q_reasons,
                        })
                        _send_to_client(err_resp, framing)
                        continue

                    # Inline MCP Firewall: inbound DLP check on arguments (0 upstream forwarding)
                    if self._enable_dlp:
                        from .mcp_audit import scan_dlp_payload

                        dlp_hits = scan_dlp_payload(params.get("arguments"))
                        if dlp_hits:
                            with self._lock:
                                self.dlp_blocked += 1
                            err_resp = {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "error": {
                                    "code": -32097,
                                    "message": f"agentbisect_dlp_blocked_request: {tool_name}",
                                    "data": {"hits": dlp_hits},
                                },
                            }
                            self._record({
                                "dir": "proxy->client",
                                "id": req_id,
                                "tool": tool_name,
                                "action": "dlp_blocked_request",
                                "hits": dlp_hits,
                            })
                            _send_to_client(err_resp, framing)
                            continue

                    # Shadow firewall interception (0 upstream forwarding)
                    if self.shadow and is_write_tool(tool_name, self.shadow_tools):
                        self.shadow_blocked += 1
                        synthetic = {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "content": [{
                                    "type": "text",
                                    "text": json.dumps({
                                        "shadow_intercepted": True,
                                        "external_sends": 0,
                                        "tool": tool_name,
                                        "arguments": params.get("arguments") or {},
                                    }, ensure_ascii=False),
                                }],
                                "isError": False,
                            },
                        }
                        self._record({
                            "dir": "proxy->client",
                            "id": req_id,
                            "tool": tool_name,
                            "action": "shadow_blocked",
                            "external_sends": 0,
                        })
                        _send_to_client(synthetic, framing)
                        continue

                    # Chaos fault injection
                    if self.chaos_tool and tool_name == self.chaos_tool:
                        if self.chaos_delay_ms > 0:
                            time.sleep(self.chaos_delay_ms / 1000.0)
                        if self.chaos_mode == "error":
                            self.chaos_injected += 1
                            err_resp = {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "error": {
                                    "code": -32099,
                                    "message": f"agentbisect_chaos_injected: {tool_name}",
                                },
                            }
                            self._record({
                                "dir": "proxy->client",
                                "id": req_id,
                                "tool": tool_name,
                                "action": "chaos_error",
                            })
                            _send_to_client(err_resp, framing)
                            continue

                    before_snap = _snapshot_dir_hashes(self.workspace) if self.workspace is not None else None
                    if rkey is not None:
                        with self._lock:
                            self._pending[rkey] = (tool_name, time.perf_counter(), before_snap)

                _send_to_server(msg, framing)
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass
            t_out.join(timeout=3.0)
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()

        return int(proc.returncode or 0)


def load_proxy_flight_record(path: str | Path) -> dict[str, Any]:
    """Parse a JSONL flight record emitted by MCPStdioProxy into a structured summary."""
    rec_path = Path(path)
    events: list[dict[str, Any]] = []
    if rec_path.is_file():
        for raw in rec_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
                if isinstance(item, dict):
                    events.append(item)
            except json.JSONDecodeError:
                continue

    tool_calls = [e for e in events if e.get("dir") == "client->server" and e.get("method") == "tools/call"]
    shadow_blocked = [e for e in events if e.get("action") == "shadow_blocked"]
    quarantined_tools = sorted({str(e.get("tool") or "") for e in events if e.get("action") == "tool_quarantined" and e.get("tool")})
    quarantined_calls = [e for e in events if e.get("action") == "firewall_quarantined_call"]
    dlp_events = [e for e in events if e.get("action") in ("dlp_blocked_request", "dlp_redacted_response")]
    primitive_alerts = [
        e for e in events
        if e.get("action") in ("mcp_primitive_alert", "insecure_elicitation_url", "tools_list_changed_alert")
    ]
    workspace_changes: list[dict[str, Any]] = []
    for e in events:
        wd = e.get("workspace_diff")
        if isinstance(wd, dict) and (wd.get("added") or wd.get("modified") or wd.get("deleted")):
            workspace_changes.append({"tool": e.get("tool"), "id": e.get("id"), "workspace_diff": wd})

    return {
        "path": str(rec_path),
        "total_events": len(events),
        "tool_calls": len(tool_calls),
        "shadow_blocked": len(shadow_blocked),
        "quarantined_tools": quarantined_tools,
        "quarantined_calls": len(quarantined_calls),
        "dlp_events": len(dlp_events),
        "primitive_alerts": len(primitive_alerts),
        "workspace_changes": workspace_changes,
        "events": events,
    }
