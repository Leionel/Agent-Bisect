"""Pure-stdlib standalone reproduction pytest exporter shared by MCP and L3 Investigator."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from .anti_gaming import verify_guard_fix_semantics
from .auto_stub import DEFAULT_DENY_MODULES
from .trace import _copy_isolated, _is_link, _is_secret_name

_SAFE_ENV_KEYS = (
    "SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "PATH",
    "TEMP", "TMP", "HOME", "USERPROFILE", "LANG", "LC_ALL",
)
TEST_NAME_RE = re.compile(r"^[a-z0-9_]{1,48}$")
ALLOWED_ASSERTION_KINDS = frozenset({
    "returncode",
    "stdout_equals",
    "file_json_equals",
    "stdout_contains",
    "stdout_not_contains",
    "file_exists",
    "file_contains",
    "file_not_contains",
    "file_changed",
})


def validate_rel_override(rel: str) -> str:
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts or not rel.strip():
        raise ValueError(f"Invalid override relative path: {rel!r}")
    if _is_secret_name(p.name):
        raise ValueError(f"Refusing secret override file: {rel!r}")
    return p.as_posix()


def validate_rel_assertion_path(rel: str) -> str:
    raw = str(rel or "").strip()
    p = Path(raw)
    if not raw or p.is_absolute() or ".." in p.parts:
        raise ValueError(f"Invalid assertion relative path: {rel!r}")
    if any(_is_secret_name(part) for part in p.parts):
        raise ValueError(f"Refusing secret file in assertion path: {rel!r}")
    return p.as_posix()


def safe_workspace_path(ws: Path, rel: str) -> Path:
    """Resolve a workspace-relative path while blocking traversal, symlinks, and secret names."""
    norm = validate_rel_assertion_path(rel)
    root = ws.resolve()
    cur = root
    for part in Path(norm).parts:
        cur = cur / part
        if _is_link(cur):
            raise ValueError(f"Refusing symlink in workspace path: {rel!r}")
    resolved = cur.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(f"Path escapes workspace root: {rel!r}")
    return resolved


def validate_repo_script(repo: Path, script_rel: str) -> tuple[str, Path]:
    raw = Path(script_rel)
    if raw.is_absolute() or ".." in raw.parts or not script_rel.strip():
        raise ValueError(f"Invalid script_rel: {script_rel!r}")
    candidate = repo / raw
    if _is_link(candidate):
        raise ValueError("Refusing symlink script")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(repo) or not resolved.is_file():
        raise ValueError(f"Script not found inside repo: {script_rel!r}")
    if _is_secret_name(resolved.name):
        raise ValueError("Refusing secret file as script")
    return resolved.relative_to(repo).as_posix(), resolved


EXPORT_MODES = ("historical_repro", "continuous_regression")
EXPORT_INTENTS = ("guard_fix", "reproduce_bug")
_IMPL_CODE_SUFFIXES = frozenset({
    ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".go", ".rs", ".java", ".kt", ".c", ".cc", ".cpp", ".h", ".hpp",
    ".cs", ".rb", ".php", ".sh", ".ps1", ".bat", ".cmd",
})


def _validate_continuous_overrides(target: Path, script_rel: str, norm_overrides: dict[str, str]) -> None:
    """Reject overriding existing implementation source files in continuous_regression mode."""
    for rel in norm_overrides:
        existing = target / rel
        if existing.exists() and (rel == script_rel or Path(rel).suffix.lower() in _IMPL_CODE_SUFFIXES):
            raise ValueError(
                f"continuous_regression cannot override existing project implementation file {rel!r}; "
                "place probes in a new file or override data inputs only"
            )


def render_target(mode: str) -> str:
    if mode not in EXPORT_MODES:
        raise ValueError(f"Unknown export mode: {mode}")
    header = f"EXPORT_MODE = {mode!r}\n"
    if mode == "historical_repro":
        return header + 'FIXTURE_DIR = Path(__file__).resolve().parent / "fixture"'
    return header + '''target = os.environ.get("AGENTBISECT_TARGET_REPO", "").strip()
if not target or not Path(target).is_dir():
    raise RuntimeError("AGENTBISECT_TARGET_REPO must point to the current project")
FIXTURE_DIR = Path(target).resolve()


def _skip(root, names):
    return [name for name in names if name in (".git", ".venv", "__pycache__", "node_modules", ".pytest_cache")
            or name.startswith(".env") or (Path(root) / name).is_symlink()
            or (Path(root) / name).is_junction()]'''


def _stubbed_modules(records: list[dict[str, Any] | str] | None) -> list[str]:
    """Only replay imports observed by the isolated run, never arbitrary source."""
    names: set[str] = set()
    for record in records or []:
        name = record.get("module") if isinstance(record, dict) else record
        if not isinstance(name, str) or not all(part.isidentifier() for part in name.split(".")):
            raise ValueError("Invalid stubbed import name")
        root = name.split(".")[0]
        if root in DEFAULT_DENY_MODULES or root in sys.stdlib_module_names or root in sys.builtin_module_names:
            raise ValueError(f"Protected stubbed import: {root}")
        names.add(name)
    return sorted(names)


# Executed only in the test's Python child. Appending the finder keeps real
# modules and namespace packages ahead of the recorded fallback in all cases.
_STANDALONE_STUB_RUNNER = r"""
import importlib.machinery
import os
import runpy
import sys
import types


