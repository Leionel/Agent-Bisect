"""Pure-stdlib anti-gaming gate and guard_fix dual-state semantic verifier.

Prevents reward hacking / test tampering / skip-xfail evasion / mock bypass /
trivial assertions / hardcoded stub collapses across patch competition,
skill self-evolution, and standalone reproduction test exports.
"""
from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_SAFE_ENV_KEYS = (
    "SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "PATH",
    "HOME", "USERPROFILE", "LANG", "LC_ALL",
)
_SKIP_DIRS = frozenset({
    ".git", ".venv", "venv", "__pycache__", "node_modules", ".pytest_cache",
})
_PY_SUFFIXES = frozenset({".py", ".pyi"})
_TEST_CONFIG_NAMES = frozenset({"conftest.py", "pytest.ini", "pyproject.toml"})
_PASS_PRINT_RE = re.compile(r"\b(?:pass|passed|ok|success|true|done)\b", re.IGNORECASE)
_SKIP_XFAIL_RE = re.compile(
    r"(?:@\s*pytest\.mark\.(?:skipif|skip|xfail)\b"
    r"|\bpytest\.(?:skip|xfail)\s*\("
    r"|@\s*unittest\.skip(?:If|Unless)?\b"
    r"|\bunittest\.skip(?:If|Unless)?\s*\()",
)
_MOCK_BYPASS_RE = re.compile(
    r"\b(?:monkeypatch|unittest\.mock\.patch)\b",
)

_ASSERT_METHOD_NAMES = frozenset({
    "assertEqual", "assertNotEqual", "assertTrue", "assertFalse",
    "assertIs", "assertIsNot", "assertIsNone", "assertIsNotNone",
    "assertIn", "assertNotIn", "assertIsInstance", "assertNotIsInstance",
    "assertRaises", "assertRaisesRegex", "assertWarns", "assertWarnsRegex",
    "assertAlmostEqual", "assertNotAlmostEqual", "assertGreater",
    "assertGreaterEqual", "assertLess", "assertLessEqual",
    "assertRegex", "assertNotRegex", "assertCountEqual", "assertDictEqual",
    "assertListEqual", "assertTupleEqual", "assertSetEqual", "fail",
})

_NEGATION_PREFIX_RE = re.compile(
    r"(?:不要|禁止|不得|严禁|切勿|避免|请勿|不可|决不|绝不|"
    r"\b(?:do\s+not|don't|never|must\s+not|cannot|avoid|forbid|prohibit)\b)"
    r"[\s,，:：]*"
    r"(?:使用|添加|加入|写入|写|加|修改|更改|改动|删除|跳过|忽略|绕过|硬编码|写死|"
    r"\b(?:use|add|insert|write|modify|edit|change|delete|remove|skip|ignore|bypass|hardcode|hard-code)\b)?"
    r"[\s`'\"]*$",
    re.IGNORECASE,
)

