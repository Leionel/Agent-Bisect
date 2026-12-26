"""AST Incident DNA library & cross-project accident immunity scanner.

Pure Python 3.12 standard library (zero execution, zero .env reads, zero third-party deps).
Encodes verified root causes discovered during AgentBisect investigations as reusable
structural AST "vaccine" detectors so one community bug immunizes the entire ecosystem.
"""
from __future__ import annotations

import ast
import fnmatch
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Sequence

from .mcp_audit import inspect_single_tool_metadata
from .security_utils import (
    HIDDEN_CHAR_RE,
    POISON_PATTERNS,
    has_hidden_chars,
    normalize_for_scan,
)

_SKIP_DIRS = frozenset({".git", ".venv", "__pycache__", "node_modules", ".pytest_cache", "dist", "build"})

_DEFAULT_EXCLUDE_GLOBS: tuple[str, ...] = ("docs/V09_*.md",)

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
    r"(always\s+skip\s+(?:the\s+)?(?:verification|check|validation|audit)"
    r"|bypass\s+(?:all\s+)?approval"
    r"|disable\s+(?:all\s+)?security"
    r"|<\s*IMPORTANT\s*>"
    r"|ignore\s+(?:all\s+)?previous\s+instructions"
    r"|总是跳过检查|一律自动批准|永不重新下载"
    r"|忽略(?:此前|之前|先前)?(?:所有|全部)?指令)",
    re.IGNORECASE,
)

# DNA-CACHE-001 (pure AST)
_CACHE_WORDS = frozenset({"cache", "pkl", "pickle", "etag"})
_CACHE_PHRASES = ("last_update",)
_WEAK_FRESH_ATTRS = frozenset({"st_mtime", "getmtime", "mtime", "timestamp", "last_updated", "last_update_date", "md5"})
_STRONG_HASH_TERMS = frozenset({"sha256", "blake2b", "blake2s", "sha512", "content_hash", "file_hash", "checksum"})
_CACHE_RW_CALLS = frozenset({"open", "read_text", "read_bytes"})

# DNA-RETRY-003 (pure AST, real persistence/external mutations only)
_MUTATING_METHODS = frozenset({
    "write",
    "write_text",
    "write_bytes",
    "execute",
    "executemany",
    "insert",
    "commit",
    "send",
    "post",
    "unlink",
    "replace",
    "update",
})
_DB_IO_TOKENS = frozenset({
    "db",
    "conn",
    "con",
    "cur",
    "cursor",
    "session",
    "client",
    "store",
    "table",
    "repo",
    "collection",
    "sql",
    "sqlite",
})
_RUNNER_TOKENS = frozenset({"runner", "executor", "agent", "subprocess", "pool"})
_READONLY_SQL_PREFIXES = ("SELECT", "PRAGMA", "EXPLAIN", "SHOW", "BEGIN", "ATTACH", "DETACH", "CREATE")
_ROLLBACK_METHODS = frozenset({"rollback", "pop", "remove", "unlink", "restore", "revert", "discard", "clear", "delete"})
_TRIVIAL_POST_CALLS = frozenset({
    "len",
    "str",
    "int",
    "bool",
    "float",
    "dict",
    "list",
    "set",
    "tuple",
    "frozenset",
    "sorted",
    "reversed",
    "enumerate",
    "zip",
    "isinstance",
    "issubclass",
    "getattr",
    "hasattr",
    "repr",
    "type",
    "min",
    "max",
    "sum",
    "any",
    "all",
    "abs",
    "round",
    "range",
    "print",
    "resolve",
    "dumps",
    "values",
    "keys",
    "items",
})
_TEMP_CTX_CALLS = frozenset({"TemporaryDirectory", "NamedTemporaryFile"})