class Placeholder:
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return self

    def __call__(self, *args, **kwargs):
        if len(args) == 1 and not kwargs and callable(args[0]) and not isinstance(args[0], Placeholder):
            return args[0]
        return self

    def __bool__(self): return False
    def __len__(self): return 0
    def __iter__(self): return iter(())
    def __getitem__(self, key): return self
    def __enter__(self): return self
    def __exit__(self, *args): return False
    async def __aenter__(self): return self
    async def __aexit__(self, *args): return False
    def __await__(self):
        yield from ()
        return self
    def __mro_entries__(self, bases): return (object,)
    def __or__(self, other): return self
    def __ror__(self, other): return self


class MissingModule(types.ModuleType):
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        value = Placeholder()
        setattr(self, name, value)
        return value


class RecordedImports:
    def find_spec(self, fullname, path=None, target=None):
        if fullname not in STUBBED_IMPORTS:
            return None
        parent = fullname.rpartition(".")[0]
        if parent and not isinstance(sys.modules.get(parent), MissingModule):
            return None
        return importlib.machinery.ModuleSpec(fullname, self, is_package=True)

    def create_module(self, spec):
        return MissingModule(spec.name)

    def exec_module(self, module):
        pass


sys.meta_path.append(RecordedImports())
sys.argv.pop(0)
sys.path[0] = os.path.dirname(sys.argv[0])
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def render_standalone_pytest(
    *,
    name: str,
    script_rel: str,
    script_args: list[str],
    file_overrides: dict[str, str],
    assertions: list[dict[str, Any]],
    mode: str = "continuous_regression",
    intent: str = "guard_fix",
    stubbed_imports: list[dict[str, Any] | str] | None = None,
) -> str:
    modules = _stubbed_modules(stubbed_imports)
    if intent not in EXPORT_INTENTS:
        raise ValueError(f"Unknown export intent: {intent}")
    return f'''"""Standalone reproduction test exported by AgentBisect (zero AgentBisect imports).
Intent: {intent} | Mode: {mode}
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

{render_target(mode)}
EXPORT_INTENT = {intent!r}
SCRIPT_REL = {script_rel!r}
SCRIPT_ARGS = {script_args!r}
FILE_OVERRIDES = {file_overrides!r}
ASSERTIONS = {assertions!r}
STUBBED_IMPORTS = {modules!r}
STUB_RUNNER = {(_STANDALONE_STUB_RUNNER if modules else "")!r}


def _copy_fixture(dst: Path) -> None:
    shutil.copytree(FIXTURE_DIR, dst, dirs_exist_ok=True, ignore=_skip if EXPORT_MODE == "continuous_regression" else None)


def _run_case(ws: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    pp_parts = [str(ws)]
    if (ws / "src").is_dir():
        pp_parts.append(str(ws / "src"))
    if env.get("PYTHONPATH"):
        pp_parts.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(pp_parts)
    cmd = [sys.executable]
    if STUBBED_IMPORTS:
        runner = ws.parent / "_recorded_imports.py"
        runner.write_text("STUBBED_IMPORTS = " + repr(STUBBED_IMPORTS) + "\\n" + STUB_RUNNER, encoding="utf-8")
        cmd.append(str(runner))
    return subprocess.run(
        [*cmd, str(ws / SCRIPT_REL), *SCRIPT_ARGS],
        cwd=str(ws),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def _safe_ws_path(ws: Path, rel: str) -> Path:
    raw = str(rel or "").strip()
    p = Path(raw)
    if not raw or p.is_absolute() or ".." in p.parts:
        raise AssertionError(f"Invalid relative path: {{rel!r}}")
    root = ws.resolve()
    cur = root
    for part in p.parts:
        if part.lower().startswith(".env"):
            raise AssertionError(f"Refusing secret path: {{rel!r}}")
        cur = cur / part
        if cur.is_symlink() or (hasattr(cur, "is_junction") and cur.is_junction()):
            raise AssertionError(f"Refusing symlink path: {{rel!r}}")
    resolved = cur.resolve()
    if not resolved.is_relative_to(root):
        raise AssertionError(f"Path escapes workspace: {{rel!r}}")
    return resolved


def test_{name}(tmp_path: Path) -> None:
    ws = tmp_path / "case"
    _copy_fixture(ws)
    before_bytes = {{}}
    for item in ASSERTIONS:
        if item.get("kind") == "file_changed":
            target = _safe_ws_path(ws, str(item["path"]))
            before_bytes[str(item["path"])] = target.read_bytes() if target.is_file() else None
    for rel, content in FILE_OVERRIDES.items():
        dest = _safe_ws_path(ws, rel)
        if EXPORT_MODE == "continuous_regression" and dest.exists() and (
            rel == SCRIPT_REL or dest.suffix.lower() in {{".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".kt", ".c", ".cc", ".cpp", ".h", ".hpp", ".cs", ".rb", ".php", ".sh", ".ps1", ".bat", ".cmd"}}
        ):
            raise AssertionError(f"continuous_regression refuses to overwrite existing implementation file: {{rel}}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    proc = _run_case(ws)
    stdout = (proc.stdout or "") + "\\n" + (proc.stderr or "")
    for item in ASSERTIONS:
        kind = item.get("kind")
        if kind == "returncode":
            assert proc.returncode == int(item["equals"]), f"returncode {{proc.returncode}} != {{item['equals']}}: {{stdout}}"
        elif kind == "stdout_equals":
            assert proc.returncode == 0 and proc.stdout.strip() == item["text"], "stdout differs from the expected value"
        elif kind == "file_json_equals":
            assert proc.returncode == 0
            data = json.loads(_safe_ws_path(ws, item["path"]).read_text(encoding="utf-8"))
            assert isinstance(data, dict) and item["field"] in data
            actual = data[item["field"]]
            assert type(actual) is type(item["equals"]) and actual == item["equals"]
        elif kind == "stdout_contains":
            assert str(item["text"]) in stdout, f"missing stdout text {{item['text']!r}}: {{stdout}}"
        elif kind == "stdout_not_contains":
            assert str(item["text"]) not in stdout, f"unexpected stdout text {{item['text']!r}}: {{stdout}}"
        elif kind == "file_exists":
            p = _safe_ws_path(ws, str(item["path"]))
            want = bool(item.get("equals", True))
            assert p.is_file() is want, f"file_exists({{p.name}}) expected {{want}}"
        elif kind == "file_contains":
            p = _safe_ws_path(ws, str(item["path"]))
            text = p.read_text(encoding="utf-8", errors="replace")
            assert str(item["text"]) in text, f"missing {{item['text']!r}} in {{item['path']}}"
        elif kind == "file_not_contains":
            p = _safe_ws_path(ws, str(item["path"]))
            text = p.read_text(encoding="utf-8", errors="replace")
            assert str(item["text"]) not in text, f"unexpected {{item['text']!r}} in {{item['path']}}"
        elif kind == "file_changed":
            rel = str(item["path"])
            p = _safe_ws_path(ws, rel)
            after = p.read_bytes() if p.is_file() else None
            want = bool(item.get("equals", True))
            assert (after != before_bytes.get(rel)) is want, f"file_changed({{rel}}) expected {{want}}"
        else:
            raise AssertionError(f"Unsupported assertion kind: {{kind}}")
'''


