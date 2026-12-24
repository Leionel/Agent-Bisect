"""Experimental pure-stdlib JSON-RPC 2.0 stdio transparent MCP proxy (exp/v08-eval).

Wraps any stdio MCP server (Python, Node, Go, Rust) without modifying server code:
  - Flight recording of tools/call requests & responses to JSONL
  - Shadow firewall (--shadow) blocking write/irreversible tools before upstream
  - Chaos fault injection (--chaos) for error, delay, or field-drop testing
"""
from __future__ import annotations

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


def is_write_tool(name: str, extra_patterns: list[str] | None = None) -> bool:
    if extra_patterns:
        for pat in extra_patterns:
            if name == pat or re.search(pat, name, re.IGNORECASE):
                return True
    return bool(_DEFAULT_WRITE_RE.search(name))


class MCPStdioProxy:
    """Line-delimited JSON-RPC 2.0 stdio proxy with recording, shadow, and chaos hooks."""

    def __init__(
        self,
        command: list[str],
        *,
        record_path: Path | None = None,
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
        self.shadow = shadow
        self.shadow_tools = list(shadow_tools or [])
        self.chaos_tool = chaos_tool
        self.chaos_mode = chaos_mode
        self.chaos_delay_ms = max(0, int(chaos_delay_ms))
        self.cwd = str(cwd) if cwd else None

        self._lock = threading.Lock()
        self._pending: dict[Any, tuple[str, float]] = {}
        self.events: list[dict[str, Any]] = []
        self.shadow_blocked: int = 0
        self.chaos_injected: int = 0

    def _record(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        if self.record_path is not None:
            self.record_path.parent.mkdir(parents=True, exist_ok=True)
            with self.record_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")

    @staticmethod
    def _write_msg(stream: BinaryIO, payload: dict[str, Any]) -> None:
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        stream.write(raw)
        stream.flush()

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
                for raw_line in proc.stdout:
                    text = raw_line.decode("utf-8", errors="replace").strip()
                    if not text:
                        continue
                    try:
                        msg = json.loads(text)
                    except json.JSONDecodeError:
                        with self._lock:
                            cout.write(raw_line)
                            cout.flush()
                        continue

                    req_id = msg.get("id")
                    tool_name = None
                    elapsed_ms = None
                    with self._lock:
                        if req_id in self._pending:
                            tool_name, t0 = self._pending.pop(req_id)
                            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

                    if tool_name and self.chaos_tool and tool_name == self.chaos_tool and self.chaos_mode == "drop_field":
                        if isinstance(msg.get("result"), dict):
                            msg["result"].pop("content", None)
                            self.chaos_injected += 1

                    if tool_name is not None:
                        self._record({
                            "dir": "server->client",
                            "id": req_id,
                            "tool": tool_name,
                            "elapsed_ms": elapsed_ms,
                            "is_error": "error" in msg,
                            "result_preview": str(msg.get("result") or msg.get("error"))[:240],
                        })

                    with self._lock:
                        self._write_msg(cout, msg)
            except OSError:
                pass

        t_out = threading.Thread(target=_server_to_client, daemon=True)
        t_out.start()

        try:
            for raw_line in cin:
                text = raw_line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except json.JSONDecodeError:
                    proc.stdin.write(raw_line)
                    proc.stdin.flush()
                    continue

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
                            self._write_msg(cout, synthetic)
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
                                self._write_msg(cout, err_resp)
                            continue

                    with self._lock:
                        self._pending[req_id] = (tool_name, time.perf_counter())

                self._write_msg(proc.stdin, msg)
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
                proc.wait(timeout=2.0)

        return int(proc.returncode or 0)
