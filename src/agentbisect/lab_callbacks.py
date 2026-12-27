"""Standalone guards for trusted Python callbacks. Never pickle code or live objects."""
from __future__ import annotations

import ast
import asyncio
from concurrent.futures import ThreadPoolExecutor
import dis
import inspect
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import textwrap
from types import CodeType

from .repro_export import TEST_NAME_RE, render_target


async def call(function, *args):
    value = function(*args)
    return await value if inspect.isawaitable(value) else value


def complete(coro):
    """Support the synchronous SDK from notebooks as well as normal Python."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _global_names(code):
    # Nested functions and generators can reference a global not used in the outer body.
    for instruction in dis.get_instructions(code):
        if instruction.opname == "LOAD_GLOBAL":
            yield instruction.argval
    for constant in code.co_consts:
        if isinstance(constant, CodeType):
            yield from _global_names(constant)


def _definition(callback, alias):
    if not inspect.isfunction(callback):
        raise ValueError("Export requires a Python function with available source")
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(callback)))
    except (OSError, TypeError, SyntaxError) as exc:
        raise ValueError("Cannot export callback source. Define a named function in a .py file") from exc
    if callback.__name__ == "<lambda>":
        choices = [n for n in ast.walk(tree) if isinstance(n, ast.Lambda)
                   and [a.arg for a in n.args.args] == list(inspect.signature(callback).parameters)]
        if len(choices) != 1:
            raise ValueError("Ambiguous lambda. Use a named callback for export")
        node = ast.FunctionDef(name=alias, args=choices[0].args, body=[ast.Return(choices[0].body)],
                               decorator_list=[], type_params=[])
        ast.fix_missing_locations(node)
    else:
        node = tree.body[0]
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.decorator_list:
            raise ValueError("Export requires an undecorated callback")
        node.name = alias
    if node.args.defaults or any(node.args.kw_defaults):
        raise ValueError("Use explicit callback arguments instead of captured defaults")
    for child in ast.walk(node):
        if isinstance(child, ast.arg):
            child.annotation = None
    node.returns = None
    # Each callback has its own scope. Never capture a module namespace, instance or credentials.
    closure = inspect.getclosurevars(callback)
    bindings = []
    namespace = callback.__globals__
    dependencies = {name: namespace[name] for name in _global_names(callback.__code__) if name in namespace}
    for key, value in {**dependencies, **closure.nonlocals}.items():
        module = getattr(value, "__module__", "") or ""
        if inspect.ismodule(value) and value.__name__.split(".")[0] in sys.stdlib_module_names:
            bindings.append(f"import {value.__name__} as {key}")
        elif module.split(".")[0] in sys.stdlib_module_names and hasattr(value, "__name__"):
            bindings.append(f"from {module} import {value.__name__} as {key}")
        elif (type(value) in (int, bool, str, float, type(None)) and len(repr(value)) <= 4096
              and not re.search("secret|password|token|api_?key|credential", key, re.I)):
            bindings.append(f"{key} = {value!r}")
        else:
            raise ValueError(f"Unsupported callback dependency {key!r}. Use stdlib imports or public constants")
    for child in ast.walk(node):
        if isinstance(child, (ast.Import, ast.ImportFrom)):
            names = [child.module or ""] if isinstance(child, ast.ImportFrom) else [a.name for a in child.names]
            if any(n.split(".")[0] not in sys.stdlib_module_names for n in names):
                raise ValueError("Standalone callbacks must use standard library imports only")
    body = "\n".join([*bindings, ast.unparse(node), f"return {alias}"])
    return f"def _make{alias}():\n" + textwrap.indent(body, "    ") + "\n"


def callback_source(lab):
    factories = "\n".join(_definition(callback, alias) for callback, alias in (
        (lab.apply_intervention, "_apply"), (lab.read_deliverable, "_read"), (lab.check_rule, "_check")))
    return factories + '''

def _verify_callbacks(tmp_path):
    import asyncio
    import inspect
    import re

    async def invoke(fn, *args):
        result = fn(*args)
        return await result if inspect.isawaitable(result) else result

    def exclude(root, names):
        def skip(name):
            path = Path(root) / name
            return (name in {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build"}
                    or path.is_symlink() or path.is_junction()
                    or re.search(r"^\\.env($|\\.)|\\.(pem|key|p12|pfx|crt)$|^id_rsa|^id_ed25519|secret|credential", name, re.I))
        return [name for name in names if skip(name)]

    async def verify():
        ws = tmp_path / "callback_workspace"
        shutil.copytree(FIXTURE_DIR, ws, ignore=exclude)
        await invoke(_make_apply(), ws, {})
        value = await invoke(_make_read(), ws)
        verdict = await invoke(_make_check(), value)
        assert isinstance(verdict, tuple) and len(verdict) == 2 and isinstance(verdict[1], str)
        assert verdict[0] is True, verdict[1]

    asyncio.run(verify())
'''


def export_callbacks(lab, out: Path, name: str, source: str, *, run_self_check=True,
                     mode="continuous_regression", intent="guard_fix"):
    if not TEST_NAME_RE.fullmatch(name) or mode != "continuous_regression" or intent != "guard_fix":
        raise ValueError("Callback-only tests require a valid name and continuous_regression guard_fix")
    out.mkdir(parents=True, exist_ok=True)
    file = out / f"test_{name}.py"
    if file.is_symlink() or (out / "fixture").exists():
        raise ValueError("Use a clean output directory")
    code = f'''from __future__ import annotations
import os
from pathlib import Path
import shutil

{render_target(mode)}
EXPORT_INTENT = "guard_fix"
{source}

def test_{name}(tmp_path):
    _verify_callbacks(tmp_path)
'''
    compile(code, file.name, "exec")
    file.write_text(code, encoding="utf-8")
    check = dict(ran=False, passed=False, returncode=None, output="")
    if run_self_check:
        with TemporaryDirectory() as temp:
            env = {**os.environ, "AGENTBISECT_TARGET_REPO": str(lab.repo_root), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
            env.pop("PYTEST_ADDOPTS", None)
            proc = subprocess.run([sys.executable, "-I", "-B", "-m", "pytest", "--noconftest", "-q",
                                   "-p", "no:cacheprovider", "--rootdir", str(out), str(file)],
                                  cwd=temp, env=env, capture_output=True, text=True, errors="replace", timeout=120)
            check = dict(ran=True, passed=proc.returncode == 0, returncode=proc.returncode,
                         output=(proc.stdout + proc.stderr)[-1000:])
    return dict(name=name, mode=mode, intent=intent, test_file=str(file), fixture_dir=None,
                zero_agentbisect_import=True, self_check=check)