def _normalize_assertion(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict) or item.get("kind") not in ALLOWED_ASSERTION_KINDS:
        raise ValueError(f"Unsupported assertion: {item!r}")
    kind = str(item["kind"])
    out: dict[str, Any] = {"kind": kind}
    if kind == "returncode":
        raw = item.get("equals", item.get("value", item.get("expected")))
        if raw is None:
            raise ValueError(f"returncode assertion requires 'equals': {item!r}")
        out["equals"] = int(raw)
    elif kind == "file_json_equals":
        field = item.get("field")
        if not isinstance(field, str) or not field or not item.get("path") or "equals" not in item:
            raise ValueError("file_json_equals requires path, field and equals")
        if type(item["equals"]) not in (str, int, float, bool, type(None)):
            raise ValueError("Expected a JSON scalar")
        json.dumps(item["equals"], allow_nan=False)
        out.update(path=validate_rel_assertion_path(str(item["path"])), field=field, equals=item["equals"])
    elif kind in {"stdout_contains", "stdout_not_contains", "stdout_equals"}:
        raw = item.get("text", item.get("value", item.get("expected", item.get("substring"))))
        if raw is None:
            raise ValueError(f"{kind} assertion requires 'text': {item!r}")
        if not str(raw).strip():
            raise ValueError(f"{kind} requires non-empty text")
        # Numeric business values must not match a larger number or stderr.
        if kind == "stdout_contains" and re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", str(raw).strip()):
            out["kind"] = "stdout_equals"
        out["text"] = str(raw).strip() if out["kind"] == "stdout_equals" else str(raw)
    elif kind in {"file_contains", "file_not_contains"}:
        path = item.get("path", item.get("file"))
        raw = item.get("text", item.get("value", item.get("expected", item.get("substring"))))
        if not path or raw is None:
            raise ValueError(f"{kind} assertion requires 'path' and 'text': {item!r}")
        out["path"] = validate_rel_assertion_path(str(path))
        out["text"] = str(raw)
    elif kind in {"file_exists", "file_changed"}:
        path = item.get("path", item.get("file"))
        if not path:
            raise ValueError(f"{kind} assertion requires 'path': {item!r}")
        out["path"] = validate_rel_assertion_path(str(path))
        raw = item.get("equals", item.get("value", item.get("expected", True)))
        out["equals"] = bool(raw)
    return out


