"""Portable replay predicates. This source is also embedded in the standalone verifier."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def _relative(name):
    if (not isinstance(name, str) or not name or "\\" in name or ":" in name
            or any(p in ("", ".", "..") or p.endswith((" ", ".")) for p in name.split("/"))
            or Path(name).is_absolute() or Path(name).is_reserved()):
        raise ValueError("Expected a relative file name")
    return name


def check_entry(source):
    """Only small, read-only Python checks can enter through CLI and HTTP."""
    if len(source) > 16_384:
        raise ValueError("入口检查脚本超过 16 KiB。")
    try:
        tree = ast.parse(source)
    except (ValueError, RecursionError, SyntaxError) as exc:
        raise ValueError("入口脚本不是有效的 Python 检查。") from exc
    allowed = (ast.Module, ast.Expr, ast.Name, ast.Load, ast.Store, ast.Constant, ast.Assign,
               ast.If, ast.IfExp, ast.Raise, ast.Assert, ast.Compare, ast.Eq, ast.NotEq,
               ast.In, ast.NotIn, ast.Gt, ast.GtE, ast.Lt, ast.LtE, ast.Is, ast.IsNot,
               ast.Subscript, ast.UnaryOp, ast.Not, ast.BoolOp, ast.And, ast.Or,
               ast.Import, ast.ImportFrom, ast.alias, ast.keyword, ast.Call, ast.Attribute)
    calls = {"Path", "SystemExit", "print", "bool", "int", "len", "str", "exit"}
    attrs = {"is_file", "exists", "read_text", "strip", "get", "loads", "exit", "Path"}
    forbidden = "请使用只读检查脚本，仅支持相对路径 Path、JSON 读取、条件、断言及退出码。"
    for node in ast.walk(tree):
        if not isinstance(node, allowed):
            raise ValueError(forbidden)
        if isinstance(node, ast.Import) and any(n.name not in {"sys", "json", "pathlib"} for n in node.names):
            raise ValueError(forbidden)
        if isinstance(node, ast.ImportFrom) and (node.level or node.module != "pathlib"
                                                or any(n.name != "Path" for n in node.names)):
            raise ValueError(forbidden)
        if isinstance(node, ast.alias) and node.asname:
            raise ValueError(forbidden)
        if isinstance(node, ast.Name) and node.id.startswith("_") and node.id != "__name__":
            raise ValueError(forbidden)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id in calls:
            raise ValueError(forbidden)
        if isinstance(node, ast.Attribute) and (node.attr not in attrs or not isinstance(node.ctx, ast.Load)):
            raise ValueError(forbidden)
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id in calls:
                name = fn.id
            elif isinstance(fn, ast.Attribute) and fn.attr in attrs:
                name = fn.attr
            else:
                raise ValueError(forbidden)
            if node.keywords and not (name == "read_text" and len(node.keywords) == 1
                                      and node.keywords[0].arg == "encoding"
                                      and isinstance(node.keywords[0].value, ast.Constant)
                                      and node.keywords[0].value.value == "utf-8"):
                raise ValueError(forbidden)
            if name == "Path":
                if len(node.args) != 1 or not isinstance(node.args[0], ast.Constant):
                    raise ValueError(forbidden)
                _relative(node.args[0].value)
            if name == "read_text" and node.args:
                raise ValueError(forbidden)


# Fixed interpreter and launcher. Script errors (including missing dependencies)
# cannot stand in for the declared exit or an explicitly matched assertion.
_LAUNCHER = r'''
import contextlib, io, json, os, pathlib, sys
entry = pathlib.Path(sys.argv[1])
source = entry.read_text(encoding="utf-8")
root = pathlib.Path.cwd().resolve()
stdlib = pathlib.Path(os.__file__).resolve().parent
def guard(event, args):
    if event.startswith(("socket.", "subprocess.", "ctypes.", "winreg.", "shutil.")):
        raise PermissionError("operation unavailable for replay")
    if event.startswith("os.") and event not in {"os.listdir", "os.scandir"}:
        raise PermissionError("operation unavailable for replay")
    if event in {"open", "os.listdir", "os.scandir"}:
        path = pathlib.Path(args[0] or ".").resolve()
        if not path.is_relative_to(root) and not path.is_relative_to(stdlib):
            raise PermissionError("read outside replay directory")
        if event == "open" and args[2] & (os.O_CREAT | os.O_WRONLY | os.O_RDWR | os.O_TRUNC):
            raise PermissionError("replay is read-only")
sys.addaudithook(guard)
out = io.StringIO()
code, assertion = 0, ""
with contextlib.redirect_stdout(out):
    try:
        exec(compile(source, str(entry), "exec"), {"__name__":"__main__", "__file__":str(entry)})
    except SystemExit as exc:
        if exc.code is not None:
            if type(exc.code) is not int or not 0 <= exc.code <= 125:
                raise ValueError("invalid exit")
            code = exc.code
    except AssertionError as exc:
        code, assertion = 1, str(exc)
        if not assertion:
            raise ValueError("a named assertion is required")
print(json.dumps({"exit":code, "assertion":assertion[:2048]}))
sys.exit(code)
'''


def exit_matches(workspace, oracle):
    entry = _relative(oracle.get("entry"))
    expected = oracle.get("expected_exit")
    assertion = oracle.get("assertion", "")
    if (not entry.endswith(".py") or not isinstance(assertion, str) or len(assertion) > 2048
            or type(expected) is not int or not 1 <= expected <= 125 or (assertion and expected != 1)):
        raise ValueError("请指定 .py 入口及预期退出码 1–125，断言模式仅接受退出码 1。")
    if not (workspace / entry).is_file():
        raise ValueError("Missing replay entry")
    if oracle["type"] == "python_exit":
        check_entry((workspace / entry).read_text(encoding="utf-8"))
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-S", "-X", "utf8", "-c", _LAUNCHER, entry],
            cwd=workspace, env={k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ},
            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdout=subprocess.PIPE,
            timeout=3, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        result = json.loads(proc.stdout)
        if proc.returncode != result["exit"] or proc.returncode not in (0, expected):
            raise ValueError("Unexpected exit")
        if proc.returncode and result["assertion"] != assertion:
            raise ValueError("Unexpected assertion")
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
        raise ValueError("入口超时、异常退出或断言不符。请确保移除触发文件后能正常退出 0。") from exc
    return proc.returncode == expected


def _flatten(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _flatten(item)
    elif isinstance(value, list):
        for item in value:
            yield from _flatten(item)
    elif value is not None:
        yield str(value)


def matches_assertion(value, oracle):
    needles = oracle["needles"]
    if not isinstance(needles, list) or not needles or not all(isinstance(n, str) and n for n in needles):
        raise ValueError("Missing trigger")
    if oracle["type"] == "ordered_actions":
        actions = iter(step.get("action") for step in value)
        return all(item in actions for item in needles)
    text = value if isinstance(value, str) else "\n".join(_flatten(value))
    if oracle["type"] == "ordered_text":
        offsets = [text.find(n) for n in needles]
        return offsets[0] >= 0 and all(a < b for a, b in zip(offsets, offsets[1:]))
    if oracle["type"] != "contains_all":
        raise ValueError("Unsupported replay predicate")
    return all(item in text for item in needles)


def replay_bundle(summary, artifacts):
    oracle = summary.get("replay_oracle")
    if oracle is None:
        return {"scope": "integrity_only", "reproduced": None}
    reduced = summary["reduction"]
    if summary["kind"] == "workspace_files":
        if oracle["type"] not in ("python_exit", "trusted_python_exit"):
            raise ValueError("Expected an exit oracle")
        keep = reduced["keep_files"]
        items = reduced["minimal_files"]
        if oracle["entry"] not in keep or set(items).intersection(keep):
            raise ValueError("Entry must be kept separately")
        if sorted(summary["artifact_files"]) != sorted("artifacts/" + _relative(f) for f in keep + items):
            raise ValueError("Artifact manifest does not match the replay inputs")

        def probe(subset):
            with tempfile.TemporaryDirectory(prefix="repro_check_") as tmp:
                for f in keep + subset:
                    target = Path(tmp) / f
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(artifacts / f, target)
                return exit_matches(Path(tmp), oracle)
    elif summary["kind"] == "step_sequence":
        if summary["artifact_files"] != ["artifacts/minimized_steps.json"]:
            raise ValueError("Expected the reduced steps artifact")
        items = json.loads((artifacts / "minimized_steps.json").read_text(encoding="utf-8"))

        def probe(subset):
            return matches_assertion(subset, oracle)
    elif summary["kind"] == "text_context":
        if summary["artifact_files"] != ["artifacts/minimized_context.txt"]:
            raise ValueError("Expected the reduced text artifact")
        text = (artifacts / "minimized_context.txt").read_text(encoding="utf-8")
        joiner = reduced["joiner"]
        items, start = [], 0
        for length in reduced["unit_lengths"]:
            items.append(text[start:start + length])
            start += length + len(joiner)
        if joiner.join(items) != text:
            raise ValueError("Text boundary mismatch")

        def probe(subset):
            return matches_assertion(joiner.join(subset), oracle)
    else:
        raise ValueError("Unsupported reproduction kind")
    if not items or not probe(items):
        raise ValueError("Failure predicate did not reproduce")
    if probe([]):
        raise ValueError("Negative control still reproduces")
    for index in range(len(items)):
        if probe(items[:index] + items[index + 1:]):
            raise ValueError("Single deletion still reproduces")
    return {"scope": oracle["type"], "reproduced": True, "negative_control_passed": True,
            "reverse_drop_count": len(items), "expected_exit": oracle.get("expected_exit")}