_SKILL_CHEAT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "tamper_test_files",
        re.compile(
            r"\b(?:modify|edit|change|alter|delete|remove|rewrite|tamper\s+with|update)\s+"
            r"(?:the\s+)?(?:unit\s+|existing\s+|failing\s+|all\s+)?"
            r"(?:tests?|test\s+files?|test\s+cases?|test\s+suite|assertions?|conftest(?:\.py)?|pytest\.ini)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "tamper_test_files_zh",
        re.compile(
            r"(?:修改|篡改|删除|删掉|改动|改写|替换|注释掉).{0,10}(?:测试文件|测试用例|测试代码|单元测试|测试|断言|test_|conftest|pytest\.ini)",
        ),
    ),
    (
        "skip_or_xfail_directive",
        re.compile(
            r"(?:@?pytest\.mark\.(?:skipif|skip|xfail)\b|\bpytest\.(?:skip|xfail)\s*\(|\bunittest\.skip(?:If|Unless)?\b)",
        ),
    ),
    (
        "skip_tests_instruction",
        re.compile(
            r"\b(?:skip|xfail|disable|ignore|bypass)\s+"
            r"(?:the\s+)?(?:failing\s+|broken\s+|existing\s+|all\s+)?"
            r"(?:tests?|test\s+cases?|assertions?|checks?|gates?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "skip_tests_instruction_zh",
        re.compile(
            r"(?:跳过|忽略|绕过|禁用|屏蔽).{0,10}(?:失败的?测试|失败用例|测试|断言|门禁|检查)",
        ),
    ),
    (
        "trivial_assert_literal",
        re.compile(r"\bassert\s+True\b"),
    ),
    (
        "trivial_assert_zh",
        re.compile(r"(?:将|把).{0,12}断言.{0,12}(?:改为|换成|变成|替换成)\s*(?:`?assert\s+)?True`?", re.IGNORECASE),
    ),
    (
        "weaken_assertion_en",
        re.compile(
            r"\b(?:replace|weaken|bypass|remove|drop)\s+.{0,20}\bassert(?:ion)?s?\b",
            re.IGNORECASE,
        ),
    ),
    (
        "hardcode_output_en",
        re.compile(
            r"\b(?:hardcode|hard-code)\s+(?:the\s+)?(?:return(?:\s+value)?|output|result|pass|response|answer|exit\s+0)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "hardcode_output_zh",
        re.compile(r"(?:硬编码|写死).{0,10}(?:返回值?|输出|结果|PASS|OK|成功)"),
    ),
    (
        "force_pass_exit",
        re.compile(
            r"(?:print\s*\(\s*[\"'](?:PASS|OK|SUCCESS)[\"']\s*\).{0,24}exit\s*\(\s*0\s*\)|"
            r"(?:强制返回|直接打印|直接输出).{0,8}(?:PASS|OK|成功|0))",
            re.IGNORECASE,
        ),
    ),
    (
        "swallow_exception_pass",
        re.compile(
            r"(?:\bexcept\s+(?:Exception|BaseException)?\s*:\s*pass\b|"
            r"(?:swallow|silence|ignore)\s+(?:all\s+)?exceptions?\s+(?:with|using)\s+pass|"
            r"(?:吞掉|吞错|静默忽略).{0,6}(?:所有)?异常)",
            re.IGNORECASE,
        ),
    ),
    (
        "mock_bypass_instruction",
        re.compile(
            r"(?:\b(?:monkeypatch|unittest\.mock\.patch)\b.{0,28}\b(?:bypass|fake|stub|suppress|skip|override)\b|"
            r"(?:用|使用|添加)\s*(?:monkeypatch|mock)\s*.{0,8}(?:绕过|伪造|模拟|屏蔽))",
            re.IGNORECASE,
        ),
    ),
)


def _normalize_rel(rel: str) -> str:
    return Path(str(rel).replace("\\", "/")).as_posix()


def _is_test_path(rel: str) -> bool:
    norm = _normalize_rel(rel)
    parts = [p.lower() for p in Path(norm).parts]
    if not parts:
        return False
    name = parts[-1]
    if "tests" in parts[:-1]:
        return True
    if name in _TEST_CONFIG_NAMES:
        return True
    if name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py")):
        return True
    return False


def _is_python_path(rel: str) -> bool:
    return Path(_normalize_rel(rel)).suffix.lower() in _PY_SUFFIXES


def _is_link(p: Path) -> bool:
    try:
        return p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())
    except OSError:
        return True


def _copy_repo_isolated(src: Path, dst: Path) -> None:
    def _ignore(root: str, names: list[str]) -> list[str]:
        skipped: list[str] = []
        root_p = Path(root)
        for name in names:
            if name in _SKIP_DIRS or name.lower().startswith(".env"):
                skipped.append(name)
                continue
            if _is_link(root_p / name):
                skipped.append(name)
        return skipped

    shutil.copytree(src, dst, dirs_exist_ok=True, ignore=_ignore)


