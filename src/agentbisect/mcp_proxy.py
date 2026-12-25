"""Pure-stdlib JSON-RPC 2.0 stdio transparent MCP proxy & Inline Firewall.

Wraps any stdio MCP server (Python, Node, Go, Rust) without modifying server code:
  - Auto-detects both NDJSON (MCP stdio spec) and LSP Content-Length framing
  - Flight recording of tools/call requests, responses & optional workspace SHA-256 diffs
  - Shadow firewall (--shadow) blocking write/irreversible tools before upstream (0 external sends)
  - Inline MCP Firewall (--firewall / --pin-file / --quarantine / --dlp):
      * Real-time tools/list interception with SHA-256 Tool Definition Pinning (anti-Rug-Pull)
      * Quarantine removal of poisoned or mutated tools before entering LLM context
      * Bidirectional DLP blocking sensitive arguments upstream and redacting secret responses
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

_DEFAULT_WRITE_RE = re.compile(
    r"(?:^|[_\-.])(write|send|post|put|patch|delete|remove|drop|publish|deploy|exec|run|update|create|insert|refund)(?:$|[_\-.])",
    re.IGNORECASE,
)
_SKIP_DIRS = {".git", ".venv", "__pycache__", "node_modules", ".pytest_cache"}


def is_write_tool(name: str, extra_patterns: list[str] | None = None) -> bool:
    if extra_patterns:
        for pat in extra_patterns:
            if name == pat or re.search(pat, name, re.IGNORECASE):
                return True
    return bool(_DEFAULT_WRITE_RE.search(name))


def read_jsonrpc_frame(stream: BinaryIO) -> tuple[dict[str, Any] | None, str]:
    """Read one JSON-RPC message from a binary stream, supporting NDJSON & Content-Length."""
    while True:
        first = stream.readline()
        if not first:
            return None, "ndjson"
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
                hdr = stream.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stream.read(length)
            if not body:
                return None, "content-length"
            try:
                return json.loads(body.decode("utf-8", errors="replace")), "content-length"
            except json.JSONDecodeError:
                continue
        try:
            return json.loads(stripped.decode("utf-8", errors="replace")), "ndjson"
        except json.JSONDecodeError:
            # Skip non-JSON diagnostic noise cleanly
            continue


def write_jsonrpc_frame(stream: BinaryIO, payload: dict[str, Any], framing: str = "ndjson") -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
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
        dlp: bool = False,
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
        self._enable_dlp = bool(firewall or dlp)
        self._enable_pinning = bool(firewall or pin_file)
        self.cwd = str(cwd) if cwd else None

        self._lock = threading.Lock()
        self._pending: dict[Any, tuple[str, float, dict[str, str] | None]] = {}
        self._pending_list: set[Any] = set()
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

    def _save_pins(self) -> None:
        if self.pin_file is None:
            return
        self.pin_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.pin_file.with_suffix(self.pin_file.suffix + ".tmp")
        tmp.write_text(
            json.dumps(
                {"schema": "agentbisect.mcp_audit_baseline.v1", "tools": self._session_pins},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        tmp.replace(self.pin_file)

    def _record(self, event: dict[str, Any]) -> None:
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

        def _server_to_client() -> None:
            from .mcp_audit import (
                _canonical_tool_hash,
                inspect_single_tool_metadata,
                redact_dlp_payload,
            )

            try:
                while True:
                    msg, srv_framing = read_jsonrpc_frame(proc.stdout)
                    if msg is None:
                        break
                    req_id = msg.get("id")
                    tool_name = None
                    elapsed_ms = None
                    before_hashes = None
                    is_tools_list = False
                    with self._lock:
                        if req_id in self._pending_list:
                            self._pending_list.discard(req_id)
                            is_tools_list = True
                        elif req_id in self._pending:
                            tool_name, t0, before_hashes = self._pending.pop(req_id)
                            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                        out_framing = self._framing or srv_framing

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
                            if old_pin is not None:
                                old_hash = old_pin.get("sha256_16")
                                old_write = bool(old_pin.get("write_risk"))
                                if old_hash != digest:
                                    self.rug_pull_detected += 1
                                    reasons.append(
                                        "rug_pull_permission_escalation"
                                        if (not old_write and write_risk)
                                        else "rug_pull_definition_mutated"
                                    )
                            if reasons:
                                with self._lock:
                                    self._quarantined_tools[tname] = sorted(set(reasons))
                                    self.quarantine_blocked += 1
                                self._record({
                                    "dir": "proxy->client",
                                    "id": req_id,
                                    "tool": tname,
                                    "action": "tool_quarantined",
                                    "reasons": sorted(set(reasons)),
                                    "sha256_16": digest,
                                })
                                if self._enable_quarantine:
                                    continue
                            else:
                                if old_pin is None:
                                    with self._lock:
                                        self._session_pins[tname] = {
                                            "sha256_16": digest,
                                            "write_risk": write_risk,
                                            "param_count": len(
                                                (
                                                    (tool.get("inputSchema") or tool.get("input_schema") or {}).get("properties")
                                                    or {}
                                                )
                                            ),
                                        }
                                    pins_updated = True
                                else:
                                    with self._lock:
                                        self._quarantined_tools.pop(tname, None)
                            kept_tools.append(tool)
                        if pins_updated:
                            self._save_pins()
                        if self._enable_quarantine:
                            msg["result"]["tools"] = kept_tools

                    if tool_name is not None and self._enable_dlp and "result" in msg:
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
                    with self._lock:
                        write_jsonrpc_frame(cout, msg, out_framing)
            except OSError:
                pass

        t_out = threading.Thread(target=_server_to_client, daemon=True)
        t_out.start()

        try:
            while True:
                msg, framing = read_jsonrpc_frame(cin)
                if msg is None:
                    break
                with self._lock:
                    self._framing = framing

                method = msg.get("method")
                req_id = msg.get("id")
                params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                if method == "tools/list" and req_id is not None:
                    with self._lock:
                        self._pending_list.add(req_id)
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
                        with self._lock:
                            write_jsonrpc_frame(cout, err_resp, framing)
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
                            with self._lock:
                                write_jsonrpc_frame(cout, err_resp, framing)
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
                        with self._lock:
                            write_jsonrpc_frame(cout, synthetic, framing)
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
                            with self._lock:
                                write_jsonrpc_frame(cout, err_resp, framing)
                            continue

                    before_snap = _snapshot_dir_hashes(self.workspace) if self.workspace is not None else None
                    with self._lock:
                        self._pending[req_id] = (tool_name, time.perf_counter(), before_snap)

                write_jsonrpc_frame(proc.stdin, msg, framing)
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
        "workspace_changes": workspace_changes,
        "events": events,
    }