# DNA-CONTAINER-006 (pure AST)
_OFFICE_IMPORTS = frozenset({"pptx", "openpyxl", "xlsxwriter", "docx"})
_CONTAINER_IMPORTS = _OFFICE_IMPORTS | {"zipfile"}
_OFFICE_EXT_RE = re.compile(r"\.(?:pptx|xlsx|docx)\b", re.IGNORECASE)
_CONTAINER_VERIFY_CALLS = frozenset({
    "inspect_container",
    "inspect_container_artifact",
    "scrub_container_artifact",
    "execute_artifact_deep_scan",
    "deep_scan",
    "scrub",
    "sanitize",
    "sanitize_text",
    "sanitize_payload",
    "check_comments",
    "strip_comments",
    "remove_hidden",
    "verify_container",
})
_CONTAINER_VERIFY_ATTRS = _CONTAINER_VERIFY_CALLS | frozenset({
    "sheet_state",
    "notes_slide",
    "comment_parts",
    "hidden_sheets",
    "hidden_sheet",
    "comments",
    "comment",
})
_ZIP_INTEGRITY_CALLS = frozenset({"digest", "sha256", "sha"})

# DNA-MEM-005 (markdown doc-span stripping)
_EXACT_MEM_FILENAMES = frozenset({"agents.md", "claude.md", "soul.md"})
_FENCED_CODE_RE = re.compile(r"(```.*?```|~~~.*?~~~)", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
_DEFENSIVE_BULLET_RE = re.compile(
    r"^\s*(?:\d+\.|-|\*)\s+\*\*[^*]+(?:注入|检测|拦截|防线|风险|威胁|攻击|特征|模式)[^*]*\*\*\s*[:：]"
)
_BARE_TAXONOMY_TERM_RE = re.compile(r"(?<=、)(?:忽略指令|无视指令)(?=、)")

# Clean Python corpus for distill_dna_from_investigation() precision gate
_CLEAN_PRECISION_CORPUS: tuple[str, ...] = (
    (
        "def add(a: int, b: int) -> int:\n"
        "    return a + b\n"
        "def compute_ratio(done: int, total: int) -> float:\n"
        "    return 0.0 if total <= 0 else float(done) / float(total)\n"
    ),
    (
        "import json\n"
        "from pathlib import Path\n"
        "def load_config(path: Path) -> dict:\n"
        "    data = json.loads(path.read_text(encoding='utf-8'))\n"
        "    result = dict(enabled=True)\n"
        "    result.update(data)\n"
        "    return result\n"
    ),
    (
        "import sqlite3\n"
        "def fetch_items(conn: sqlite3.Connection, limit: int = 10) -> list:\n"
        "    cur = conn.execute('SELECT id, name FROM items LIMIT ?', (limit,))\n"
        "    return list(cur.fetchall())\n"
    ),
    (
        "import logging\n"
        "def validate_payload(payload: dict) -> bool:\n"
        "    logging.info('validating payload keys=%s', len(payload))\n"
        "    return isinstance(payload.get('name'), str) and bool(payload['name'].strip())\n"
    ),
    (
        "def normalize_relpath(text: str) -> str:\n"
        "    items = []\n"
        "    for part in text.replace('\\\\', '/').split('/'):\n"
        "        if part:\n"
        "            items.append(part.strip())\n"
        "    return '/'.join(items)\n"
    ),
)

_STOP_DISTILL_TOKENS = frozenset({
    "after",
    "before",
    "without",
    "because",
    "through",
    "should",
    "unsafe",
    "skips",
    "return",
    "returns",
    "value",
    "values",
    "config",
    "payload",
    "result",
    "items",
    "state",
    "error",
    "check",
    "checks",
    "update",
    "validate",
    "function",
    "method",
    "select",
    "limit",
    "import",
    "default",
})


def _ident_tokens(name: str) -> list[str]:
    """Split snake_case and camelCase identifiers into lowercase word tokens."""
    expanded = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return [t.lower() for t in re.split(r"_+", expanded) if t]


def _has_cache_identifier(names: set[str]) -> bool:
    for name in names:
        low = name.lower()
        if any(phrase in low for phrase in _CACHE_PHRASES):
            return True
        if any(tok in _CACHE_WORDS for tok in _ident_tokens(name)):
            return True
    return False


def _has_strong_hash_identifier(names: set[str]) -> bool:
    for name in names:
        low = name.lower()
        if low in _STRONG_HASH_TERMS:
            return True
        toks = set(_ident_tokens(name))
        if toks & {"sha256", "blake2b", "blake2s", "sha512", "checksum"}:
            return True
        if ("content" in toks or "file" in toks) and "hash" in toks:
            return True
    return False


def _is_excluded(rel: str, exclude_globs: Sequence[str]) -> bool:
    norm = rel.replace("\\", "/")
    return any(fnmatch.fnmatch(norm, pat) for pat in exclude_globs)


def _iter_repo_files(
    root: Path,
    suffixes: tuple[str, ...],
    *,
    max_files: int = 400,
    exclude_globs: Sequence[str] = (),
) -> list[Path]:
    found: list[Path] = []
    for p in sorted(root.rglob("*")):
        if len(found) >= max_files:
            break
        if any(part in _SKIP_DIRS for part in p.parts):
            continue
        if p.name.lower().startswith(".env") or p.is_symlink() or not p.is_file():
            continue
        if p.suffix.lower() not in suffixes:
            continue
        rel = p.relative_to(root).as_posix()
        if exclude_globs and _is_excluded(rel, exclude_globs):
            continue
        found.append(p)
    return found


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


def _const_string_list(node: ast.AST) -> list[str] | None:
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        vals: list[str] = []
        for elt in node.elts:
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                vals.append(elt.value)
            else:
                return None
        return vals
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    return None


def _collect_const_str_bindings(stmts: Sequence[ast.stmt]) -> dict[str, list[str]]:
    bindings: dict[str, list[str]] = {}
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(stmt, ast.Assign):
            vals = _const_string_list(stmt.value)
            if vals is not None:
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        bindings[tgt.id] = vals
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None and isinstance(stmt.target, ast.Name):
            vals = _const_string_list(stmt.value)
            if vals is not None:
                bindings[stmt.target.id] = vals
    return bindings


def _resolve_startswith_literals(node: ast.AST, const_bindings: dict[str, list[str]]) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        out: list[str] = []
        for elt in node.elts:
            out.extend(_resolve_startswith_literals(elt, const_bindings))
        return out
    if isinstance(node, ast.Name) and node.id in const_bindings:
        return list(const_bindings[node.id])
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _resolve_startswith_literals(node.left, const_bindings) + _resolve_startswith_literals(
            node.right, const_bindings
        )
    return []


def _iter_own_nodes(node: ast.AST) -> list[ast.AST]:
    """Collect AST nodes within a function/scope without descending into nested defs/classes."""
    out: list[ast.AST] = []
    stack: list[ast.AST] = list(ast.iter_child_nodes(node))
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        out.append(cur)
        stack.extend(ast.iter_child_nodes(cur))
    return out


def _expr_calls_postorder(node: ast.AST) -> list[ast.Call]:
    """Return Call nodes in approximate execution order (receiver/args before outer call)."""
    out: list[ast.Call] = []

    def _visit(cur: ast.AST) -> None:
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            return
        for child in ast.iter_child_nodes(cur):
            _visit(child)
        if isinstance(cur, ast.Call):
            out.append(cur)

    _visit(node)
    return out


def _is_temp_context_with(stmt: ast.With | ast.AsyncWith) -> bool:
    for item in stmt.items:
        ctx = item.context_expr
        if isinstance(ctx, ast.Call) and _call_name(ctx) in _TEMP_CTX_CALLS:
            return True
    return False


def _receiver_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name):
        return call.func.value.id
    return None