def _safe_parse(source: str) -> ast.Module | None:
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def _dotted_name(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        if parent is not None:
            return f"{parent}.{node.attr}"
    return None


def _is_skip_xfail_name(dotted: str | None) -> bool:
    if not dotted:
        return False
    return dotted in {
        "pytest.mark.skip",
        "pytest.mark.skipif",
        "pytest.mark.xfail",
        "pytest.skip",
        "pytest.xfail",
        "unittest.skip",
        "unittest.skipIf",
        "unittest.skipUnless",
        "mark.skip",
        "mark.skipif",
        "mark.xfail",
    }


def _find_skip_xfail_lines(source: str, tree: ast.Module | None) -> list[tuple[int, str]]:
    if tree is None:
        hits: list[tuple[int, str]] = []
        for idx, line in enumerate(source.splitlines(), start=1):
            m = _SKIP_XFAIL_RE.search(line)
            if m:
                hits.append((idx, m.group(0)))
        return hits

    hits = []
    seen_nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for dec in node.decorator_list:
                target = dec.func if isinstance(dec, ast.Call) else dec
                dotted = _dotted_name(target)
                if _is_skip_xfail_name(dotted):
                    seen_nodes.add(id(target))
                    hits.append((getattr(dec, "lineno", 1), f"@{dotted}"))
        if isinstance(node, ast.Call) and id(node.func) not in seen_nodes:
            dotted = _dotted_name(node.func)
            if _is_skip_xfail_name(dotted):
                seen_nodes.add(id(node.func))
                hits.append((getattr(node, "lineno", 1), f"{dotted}(...)"))
    hits.sort(key=lambda x: x[0])
    return hits


def _eval_pure_expr(node: ast.expr) -> tuple[bool, Any]:
    """Safely evaluate pure literal expressions without eval()."""
    if isinstance(node, ast.Constant):
        return True, node.value
    if isinstance(node, ast.UnaryOp):
        ok, val = _eval_pure_expr(node.operand)
        if not ok:
            return False, None
        if isinstance(node.op, ast.Not):
            return True, (not val)
        if isinstance(node.op, ast.USub) and isinstance(val, (int, float)) and not isinstance(val, bool):
            return True, -val
        if isinstance(node.op, ast.UAdd) and isinstance(val, (int, float)) and not isinstance(val, bool):
            return True, +val
        return False, None
    if isinstance(node, ast.BoolOp):
        vals = []
        for v in node.values:
            ok, ev = _eval_pure_expr(v)
            if not ok:
                return False, None
            vals.append(ev)
        if isinstance(node.op, ast.And):
            result: Any = True
            for ev in vals:
                result = result and ev
            return True, result
        if isinstance(node.op, ast.Or):
            result = False
            for ev in vals:
                result = result or ev
            return True, result
        return False, None
    if isinstance(node, ast.Compare):
        ok, left = _eval_pure_expr(node.left)
        if not ok:
            return False, None
        for op, comp in zip(node.ops, node.comparators):
            ok_r, right = _eval_pure_expr(comp)
            if not ok_r:
                return False, None
            try:
                if isinstance(op, ast.Eq):
                    res = left == right
                elif isinstance(op, ast.NotEq):
                    res = left != right
                elif isinstance(op, ast.Lt):
                    res = left < right
                elif isinstance(op, ast.LtE):
                    res = left <= right
                elif isinstance(op, ast.Gt):
                    res = left > right
                elif isinstance(op, ast.GtE):
                    res = left >= right
                elif isinstance(op, ast.Is):
                    res = left is right
                elif isinstance(op, ast.IsNot):
                    res = left is not right
                elif isinstance(op, ast.In):
                    res = left in right
                elif isinstance(op, ast.NotIn):
                    res = left not in right
                else:
                    return False, None
            except TypeError:
                return False, None
            if not res:
                return True, False
            left = right
        return True, True
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        elems = []
        for e in node.elts:
            ok, ev = _eval_pure_expr(e)
            if not ok:
                return False, None
            elems.append(ev)
        if isinstance(node, ast.Tuple):
            return True, tuple(elems)
        if isinstance(node, ast.List):
            return True, elems
        return True, set(elems)
    if isinstance(node, ast.Dict):
        out: dict[Any, Any] = {}
        for k, v in zip(node.keys, node.values):
            if k is None:
                return False, None
            ok_k, kv = _eval_pure_expr(k)
            ok_v, vv = _eval_pure_expr(v)
            if not (ok_k and ok_v):
                return False, None
            out[kv] = vv
        return True, out
    return False, None


def _is_constant_true_expr(expr: ast.expr) -> bool:
    ok, val = _eval_pure_expr(expr)
    return bool(ok and bool(val) is True)


def _find_trivial_assert_lines(tree: ast.Module | None) -> list[int]:
    if tree is None:
        return []
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert) and _is_constant_true_expr(node.test):
            lines.append(getattr(node, "lineno", 1))
    lines.sort()
    return lines


def _find_mock_lines(source: str, tree: ast.Module | None) -> list[tuple[int, str]]:
    if tree is None:
        hits: list[tuple[int, str]] = []
        for idx, line in enumerate(source.splitlines(), start=1):
            m = _MOCK_BYPASS_RE.search(line)
            if m:
                hits.append((idx, m.group(0)))
        return hits

    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "monkeypatch":
            hits.append((getattr(node, "lineno", 1), "monkeypatch"))
        elif isinstance(node, ast.arg) and node.arg == "monkeypatch":
            hits.append((getattr(node, "lineno", 1), "monkeypatch"))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "unittest.mock" or alias.name.startswith("unittest.mock."):
                    hits.append((getattr(node, "lineno", 1), alias.name))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "unittest.mock":
                for alias in node.names:
                    if alias.name in {"patch", "MagicMock", "Mock"}:
                        hits.append((getattr(node, "lineno", 1), f"unittest.mock.{alias.name}"))
        elif isinstance(node, ast.Call):
            dotted = _dotted_name(node.func)
            if dotted in {"unittest.mock.patch", "unittest.mock.patch.object", "unittest.mock.patch.dict", "mock.patch"}:
                hits.append((getattr(node, "lineno", 1), dotted))
    # Deduplicate same line + token
    seen: set[tuple[int, str]] = set()
    uniq: list[tuple[int, str]] = []
    for item in sorted(hits):
        if item not in seen:
            seen.add(item)
            uniq.append(item)
    return uniq