def evaluate_assertions(
    assertions: list[dict[str, Any]],
    *,
    returncode: int,
    stdout: str = "",
    stderr: str = "",
    workspace: Path | None = None,
    file_diff: dict[str, Any] | None = None,
) -> tuple[bool, list[dict[str, Any]]]:
    """Deterministically evaluate normalized repro assertions against a trial outcome."""
    norm = [_normalize_assertion(item) for item in assertions]
    combined = (stdout or "") + "\n" + (stderr or "")
    changed_set: set[str] = set()
    if isinstance(file_diff, dict):
        for bucket in ("added", "modified", "removed"):
            for rel in file_diff.get(bucket) or []:
                changed_set.add(str(rel).replace("\\", "/").lstrip("./"))
    results: list[dict[str, Any]] = []
    all_ok = True
    for item in norm:
        kind = item["kind"]
        ok = False
        detail = ""
        if kind == "returncode":
            want = int(item["equals"])
            ok = int(returncode) == want
            detail = f"returncode={returncode} expected={want}"
        elif kind == "stdout_equals":
            ok = returncode == 0 and stdout.strip() == item["text"]
            detail = f"stdout_equals={ok}"
        elif kind == "file_json_equals":
            try:
                data = json.loads(safe_workspace_path(workspace, item["path"]).read_text("utf8")) if workspace else None
                ok = (returncode == 0 and isinstance(data, dict) and item["field"] in data
                      and type(data[item["field"]]) is type(item["equals"]) and data[item["field"]] == item["equals"])
            except (ValueError, OSError):
                ok = False
            detail = f"file_json_equals={ok}"
        elif kind == "stdout_contains":
            needle = str(item["text"])
            ok = needle in combined
            detail = f"needle={'found' if ok else 'missing'}"
        elif kind == "stdout_not_contains":
            needle = str(item["text"])
            ok = needle not in combined
            detail = f"needle={'absent' if ok else 'present'}"
        elif kind == "file_exists":
            rel = validate_rel_assertion_path(str(item["path"]))
            want = bool(item.get("equals", True))
            exists = bool(workspace and safe_workspace_path(workspace, rel).is_file())
            ok = exists is want
            detail = f"exists={exists} expected={want}"
        elif kind == "file_changed":
            rel = validate_rel_assertion_path(str(item["path"]))
            want = bool(item.get("equals", True))
            changed = rel in changed_set
            ok = changed is want
            detail = f"changed={changed} expected={want}"
        elif kind in ("file_contains", "file_not_contains"):
            rel = validate_rel_assertion_path(str(item["path"]))
            needle = str(item["text"])
            p = safe_workspace_path(workspace, rel) if workspace else None
            if p and p.is_file():
                body = p.read_text(encoding="utf-8", errors="replace")
                ok = (needle in body) if kind == "file_contains" else (needle not in body)
                detail = f"file_match={ok}"
            else:
                ok = False
                detail = f"file_missing:{rel}"
        if not ok:
            all_ok = False
        results.append({"assertion": item, "passed": ok, "detail": detail})
    return all_ok, results