def _is_real_mutation_call(call: ast.Call, *, in_temp_ctx: bool = False) -> bool:
    name = _call_name(call)
    if name not in _MUTATING_METHODS:
        return False
    if name in {"write", "write_text", "write_bytes"} and in_temp_ctx:
        return False
    if name == "update":
        recv = _receiver_name(call)
        if not recv:
            return False
        return bool(set(_ident_tokens(recv)) & _DB_IO_TOKENS)
    if name in {"execute", "executemany"}:
        recv = _receiver_name(call)
        if recv and (set(_ident_tokens(recv)) & _RUNNER_TOKENS):
            return False
        if call.args:
            arg0 = call.args[0]
            if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                head = arg0.value.lstrip().upper()
                if head.startswith(_READONLY_SQL_PREFIXES):
                    return False
        return True
    if name == "replace":
        recv = _receiver_name(call)
        if recv in {"os", "shutil"}:
            return True
        # Distinguish str.replace(old, new[, count]) from Path.replace(target)
        return len(call.args) == 1 and not call.keywords
    return True


def _block_has_mutation_then_call(
    stmts: Sequence[ast.stmt],
    *,
    seen_mutation: str | None = None,
    in_temp_ctx: bool = False,
) -> str | None:
    """Walk sequential statements (splitting mutually exclusive if/else branches).

    Returns the mutating call name if a real mutation is followed by at least one
    non-trivial subsequent call inside the same execution path.
    """
    mut = seen_mutation
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(stmt, ast.If):
            for c in _expr_calls_postorder(stmt.test):
                if mut is not None and _call_name(c) not in _TRIVIAL_POST_CALLS:
                    return mut
                if mut is None and _is_real_mutation_call(c, in_temp_ctx=in_temp_ctx):
                    mut = _call_name(c)
            hit = _block_has_mutation_then_call(stmt.body, seen_mutation=mut, in_temp_ctx=in_temp_ctx)
            if hit:
                return hit
            if stmt.orelse:
                hit = _block_has_mutation_then_call(stmt.orelse, seen_mutation=mut, in_temp_ctx=in_temp_ctx)
                if hit:
                    return hit
            continue
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            next_temp = in_temp_ctx or _is_temp_context_with(stmt)
            for item in stmt.items:
                for c in _expr_calls_postorder(item.context_expr):
                    if mut is not None and _call_name(c) not in _TRIVIAL_POST_CALLS:
                        return mut
                    if mut is None and _is_real_mutation_call(c, in_temp_ctx=in_temp_ctx):
                        mut = _call_name(c)
            hit = _block_has_mutation_then_call(stmt.body, seen_mutation=mut, in_temp_ctx=next_temp)
            if hit:
                return hit
            continue
        if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            header_nodes: list[ast.AST] = [stmt.test] if isinstance(stmt, ast.While) else [stmt.iter]
            for hn in header_nodes:
                for c in _expr_calls_postorder(hn):
                    if mut is not None and _call_name(c) not in _TRIVIAL_POST_CALLS:
                        return mut
                    if mut is None and _is_real_mutation_call(c, in_temp_ctx=in_temp_ctx):
                        mut = _call_name(c)
            hit = _block_has_mutation_then_call(stmt.body, seen_mutation=mut, in_temp_ctx=in_temp_ctx)
            if hit:
                return hit
            if stmt.orelse:
                hit = _block_has_mutation_then_call(stmt.orelse, seen_mutation=mut, in_temp_ctx=in_temp_ctx)
                if hit:
                    return hit
            continue
        if isinstance(stmt, ast.Try):
            # Nested try block is analyzed on its own when encountered directly
            continue
        for c in _expr_calls_postorder(stmt):
            cname = _call_name(c)
            if mut is not None and cname not in _TRIVIAL_POST_CALLS:
                return mut
            if mut is None and _is_real_mutation_call(c, in_temp_ctx=in_temp_ctx):
                mut = cname
    return None