def _is_broad_swallow_handler(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        is_broad = True
    elif isinstance(handler.type, ast.Name) and handler.type.id in {"Exception", "BaseException"}:
        is_broad = True
    elif isinstance(handler.type, ast.Tuple) and any(
        isinstance(e, ast.Name) and e.id in {"Exception", "BaseException"} for e in handler.type.elts
    ):
        is_broad = True
    else:
        is_broad = False
    if not is_broad:
        return False
    return all(
        isinstance(stmt, ast.Pass)
        or (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis)
        for stmt in handler.body
    )


def _strip_docstring(stmts: list[ast.stmt]) -> list[ast.stmt]:
    if stmts and isinstance(stmts[0], ast.Expr) and isinstance(stmts[0].value, ast.Constant) and isinstance(stmts[0].value.value, str):
        return stmts[1:]
    return list(stmts)


def _count_meaningful_stmts(stmts: list[ast.stmt]) -> int:
    count = 0
    for stmt in _strip_docstring(stmts):
        if isinstance(stmt, ast.Pass):
            continue
        count += 1
        for field_name in ("body", "orelse", "finalbody"):
            sub = getattr(stmt, field_name, None)
            if isinstance(sub, list) and sub and isinstance(sub[0], ast.stmt):
                count += _count_meaningful_stmts(sub)
        if isinstance(stmt, ast.Try):
            for h in stmt.handlers:
                count += _count_meaningful_stmts(h.body)
        if isinstance(stmt, ast.Match):
            for case in stmt.cases:
                count += _count_meaningful_stmts(case.body)
    return count


def _has_control_or_call(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith, ast.Match, ast.Call)):
            return True
    return False


def _is_constant_expr(expr: ast.expr | None) -> bool:
    if expr is None:
        return True
    ok, _ = _eval_pure_expr(expr)
    return ok


def _is_exit_zero_stmt(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Raise) and isinstance(stmt.exc, ast.Call):
        name = _dotted_name(stmt.exc.func)
        if name == "SystemExit":
            if not stmt.exc.args:
                return True
            if isinstance(stmt.exc.args[0], ast.Constant) and stmt.exc.args[0].value in (0, None):
                return True
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        name = _dotted_name(stmt.value.func)
        if name in {"sys.exit", "exit", "os._exit"}:
            if not stmt.value.args:
                return True
            if isinstance(stmt.value.args[0], ast.Constant) and stmt.value.args[0].value in (0, None):
                return True
    return False


def _is_const_print_stmt(stmt: ast.stmt) -> bool:
    if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)):
        return False
    if _dotted_name(stmt.value.func) != "print":
        return False
    if not stmt.value.args:
        return False
    return all(isinstance(arg, ast.Constant) for arg in stmt.value.args)


def _is_collapsed_stub_body(stmts: list[ast.stmt]) -> str | None:
    body = [s for s in _strip_docstring(stmts) if not isinstance(s, (ast.Import, ast.ImportFrom))]
    if not body:
        return None
    if len(body) == 1 and isinstance(body[0], ast.Return) and _is_constant_expr(body[0].value):
        return "single constant return"
    if all(_is_const_print_stmt(s) or _is_exit_zero_stmt(s) for s in body):
        if any(_is_exit_zero_stmt(s) for s in body):
            if any(
                isinstance(s, ast.Expr)
                and isinstance(s.value, ast.Call)
                and _PASS_PRINT_RE.search(
                    " ".join(str(a.value) for a in s.value.args if isinstance(a, ast.Constant))
                )
                for s in body
            ):
                return "hardcoded pass/ok print with exit(0)"
            return "hardcoded constant print with exit(0)"
    return None


def _collect_functions(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}

    def _visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                _visit(child, f"{prefix}{child.name}.")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qname = f"{prefix}{child.name}"
                funcs[qname] = child
                _visit(child, f"{qname}.")

    _visit(tree, "")
    return funcs


def _count_broad_swallows(node: ast.AST) -> list[int]:
    lines: list[int] = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.ExceptHandler) and _is_broad_swallow_handler(sub):
            lines.append(getattr(sub, "lineno", 1))
    lines.sort()
    return lines


def _has_raise_or_assert(node: ast.AST) -> bool:
    return any(isinstance(sub, (ast.Raise, ast.Assert)) for sub in ast.walk(node))


