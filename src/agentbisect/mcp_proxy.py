"""Experimental pure-stdlib JSON-RPC 2.0 stdio transparent MCP proxy (exp/v08-eval).

Wraps any stdio MCP server (Python, Node, Go, Rust) without modifying server code:
  - Auto-detects both NDJSON (MCP stdio spec) and LSP Content-Length framing
  - Flight recording of tools/call requests, responses & optional workspace SHA-256 diffs
  - Shadow firewall (--shadow) blocking write/irreversible tools before upstream (0 external sends)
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
    """Dual-framing JSON-RPC 2.0 stdio proxy with recording, workspace diff, shadow & chaos."""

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
        self.cwd = str(cwd) if cwd else None

        self._lock = threading.Lock()
        self._pending: dict[Any, tuple[str, float, dict[str, str] | None]] = {}
        self._framing: str = "ndjson"
        self.events: list[dict[str, Any]] = []
        self.shadow_blocked: int = 0
        self.chaos_injected: int = 0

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
            try:
                while True:
                    msg, srv_framing = read_jsonrpc_frame(proc.stdout)
                    if msg is None:
                        break
                    req_id = msg.get("id")
                    tool_name = None
                    elapsed_ms = None
                    before_hashes = None
                    with self._lock:
                        if req_id in self._pending:
                            tool_name, t0, before_hashes = self._pending.pop(req_id)
                            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                        out_framing = self._framing or srv_framing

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