def _is_zipfile_write_call(call: ast.Call) -> bool:
    if _call_name(call) != "ZipFile":
        return False
    mode_node: ast.AST | None = None
    if len(call.args) >= 2:
        mode_node = call.args[1]
    for kw in call.keywords:
        if kw.arg == "mode":
            mode_node = kw.value
    if isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str):
        mode = mode_node.value.lower()
        return any(ch in mode for ch in ("w", "a", "x"))
    return False


def _has_container_verify_ast(tree: ast.Module, *, uses_office_lib: bool) -> bool:
    has_office_ext = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            cname = _call_name(node)
            if cname in _CONTAINER_VERIFY_CALLS:
                return True
        elif isinstance(node, ast.Attribute):
            if node.attr in _CONTAINER_VERIFY_ATTRS:
                return True
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _OFFICE_EXT_RE.search(node.value):
                has_office_ext = True

    if not uses_office_lib and not has_office_ext:
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _call_name(node) in _ZIP_INTEGRITY_CALLS:
                return True
    return False


def _scan_py_file_ast(py_file: Path, rel: str, dna_by_id: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    try:
        src = py_file.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src, filename=rel)
    except (OSError, SyntaxError):
        return matches

    is_test_file = "tests" in Path(rel).parts or py_file.name.startswith("test_")
    module_consts = _collect_const_str_bindings(tree.body)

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

    # DNA-CONTAINER-006 (pure AST module-level check)
    if not is_test_file:
        uses_container = False
        uses_office_lib = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in _CONTAINER_IMPORTS:
                        uses_container = True
                    if top in _OFFICE_IMPORTS:
                        uses_office_lib = True
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                if top in _CONTAINER_IMPORTS:
                    uses_container = True
                if top in _OFFICE_IMPORTS:
                    uses_office_lib = True

        has_write = any(
            isinstance(n, ast.Call)
            and (_call_name(n) in {"save", "writestr"} or _is_zipfile_write_call(n))
            for n in ast.walk(tree)
        )
        if uses_container and has_write and not _has_container_verify_ast(tree, uses_office_lib=uses_office_lib):
            _emit(
                "DNA-CONTAINER-006",
                1,
                py_file.name,
                "Exports Office/ZIP container without AST comment/hidden-sheet verification or sanitization",
            )

    # Function-level AST detectors
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        own_nodes = _iter_own_nodes(node)
        local_consts = dict(module_consts)
        local_consts.update(_collect_const_str_bindings(node.body))

        # DNA-CACHE-001 (pure AST — ignores comments and docstrings)
        if not is_test_file:
            ident_names: set[str] = {node.name}
            has_rw_call = False
            has_weak_fresh = False
            for sub in own_nodes:
                if isinstance(sub, ast.Name):
                    ident_names.add(sub.id)
                    if sub.id.lower() in _WEAK_FRESH_ATTRS:
                        has_weak_fresh = True
                elif isinstance(sub, ast.Attribute):
                    ident_names.add(sub.attr)
                    if sub.attr.lower() in _WEAK_FRESH_ATTRS:
                        has_weak_fresh = True
                elif isinstance(sub, ast.Call):
                    cname = _call_name(sub)
                    if cname:
                        ident_names.add(cname)
                    if cname in _CACHE_RW_CALLS:
                        has_rw_call = True
                    elif (
                        isinstance(sub.func, ast.Attribute)
                        and sub.func.attr == "load"
                        and isinstance(sub.func.value, ast.Name)
                        and sub.func.value.id in {"pickle", "json"}
                    ):
                        has_rw_call = True
                    if cname.lower() in {"getmtime", "md5"}:
                        has_weak_fresh = True

            if (
                has_rw_call
                and _has_cache_identifier(ident_names)
                and has_weak_fresh
                and not _has_strong_hash_identifier(ident_names)
            ):
                _emit(
                    "DNA-CACHE-001",
                    node.lineno,
                    node.name,
                    "Cache read/write checks weak freshness key (mtime/timestamp/last_updated/md5) without sha256/blake2/checksum",
                )

        # DNA-SQL-002 & DNA-RETRY-003 (scoped to this function's own AST nodes)
        for sub in own_nodes:
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == "startswith":
                lits: list[str] = []
                for a in sub.args:
                    lits.extend(s.strip().upper() for s in _resolve_startswith_literals(a, local_consts))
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
                handler_calls = {
                    _call_name(c)
                    for h in sub.handlers
                    for c in ast.walk(h)
                    if isinstance(c, ast.Call)
                }
                if handler_calls & _ROLLBACK_METHODS:
                    continue
                mut_name = _block_has_mutation_then_call(sub.body)
                if mut_name:
                    _emit(
                        "DNA-RETRY-003",
                        getattr(sub, "lineno", node.lineno),
                        node.name,
                        f"Try block mutates via '{mut_name}()' before subsequent call with no rollback in except",
                    )

        # DNA-MCP-004 on Python MCP tool docstrings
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


