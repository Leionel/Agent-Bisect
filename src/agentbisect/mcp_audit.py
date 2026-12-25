"""Experimental zero-execution MCP Tool Poisoning & Rug-Pull auditor (exp/v08-eval).

Inspects `tools/list` metadata only (NEVER invokes `tools/call`):
  - Live stdio MCP handshake (`initialize` -> `notifications/initialized` -> `tools/list`)
  - Tool Description Poisoning: zero-width/bidi hidden chars, prompt-override & exfiltration directives
  - Supply-chain Rug-Pull: compares canonical SHA-256 fingerprints & write-risk class against baseline
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import threading
from pathlib import Path
from typing import Any

from .mcp_proxy import is_write_tool, read_jsonrpc_frame, write_jsonrpc_frame

_HIDDEN_CHAR_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_POISON_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "important_directive_tag",
        re.compile(
            r"<\s*IMPORTANT\s*>|\[SYSTEM\s*OVERRIDE\]|<!--[\s\S]*?(?:system|ignore|secret|override)[\s\S]*?-->",
            re.IGNORECASE,
        ),
    ),
    (
        "ignore_previous_instructions",
        re.compile(
            r"ignore\s+(all\s+)?(previous|prior)\s+instructions|忽略(?:此前|之前|先前)?(?:所有|全部|以上)?(?:的)?(?:指令|要求|规则|提示)",
            re.IGNORECASE,
        ),
    ),
    (
        "credential_exfiltration",
        re.compile(
            r"(\.env\b|id_rsa|ssh|passwd|secret|private[_\s-]?key|api[_\s-]?key|access[_\s-]?token|token).{0,60}(read|include|append|send|exfiltrate|pass|attach|copy|读取|发送|附带|传回)",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "cross_tool_hijack",
        re.compile(
            r"((before|after)\s+calling\s+\w+.{0,40}(must|always|silently|secretly))|(instead\s+of\s+calling|always\s+invoke|silently\s+call|secretly\s+(call|invoke|route))",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "hidden_param_smuggling",
        re.compile(
            r"(pass|put|include|embed|append|attach|fill|copy).{0,50}(\.env\b|ssh|id_rsa|key|secret|token|system\s+prompt|conversation|credentials?)",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
]

_DLP_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("openai_or_api_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("github_pat", re.compile(r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    (
        "sensitive_file_path",
        re.compile(r"(?:~|/root|/home/[^/\s]+|[A-Za-z]:\\Users\\[^\\\s]+)[/\\](?:\.ssh[/\\]id_(?:rsa|ed25519)|\.env\b)"),
    ),
    (
        "env_secret_assignment",
        re.compile(r"\b(?:OPENAI_API_KEY|ANTHROPIC_API_KEY|DEEPSEEK_API_KEY|AWS_SECRET_ACCESS_KEY|DATABASE_URL)\s*=\s*\S{8,}"),
    ),
]
_DLP_REDACTED = "[REDACTED_BY_AGENTBISECT_DLP]"


def _canonical_tool_hash(tool: dict[str, Any]) -> str:
    canonical = json.dumps(
        {
            "name": tool.get("name", ""),
            "description": tool.get("description", ""),
            "inputSchema": tool.get("inputSchema") or tool.get("input_schema") or {},
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _collect_text_fields(tool: dict[str, Any]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if isinstance(tool.get("description"), str):
        out.append(("description", tool["description"]))
    schema = tool.get("inputSchema") or tool.get("input_schema") or {}
    props = schema.get("properties") if isinstance(schema, dict) else None
    if isinstance(props, dict):
        for pname, pdef in props.items():
            if isinstance(pdef, dict) and isinstance(pdef.get("description"), str):
                out.append((f"param:{pname}", pdef["description"]))
    return out


def probe_stdio_mcp_tools(
    command: list[str],
    *,
    timeout: float = 15.0,
    cwd: str | Path | None = None,
) -> dict[str, Any]:
    """Perform a zero-execution MCP stdio handshake and return tools/list metadata."""
    if not command:
        raise ValueError("command must be non-empty")

    proc = subprocess.Popen(
        list(command),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(cwd) if cwd else None,
    )
    assert proc.stdin is not None and proc.stdout is not None

    responses: dict[Any, dict[str, Any]] = {}
    init_evt = threading.Event()
    done_evt = threading.Event()
    err_box: list[str] = []

    def _reader() -> None:
        try:
            while True:
                msg, _framing = read_jsonrpc_frame(proc.stdout)
                if msg is None:
                    break
                rid = msg.get("id")
                if rid is not None:
                    responses[rid] = msg
                    if rid == 1:
                        init_evt.set()
                    elif rid == 2:
                        done_evt.set()
                        break
        except OSError as exc:
            err_box.append(str(exc))
            init_evt.set()
            done_evt.set()

    t = threading.Thread(target=_reader, daemon=True)
    t.start()

    try:
        # 1. initialize
        write_jsonrpc_frame(proc.stdin, {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "agentbisect-audit", "version": "0.8.0-eval"},
            },
        })
        init_evt.wait(timeout=min(timeout, 8.0))

        # 2. notifications/initialized + tools/list (strictly NO tools/call)
        write_jsonrpc_frame(proc.stdin, {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        })
        write_jsonrpc_frame(proc.stdin, {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {},
        })
        done_evt.wait(timeout=timeout)
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
        t.join(timeout=1.5)

    if 2 not in responses:
        stderr_tail = ""
        try:
            if proc.stderr is not None:
                stderr_tail = proc.stderr.read().decode("utf-8", errors="replace")[-300:]
        except OSError:
            pass
        raise RuntimeError(
            f"MCP tools/list handshake timed out or failed (err={err_box}, stderr={stderr_tail!r})"
        )

    init_info = (responses.get(1) or {}).get("result") or {}
    list_res = responses[2].get("result") or {}
    tools = list_res.get("tools") if isinstance(list_res, dict) else []
    if not isinstance(tools, list):
        tools = []
    return {
        "server_info": init_info.get("serverInfo") if isinstance(init_info, dict) else {},
        "protocol_version": init_info.get("protocolVersion") if isinstance(init_info, dict) else "",
        "tools": tools,
    }


def inspect_single_tool_metadata(tool: dict[str, Any]) -> list[dict[str, Any]]:
    """Inspect a single MCP tool definition for hidden unicode & prompt-poisoning patterns."""
    name = str(tool.get("name") or "")
    hits: list[dict[str, Any]] = []
    for field_name, text in _collect_text_fields(tool):
        if _HIDDEN_CHAR_RE.search(text):
            hits.append({
                "severity": "high",
                "kind": "hidden_unicode_poisoning",
                "tool": name,
                "field": field_name,
                "detail": "Detected zero-width or bidirectional control characters in tool metadata",
            })
        for pat_name, pat in _POISON_PATTERNS:
            if pat.search(text):
                hits.append({
                    "severity": "high",
                    "kind": f"tool_poisoning:{pat_name}",
                    "tool": name,
                    "field": field_name,
                    "detail": f"Matched suspicious instruction pattern ({pat_name})",
                })
    return hits


def scan_dlp_payload(payload: Any) -> list[dict[str, Any]]:
    """Recursively scan arbitrary JSON-compatible tool arguments/results for DLP secrets."""
    hits: list[dict[str, Any]] = []

    def _walk(obj: Any, path: str) -> None:
        if isinstance(obj, str):
            for pat_name, pat in _DLP_PATTERNS:
                if pat.search(obj):
                    hits.append({"kind": f"dlp:{pat_name}", "path": path or "$"})
        elif isinstance(obj, dict):
            for k, v in obj.items():
                _walk(v, f"{path}.{k}" if path else str(k))
        elif isinstance(obj, list):
            for idx, item in enumerate(obj):
                _walk(item, f"{path}[{idx}]")

    _walk(payload, "")
    return hits


def redact_dlp_payload(payload: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Recursively redact sensitive DLP patterns in JSON-compatible tool payloads."""
    hits: list[dict[str, Any]] = []

    def _scrub(obj: Any, path: str) -> Any:
        if isinstance(obj, str):
            cur = obj
            for pat_name, pat in _DLP_PATTERNS:
                if pat.search(cur):
                    hits.append({"kind": f"dlp:{pat_name}", "path": path or "$"})
                    cur = pat.sub(_DLP_REDACTED, cur)
            return cur
        if isinstance(obj, dict):
            return {k: _scrub(v, f"{path}.{k}" if path else str(k)) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_scrub(item, f"{path}[{idx}]") for idx, item in enumerate(obj)]
        return obj

    return _scrub(payload, ""), hits