def export_repro_test_package(
    *,
    name: str,
    repo_path: Path | str,
    script_rel: str,
    assertions: list[dict[str, Any]],
    output_dir: Path | str,
    file_overrides: dict[str, str] | None = None,
    script_args: list[str] | None = None,
    run_self_check: bool = True,
    mode: str = "continuous_regression",
    intent: str = "guard_fix",
    verify_buggy_fails: bool = False,
    stubbed_imports: list[dict[str, Any] | str] | None = None,
    _callback_source: str = "",
) -> dict[str, Any]:
    """Export a standalone zero-AgentBisect-import pytest package and optionally self-check it."""
    if mode not in EXPORT_MODES:
        raise ValueError(f"Unknown export mode: {mode}")
    if intent not in EXPORT_INTENTS:
        raise ValueError(f"Unknown export intent: {intent}")
    if not TEST_NAME_RE.fullmatch(name):
        raise ValueError(f"Invalid test name {name!r}; must match ^[a-z0-9_]{{1,48}}$")
    if not assertions or not isinstance(assertions, list):
        raise ValueError("assertions must be a non-empty list")
    norm_asserts = [_normalize_assertion(item) for item in assertions]
    modules = _stubbed_modules(stubbed_imports)

    target = Path(repo_path).resolve()
    if not target.is_dir():
        raise ValueError(f"Repository directory does not exist: {repo_path}")
    norm_overrides = {validate_rel_override(k): str(v) for k, v in (file_overrides or {}).items()}
    if script_rel in norm_overrides:
        rel_script = validate_rel_override(script_rel)
    else:
        rel_script, _ = validate_repo_script(target, script_rel)
    if mode == "continuous_regression":
        _validate_continuous_overrides(target, rel_script, norm_overrides)
    args_list = [str(a) for a in (script_args or [])]

    out_dir = Path(output_dir).resolve()
    if mode == "historical_repro" and out_dir.is_relative_to(target):
        raise ValueError("Historical output must be outside the project")
    out_dir.mkdir(parents=True, exist_ok=True)
    fixture_dir = out_dir / "fixture"
    if fixture_dir.exists() or fixture_dir.is_symlink():
        raise ValueError("Existing fixture directory. Choose a separate export directory.")
    if mode == "historical_repro":
        _copy_isolated(target, fixture_dir)

    test_file = out_dir / f"test_{name}.py"
    source = render_standalone_pytest(
        name=name,
        script_rel=rel_script,
        script_args=args_list,
        file_overrides=norm_overrides,
        assertions=norm_asserts,
        stubbed_imports=modules,
        mode=mode,
        intent=intent,
    )
    if _callback_source:
        source += "\n    _verify_callbacks(tmp_path)\n\n" + _callback_source
        compile(source, test_file.name, "exec")
    assert "import agentbisect" not in source and "from agentbisect" not in source
    test_file.write_text(source, encoding="utf-8")

    guard_fix_verification: dict[str, Any] | None = None
    if intent == "guard_fix" and verify_buggy_fails:
        guard_fix_verification = verify_guard_fix_semantics(test_file, target)
        if not guard_fix_verification["passed"]:
            test_file.unlink(missing_ok=True)
            verdict = guard_fix_verification.get("verdict", "semantic_inversion_detected")
            reason = guard_fix_verification.get("reason", "guard_fix verification failed")
            if verdict == "semantic_inversion_detected":
                raise ValueError(f"semantic_inversion_detected: {reason}")
            raise ValueError(f"{verdict}: {reason}")

    self_check: dict[str, Any] = {"ran": False, "returncode": None, "passed": False, "output": ""}
    if run_self_check:
        with tempfile.TemporaryDirectory(prefix="ab_repro_empty_") as empty_cwd:
            # Allowlist-only environment: strip all host API keys/tokens and enforce offline guard.
            clean_env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
            clean_env["TEMP"] = str(empty_cwd)
            clean_env["TMP"] = str(empty_cwd)
            clean_env["PYTHONIOENCODING"] = "utf-8"
            clean_env["PYTHONDONTWRITEBYTECODE"] = "1"
            clean_env["AGENTBISECT_OFFLINE"] = "1"
            inject_dir = Path(__file__).resolve().parent / "inject"
            if inject_dir.is_dir():
                clean_env["PYTHONPATH"] = str(inject_dir)
            if mode == "continuous_regression":
                clean_env["AGENTBISECT_TARGET_REPO"] = str(target)
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    str(test_file),
                    "--rootdir",
                    str(test_file.parent),
                    "--noconftest",
                    "-o",
                    f"cache_dir={Path(empty_cwd) / '.pytest_cache'}",
                    "-q",
                ],
                cwd=empty_cwd,
                env=clean_env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            self_check = {
                "ran": True,
                "returncode": proc.returncode,
                "passed": proc.returncode == 0,
                "output": ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[:2000],
            }

    return {
        "name": name,
        "test_file": str(test_file),
        "mode": mode,
        "intent": intent,
        "fixture_dir": str(fixture_dir) if mode == "historical_repro" else None,
        "zero_agentbisect_import": True,
        "script_rel": rel_script,
        "script_args": args_list,
        "stubbed_imports": [{"module": name} for name in modules],
        "execution_env": "isolated_with_missing_dep_stubs" if modules else "isolated_clean",
        "assertions": norm_asserts,
        "self_check": self_check,
        "guard_fix_verification": guard_fix_verification,
    }