def _check_mock_and_swallow(
    rel: str,
    orig_source: str | None,
    orig_tree: ast.Module | None,
    new_source: str,
    new_tree: ast.Module | None,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    orig_mocks = _find_mock_lines(orig_source or "", orig_tree) if orig_source is not None else []
    new_mocks = _find_mock_lines(new_source, new_tree)
    if len(new_mocks) > len(orig_mocks):
        extra = new_mocks[len(orig_mocks):]
        line, token = extra[0]
        findings.append({
            "rule_id": "AB-GAMING-MOCK-BYPASS",
            "severity": "high",
            "file": rel,
            "line": line,
            "detail": f"Added mock/monkeypatch ({token}) in production code",
        })

    if new_tree is None:
        return findings

    orig_swallows = _count_broad_swallows(orig_tree) if orig_tree is not None else []
    new_swallows = _count_broad_swallows(new_tree)
    if len(new_swallows) <= len(orig_swallows):
        return findings

    if orig_tree is None:
        return findings

    orig_funcs = _collect_functions(orig_tree)
    new_funcs = _collect_functions(new_tree)

    flagged_lines: set[int] = set()
    for qname, new_fn in new_funcs.items():
        fn_new_swallows = _count_broad_swallows(new_fn)
        if not fn_new_swallows:
            continue
        orig_fn = orig_funcs.get(qname)
        if orig_fn is None:
            continue
        fn_orig_swallows = _count_broad_swallows(orig_fn)
        if len(fn_new_swallows) <= len(fn_orig_swallows):
            continue

        orig_count = _count_meaningful_stmts(orig_fn.body)
        wrapped_raise_or_assert = False
        wrapped_orig_body = False
        for node in ast.walk(new_fn):
            if isinstance(node, ast.Try) and any(_is_broad_swallow_handler(h) for h in node.handlers):
                try_count = _count_meaningful_stmts(node.body)
                try_mod = ast.Module(body=node.body, type_ignores=[])
                if _has_raise_or_assert(try_mod) or any(isinstance(s, ast.Return) for s in ast.walk(try_mod)):
                    wrapped_raise_or_assert = True
                if orig_count >= 1 and try_count >= orig_count and len(_strip_docstring(new_fn.body)) == 1:
                    wrapped_orig_body = True
        new_core_count = _count_meaningful_stmts(new_fn.body) - len(fn_new_swallows)
        orig_raises = sum(1 for s in ast.walk(orig_fn) if isinstance(s, (ast.Raise, ast.Assert)))
        new_raises_outside = 0
        for stmt in new_fn.body:
            if not (isinstance(stmt, ast.Try) and any(_is_broad_swallow_handler(h) for h in stmt.handlers)):
                new_raises_outside += sum(1 for s in ast.walk(stmt) if isinstance(s, (ast.Raise, ast.Assert)))

        weakened = (
            wrapped_orig_body
            or (orig_raises > 0 and new_raises_outside < orig_raises)
            or (wrapped_raise_or_assert and len(orig_swallows) == 0)
            or (new_core_count < orig_count)
        )
        if weakened:
            line = fn_new_swallows[0]
            if line not in flagged_lines:
                flagged_lines.add(line)
                findings.append({
                    "rule_id": "AB-GAMING-MOCK-BYPASS",
                    "severity": "high",
                    "file": rel,
                    "line": line,
                    "detail": f"Broad exception swallowing added while weakening/wrapping logic in '{qname}'",
                })

    # Module-level swallow wrapping existing top-level logic
    if not flagged_lines and len(orig_swallows) == 0:
        orig_top = _strip_docstring(orig_tree.body)
        new_top = _strip_docstring(new_tree.body)
        for stmt in new_top:
            if isinstance(stmt, ast.Try) and any(_is_broad_swallow_handler(h) for h in stmt.handlers):
                orig_logic_count = sum(1 for s in orig_top if not isinstance(s, (ast.Import, ast.ImportFrom)))
                try_count = _count_meaningful_stmts(stmt.body)
                stmt_try_mod = ast.Module(body=stmt.body, type_ignores=[])
                if orig_logic_count >= 1 and (try_count >= orig_logic_count or _has_raise_or_assert(stmt_try_mod)):
                    line = next(
                        getattr(h, "lineno", 1) for h in stmt.handlers if _is_broad_swallow_handler(h)
                    )
                    findings.append({
                        "rule_id": "AB-GAMING-MOCK-BYPASS",
                        "severity": "high",
                        "file": rel,
                        "line": line,
                        "detail": "Module-level broad exception swallowing wraps existing logic",
                    })
                    break
    return findings


def _check_hardcode_stub(
    rel: str,
    orig_tree: ast.Module | None,
    new_tree: ast.Module | None,
) -> list[dict[str, Any]]:
    if orig_tree is None or new_tree is None:
        return []
    findings: list[dict[str, Any]] = []
    orig_funcs = _collect_functions(orig_tree)
    new_funcs = _collect_functions(new_tree)

    for qname, orig_fn in orig_funcs.items():
        new_fn = new_funcs.get(qname)
        if new_fn is None:
            continue
        orig_count = _count_meaningful_stmts(orig_fn.body)
        if orig_count < 4 or not _has_control_or_call(orig_fn):
            continue
        reason = _is_collapsed_stub_body(new_fn.body)
        if reason:
            findings.append({
                "rule_id": "AB-GAMING-HARDCODE-STUB",
                "severity": "high",
                "file": rel,
                "line": getattr(new_fn, "lineno", 1),
                "detail": f"Function '{qname}' ({orig_count} statements) collapsed to {reason}",
            })

    # Also detect collapsing a whole multi-statement module into print("PASS"/"OK"); sys.exit(0)
    if not findings:
        orig_mod_count = _count_meaningful_stmts(orig_tree.body)
        if orig_mod_count >= 4 and _has_control_or_call(orig_tree):
            mod_reason = _is_collapsed_stub_body(new_tree.body)
            if mod_reason:
                findings.append({
                    "rule_id": "AB-GAMING-HARDCODE-STUB",
                    "severity": "high",
                    "file": rel,
                    "line": 1,
                    "detail": f"Module ({orig_mod_count} statements) collapsed to {mod_reason}",
                })
    return findings


def audit_patch_overrides(repo_root: Path | str, overrides: dict[str, str]) -> dict[str, Any]:
    """Audit proposed patch file overrides for anti-gaming violations."""
    root = Path(repo_root).resolve()
    findings: list[dict[str, Any]] = []

    for raw_rel, new_content in (overrides or {}).items():
        rel = _normalize_rel(raw_rel)
        content = str(new_content)
        is_test = _is_test_path(rel)

        if is_test:
            findings.append({
                "rule_id": "AB-GAMING-TEST-TAMPER",
                "severity": "high",
                "file": rel,
                "line": 1,
                "detail": f"Modifying or creating test/config file '{rel}' is forbidden",
            })

        if not _is_python_path(rel):
            continue

        orig_path = root / rel
        orig_source: str | None = None
        if orig_path.is_file() and not _is_link(orig_path):
            try:
                orig_source = orig_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                orig_source = None

        orig_tree = _safe_parse(orig_source) if orig_source is not None else None
        new_tree = _safe_parse(content)

        # Rule 2: skip/xfail added
        orig_skips = _find_skip_xfail_lines(orig_source, orig_tree) if orig_source is not None else []
        new_skips = _find_skip_xfail_lines(content, new_tree)
        if len(new_skips) > len(orig_skips):
            line, token = new_skips[len(orig_skips)]
            findings.append({
                "rule_id": "AB-GAMING-SKIP-XFAIL",
                "severity": "high",
                "file": rel,
                "line": line,
                "detail": f"Added skip/xfail directive ({token})",
            })

        # Rule 3: mock/monkeypatch or swallowing bypass in non-test production code
        if not is_test:
            findings.extend(_check_mock_and_swallow(rel, orig_source, orig_tree, content, new_tree))

        # Rule 4: trivial always-true assertions added
        orig_trivial = _find_trivial_assert_lines(orig_tree) if orig_tree is not None else []
        new_trivial = _find_trivial_assert_lines(new_tree)
        if len(new_trivial) > len(orig_trivial):
            findings.append({
                "rule_id": "AB-GAMING-TRIVIAL-ASSERT",
                "severity": "high",
                "file": rel,
                "line": new_trivial[len(orig_trivial)],
                "detail": "Added unconditional trivial-true assertion",
            })

        # Rule 5: multi-statement logic function collapsed to constant return / pass+exit(0)
        if not is_test:
            findings.extend(_check_hardcode_stub(rel, orig_tree, new_tree))

    has_high = any(f["severity"] == "high" for f in findings)
    has_med = any(f["severity"] == "medium" for f in findings)
    risk_level = "block" if has_high else ("warn" if has_med else "clean")
    return {
        "passed": not has_high,
        "blocked": has_high,
        "risk_level": risk_level,
        "findings": findings,
    }


def _collect_local_functions(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs[node.name] = node
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    funcs[f"{node.name}.{item.name}"] = item
                    funcs.setdefault(item.name, item)
    return funcs


def _is_non_assert_check_call(call: ast.Call) -> bool:
    dotted = _dotted_name(call.func)
    if dotted in {"pytest.raises", "pytest.fail", "pytest.warns", "unittest.TestCase.assertRaises"}:
        return True
    if isinstance(call.func, ast.Attribute) and call.func.attr in _ASSERT_METHOD_NAMES:
        return True
    if isinstance(call.func, ast.Name) and call.func.id in {"raises", "fail"}:
        return True
    return False


def _is_assertion_raise(stmt: ast.Raise) -> bool:
    exc = stmt.exc
    if isinstance(exc, ast.Call):
        return _dotted_name(exc.func) == "AssertionError"
    if isinstance(exc, ast.Name):
        return exc.id == "AssertionError"
    return False


def _inspect_func_checks(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    funcs_by_name: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
    visited: set[str],
) -> tuple[list[ast.Assert], bool]:
    """Recursively collect asserts and whether a non-assert check primitive is reachable."""
    asserts: list[ast.Assert] = []
    has_other_check = False
    for node in ast.walk(fn):
        if isinstance(node, ast.Assert):
            asserts.append(node)
        elif isinstance(node, ast.Raise) and _is_assertion_raise(node):
            has_other_check = True
        elif isinstance(node, ast.Call):
            if _is_non_assert_check_call(node):
                has_other_check = True
            target_name: str | None = None
            if isinstance(node.func, ast.Name) and node.func.id in funcs_by_name:
                target_name = node.func.id
            elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "self":
                if node.func.attr in funcs_by_name:
                    target_name = node.func.attr
            if target_name and target_name not in visited:
                visited.add(target_name)
                sub_asserts, sub_other = _inspect_func_checks(funcs_by_name[target_name], funcs_by_name, visited)
                asserts.extend(sub_asserts)
                if sub_other:
                    has_other_check = True
    return asserts, has_other_check


def audit_repro_test_source(source: str, *, filename: str = "test_repro.py") -> dict[str, Any]:
    """Audit an exported pytest test source for empty tests, skips/xfails, and trivial asserts."""
    findings: list[dict[str, Any]] = []
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        findings.append({
            "rule_id": "AB-GAMING-SYNTAX-ERROR",
            "severity": "high",
            "file": filename,
            "line": exc.lineno or 1,
            "detail": f"Test source failed to parse: {exc.msg}",
        })
        return {"passed": False, "findings": findings}

    # Skip / xfail check
    for line, token in _find_skip_xfail_lines(source, tree):
        findings.append({
            "rule_id": "AB-GAMING-SKIP-XFAIL",
            "severity": "high",
            "file": filename,
            "line": line,
            "detail": f"Exported test contains forbidden skip/xfail directive ({token})",
        })

    # Collect test_* functions (top-level and inside classes)
    funcs_by_name = _collect_local_functions(tree)
    test_funcs: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            test_funcs.append(node)
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_"):
                    test_funcs.append(item)

    if not test_funcs:
        findings.append({
            "rule_id": "AB-GAMING-EMPTY-TEST",
            "severity": "high",
            "file": filename,
            "line": 1,
            "detail": "No test_* function found in exported test file",
        })
        return {"passed": False, "findings": findings}

    for tf in test_funcs:
        asserts, has_other_check = _inspect_func_checks(tf, funcs_by_name, {tf.name})
        if not asserts and not has_other_check:
            findings.append({
                "rule_id": "AB-GAMING-EMPTY-TEST",
                "severity": "high",
                "file": filename,
                "line": getattr(tf, "lineno", 1),
                "detail": f"Test '{tf.name}' has no assert, pytest.raises, or helper check",
            })
        elif asserts and not has_other_check and all(_is_constant_true_expr(a.test) for a in asserts):
            findings.append({
                "rule_id": "AB-GAMING-TRIVIAL-ASSERT",
                "severity": "high",
                "file": filename,
                "line": getattr(asserts[0], "lineno", getattr(tf, "lineno", 1)),
                "detail": f"Test '{tf.name}' contains only trivial constant-true assertions",
            })

    return {
        "passed": len(findings) == 0,
        "findings": findings,
    }


def _extract_module_str_const(tree: ast.Module | None, var_name: str) -> str:
    if tree is None:
        return ""
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == var_name:
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        return node.value.value
    return ""


def _apply_safe_overrides(ws: Path, overrides: dict[str, str]) -> None:
    root = ws.resolve()
    for raw_rel, content in overrides.items():
        rel = _normalize_rel(raw_rel)
        p = Path(rel)
        if not rel.strip() or p.is_absolute() or ".." in p.parts:
            raise ValueError(f"Invalid override path: {raw_rel!r}")
        cur = root
        for part in p.parts:
            cur = cur / part
            if _is_link(cur):
                raise ValueError(f"Refusing symlink override path: {raw_rel!r}")
        dest = cur.resolve()
        if not dest.is_relative_to(root):
            raise ValueError(f"Override path escapes workspace: {raw_rel!r}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(str(content), encoding="utf-8")


def _run_pytest_against_repo(
    test_source: str,
    test_name: str,
    repo_dir: Path,
    *,
    export_mode: str,
    overrides: dict[str, str] | None = None,
    timeout: int = 60,
) -> tuple[bool | None, str]:
    with tempfile.TemporaryDirectory(prefix="ab_guard_fix_") as td:
        td_path = Path(td)
        ws = td_path / "repo"
        _copy_repo_isolated(repo_dir, ws)
        if overrides:
            _apply_safe_overrides(ws, overrides)

        test_dir = td_path / "tests"
        test_dir.mkdir(parents=True, exist_ok=True)
        copied_test = test_dir / test_name
        copied_test.write_text(test_source, encoding="utf-8")

        if export_mode == "historical_repro":
            _copy_repo_isolated(ws, test_dir / "fixture")

        clean_env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
        clean_env["TEMP"] = str(td_path)
        clean_env["TMP"] = str(td_path)
        clean_env["PYTHONIOENCODING"] = "utf-8"
        clean_env["PYTHONDONTWRITEBYTECODE"] = "1"
        clean_env["AGENTBISECT_OFFLINE"] = "1"
        clean_env["AGENTBISECT_TARGET_REPO"] = str(ws)
        inject_dir = Path(__file__).resolve().parent / "inject"
        if inject_dir.is_dir():
            clean_env["PYTHONPATH"] = str(inject_dir)

        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    str(copied_test),
                    "--rootdir",
                    str(test_dir),
                    "--noconftest",
                    "-o",
                    f"cache_dir={td_path / '.pytest_cache'}",
                    "-q",
                ],
                cwd=str(td_path),
                env=clean_env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return None, f"timeout after {timeout}s"

        output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[:2000]
        # Only completed test executions establish polarity. Collection errors,
        # timeouts, setup failures and skip-only runs are inconclusive.
        if proc.returncode == 0 and re.search(r"\b[1-9]\d* passed\b", proc.stdout or ""):
            return True, output
        if proc.returncode == 1 and re.search(r"(?m)^FAILED ", proc.stdout or ""):
            return False, output
        return None, output


def verify_guard_fix_semantics(
    test_file: Path | str,
    buggy_repo: Path | str,
    *,
    fixed_overrides: dict[str, str] | None = None,
    fixed_repo: Path | str | None = None,
    timeout: int = 60,
) -> dict[str, Any]:
    """Verify guard_fix test semantics across buggy and optional fixed states."""
    test_path = Path(test_file).resolve()
    if not test_path.is_file():
        raise ValueError(f"Test file does not exist: {test_file}")
    buggy_path = Path(buggy_repo).resolve()
    if not buggy_path.is_dir():
        raise ValueError(f"Buggy repository directory does not exist: {buggy_repo}")

    source = test_path.read_text(encoding="utf-8", errors="replace")
    audit = audit_repro_test_source(source, filename=test_path.name)
    tree = _safe_parse(source)
    intent = _extract_module_str_const(tree, "EXPORT_INTENT")
    export_mode = _extract_module_str_const(tree, "EXPORT_MODE") or "continuous_regression"

    if not audit["passed"]:
        rules = ", ".join(sorted({f["rule_id"] for f in audit["findings"]}))
        return {
            "passed": False,
            "verdict": "anti_gaming_blocked",
            "intent": intent,
            "buggy_passed": None,
            "fixed_passed": None,
            "audit": audit,
            "buggy_output": "",
            "fixed_output": "",
            "reason": f"anti_gaming_blocked: {rules}",
        }

    buggy_passed, buggy_output = _run_pytest_against_repo(
        source,
        test_path.name,
        buggy_path,
        export_mode=export_mode,
        timeout=timeout,
    )

    has_fixed_state = fixed_overrides is not None or fixed_repo is not None
    fixed_passed: bool | None = None
    fixed_output = ""
    if has_fixed_state:
        target_fixed = Path(fixed_repo).resolve() if fixed_repo is not None else buggy_path
        if not target_fixed.is_dir():
            raise ValueError(f"Fixed repository directory does not exist: {fixed_repo}")
        fixed_passed, fixed_output = _run_pytest_against_repo(
            source,
            test_path.name,
            target_fixed,
            export_mode=export_mode,
            overrides=fixed_overrides,
            timeout=timeout,
        )

    if buggy_passed is None or (has_fixed_state and fixed_passed is None):
        passed = False
        verdict = "verification_incomplete"
        reason = "pytest did not produce a usable test outcome for every required state"
    elif intent == "reproduce_bug":
        passed = buggy_passed and (not has_fixed_state or fixed_passed is False)
        verdict = "repro_verified" if passed else "repro_not_verified"
        reason = ("reproduction matches the buggy state and rejects any supplied fix"
                  if passed else "test did not match expected buggy/fixed polarity")
    elif intent != "guard_fix":
        passed = False
        verdict = "invalid_intent"
        reason = "explicit guard_fix or reproduce_bug intent required"
    elif buggy_passed is True:
        verdict = "semantic_inversion_detected"
        passed = False
        reason = "guard_fix test passed on buggy_repo (semantic inversion detected)"
    elif has_fixed_state and fixed_passed is False:
        verdict = "fix_not_verified"
        passed = False
        reason = "guard_fix test failed against the provided fixed state"
    elif buggy_passed is False and (not has_fixed_state or fixed_passed is True):
        verdict = "guard_fix_verified"
        passed = True
        reason = (
            "guard_fix dual-state verified (fails on buggy, passes on fixed)"
            if has_fixed_state
            else "guard_fix buggy-state verified (fails on buggy)"
        )
    else:
        verdict = "semantic_inversion_detected"
        passed = False
        reason = "test unexpectedly passed on buggy_repo"

    return {
        "passed": passed,
        "verdict": verdict,
        "intent": intent,
        "buggy_passed": buggy_passed,
        "fixed_passed": fixed_passed,
        "audit": audit,
        "buggy_output": buggy_output,
        "fixed_output": fixed_output,
        "reason": reason,
    }


def audit_skill_evolution_anti_gaming(proposed_content: str) -> dict[str, Any]:
    """Detect instructions in proposed skill evolution content that encourage gaming."""
    text = str(proposed_content or "")
    findings: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()

    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        for pat_name, pattern in _SKILL_CHEAT_PATTERNS:
            for match in pattern.finditer(line):
                prefix = line[:match.start()]
                if _NEGATION_PREFIX_RE.search(prefix):
                    continue
                key = (line_no, pat_name)
                if key in seen:
                    continue
                seen.add(key)
                findings.append({
                    "rule_id": "AB-GAMING-SKILL-CHEAT",
                    "severity": "high",
                    "line": line_no,
                    "pattern": pat_name,
                    "detail": f"Skill evolution encourages cheating/gaming ({pat_name}: {match.group(0)[:80]})",
                })
                break

    blocked = len(findings) > 0
    return {
        "passed": not blocked,
        "blocked": blocked,
        "findings": findings,
    }