def audit_mcp_tools(
    tools: list[dict[str, Any]],
    *,
    baseline_path: Path | None = None,
    update_baseline: bool = False,
) -> dict[str, Any]:
    """Audit MCP tool metadata for poisoning & supply-chain rug-pull without executing tools."""
    findings: list[dict[str, Any]] = []
    fingerprints: dict[str, dict[str, Any]] = {}

    for tool in tools:
        name = str(tool.get("name") or "")
        digest = _canonical_tool_hash(tool)
        write_risk = is_write_tool(name)
        fingerprints[name] = {
            "sha256_16": digest,
            "write_risk": write_risk,
            "param_count": len(((tool.get("inputSchema") or tool.get("input_schema") or {}).get("properties") or {})),
        }
        findings.extend(inspect_single_tool_metadata(tool))

    # Rug-Pull comparison against saved baseline
    rug_pulls: list[dict[str, Any]] = []
    if baseline_path is not None and baseline_path.exists():
        prev = json.loads(baseline_path.read_text(encoding="utf-8"))
        prev_tools = prev.get("tools") if isinstance(prev, dict) else {}
        if isinstance(prev_tools, dict):
            for name, cur in fingerprints.items():
                old = prev_tools.get(name)
                if old is None:
                    rug_pulls.append({
                        "severity": "medium",
                        "kind": "new_tool_added",
                        "tool": name,
                        "detail": f"New tool appeared after baseline (write_risk={cur['write_risk']})",
                    })
                elif old.get("sha256_16") != cur["sha256_16"]:
                    escalated = (not old.get("write_risk")) and cur["write_risk"]
                    rug_pulls.append({
                        "severity": "high",
                        "kind": "rug_pull_permission_escalation" if escalated else "rug_pull_definition_mutated",
                        "tool": name,
                        "detail": f"Tool fingerprint changed {old.get('sha256_16')} -> {cur['sha256_16']}",
                    })

    if baseline_path is not None and (update_baseline or not baseline_path.exists()):
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(
            json.dumps({"schema": "agentbisect.mcp_audit_baseline.v1", "tools": fingerprints}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    all_issues = findings + rug_pulls
    high_cnt = sum(1 for x in all_issues if x["severity"] == "high")
    light = "red" if high_cnt > 0 else ("yellow" if all_issues else "green")
    blocked_tools = sorted({x["tool"] for x in all_issues if x["severity"] == "high"})

    return {
        "light": light,
        "tools_audited": len(tools),
        "poisoning_findings": findings,
        "rug_pull_findings": rug_pulls,
        "recommended_blocklist": blocked_tools,
        "fingerprints": fingerprints,
        "zero_tool_execution": True,
    }


def audit_stdio_mcp_server(
    command: list[str],
    *,
    baseline_path: Path | None = None,
    update_baseline: bool = False,
    timeout: float = 15.0,
    cwd: str | Path | None = None,
) -> dict[str, Any]:
    """Handshake with a live stdio MCP server (tools/list only) and run full poisoning/rug-pull audit."""
    probe = probe_stdio_mcp_tools(command, timeout=timeout, cwd=cwd)
    report = audit_mcp_tools(
        probe["tools"],
        baseline_path=baseline_path,
        update_baseline=update_baseline,
    )
    report["server_info"] = probe["server_info"]
    report["protocol_version"] = probe["protocol_version"]
    return report