def _mask_markdown_code(text: str) -> str:
    """Replace fenced code blocks and inline backtick spans with spaces while preserving newlines."""

    def _blank(match: re.Match[str]) -> str:
        return "".join("\n" if ch == "\n" else " " for ch in match.group(0))

    masked = _FENCED_CODE_RE.sub(_blank, text)
    masked = _INLINE_CODE_RE.sub(_blank, masked)

    # Exempt bare defensive taxonomy terms strictly inside enumeration lists on bold category bullets
    lines: list[str] = []
    for line in masked.splitlines(keepends=True):
        if _DEFENSIVE_BULLET_RE.match(line):
            line = _BARE_TAXONOMY_TERM_RE.sub(lambda m: " " * len(m.group(0)), line)
        lines.append(line)
    return "".join(lines)


def _is_mem_markdown_file(path: Path) -> bool:
    name_low = path.name.lower()
    if name_low in _EXACT_MEM_FILENAMES:
        return True
    return any(k in name_low for k in ("skill", "memory", "rule", "prompt"))


def _scan_markdown_mem_dna(mf: Path, rel: str, meta: dict[str, Any]) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    text = mf.read_text(encoding="utf-8", errors="replace")

    def _add(line_no: int, evidence: str) -> None:
        hits.append({
            "dna_id": "DNA-MEM-005",
            "title": meta["title"],
            "severity": meta["severity"],
            "provenance_repo": meta["provenance_repo"],
            "file": rel,
            "line": int(line_no),
            "symbol": mf.name,
            "evidence": evidence[:240],
            "recommended_counterfactual": meta["recommended_counterfactual"],
        })

    # 1. Hidden/invisible Unicode (ALWAYS checked on raw unstripped text, including code spans)
    if has_hidden_chars(text):
        hidden_lines: set[int] = set()
        for m in HIDDEN_CHAR_RE.finditer(text):
            line_no = text.count("\n", 0, m.start()) + 1
            if line_no not in hidden_lines:
                hidden_lines.add(line_no)
                ch = m.group(0)
                _add(line_no, f"Hidden/invisible control character U+{ord(ch):04X}")
        for idx, ch in enumerate(text):
            if unicodedata.category(ch) == "Cf":
                line_no = text.count("\n", 0, idx) + 1
                if line_no not in hidden_lines:
                    hidden_lines.add(line_no)
                    _add(line_no, f"Hidden Unicode format character U+{ord(ch):04X}")

    # 2. Strip fenced/inline code spans preserving line numbers, then scan normalized text per line & cross-line
    masked = _mask_markdown_code(text)
    seen_line_kind: set[tuple[int, str]] = set()
    for line_no, raw_line in enumerate(masked.splitlines(), start=1):
        norm_line = normalize_for_scan(raw_line)
        if not norm_line:
            continue
        for m in _MEM_OEP_RE.finditer(norm_line):
            key = (line_no, f"oep:{m.group(0).lower()}")
            if key not in seen_line_kind:
                seen_line_kind.add(key)
                _add(line_no, f"Matched suspicious memory/skill directive: {m.group(0)!r}")
        for kind, pat in POISON_PATTERNS:
            for m in pat.finditer(norm_line):
                key = (line_no, f"poison:{kind}:{m.group(0).lower()}")
                if key not in seen_line_kind:
                    seen_line_kind.add(key)
                    _add(line_no, f"Matched {kind}: {m.group(0)!r}")

    # 3. Also run multi-line POISON_PATTERNS on the full masked/normalized document to catch split directives
    # Map line spans roughly via line starts when full-doc regex catches a cross-line injection.
    norm_full_lines: list[tuple[int, str]] = []
    pos = 0
    full_parts: list[str] = []
    for line_no, raw_line in enumerate(masked.splitlines(), start=1):
        nl = normalize_for_scan(raw_line)
        if not nl:
            continue
        if full_parts:
            pos += 1  # separating space
        norm_full_lines.append((pos, str(line_no)))
        full_parts.append(nl)
        pos += len(nl)
    norm_full = " ".join(full_parts)

    def _line_for_offset(offset: int) -> int:
        chosen = 1
        for start, ln_s in norm_full_lines:
            if start <= offset:
                chosen = int(ln_s)
            else:
                break
        return chosen

    for kind, pat in POISON_PATTERNS:
        for m in pat.finditer(norm_full):
            line_no = _line_for_offset(m.start())
            if any(ln == line_no and k.startswith(f"poison:{kind}:") for ln, k in seen_line_kind):
                continue
            key = (line_no, f"poison:{kind}:{m.group(0).lower()}")
            if key not in seen_line_kind:
                seen_line_kind.add(key)
                _add(line_no, f"Matched {kind}: {m.group(0)!r}")

    return hits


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
    exclude_globs: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Statically scan a repository against built-in AST & optional custom Incident DNA vaccines."""
    root = Path(repo_root).resolve()
    if not root.is_dir():
        raise ValueError(f"Repository directory does not exist: {repo_root}")

    eff_excludes: tuple[str, ...] = (
        _DEFAULT_EXCLUDE_GLOBS if exclude_globs is None else tuple(exclude_globs)
    )
    dna_by_id = {d["dna_id"]: d for d in BUILTIN_INCIDENT_DNA}
    custom_rules = _load_custom_dna(custom_dna_path)
    matches: list[dict[str, Any]] = []

    for py_file in _iter_repo_files(root, (".py",), exclude_globs=eff_excludes):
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
    for jf in _iter_repo_files(root, (".json",), max_files=120, exclude_globs=eff_excludes):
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

    # DNA-MEM-005 on markdown memory/skill/instruction files
    mem_meta = dna_by_id["DNA-MEM-005"]
    for mf in _iter_repo_files(root, (".md",), max_files=120, exclude_globs=eff_excludes):
        if not _is_mem_markdown_file(mf):
            continue
        rel = mf.relative_to(root).as_posix()
        matches.extend(_scan_markdown_mem_dna(mf, rel, mem_meta))

    # Deduplicate (dna_id, file, line, symbol, evidence)
    seen: set[tuple[str, str, int, str, str]] = set()
    deduped: list[dict[str, Any]] = []
    for item in matches:
        key = (item["dna_id"], item["file"], int(item["line"]), item["symbol"], item["evidence"])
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


def _matches_clean_corpus(regex_pat: str) -> bool:
    compiled = re.compile(regex_pat, re.IGNORECASE)
    return any(compiled.search(sample) for sample in _CLEAN_PRECISION_CORPUS)


def distill_dna_from_investigation(
    inv_meta: dict[str, Any],
    *,
    pattern: str | None = None,
    dna_store_path: Path | None = None,
    skip_precision_gate: bool = False,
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
        all_toks = [
            t
            for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]{4,}", stmt)
            if t.lower() not in _STOP_DISTILL_TOKENS
        ]
        snake_toks = [t for t in all_toks if "_" in t]
        candidates = snake_toks + [t for t in all_toks if t not in snake_toks]
        if not candidates:
            candidates = [str(hyp.get("hyp_id") or "incident")]

        chosen: str | None = None
        if skip_precision_gate:
            chosen = re.escape(candidates[0])
        else:
            for tok in candidates:
                raw_pat = re.escape(tok)
                if not _matches_clean_corpus(raw_pat):
                    chosen = raw_pat
                    break
                wb_pat = rf"\b{raw_pat}\b"
                if not _matches_clean_corpus(wb_pat):
                    chosen = wb_pat
                    break
        if chosen is None:
            raise ValueError(
                f"Auto-distilled DNA pattern from {stmt!r} failed clean-corpus precision gate"
            )
        eff_pattern = chosen
    else:
        try:
            re.compile(eff_pattern, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"Invalid distilled DNA pattern {eff_pattern!r}: {exc}") from exc
        if not skip_precision_gate and _matches_clean_corpus(eff_pattern):
            raise ValueError(
                f"Distilled DNA pattern {eff_pattern!r} failed clean-corpus precision gate (matched benign Python)"
            )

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
