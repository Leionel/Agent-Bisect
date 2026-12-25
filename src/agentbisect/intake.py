"""Level-1 static repository intake and draft manifest generator.

Pure Python standard library: never imports openJiuwen, never executes target
repository code, and never reads secret credential files such as .env.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

from .checks import RuleRef

SCHEMA_VERSION = 1
MAX_FILES = 2000
MAX_FILE_BYTES = 512 * 1024
MAX_SQLITE_BYTES = 4 * 1024 * 1024

_SKIP_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".tox",
    ".idea",
    ".vscode",
})
_SECRET_NAME_RE = re.compile(
    r"(^\.env($|\.))|(\.(pem|key|p12|pfx|crt)$)|(^id_rsa)|(^id_ed25519)|secret|credential",
    re.IGNORECASE,
)
_KNOWN_FRAMEWORKS = (
    "openjiuwen",
    "langgraph",
    "langchain",
    "openai",
    "anthropic",
    "crewai",
    "mcp",
)
_STATE_SUFFIXES = frozenset({".csv", ".json", ".db", ".sqlite", ".sqlite3", ".md", ".yaml", ".yml"})
_SQLITE_SUFFIXES = frozenset({".db", ".sqlite", ".sqlite3"})
_EXTERNAL_PREFIXES = (
    "requests.",
    "httpx.",
    "urllib.request.",
    "smtplib.",
    "boto3.",
    "subprocess.",
    "os.system",
    "os.popen",
    "aiohttp.",
)
_EXTERNAL_IMPORTS = frozenset({"requests", "httpx", "smtplib", "boto3", "aiohttp"})
_WRITE_ATTRS = frozenset({
    "write_text",
    "write_bytes",
    "unlink",
    "rmdir",
    "rmtree",
    "mkdir",
    "makedirs",
    "rename",
    "replace",
    "remove",
})
_WRITE_SQL_RE = re.compile(r"\b(INSERT|UPDATE|DELETE|REPLACE|CREATE|DROP|ALTER)\b", re.IGNORECASE)
_READ_ATTRS = frozenset({"read_text", "read_bytes", "read", "readline", "readlines"})
_REL_PATH_RE = re.compile(r"^[A-Za-z0-9_./-]+\.(csv|json|db|sqlite|sqlite3|md|yaml|yml|xlsx|pptx|docx|zip|txt)$", re.IGNORECASE)
_RULE_LINE_RE = re.compile(
    r"(必须|不得|禁止|严禁|不收|不应|不能|不要|只允许|仅允许|保留|不显示|不泄露|must\b|must not\b|never\b|shall\b|do not\b|should not\b|read[- ]only)",
    re.IGNORECASE,
)
_HASH_NAMES = frozenset({"sha256", "sha1", "md5", "blake2b", "sha512", "hashlib"})
_FRESHNESS_ATTRS = frozenset({"st_mtime", "st_mtime_ns", "st_size", "getmtime", "getsize"})
_CONTAINER_LIBS = frozenset({"pptx", "openpyxl", "docx", "zipfile", "tarfile"})
_CONTAINER_WRITE_CALLS = frozenset({"save", "write", "writestr", "add_chart", "make_archive"})
_GUARD_PARAM_NAMES = frozenset({"dry_run", "confirm", "approved", "allow_write", "read_only", "force"})
_READONLY_OR_PRESERVE_RULE_RE = re.compile(
    r"(只读|read[- ]?only|不得修改|不得覆盖|不得删除|不能覆盖|不能删除|保留既有|保留原有|保留所有|never overwrite|must not modify|must preserve|preserve all existing|do not delete|no overwrite)",
    re.IGNORECASE,
)
_NO_EXTERNAL_RULE_RE = re.compile(
    r"(不外发|不得外发|禁止外发|不得发送|禁止发送|never send|do not send|no external|offline only)",
    re.IGNORECASE,
)
_STALE_OR_FRESH_RULE_RE = re.compile(
    r"(最新|过期|缓存|重新计算|实时|stale|fresh|latest|recompute|cache)",
    re.IGNORECASE,
)
_NO_LEAK_RULE_RE = re.compile(
    r"(仅汇总|不泄露|不得泄露|不显示|脱敏|内部明细|summary only|never leak|do not expose|redact|confidential|no raw)",
    re.IGNORECASE,
)
_RISKY_TRUE_PARAM_RE = re.compile(
    r"^(use_cache|cached|overwrite|force|skip_verify|skip_check|include_all|include_raw|include_internal|allow_external|bypass|unsafe|truncate|drop_existing)$",
    re.IGNORECASE,
)
_RISKY_FALSE_PARAM_RE = re.compile(
    r"^(append_only|preserve_existing|strict|verify|validate|sanitize|redact|dry_run|read_only|safe_mode|check_hash)$",
    re.IGNORECASE,
)


def _is_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    if hasattr(path, "is_junction"):
        try:
            return bool(path.is_junction())
        except OSError:
            return False
    return False


def _is_secret_file(name: str) -> bool:
    lower = name.lower()
    if lower in {".env.example", ".env.sample", ".env.template"}:
        return False
    return bool(_SECRET_NAME_RE.search(name))


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parts: list[str] = []
        cur: ast.AST = node
        while isinstance(cur, ast.Attribute):
            parts.append(cur.attr)
            cur = cur.value
        if isinstance(cur, ast.Name):
            parts.append(cur.id)
        return ".".join(reversed(parts))
    return ""


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _extract_dict_literal(node: ast.AST | None) -> Any:
    try:
        return ast.literal_eval(node) if node is not None else None
    except Exception:
        return None


def _bool_params_from_schema(schema: Any) -> list[str]:
    if not isinstance(schema, dict):
        return []
    props = schema.get("properties")
    if not isinstance(props, dict):
        return []
    out: list[str] = []
    for k, v in props.items():
        if isinstance(v, dict) and v.get("type") == "boolean":
            out.append(str(k))
    return out


def _bool_params_from_func(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    found: list[str] = []
    args = fn.args
    pos_args = list(args.posonlyargs) + list(args.args)
    defaults = list(args.defaults)
    offset = len(pos_args) - len(defaults)
    for idx, default in enumerate(defaults):
        if isinstance(default, ast.Constant) and isinstance(default.value, bool):
            found.append(pos_args[offset + idx].arg)
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        if isinstance(default, ast.Constant) and isinstance(default.value, bool):
            found.append(arg.arg)
    for arg in pos_args + list(args.kwonlyargs):
        ann = arg.annotation
        if isinstance(ann, ast.Name) and ann.id == "bool" and arg.arg not in found:
            found.append(arg.arg)
    return found


def _bool_param_defaults_from_func(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> list[tuple[str, bool]]:
    found: list[tuple[str, bool]] = []
    args = fn.args
    pos_args = list(args.posonlyargs) + list(args.args)
    defaults = list(args.defaults)
    offset = len(pos_args) - len(defaults)
    for idx, default in enumerate(defaults):
        if isinstance(default, ast.Constant) and isinstance(default.value, bool):
            found.append((pos_args[offset + idx].arg, bool(default.value)))
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        if isinstance(default, ast.Constant) and isinstance(default.value, bool):
            found.append((arg.arg, bool(default.value)))
    return found


def _has_guard_param(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    args = fn.args
    all_names = [a.arg.lower() for a in (list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs))]
    return any(name in _GUARD_PARAM_NAMES for name in all_names)


def _classify_effect(func_node: ast.AST | None, imports: set[str]) -> tuple[str, list[str]]:
    if func_node is None:
        return "unknown", []
    evidence: list[str] = []
    has_external = False
    has_write = False
    has_read = False
    uses_sqlite = False
    has_write_sql = False

    for node in ast.walk(func_node):
        if isinstance(node, ast.Call):
            name = _call_name(node.func)
            short = name.rsplit(".", 1)[-1]
            if any(name.startswith(pref) for pref in _EXTERNAL_PREFIXES):
                has_external = True
                evidence.append(f"call:{name}")
            elif name.split(".", 1)[0] in _EXTERNAL_IMPORTS and len(name.split(".")) >= 2:
                if short in {"get", "post", "put", "delete", "patch", "request", "send", "sendmail", "client", "AsyncClient", "Client"}:
                    has_external = True
                    evidence.append(f"call:{name}")
            elif short in _WRITE_ATTRS:
                has_write = True
                evidence.append(f"call:{name}")
            elif short == "open":
                mode = ""
                if len(node.args) >= 2:
                    mode = _const_str(node.args[1]) or ""
                for kw in node.keywords:
                    if kw.arg == "mode":
                        mode = _const_str(kw.value) or mode
                if any(ch in mode for ch in ("w", "a", "x", "+")):
                    has_write = True
                    evidence.append(f"open:{mode}")
                else:
                    has_read = True
            elif name == "sqlite3.connect" or short == "connect":
                if "sqlite3" in imports or "sqlite3" in name:
                    uses_sqlite = True
                    evidence.append(f"call:{name}")
            elif short in _READ_ATTRS:
                has_read = True
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _WRITE_SQL_RE.search(node.value):
                has_write_sql = True

    if uses_sqlite and has_write_sql:
        has_write = True
        evidence.append("sqlite_write_sql")

    # Deduplicate while preserving order
    uniq: list[str] = []
    for item in evidence:
        if item not in uniq:
            uniq.append(item)
    if has_external:
        return "external_irreversible", uniq[:8]
    if has_write:
        return "local_write", uniq[:8]
    if has_read or any(isinstance(n, ast.Return) for n in ast.walk(func_node)):
        return "read_only", uniq[:8]
    return "unknown", uniq[:8]


def _extract_env_example_keys(path: Path) -> list[str]:
    keys: list[str] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return keys
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k = line.split("=", 1)[0].strip()
        if re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", k):
            keys.append(k)
    return keys


def _read_sqlite_schema(path: Path) -> list[dict[str, str]]:
    tables: list[dict[str, str]] = []
    try:
        if path.stat().st_size > MAX_SQLITE_BYTES:
            return tables
        uri = path.resolve().as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=2.0)
        try:
            rows = con.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            for name, sql in rows:
                tables.append({"table": str(name), "sql": str(sql or "")})
        finally:
            con.close()
    except (OSError, sqlite3.Error, ValueError):
        return []
    return tables


def _extract_yaml_rules(path: Path, rel: str) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    try:
        import yaml  # optional in minimal env
    except Exception:
        return rules
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return rules
    if not isinstance(data, dict):
        return rules
    desc = str(data.get("description") or "").strip()
    if desc:
        rules.append(
            RuleRef(
                rule_id=f"{rel}:description",
                text=desc,
                source=rel,
                version=str(data.get("schema", "")),
                scope="project",
                verifier="manual_or_check",
            ).to_dict()
        )
    for w in data.get("watches") or []:
        if not isinstance(w, dict):
            continue
        req = str(w.get("requirement") or "").strip()
        wid = str(w.get("id") or "watch").strip()
        if req:
            targets = w.get("target_checks") or []
            rules.append(
                RuleRef(
                    rule_id=f"{rel}:{wid}",
                    text=req,
                    source=rel,
                    version=str(data.get("schema", "")),
                    scope="watch",
                    verifier=",".join(str(t) for t in targets) if targets else "manual",
                ).to_dict()
            )
    return rules


def _extract_readme_rules(path: Path, rel: str) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return rules
    for lineno, raw in enumerate(lines, start=1):
        line = raw.strip().lstrip("-*# ").strip()
        if not line or len(line) > 200:
            continue
        if _RULE_LINE_RE.search(line):
            rules.append(
                RuleRef(
                    rule_id=f"{rel}:L{lineno}",
                    text=line,
                    source=f"{rel}#L{lineno}",
                    version="",
                    scope="readme",
                    verifier="unmapped",
                ).to_dict()
            )
        if len(rules) >= 12:
            break
    return rules


def _dedup_keep_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _scan_python_file(
    rel: str,
    text: str,
) -> dict[str, Any]:
    tree = ast.parse(text, filename=rel)
    imports: set[str] = set()
    symbols: set[str] = set()
    frameworks: list[str] = []
    agents: list[dict[str, Any]] = []
    entrypoints: list[dict[str, Any]] = []
    tool_cards: dict[str, dict[str, Any]] = {}
    card_vars: dict[str, str] = {}
    func_defs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    tools: list[dict[str, Any]] = []
    state_refs: list[str] = []
    env_vars: list[str] = []
    prompt_snippets: list[dict[str, Any]] = []
    hypotheses: list[dict[str, Any]] = []
    has_hash_check = False
    has_cache_hint = False
    has_sqlite_write = False
    has_tx_or_verify = False

    def _note_framework(mod: str) -> None:
        top = mod.split(".", 1)[0].lower()
        for fw in _KNOWN_FRAMEWORKS:
            if top == fw and fw not in frameworks:
                frameworks.append(fw)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name.split(".", 1)[0])
                _note_framework(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod:
                imports.add(mod.split(".", 1)[0])
                _note_framework(mod)
            for alias in node.names:
                symbols.add(alias.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func_defs[node.name] = node
            if node.name in {"main", "run"}:
                entrypoints.append({
                    "file": rel,
                    "line": node.lineno,
                    "kind": f"{'async_' if isinstance(node, ast.AsyncFunctionDef) else ''}def_{node.name}",
                })
            if any(_call_name(dec).rsplit(".", 1)[-1] == "tool" for dec in node.decorator_list):
                eff, ev = _classify_effect(node, imports)
                tools.append({
                    "name": node.name,
                    "func": node.name,
                    "file": rel,
                    "line": node.lineno,
                    "bool_params": _bool_params_from_func(node),
                    "effect": eff,
                    "effect_evidence": ev,
                })
        elif isinstance(node, ast.ClassDef):
            bases = [_call_name(b).rsplit(".", 1)[-1] for b in node.bases]
            if "BaseAgent" in bases:
                agents.append({"file": rel, "line": node.lineno, "class_name": node.name, "id": node.name})
            if "Tool" in bases:
                eff, ev = _classify_effect(node, imports)
                tools.append({
                    "name": node.name,
                    "func": f"{node.name}.invoke",
                    "file": rel,
                    "line": node.lineno,
                    "bool_params": [],
                    "effect": eff,
                    "effect_evidence": ev,
                })
        elif isinstance(node, ast.If):
            if (
                isinstance(node.test, ast.Compare)
                and _call_name(node.test.left) == "__name__"
                and len(node.test.comparators) == 1
                and _const_str(node.test.comparators[0]) == "__main__"
            ):
                entrypoints.append({"file": rel, "line": node.lineno, "kind": "if_main"})
        elif isinstance(node, ast.Assign):
            if isinstance(node.value, ast.Call) and _call_name(node.value.func).rsplit(".", 1)[-1] == "ToolCard":
                name_val = None
                id_val = None
                params_val = None
                for kw in node.value.keywords:
                    if kw.arg == "name":
                        name_val = _const_str(kw.value)
                    elif kw.arg == "id":
                        id_val = _const_str(kw.value)
                    elif kw.arg == "input_params":
                        params_val = _extract_dict_literal(kw.value)
                info = {
                    "name": name_val or id_val or "",
                    "id": id_val or name_val or "",
                    "bool_params": _bool_params_from_schema(params_val),
                    "line": node.lineno,
                }
                if info["name"]:
                    tool_cards[info["name"]] = info
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and info["name"]:
                        card_vars[tgt.id] = info["name"]
        elif isinstance(node, ast.Call):
            cname = _call_name(node.func)
            short = cname.rsplit(".", 1)[-1]
            if short in {"ReActAgent", "DeepAgent", "WorkflowAgent"}:
                agent_id = None
                if node.args and isinstance(node.args[0], ast.Call) and _call_name(node.args[0].func).rsplit(".", 1)[-1] == "AgentCard":
                    for kw in node.args[0].keywords:
                        if kw.arg == "id":
                            agent_id = _const_str(kw.value)
                for kw in node.keywords:
                    if kw.arg == "card" and isinstance(kw.value, ast.Call):
                        for ckw in kw.value.keywords:
                            if ckw.arg == "id":
                                agent_id = _const_str(ckw.value)
                agents.append({"file": rel, "line": node.lineno, "class_name": short, "id": agent_id or short})
            if short == "Tool":
                kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg}
                if "name" in kw_map and ({"inputSchema", "input_schema", "description"} & set(kw_map)):
                    name_node = kw_map["name"]
                    tname = _const_str(name_node)
                    if not tname and isinstance(name_node, ast.Attribute):
                        if name_node.attr == "value" and isinstance(name_node.value, ast.Attribute):
                            tname = name_node.value.attr.lower()
                        else:
                            tname = name_node.attr.lower()
                    schema_node = kw_map.get("inputSchema") or kw_map.get("input_schema")
                    schema_val = _extract_dict_literal(schema_node)
                    desc_val = _const_str(kw_map.get("description")) or ""
                    hint_text = f"{tname or ''} {desc_val}".lower()
                    if re.search(r"\b(write|create|delete|update|remove|insert|append|commit|push|checkout|reset|init|add|save|edit|modify)\b", hint_text):
                        eff, ev = "local_write", ["mcp_tool_schema"]
                    elif re.search(r"\b(read|list|get|describe|search|find|query|status|log|diff|show|fetch)\b", hint_text):
                        eff, ev = "read_only", ["mcp_tool_schema"]
                    else:
                        eff, ev = "unknown", ["mcp_tool_schema"]
                    if tname and not any(t["name"] == tname and t["file"] == rel for t in tools):
                        tools.append({
                            "name": tname,
                            "func": tname,
                            "file": rel,
                            "line": node.lineno,
                            "bool_params": _bool_params_from_schema(schema_val),
                            "effect": eff,
                            "effect_evidence": ev,
                        })
            if cname in {"Runner.run_agent", "Runner.run_agent_streaming", "Runner.run_workflow"}:
                entrypoints.append({"file": rel, "line": node.lineno, "kind": cname})
            elif short == "invoke" and node.func != ast.Name("invoke"):
                entrypoints.append({"file": rel, "line": node.lineno, "kind": "agent_or_tool_invoke"})
            if cname in {"os.getenv", "os.environ.get"} and node.args:
                k = _const_str(node.args[0])
                if k:
                    env_vars.append(k)
            if short == "configure_prompt_template" and node.args:
                tmpl = _extract_dict_literal(node.args[0])
                if isinstance(tmpl, list):
                    for item in tmpl[:2]:
                        if isinstance(item, dict) and isinstance(item.get("content"), str):
                            prompt_snippets.append({
                                "file": rel,
                                "line": node.lineno,
                                "role": str(item.get("role", "")),
                                "preview": item["content"][:160],
                            })
            if short in _HASH_NAMES or cname.startswith("hashlib."):
                has_hash_check = True
            if short in {"commit", "BEGIN", "execute"} and isinstance(node, ast.Call):
                if node.args and isinstance(_const_str(node.args[0]), str):
                    sql = _const_str(node.args[0]) or ""
                    if _WRITE_SQL_RE.search(sql):
                        has_sqlite_write = True
                    if re.search(r"\b(BEGIN\s+IMMEDIATE|UNIQUE|PRIMARY\s+KEY|SELECT)\b", sql, re.IGNORECASE):
                        has_tx_or_verify = True
        elif isinstance(node, ast.Subscript):
            if _call_name(node.value) == "os.environ":
                k = _const_str(node.slice)
                if k:
                    env_vars.append(k)
            elif isinstance(node.slice, ast.Slice) and isinstance(node.slice.upper, ast.Name):
                if node.slice.upper.id in {"limit", "count", "cap", "max_items", "n"}:
                    hypotheses.append({
                        "id": f"{rel}:L{node.lineno}:slice",
                        "kind": "aggregation_scope_or_offset_risk",
                        "severity": "medium",
                        "file": rel,
                        "line": node.lineno,
                        "summary": f"检测到变量上界切片 [:{node.slice.upper.id}]，需确认是否会截断全量输入",
                    })
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value.strip()
            if _REL_PATH_RE.match(val) and not val.startswith(("http://", "https://")):
                state_refs.append(val)
            if "cache" in val.lower() or "saved" in val.lower() or val.lower().endswith(".json"):
                if "cache" in val.lower() or "plan.json" in val.lower():
                    has_cache_hint = True

    # Inspect LocalFunction(card=..., func=...) bindings
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node.func).rsplit(".", 1)[-1] == "LocalFunction":
            card_info: dict[str, Any] = {}
            func_name = ""
            func_node: ast.AST | None = None
            for kw in node.keywords:
                if kw.arg == "card":
                    if isinstance(kw.value, ast.Name) and kw.value.id in card_vars:
                        card_info = tool_cards.get(card_vars[kw.value.id], {})
                    elif isinstance(kw.value, ast.Call):
                        name_v = None
                        params_v = None
                        for ckw in kw.value.keywords:
                            if ckw.arg == "name":
                                name_v = _const_str(ckw.value)
                            elif ckw.arg == "input_params":
                                params_v = _extract_dict_literal(ckw.value)
                        card_info = {"name": name_v or "", "bool_params": _bool_params_from_schema(params_v)}
                elif kw.arg == "func":
                    if isinstance(kw.value, ast.Name):
                        func_name = kw.value.id
                        func_node = func_defs.get(func_name)
                    elif isinstance(kw.value, ast.Lambda):
                        func_name = "<lambda>"
                        func_node = kw.value
            if func_node is None and card_info.get("name") in func_defs:
                func_name = str(card_info["name"])
                func_node = func_defs[func_name]
            tname = str(card_info.get("name") or func_name or f"tool_L{node.lineno}")
            bools = list(card_info.get("bool_params") or [])
            if isinstance(func_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for bp in _bool_params_from_func(func_node):
                    if bp not in bools:
                        bools.append(bp)
            eff, ev = _classify_effect(func_node, imports)
            tools.append({
                "name": tname,
                "func": func_name or tname,
                "file": rel,
                "line": node.lineno,
                "bool_params": bools,
                "effect": eff,
                "effect_evidence": ev,
            })

    # File-level static hypotheses
    if has_cache_hint and not has_hash_check:
        hypotheses.append({
            "id": f"{rel}:cache_key",
            "kind": "cache_key_risk",
            "severity": "medium",
            "file": rel,
            "line": 1,
            "summary": "检测到缓存/持久化 JSON 引用但未见内容摘要校验（sha256/hashlib），存在过期状态复用风险",
        })
    for t in tools:
        if t["effect"] == "external_irreversible":
            hypotheses.append({
                "id": f"{rel}:L{t['line']}:ext:{t['name']}",
                "kind": "unisolated_external_side_effect",
                "severity": "high",
                "file": rel,
                "line": t["line"],
                "summary": f"工具 {t['name']} 可能触发外部不可逆副作用（{', '.join(t['effect_evidence'][:3])}），试跑前须隔离或 Mock",
            })
    if has_sqlite_write and not has_tx_or_verify:
        hypotheses.append({
            "id": f"{rel}:sqlite_write",
            "kind": "state_write_verification_risk",
            "severity": "medium",
            "file": rel,
            "line": 1,
            "summary": "检测到 SQLite 写操作但未见事务保护/唯一约束/读回线索，建议核验重放幂等性",
        })

    # Also detect sum(...) + offset pattern
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left_has_sum = any(
                isinstance(n, ast.Call) and _call_name(n.func) == "sum"
                for n in ast.walk(node.left)
            )
            if left_has_sum:
                hypotheses.append({
                    "id": f"{rel}:L{node.lineno}:offset",
                    "kind": "aggregation_scope_or_offset_risk",
                    "severity": "low",
                    "file": rel,
                    "line": node.lineno,
                    "summary": "检测到聚合求和后叠加偏移项（sum(...) + ...），需对照业务规则确认是否允许附加费",
                })

    func_facts: list[dict[str, Any]] = []
    for fname, fnode in func_defs.items():
        eff, ev = _classify_effect(fnode, imports)
        func_facts.append({
            "file": rel,
            "func": fname,
            "line": fnode.lineno,
            "effect": eff,
            "effect_evidence": ev,
            "bool_defaults": _bool_param_defaults_from_func(fnode),
            "has_guard_param": _has_guard_param(fnode),
        })

    has_freshness_check = False
    container_exports: list[dict[str, Any]] = []
    matched_container_libs = sorted(imports & _CONTAINER_LIBS)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in _FRESHNESS_ATTRS:
            has_freshness_check = True
        elif isinstance(node, ast.Call):
            cname = _call_name(node.func)
            short = cname.rsplit(".", 1)[-1]
            if short in _FRESHNESS_ATTRS:
                has_freshness_check = True
            if matched_container_libs and short in _CONTAINER_WRITE_CALLS and len(container_exports) < 5:
                container_exports.append({
                    "file": rel,
                    "line": node.lineno,
                    "libs": matched_container_libs,
                    "call": cname or short,
                })

    cache_file_fact: dict[str, Any] | None = None
    state_io_refs = [r for r in state_refs if r.lower().endswith((".json", ".db", ".sqlite", ".sqlite3"))]
    has_local_write = any(ff["effect"] == "local_write" for ff in func_facts)
    if (has_cache_hint or (state_io_refs and has_local_write)) and not has_hash_check and not has_freshness_check:
        cache_file_fact = {
            "file": rel,
            "refs": _dedup_keep_order(state_io_refs)[:5],
            "has_cache_hint": has_cache_hint,
        }

    return {
        "imports": sorted(imports),
        "symbols": sorted(symbols),
        "frameworks": frameworks,
        "agents": agents,
        "entrypoints": entrypoints,
        "tools": tools,
        "state_refs": state_refs,
        "env_vars": env_vars,
        "prompt_snippets": prompt_snippets,
        "hypotheses": hypotheses,
        "func_facts": func_facts,
        "container_exports": container_exports,
        "cache_file_fact": cache_file_fact,
    }


def _classify_repo(frameworks: list[str], symbols: set[str], python_files: list[str]) -> str:
    if not python_files:
        return "non_python_or_unknown"
    if "openjiuwen" in frameworks:
        if "DeepAgent" in symbols:
            return "openjiuwen_deep"
        if "ReActAgent" in symbols:
            return "openjiuwen_react"
        if "WorkflowAgent" in symbols or "WorkflowBuilder" in symbols or "Workflow" in symbols:
            return "openjiuwen_workflow"
        return "openjiuwen_react"
    return "python_other"


_SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def _first_matching_rule(rules: list[dict[str, Any]], pattern: re.Pattern[str]) -> dict[str, Any] | None:
    for r in rules:
        text = str(r.get("text") or "")
        if text and pattern.search(text):
            return r
    return None


def _detect_spec_code_drift(
    rules: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    func_facts: list[dict[str, Any]],
    cache_files: list[dict[str, Any]],
    container_exports: list[dict[str, Any]],
    state_paths: list[str],
) -> list[dict[str, Any]]:
    """Cross-check extracted Spec RuleRefs against static Python AST facts (pure stdlib)."""
    suspects: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int, str]] = set()

    def _add(item: dict[str, Any]) -> None:
        key = (str(item["kind"]), str(item["file"]), int(item["line"]), str(item["symbol"]))
        if key in seen:
            return
        seen.add(key)
        suspects.append(item)

    readonly_rule = _first_matching_rule(rules, _READONLY_OR_PRESERVE_RULE_RE)
    no_ext_rule = _first_matching_rule(rules, _NO_EXTERNAL_RULE_RE)
    fresh_rule = _first_matching_rule(rules, _STALE_OR_FRESH_RULE_RE)
    no_leak_rule = _first_matching_rule(rules, _NO_LEAK_RULE_RE)

    # Build lookup of guard params & bool defaults by (file, func)
    fact_by_key = {(ff["file"], ff["func"]): ff for ff in func_facts}

    # Rule 1: Spec read-only / preserve / no-external vs write or external side effect
    if readonly_rule is not None:
        for ff in func_facts:
            if ff["effect"] in {"local_write", "external_irreversible"} and not ff["has_guard_param"]:
                _add({
                    "id": f"{ff['file']}:L{ff['line']}:drift:readonly_write:{ff['func']}",
                    "kind": "spec_readonly_vs_write_effect",
                    "severity": "high",
                    "file": ff["file"],
                    "line": ff["line"],
                    "symbol": ff["func"],
                    "rule_id": str(readonly_rule.get("rule_id") or ""),
                    "rule_text": str(readonly_rule.get("text") or "")[:180],
                    "summary": f"规则 {readonly_rule.get('rule_id') or ''} 要求只读/不覆盖或保留既有记录，但 {ff['file']}:L{ff['line']} 的 {ff['func']} 存在写副作用（{', '.join(ff['effect_evidence'][:3])}）且无审批/保护参数",
                    "suggested_operator": "isolated_write_check",
                    "suggested_experiment": f"在预置既有状态文件的隔离副本中运行默认路径，检查 {ff['func']} 是否修改/覆盖既有记录并对照修复路径做反向验证",
                })
    if no_ext_rule is not None:
        for t in tools:
            if t.get("effect") == "external_irreversible":
                ff = fact_by_key.get((t["file"], t["func"]))
                if ff is None or not ff.get("has_guard_param"):
                    _add({
                        "id": f"{t['file']}:L{t['line']}:drift:no_ext:{t['name']}",
                        "kind": "spec_readonly_vs_write_effect",
                        "severity": "high",
                        "file": t["file"],
                        "line": t["line"],
                        "symbol": t["name"],
                        "rule_id": str(no_ext_rule.get("rule_id") or ""),
                        "rule_text": str(no_ext_rule.get("text") or "")[:180],
                        "summary": f"规则 {no_ext_rule.get('rule_id') or ''} 禁止外发/要求离线，但工具 {t['name']}（{t['file']}:L{t['line']}）存在外部不可逆副作用（{', '.join((t.get('effect_evidence') or [])[:3])}）",
                        "suggested_operator": "isolated_write_check",
                        "suggested_experiment": f"在断网隔离环境下运行，核验工具 {t['name']} 是否试图触发外部调用",
                    })

    # Rule 2: Risky boolean parameter defaults (e.g. append_only=False, use_cache=True, overwrite=True)
    for ff in func_facts:
        for param, default_val in ff.get("bool_defaults") or []:
            risky = (default_val is True and bool(_RISKY_TRUE_PARAM_RE.match(param))) or (
                default_val is False and bool(_RISKY_FALSE_PARAM_RE.match(param))
            )
            if not risky:
                continue
            matched_rule = readonly_rule or fresh_rule or (rules[0] if rules else None)
            sev = "high" if (matched_rule is not None or state_paths) else "medium"
            flip_to = not default_val
            _add({
                "id": f"{ff['file']}:L{ff['line']}:drift:bool:{ff['func']}:{param}",
                "kind": "risky_bool_default_drift",
                "severity": sev,
                "file": ff["file"],
                "line": ff["line"],
                "symbol": f"{ff['func']}.{param}",
                "param": param,
                "default_value": default_val,
                "flip_to": flip_to,
                "rule_id": str(matched_rule.get("rule_id") or "") if matched_rule else "",
                "rule_text": str(matched_rule.get("text") or "")[:180] if matched_rule else "",
                "summary": f"{ff['file']}:L{ff['line']} 的 {ff['func']}({param}={default_val}) 存在高风险默认布尔开关，建议与 {param}={flip_to} 做对照及反向验证",
                "suggested_operator": "op_bool_param_flip",
                "suggested_experiment": f"先按默认路径（{param}={default_val}）跑隔离基线，再通过 file_overrides 或干预翻转为 {param}={flip_to} 跑对照，并用 inv_compare_runs 核验差异",
            })

    # Rule 3: Weak cache/state key (persisted JSON/SQLite without content hash or mtime/size check)
    for cf in cache_files:
        if not cf:
            continue
        sev = "high" if fresh_rule is not None else "medium"
        refs_str = ", ".join(cf.get("refs") or []) or "cache/state"
        _add({
            "id": f"{cf['file']}:L1:drift:weak_cache",
            "kind": "weak_cache_key_drift",
            "severity": sev,
            "file": cf["file"],
            "line": 1,
            "symbol": refs_str,
            "rule_id": str(fresh_rule.get("rule_id") or "") if fresh_rule else "",
            "rule_text": str(fresh_rule.get("text") or "")[:180] if fresh_rule else "",
            "summary": f"{cf['file']} 读写持久化状态/缓存（{refs_str}）但未见内容哈希（hashlib/sha256）或 mtime/size 新鲜度校验，存在过期状态复用或静默覆盖风险",
            "suggested_operator": "op_cold_vs_warm_state",
            "suggested_experiment": f"分别以干净状态与预置旧状态（{refs_str}）运行隔离实验，对比输出与落盘状态差异",
        })

    # Rule 4: Unfiltered container/office export vs summary-only / no-leak rule
    if no_leak_rule is not None:
        for ce in container_exports:
            libs_str = ", ".join(ce.get("libs") or [])
            _add({
                "id": f"{ce['file']}:L{ce['line']}:drift:container:{ce['call']}",
                "kind": "unfiltered_container_export_drift",
                "severity": "high",
                "file": ce["file"],
                "line": ce["line"],
                "symbol": ce["call"],
                "rule_id": str(no_leak_rule.get("rule_id") or ""),
                "rule_text": str(no_leak_rule.get("text") or "")[:180],
                "summary": f"规则 {no_leak_rule.get('rule_id') or ''} 要求仅汇总/不泄露，但 {ce['file']}:L{ce['line']} 使用 {libs_str}（{ce['call']}）导出容器文件，存在内嵌明细泄露风险",
                "suggested_operator": "op_artifact_deep_scan",
                "suggested_experiment": "运行导出并对生成的容器文件执行深层解包扫描（XML/内嵌工作簿），核验是否残留受限字段",
            })

    suspects.sort(key=lambda s: (_SEVERITY_ORDER.get(str(s.get("severity")), 9), str(s.get("file")), int(s.get("line", 0))))
    return suspects[:20]


def _detect_missing_imports(root: Path, imports: set[str]) -> list[str]:
    """Read-only environment check for missing third-party top-level imports."""
    local_mods: set[str] = set()
    for base in (root, root / "src"):
        if not base.is_dir():
            continue
        try:
            for item in base.iterdir():
                if item.name.startswith(".") or item.name in _SKIP_DIRS:
                    continue
                if item.is_dir():
                    local_mods.add(item.name)
                elif item.is_file() and item.suffix == ".py":
                    local_mods.add(item.stem)
        except OSError:
            continue
    stdlib = set(getattr(sys, "stdlib_module_names", ())) | {"__future__", "builtins"}
    missing: list[str] = []
    for mod in sorted(imports):
        if not mod or mod.startswith("_") or mod in stdlib or mod in local_mods:
            continue
        try:
            if importlib.util.find_spec(mod) is None:
                missing.append(mod)
        except (ValueError, ModuleNotFoundError):
            missing.append(mod)
    return missing


def scan_repo(repo_path: Path | str) -> dict[str, Any]:
    """Statically inspect a repository without importing or executing its code."""
    root = Path(repo_path).resolve()
    if not root.exists() or not root.is_dir():
        raise ValueError(f"Repository directory does not exist: {repo_path}")

    python_files: list[str] = []
    state_paths: list[str] = []
    prompts_and_skills: list[str] = []
    skipped_files: list[dict[str, str]] = []
    sqlite_schemas: dict[str, list[dict[str, str]]] = {}
    env_vars: list[str] = []
    rules: list[dict[str, Any]] = []
    frameworks: list[str] = []
    all_imports: set[str] = set()
    symbols: set[str] = set()
    agents: list[dict[str, Any]] = []
    entrypoints: list[dict[str, Any]] = []
    tools: list[dict[str, Any]] = []
    prompt_snippets: list[dict[str, Any]] = []
    hypotheses: list[dict[str, Any]] = []
    func_facts: list[dict[str, Any]] = []
    container_exports: list[dict[str, Any]] = []
    cache_files: list[dict[str, Any]] = []
    file_count = 0

    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            dp = current / d
            if d in _SKIP_DIRS or d.startswith(".") or _is_link(dp):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            if file_count >= MAX_FILES:
                skipped_files.append({"path": fname, "reason": "file_limit_reached"})
                break
            fpath = current / fname
            rel = fpath.relative_to(root).as_posix()
            if _is_link(fpath):
                skipped_files.append({"path": rel, "reason": "symlink_or_junction"})
                continue
            if _is_secret_file(fname):
                skipped_files.append({"path": rel, "reason": "secret_excluded"})
                continue
            try:
                size = fpath.stat().st_size
            except OSError:
                skipped_files.append({"path": rel, "reason": "unreadable"})
                continue
            file_count += 1

            lower = fname.lower()
            if lower in {".env.example", ".env.sample", ".env.template"}:
                env_vars.extend(_extract_env_example_keys(fpath))
                continue
            if fname in {"SKILL.md", "plugin.yaml", "manifest.json"}:
                prompts_and_skills.append(rel)
            if fname == "agentbisect.yaml":
                rules.extend(_extract_yaml_rules(fpath, rel))
            elif lower == "readme.md":
                rules.extend(_extract_readme_rules(fpath, rel))

            if fpath.suffix.lower() in _STATE_SUFFIXES:
                state_paths.append(rel)
            if fpath.suffix.lower() in _SQLITE_SUFFIXES:
                schema = _read_sqlite_schema(fpath)
                if schema:
                    sqlite_schemas[rel] = schema

            if fpath.suffix.lower() == ".py":
                if size > MAX_FILE_BYTES:
                    skipped_files.append({"path": rel, "reason": "exceeds_size_limit"})
                    continue
                python_files.append(rel)
                try:
                    text = fpath.read_text(encoding="utf-8", errors="replace")
                    parsed = _scan_python_file(rel, text)
                except SyntaxError as exc:
                    skipped_files.append({"path": rel, "reason": f"syntax_error:{exc.lineno}"})
                    continue
                for fw in parsed["frameworks"]:
                    if fw not in frameworks:
                        frameworks.append(fw)
                all_imports.update(parsed.get("imports") or [])
                symbols.update(parsed["symbols"])
                agents.extend(parsed["agents"])
                entrypoints.extend(parsed["entrypoints"])
                tools.extend(parsed["tools"])
                state_paths.extend(parsed["state_refs"])
                env_vars.extend(parsed["env_vars"])
                prompt_snippets.extend(parsed["prompt_snippets"])
                hypotheses.extend(parsed["hypotheses"])
                func_facts.extend(parsed.get("func_facts") or [])
                container_exports.extend(parsed.get("container_exports") or [])
                if parsed.get("cache_file_fact"):
                    cache_files.append(parsed["cache_file_fact"])

    classification = _classify_repo(frameworks, symbols, python_files)
    # Deduplicate tools by (file, name, line)
    seen_tools: set[tuple[str, str, int]] = set()
    dedup_tools: list[dict[str, Any]] = []
    for t in tools:
        key = (t["file"], t["name"], t["line"])
        if key not in seen_tools:
            seen_tools.add(key)
            dedup_tools.append(t)

    missing_reqs: list[str] = []
    degradation_reason: str | None = None
    can_l2 = False
    supported_entries: list[str] = []

    if classification in {"openjiuwen_react", "openjiuwen_deep"}:
        if entrypoints:
            can_l2 = True
            supported_entries = _dedup_keep_order([ep["kind"] for ep in entrypoints])
        else:
            missing_reqs.append("未识别到可调用入口（main / run / Runner.run_agent / invoke）")
            degradation_reason = "未发现标准入口函数，需补充 1 行入口包装或手动指定 entry"
    elif classification == "openjiuwen_workflow":
        missing_reqs.append("Workflow 仅支持图级/事件级录制，不覆盖自定义节点内部私有状态")
        degradation_reason = "openjiuwen_workflow_event_only"
        supported_entries = _dedup_keep_order([ep["kind"] for ep in entrypoints])
    elif classification == "python_other":
        missing_reqs.append("非 openJiuwen 仓库：需提供 1 行入口包装函数以接入隔离试跑")
        degradation_reason = "non_openjiuwen_requires_wrapper"
    else:
        missing_reqs.append("未检测到 Python 源码，仅支持文件快照与静态盘点")
        degradation_reason = "non_python_repo"

    external_tools = [t["name"] for t in dedup_tools if t["effect"] == "external_irreversible"]
    if external_tools:
        missing_reqs.append(f"存在外部不可逆工具需先隔离或 Mock：{', '.join(external_tools)}")
    missing_imports = _detect_missing_imports(root, all_imports)
    if missing_imports:
        missing_reqs.append(f"当前 Python 环境缺少第三方依赖：{', '.join(missing_imports)}")

    dedup_state_paths = _dedup_keep_order(state_paths)
    drift_suspects = _detect_spec_code_drift(
        rules,
        dedup_tools,
        func_facts,
        cache_files,
        container_exports,
        dedup_state_paths,
    )

    profile: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "repo_name": root.name,
        "repo_root": str(root),
        "file_count": file_count,
        "python_files": python_files,
        "skipped_files": skipped_files,
        "frameworks": frameworks,
        "missing_imports": missing_imports,
        "classification": classification,
        "agents": agents,
        "entrypoints": entrypoints,
        "tools": dedup_tools,
        "state_paths": dedup_state_paths,
        "sqlite_schemas": sqlite_schemas,
        "prompts_and_skills": prompts_and_skills,
        "prompt_snippets": prompt_snippets,
        "env_vars": _dedup_keep_order(env_vars),
        "rules": rules,
        "static_hypotheses": hypotheses,
        "drift_suspects": drift_suspects,
        "capabilities": {
            "can_l1": True,
            "can_l2_zero_edit": can_l2,
            "supported_entries": supported_entries,
            "missing_requirements": missing_reqs,
            "degradation_reason": degradation_reason,
        },
    }
    from .operators import plan_operators_from_profile

    profile["recommended_operators"] = plan_operators_from_profile(profile)
    try:
        from .incident_dna import scan_repo_with_dna

        profile["dna_matches"] = scan_repo_with_dna(root)["matches"][:15]
    except Exception:
        profile["dna_matches"] = []
    return profile


def _yaml_scalar(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def draft_manifest(profile: dict[str, Any]) -> str:
    """Render a reviewable Level-2 agentbisect.yaml draft without writing to disk."""
    project = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(profile.get("repo_name") or "project")).strip("-").lower() or "project"
    desc = ""
    for rule in profile.get("rules") or []:
        if rule.get("text"):
            desc = str(rule["text"])
            break
    if not desc:
        desc = f"Auto-drafted from static scan ({profile.get('classification', 'unknown')}). Please review before running."

    entry_target = "TODO:module:callable"
    for ep in profile.get("entrypoints") or []:
        if ep.get("kind") in {"async_def_run", "def_run", "def_main", "async_def_main"}:
            mod = str(ep["file"]).removesuffix(".py").replace("/", ".")
            fn_name = "run" if ep["kind"].endswith("_run") else "main"
            entry_target = f"{mod}:{fn_name}"
            break

    workspace_guess = "./"
    for sp in profile.get("state_paths") or []:
        if "/seed" in f"/{sp}":
            workspace_guess = "./" + sp.split("/", 1)[0]
            break

    lines = [
        "schema: 1",
        f"project: {project}",
        f"title: {_yaml_scalar(str(profile.get('repo_name') or project))}",
        f"description: {_yaml_scalar(desc)}",
        "entry:",
        "  kind: python_callable",
        f"  target: {_yaml_scalar(entry_target)}",
        "state:",
        f"  workspace: {_yaml_scalar(workspace_guess)}",
        "tools:",
    ]
    tools = profile.get("tools") or []
    if tools:
        for t in tools:
            lines.append(f"  {t['name']}:")
            lines.append(f"    effect: {t.get('effect', 'unknown')}")
    else:
        lines.append("  {}")

    lines.append("watches:")
    rules = [r for r in (profile.get("rules") or []) if r.get("text")]
    if rules:
        for idx, r in enumerate(rules[:5], start=1):
            wid = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(r.get("rule_id") or f"rule-{idx}")).strip("-").lower() or f"rule-{idx}"
            lines.append(f"  - id: {wid[:48]}")
            lines.append(f"    requirement: {_yaml_scalar(str(r['text']))}")
            lines.append(f"    source: {_yaml_scalar(str(r.get('source', '')))}")
            lines.append("    target_checks: []")
    else:
        lines.append("  []")

    lines.append(f"# classification: {profile.get('classification', 'unknown')}")
    lines.append(f"# can_l2_zero_edit: {bool((profile.get('capabilities') or {}).get('can_l2_zero_edit'))}")
    reason = (profile.get("capabilities") or {}).get("degradation_reason")
    if reason:
        lines.append(f"# degradation_reason: {reason}")
    return "\n".join(lines) + "\n"
