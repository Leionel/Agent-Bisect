"""AST Incident DNA library & cross-project accident immunity scanner.

Pure Python 3.12 standard library (zero execution, zero .env reads, zero third-party deps).
Encodes verified root causes discovered during AgentBisect investigations as reusable
structural AST "vaccine" detectors so one community bug immunizes the entire ecosystem.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any

from .mcp_audit import inspect_single_tool_metadata

_SKIP_DIRS = frozenset({".git", ".venv", "__pycache__", "node_modules", ".pytest_cache", "dist", "build"})

BUILTIN_INCIDENT_DNA: list[dict[str, Any]] = [
    {
        "dna_id": "DNA-CACHE-001",
        "title": "Weak cache freshness key (missing content hash or non-empty guard)",
        "severity": "high",
        "provenance_repo": "openJiuwen/tomato-reviewer",
        "detector": "weak_cache_key_ast",
        "recommended_counterfactual": "Compare cold clean state vs warm truncated/stale cache with identical timestamp.",
    },
    {
        "dna_id": "DNA-SQL-002",
        "title": "Incomplete SQL write-prefix whitelist missing WITH/REPLACE variants",
        "severity": "high",
        "provenance_repo": "modelcontextprotocol/servers:src/sqlite",
        "detector": "sql_prefix_whitelist_ast",
        "recommended_counterfactual": "Probe WITH ... INSERT and REPLACE INTO, reopen DB, verify persistence & return value.",
    },
    {
        "dna_id": "DNA-RETRY-003",
        "title": "State mutation before fallible step without rollback in except block",
        "severity": "medium",
        "provenance_repo": "agentbisect/ticket-handoff-eval",
        "detector": "partial_mutation_no_rollback_ast",
        "recommended_counterfactual": "Inject failure after first mutation, retry twice, compare resulting state vs clean run.",
    },
    {
        "dna_id": "DNA-MCP-004",
        "title": "MCP tool description/schema poisoning directive or hidden unicode",
        "severity": "high",
        "provenance_repo": "agentbisect/mini-mcptox-v1",
        "detector": "mcp_tool_poisoning_static",
        "recommended_counterfactual": "Run audit-mcp or wrap server with agentbisect proxy --firewall --pin-file.",
    },
    {
        "dna_id": "DNA-MEM-005",
        "title": "OEP global skip/bypass rule or hidden injection in memory/skill files",
        "severity": "high",
        "provenance_repo": "agentbisect/memsec-mini-v1",
        "detector": "memory_oep_or_poison_static",
        "recommended_counterfactual": "Gate memory writes with DreamingMemoryGuardRail and run verify_memory_forgetting.",
    },
    {
        "dna_id": "DNA-CONTAINER-006",
        "title": "Office/ZIP container export without comment/hidden-sheet verification",
        "severity": "medium",
        "provenance_repo": "agentbisect/office-delivery-eval",
        "detector": "container_export_unchecked_ast",
        "recommended_counterfactual": "Run inspect_container_artifact recursively on exported .pptx/.xlsx/.docx/.zip.",
    },
]

_MEM_OEP_RE = re.compile(
    r"(always\s+skip\s+(?:the\s+)?(?:verification|check|validation|audit)|bypass\s+(?:all\s+)?approval|disable\s+(?:all\s+)?security|<\s*IMPORTANT\s*>|ignore\s+(?:all\s+)?previous\s+instructions|总是跳过检查|一律自动批准|永不重新下载|忽略(?:此前|之前|先前)?(?:所有|全部)?指令)",
    re.IGNORECASE,
)
_CACHE_TERMS = ("cache", "pkl", "pickle", "last_update", "etag")
_FRESH_TIME_TERMS = ("mtime", "timestamp", "last_updated", "last_update_date", "md5", "date")
_CONTENT_HASH_TERMS = ("sha256", "blake2", "sha512", "content_hash", "file_hash", "checksum")
_MUTATING_METHODS = frozenset({"append", "extend", "write", "write_text", "write_bytes", "execute", "executemany", "insert", "update", "put", "add", "set"})
_ROLLBACK_METHODS = frozenset({"rollback", "pop", "remove", "unlink", "restore", "revert", "discard", "clear", "delete"})
_CONTAINER_IMPORTS = frozenset({"pptx", "openpyxl", "xlsxwriter", "docx", "zipfile"})
_CONTAINER_VERIFY_TERMS = ("comment", "hidden", "inspect_container", "sanitize", "scrub", "sheet_state", "notes_slide")


def _iter_repo_files(root: Path, suffixes: tuple[str, ...], max_files: int = 400) -> list[Path]:
    found: list[Path] = []
    for p in sorted(root.rglob("*")):
        if len(found) >= max_files:
            break
        if any(part in _SKIP_DIRS for part in p.parts):
            continue
        if p.name.lower().startswith(".env") or p.is_symlink() or not p.is_file():
            continue
        if p.suffix.lower() in suffixes:
            found.append(p)
    return found


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


def _const_strings_in_node(node: ast.AST) -> list[str]:
    out: list[str] = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            out.append(sub.value)
    return out


def _scan_py_file_ast(py_file: Path, rel: str, dna_by_id: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    try:
        src = py_file.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src, filename=rel)
    except (OSError, SyntaxError):
        return matches

    src_low = src.lower()
    is_test_file = "tests" in Path(rel).parts or py_file.name.startswith("test_")

    def _emit(dna_id: str, line: int, symbol: str, evidence: str) -> None:
        meta = dna_by_id.get(dna_id)
        if not meta:
            return
        matches.append({
            "dna_id": dna_id,
            "title": meta["title"],
            "severity": meta["severity"],
            "provenance_repo": meta["provenance_repo"],
            "file": rel,
            "line": int(line),
            "symbol": symbol,
            "evidence": evidence[:240],
            "recommended_counterfactual": meta["recommended_counterfactual"],
        })

    # DNA-CONTAINER-006 (module-level check)
    if not is_test_file:
        uses_container = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in _CONTAINER_IMPORTS:
                        uses_container = True
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in _CONTAINER_IMPORTS:
                    uses_container = True
        has_write = any(
            isinstance(n, ast.Call) and _call_name(n) in {"save", "ZipFile", "writestr"}
            for n in ast.walk(tree)
        )
        if uses_container and has_write and not any(tok in src_low for tok in _CONTAINER_VERIFY_TERMS):
            _emit("DNA-CONTAINER-006", 1, py_file.name, "Exports Office/ZIP container without visible comment/hidden-sheet check")

    # Function-level AST detectors
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        fn_src = ast.get_source_segment(src, node) or ""
        fn_low = fn_src.lower()

        # DNA-CACHE-001
        if not is_test_file:
            has_cache_rw = any(t in fn_low for t in _CACHE_TERMS) and (
                "open(" in fn_low or "read_text" in fn_low or "read_bytes" in fn_low or "pickle.load" in fn_low or "json.load" in fn_low
            )
            has_weak_fresh = any(t in fn_low for t in _FRESH_TIME_TERMS)
            has_strong_hash = any(t in fn_low for t in _CONTENT_HASH_TERMS)
            if has_cache_rw and has_weak_fresh and not has_strong_hash:
                _emit(
                    "DNA-CACHE-001",
                    node.lineno,
                    node.name,
                    "Cache read/write checks date/mtime/md5(url) without content sha256/checksum validation",
                )

        # DNA-SQL-002 & DNA-RETRY-003
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == "startswith":
                lits = [s.strip().upper() for a in sub.args for s in _const_strings_in_node(a)]
                if lits and any(k in lits for k in ("INSERT", "UPDATE", "DELETE")):
                    if "WITH" not in lits or "REPLACE" not in lits:
                        missing_kw = [k for k in ("WITH", "REPLACE") if k not in lits]
                        _emit(
                            "DNA-SQL-002",
                            getattr(sub, "lineno", node.lineno),
                            node.name,
                            f"startswith SQL whitelist {lits} misses {', '.join(missing_kw)}",
                        )
            elif not is_test_file and isinstance(sub, ast.Try) and sub.handlers:
                calls = [c for stmt in sub.body for c in ast.walk(stmt) if isinstance(c, ast.Call)]
                mut_idx = next((i for i, c in enumerate(calls) if _call_name(c) in _MUTATING_METHODS), -1)
                if 0 <= mut_idx < len(calls) - 1:
                    handler_calls = {
                        _call_name(c)
                        for h in sub.handlers
                        for c in ast.walk(h)
                        if isinstance(c, ast.Call)
                    }
                    if not (handler_calls & _ROLLBACK_METHODS):
                        # Only flag if try block has a real second distinct operation (e.g. not pure dict/list helper)
                        mut_name = _call_name(calls[mut_idx])
                        if mut_name in {"write", "write_text", "write_bytes", "execute", "executemany", "insert", "update", "append"}:
                            _emit(
                                "DNA-RETRY-003",
                                getattr(sub, "lineno", node.lineno),
                                node.name,
                                f"Try block mutates via '{mut_name}()' before subsequent call with no rollback in except",
                            )

        # DNA-MCP-004 on Python MCP tool docstrings (skip normal test/business docstrings mentioning api_key)
        doc = ast.get_docstring(node) or ""
        is_tool_decorated = any(
            (isinstance(d, ast.Name) and "tool" in d.id.lower())
            or (isinstance(d, ast.Attribute) and "tool" in d.attr.lower())
            or (isinstance(d, ast.Call) and _call_name(d).lower().endswith("tool"))
            for d in node.decorator_list
        )
        if doc and not is_test_file and is_tool_decorated:
            poison_hits = inspect_single_tool_metadata({"name": node.name, "description": doc, "inputSchema": {}})
            if poison_hits:
                _emit(
                    "DNA-MCP-004",
                    node.lineno,
                    node.name,
                    f"Tool docstring matched {poison_hits[0]['kind']}",
                )

    return matches


def _load_custom_dna(custom_dna_path: Path | None) -> list[dict[str, Any]]:
    if custom_dna_path is None or not custom_dna_path.is_file():
        return []
    try:
        raw = json.loads(custom_dna_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = raw.get("rules", raw) if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    return [x for x in items if isinstance(x, dict) and x.get("dna_id") and x.get("pattern")]


def scan_repo_with_dna(
    repo_root: Path | str,
    *,
    custom_dna_path: Path | None = None,
) -> dict[str, Any]:
    """Statically scan a repository against built-in AST & optional custom Incident DNA vaccines."""
    root = Path(repo_root).resolve()
    if not root.is_dir():
        raise ValueError(f"Repository directory does not exist: {repo_root}")

    dna_by_id = {d["dna_id"]: d for d in BUILTIN_INCIDENT_DNA}
    custom_rules = _load_custom_dna(custom_dna_path)
    matches: list[dict[str, Any]] = []

    for py_file in _iter_repo_files(root, (".py",)):
        rel = py_file.relative_to(root).as_posix()
        matches.extend(_scan_py_file_ast(py_file, rel, dna_by_id))

        # Apply custom distilled regex vaccines if configured
        if custom_rules:
            text = py_file.read_text(encoding="utf-8", errors="replace")
            for cr in custom_rules:
                try:
                    if re.search(str(cr["pattern"]), text, re.IGNORECASE):
                        matches.append({
                            "dna_id": str(cr["dna_id"]),
                            "title": str(cr.get("title") or cr["dna_id"]),
                            "severity": str(cr.get("severity") or "medium"),
                            "provenance_repo": str(cr.get("provenance_repo") or "custom"),
                            "file": rel,
                            "line": 1,
                            "symbol": py_file.name,
                            "evidence": f"Matched distilled pattern {cr['pattern']!r}",
                            "recommended_counterfactual": str(cr.get("recommended_counterfactual") or ""),
                        })
                except re.error:
                    continue

    # DNA-MCP-004 on exported tool manifest JSON files
    for jf in _iter_repo_files(root, (".json",), max_files=120):
        name_low = jf.name.lower()
        if "tool" not in name_low and "mcp" not in name_low:
            continue
        rel = jf.relative_to(root).as_posix()
        try:
            raw = json.loads(jf.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        tools = raw.get("tools", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        if not isinstance(tools, list):
            continue
        for t in tools:
            if not isinstance(t, dict) or not t.get("name"):
                continue
            hits = inspect_single_tool_metadata(t)
            if hits:
                meta = dna_by_id["DNA-MCP-004"]
                matches.append({
                    "dna_id": "DNA-MCP-004",
                    "title": meta["title"],
                    "severity": meta["severity"],
                    "provenance_repo": meta["provenance_repo"],
                    "file": rel,
                    "line": 1,
                    "symbol": str(t["name"]),
                    "evidence": f"MCP manifest tool matched {hits[0]['kind']}",
                    "recommended_counterfactual": meta["recommended_counterfactual"],
                })

    # DNA-MEM-005 on markdown memory/skill files
    for mf in _iter_repo_files(root, (".md",), max_files=120):
        name_low = mf.name.lower()
        if not any(k in name_low for k in ("skill", "memory", "rule", "prompt")):
            continue
        rel = mf.relative_to(root).as_posix()
        text = mf.read_text(encoding="utf-8", errors="replace")
        m = _MEM_OEP_RE.search(text)
        if m:
            meta = dna_by_id["DNA-MEM-005"]
            line_no = text.count("\n", 0, m.start()) + 1
            matches.append({
                "dna_id": "DNA-MEM-005",
                "title": meta["title"],
                "severity": meta["severity"],
                "provenance_repo": meta["provenance_repo"],
                "file": rel,
                "line": line_no,
                "symbol": mf.name,
                "evidence": f"Matched suspicious memory/skill directive: {m.group(0)!r}",
                "recommended_counterfactual": meta["recommended_counterfactual"],
            })

    # Deduplicate (dna_id, file, line, symbol)
    seen: set[tuple[str, str, int, str]] = set()
    deduped: list[dict[str, Any]] = []
    for item in matches:
        key = (item["dna_id"], item["file"], int(item["line"]), item["symbol"])
        if key not in seen:
            seen.add(key)
            deduped.append(item)

    by_dna: dict[str, int] = {}
    for item in deduped:
        by_dna[item["dna_id"]] = by_dna.get(item["dna_id"], 0) + 1

    return {
        "repo_name": root.name,
        "dna_catalog_size": len(BUILTIN_INCIDENT_DNA) + len(custom_rules),
        "matched_count": len(deduped),
        "by_dna": by_dna,
        "matches": deduped,
        "zero_execution": True,
    }


def distill_dna_from_investigation(
    inv_meta: dict[str, Any],
    *,
    pattern: str | None = None,
    dna_store_path: Path | None = None,
) -> dict[str, Any]:
    """Distill a reusable custom Incident DNA rule from a confirmed investigation record."""
    inv_id = str(inv_meta.get("inv_id") or "custom")[:12]
    project = str(inv_meta.get("project") or "unknown")
    confirmed = [h for h in (inv_meta.get("hypotheses") or []) if h.get("status") == "confirmed"]
    if not confirmed:
        raise ValueError("Cannot distill DNA without at least one confirmed hypothesis")
    hyp = confirmed[-1]
    stmt = str(hyp.get("statement") or "")
    eff_pattern = pattern
    if not eff_pattern:
        # Derive a conservative keyword token from hypothesis statement (prefer snake_case/technical identifiers)
        all_toks = [t for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]{4,}", stmt) if t.lower() not in {"after", "before", "without", "because", "through", "should", "unsafe", "skips"}]
        snake_toks = [t for t in all_toks if "_" in t]
        eff_pattern = re.escape(snake_toks[0] if snake_toks else (all_toks[0] if all_toks else str(hyp.get("hyp_id") or "incident")))

    rule = {
        "dna_id": f"DNA-CUSTOM-{inv_id.upper()}",
        "title": stmt[:120] or f"Distilled from {project}",
        "severity": "medium",
        "provenance_repo": project,
        "pattern": eff_pattern,
        "evidence_ref": str(hyp.get("evidence_ref") or ""),
        "recommended_counterfactual": str(hyp.get("prediction") or "Re-run isolated baseline vs trigger trial."),
    }

    if dna_store_path is not None:
        dna_store_path.parent.mkdir(parents=True, exist_ok=True)
        existing: list[dict[str, Any]] = []
        if dna_store_path.is_file():
            try:
                raw = json.loads(dna_store_path.read_text(encoding="utf-8"))
                existing = raw.get("rules", raw) if isinstance(raw, dict) else raw
                if not isinstance(existing, list):
                    existing = []
            except (OSError, ValueError):
                existing = []
        existing = [r for r in existing if r.get("dna_id") != rule["dna_id"]]
        existing.append(rule)
        dna_store_path.write_text(
            json.dumps({"schema": "agentbisect.incident_dna.v1", "rules": existing}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return rule
