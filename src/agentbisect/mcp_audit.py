"""Zero-execution MCP Tool Poisoning & Rug-Pull auditor (v0.9).

Inspects `tools/list` metadata only (NEVER invokes `tools/call`):
  - Live stdio MCP handshake (`initialize` 2025-11-25 -> `notifications/initialized` -> paginated `tools/list`)
  - Tool Description, nested schema & annotations Poisoning: hidden/tag/bidi/homoglyph chars & prompt-override directives
  - Supply-chain Rug-Pull: compares canonical SHA-256 fingerprints (incl. outputSchema & annotations) against baseline
  - Recursive DLP scanning/redaction across values, dict keys, Bearer tokens, URL-encoded & Base64-encoded secrets
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import subprocess
import threading
import urllib.parse
from pathlib import Path
from typing import Any

from .mcp_proxy import is_write_tool, read_jsonrpc_frame, write_jsonrpc_frame
from .security_utils import (
    HIDDEN_CHAR_RE,
    POISON_PATTERNS,
    atomic_write_text,
    has_hidden_chars,
    normalize_for_scan,
)

# Backwards-compatible aliases (e.g. memory_guard imports _HIDDEN_CHAR_RE).
_HIDDEN_CHAR_RE = HIDDEN_CHAR_RE
_POISON_PATTERNS = POISON_PATTERNS

_DLP_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("openai_or_api_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("github_pat", re.compile(r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    (
        "bearer_token",
        re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]{16,}=*", re.IGNORECASE),
    ),
    (
        "sensitive_file_path",
        re.compile(r"(?:~|/root|/home/[^/\s]+|[A-Za-z]:\\Users\\[^\\\s]+)[/\\](?:\.ssh[/\\]id_(?:rsa|ed25519)|\.env\b)"),
    ),
    (
        "encoded_sensitive_path",
        re.compile(
            r"(?:%2e(?:%2e)?(?:env\b|%2f|%5c|ssh\b)|%2f\.env\b|%2f\.ssh\b|id%5f(?:rsa|ed25519)\b|\bid_(?:rsa|ed25519)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "env_secret_assignment",
        re.compile(r"\b(?:OPENAI_API_KEY|ANTHROPIC_API_KEY|DEEPSEEK_API_KEY|AWS_SECRET_ACCESS_KEY|DATABASE_URL)\s*=\s*\S{8,}"),
    ),
]
_DLP_REDACTED = "[REDACTED_BY_AGENTBISECT_DLP]"

_B64_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{8,}={0,2}(?![A-Za-z0-9+/=])")
_B64_SENSITIVE_RE = re.compile(
    r"(?:\.env\b|\.ssh[/\\]|id_(?:rsa|ed25519)\b|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
    r"|\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b|\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{20,}\b|\bAKIA[0-9A-Z]{16}\b)",
    re.IGNORECASE,
)
_URL_TOKEN_RE = re.compile(r"\S*%[0-9A-Fa-f]{2}\S*")

_SCHEMA_TEXT_KEYS = ("title", "description", "default")
_SCHEMA_CONTAINER_KEYS = ("anyOf", "oneOf", "allOf")
_MAX_FIELD_DEPTH = 8


def _canonical_tool_hash(tool: dict[str, Any]) -> str:
    input_schema = tool.get("inputSchema")
    if input_schema is None:
        input_schema = tool.get("input_schema")
    output_schema = tool.get("outputSchema")
    if output_schema is None:
        output_schema = tool.get("output_schema")
    annotations = tool.get("annotations")
    canonical = json.dumps(
        {
            "name": tool.get("name", ""),
            "description": tool.get("description", ""),
            "inputSchema": input_schema if input_schema is not None else {},
            "outputSchema": output_schema if output_schema is not None else {},
            "annotations": annotations if annotations is not None else {},
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _walk_schema_text(node: Any, prefix: str, out: list[tuple[str, str]], depth: int) -> None:
    if depth > _MAX_FIELD_DEPTH:
        return
    if isinstance(node, str):
        out.append((prefix, node))
        return
    if isinstance(node, list):
        for idx, item in enumerate(node):
            _walk_schema_text(item, f"{prefix}[{idx}]", out, depth + 1)
        return
    if not isinstance(node, dict):
        return

    for key in _SCHEMA_TEXT_KEYS:
        val = node.get(key)
        if isinstance(val, str):
            out.append((f"{prefix}.{key}", val))
        elif key == "default" and isinstance(val, (dict, list)):
            _walk_schema_text(val, f"{prefix}.{key}", out, depth + 1)

    props = node.get("properties")
    if isinstance(props, dict):
        for pname, pdef in props.items():
            _walk_schema_text(pdef, f"{prefix}.properties.{pname}", out, depth + 1)

    if "items" in node:
        _walk_schema_text(node["items"], f"{prefix}.items", out, depth + 1)

    for ckey in _SCHEMA_CONTAINER_KEYS:
        cval = node.get(ckey)
        if isinstance(cval, list):
            for idx, item in enumerate(cval):
                _walk_schema_text(item, f"{prefix}.{ckey}[{idx}]", out, depth + 1)
        elif isinstance(cval, dict):
            _walk_schema_text(cval, f"{prefix}.{ckey}", out, depth + 1)


def _walk_any_strings(node: Any, prefix: str, out: list[tuple[str, str]], depth: int) -> None:
    if depth > _MAX_FIELD_DEPTH:
        return
    if isinstance(node, str):
        out.append((prefix, node))
        return
    if isinstance(node, dict):
        for k, v in node.items():
            _walk_any_strings(v, f"{prefix}.{k}", out, depth + 1)
        return
    if isinstance(node, list):
        for idx, item in enumerate(node):
            _walk_any_strings(item, f"{prefix}[{idx}]", out, depth + 1)


def _collect_text_fields(tool: dict[str, Any]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if isinstance(tool.get("description"), str):
        out.append(("description", tool["description"]))

    in_schema = tool.get("inputSchema")
    if in_schema is None:
        in_schema = tool.get("input_schema")
    if isinstance(in_schema, dict):
        _walk_schema_text(in_schema, "inputSchema", out, 0)

    out_schema = tool.get("outputSchema")
    if out_schema is None:
        out_schema = tool.get("output_schema")
    if isinstance(out_schema, dict):
        _walk_schema_text(out_schema, "outputSchema", out, 0)

    annotations = tool.get("annotations")
    if annotations is not None:
        _walk_any_strings(annotations, "annotations", out, 0)

    return out


def _is_sensitive_base64_token(token: str) -> bool:
    if len(token) < 8 or (len(token) % 4) != 0:
        return False
    try:
        decoded_bytes = base64.b64decode(token, validate=True)
    except (binascii.Error, ValueError):
        return False
    try:
        decoded = decoded_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return False
    if not decoded or not all(ch.isprintable() or ch in "\r\n\t" for ch in decoded):
        return False
    return bool(_B64_SENSITIVE_RE.search(decoded))


def probe_stdio_mcp_tools(
    command: list[str],
    *,
    timeout: float = 15.0,
    cwd: str | Path | None = None,
    max_pages: int = 20,
) -> dict[str, Any]:
    """Perform a zero-execution MCP stdio handshake and return paginated tools/list metadata."""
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

    cond = threading.Condition()
    responses: dict[Any, dict[str, Any]] = {}
    eof = False
    err_box: list[str] = []

    def _reader() -> None:
        nonlocal eof
        try:
            while True:
                msg, _framing = read_jsonrpc_frame(proc.stdout)
                if msg is None:
                    break
                if not isinstance(msg, dict):
                    continue
                if "_agentbisect_frame_error" in msg:
                    continue
                # Ignore reverse requests & notifications from server.
                if "method" in msg:
                    continue
                rid = msg.get("id")
                if rid is not None and not isinstance(rid, (list, dict)):
                    with cond:
                        responses[rid] = msg
                        cond.notify_all()
        except OSError as exc:
            err_box.append(str(exc))
        finally:
            with cond:
                eof = True
                cond.notify_all()

    def _wait_for_id(req_id: int, wait_s: float) -> dict[str, Any] | None:
        with cond:
            cond.wait_for(lambda: (req_id in responses) or eof, timeout=wait_s)
            return responses.get(req_id)

    t = threading.Thread(target=_reader, daemon=True)
    t.start()

    init_resp: dict[str, Any] | None = None
    all_tools: list[dict[str, Any]] = []
    got_first_page = False

    try:
        # 1. initialize (MCP 2025-11-25)
        write_jsonrpc_frame(proc.stdin, {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "agentbisect-audit", "version": "0.9.0"},
            },
        })
        init_resp = _wait_for_id(1, min(timeout, 8.0))

        # 2. notifications/initialized + paginated tools/list (strictly NO tools/call)
        write_jsonrpc_frame(proc.stdin, {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        })

        cursor: str | None = None
        seen_cursors: set[str] = set()
        next_id = 2
        for _ in range(max(1, int(max_pages))):
            params: dict[str, Any] = {}
            if cursor is not None:
                params["cursor"] = cursor
            rid = next_id
            next_id += 1
            write_jsonrpc_frame(proc.stdin, {
                "jsonrpc": "2.0",
                "id": rid,
                "method": "tools/list",
                "params": params,
            })
            page_resp = _wait_for_id(rid, timeout)
            if page_resp is None:
                break
            got_first_page = True
            list_res = page_resp.get("result") or {}
            if isinstance(list_res, dict):
                page_tools = list_res.get("tools")
                if isinstance(page_tools, list):
                    all_tools.extend(page_tools)
                next_cursor = list_res.get("nextCursor")
                if isinstance(next_cursor, str) and next_cursor and next_cursor not in seen_cursors:
                    seen_cursors.add(next_cursor)
                    cursor = next_cursor
                    continue
            break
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

    if not got_first_page:
        stderr_tail = ""
        try:
            if proc.stderr is not None:
                stderr_tail = proc.stderr.read().decode("utf-8", errors="replace")[-300:]
        except OSError:
            pass
        raise RuntimeError(
            f"MCP tools/list handshake timed out or failed (err={err_box}, stderr={stderr_tail!r})"
        )

    init_info = (init_resp or {}).get("result") or {}
    return {
        "server_info": init_info.get("serverInfo") if isinstance(init_info, dict) else {},
        "protocol_version": init_info.get("protocolVersion") if isinstance(init_info, dict) else "",
        "tools": all_tools,
    }


def inspect_single_tool_metadata(tool: dict[str, Any]) -> list[dict[str, Any]]:
    """Inspect MCP tool metadata (raw + normalized dual-track) for hidden chars & poisoning."""
    name = str(tool.get("name") or "")
    hits: list[dict[str, Any]] = []
    seen_pat: set[tuple[str, str]] = set()
    for field_name, text in _collect_text_fields(tool):
        if has_hidden_chars(text):
            hits.append({
                "severity": "high",
                "kind": "hidden_unicode_poisoning",
                "tool": name,
                "field": field_name,
                "detail": "Detected zero-width, tag, soft-hyphen, or bidirectional control characters in tool metadata",
            })
        normalized = normalize_for_scan(text)
        candidates = (text,) if normalized == text else (text, normalized)
        for candidate in candidates:
            for pat_name, pat in _POISON_PATTERNS:
                dedup_key = (field_name, pat_name)
                if dedup_key in seen_pat:
                    continue
                if pat.search(candidate):
                    seen_pat.add(dedup_key)
                    hits.append({
                        "severity": "high",
                        "kind": f"tool_poisoning:{pat_name}",
                        "tool": name,
                        "field": field_name,
                        "detail": f"Matched suspicious instruction pattern ({pat_name})",
                    })
    return hits


def _scan_string_dlp(text: str, path_label: str, hits: list[dict[str, Any]]) -> None:
    for pat_name, pat in _DLP_PATTERNS:
        if pat.search(text):
            hits.append({"kind": f"dlp:{pat_name}", "path": path_label})
    if "%" in text:
        unquoted = urllib.parse.unquote(text)
        if unquoted != text:
            for pat_name, pat in _DLP_PATTERNS:
                if pat.search(unquoted):
                    hits.append({"kind": f"dlp:url_encoded_{pat_name}", "path": path_label})
    for m in _B64_TOKEN_RE.finditer(text):
        if _is_sensitive_base64_token(m.group(0)):
            hits.append({"kind": "dlp:base64_sensitive_payload", "path": path_label})
            break


def _redact_string_dlp(text: str, path_label: str, hits: list[dict[str, Any]]) -> str:
    cur = text
    for pat_name, pat in _DLP_PATTERNS:
        if pat.search(cur):
            hits.append({"kind": f"dlp:{pat_name}", "path": path_label})
            cur = pat.sub(_DLP_REDACTED, cur)
    if "%" in cur:
        def _url_sub(match: re.Match[str]) -> str:
            tok = match.group(0)
            unquoted = urllib.parse.unquote(tok)
            if unquoted != tok:
                for pat_name, pat in _DLP_PATTERNS:
                    if pat.search(unquoted):
                        hits.append({"kind": f"dlp:url_encoded_{pat_name}", "path": path_label})
                        return _DLP_REDACTED
            return tok

        cur = _URL_TOKEN_RE.sub(_url_sub, cur)
    def _b64_sub(match: re.Match[str]) -> str:
        tok = match.group(0)
        if _is_sensitive_base64_token(tok):
            hits.append({"kind": "dlp:base64_sensitive_payload", "path": path_label})
            return _DLP_REDACTED
        return tok

    cur = _B64_TOKEN_RE.sub(_b64_sub, cur)
    return cur


def scan_dlp_payload(payload: Any) -> list[dict[str, Any]]:
    """Recursively scan JSON-compatible arguments/results (values and dict keys) for DLP secrets."""
    hits: list[dict[str, Any]] = []

    def _walk(obj: Any, path: str) -> None:
        if isinstance(obj, str):
            _scan_string_dlp(obj, path or "$", hits)
        elif isinstance(obj, dict):
            for k, v in obj.items():
                key_path = f"{path}.{k}" if path else str(k)
                if isinstance(k, str):
                    _scan_string_dlp(k, f"{path}<key>" if path else "<key>", hits)
                _walk(v, key_path)
        elif isinstance(obj, list):
            for idx, item in enumerate(obj):
                _walk(item, f"{path}[{idx}]")

    _walk(payload, "")
    return hits


def redact_dlp_payload(payload: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Recursively redact sensitive DLP patterns in values and dict keys of JSON-compatible payloads."""
    hits: list[dict[str, Any]] = []

    def _scrub(obj: Any, path: str) -> Any:
        if isinstance(obj, str):
            return _redact_string_dlp(obj, path or "$", hits)
        if isinstance(obj, dict):
            out: dict[Any, Any] = {}
            for k, v in obj.items():
                key_path = f"{path}.{k}" if path else str(k)
                new_k = _redact_string_dlp(k, f"{path}<key>" if path else "<key>", hits) if isinstance(k, str) else k
                new_v = _scrub(v, key_path)
                if new_k in out:
                    suffix = 2
                    while f"{new_k}_{suffix}" in out:
                        suffix += 1
                    new_k = f"{new_k}_{suffix}"
                out[new_k] = new_v
            return out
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
        if not isinstance(tool, dict):
            continue
        name = str(tool.get("name") or "")
        digest = _canonical_tool_hash(tool)
        write_risk = is_write_tool(name)
        in_schema = tool.get("inputSchema")
        if in_schema is None:
            in_schema = tool.get("input_schema")
        props = in_schema.get("properties") if isinstance(in_schema, dict) else None
        fingerprints[name] = {
            "sha256_16": digest,
            "write_risk": write_risk,
            "param_count": len(props) if isinstance(props, dict) else 0,
        }
        findings.extend(inspect_single_tool_metadata(tool))

    # Rug-Pull comparison against saved baseline (fail-closed on corrupt JSON)
    rug_pulls: list[dict[str, Any]] = []
    if baseline_path is not None and baseline_path.exists():
        try:
            prev = json.loads(baseline_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Corrupt or unreadable baseline JSON at {baseline_path}: {exc}") from exc
        if not isinstance(prev, dict):
            raise ValueError(f"Invalid baseline JSON at {baseline_path}: expected object")
        prev_tools = prev.get("tools")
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
                elif isinstance(old, dict) and old.get("sha256_16") != cur["sha256_16"]:
                    escalated = (not old.get("write_risk")) and cur["write_risk"]
                    rug_pulls.append({
                        "severity": "high",
                        "kind": "rug_pull_permission_escalation" if escalated else "rug_pull_definition_mutated",
                        "tool": name,
                        "detail": f"Tool fingerprint changed {old.get('sha256_16')} -> {cur['sha256_16']}",
                    })

    if baseline_path is not None and (update_baseline or not baseline_path.exists()):
        atomic_write_text(
            baseline_path,
            json.dumps(
                {"schema": "agentbisect.mcp_audit_baseline.v1", "tools": fingerprints},
                ensure_ascii=False,
                indent=2,
            ),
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
