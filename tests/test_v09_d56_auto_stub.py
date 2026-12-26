"""Tests for Day 5.6 automatic missing-external-dependency isolation stubs."""
from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import sys
from pathlib import Path
from typing import Optional

import pytest

from agentbisect.auto_stub import (
    AutoStubModule,
    AutoStubObject,
    MissingDepStubFinder,
    flush_stub_log,
    get_stub_report,
    install_missing_dep_stubs,
    uninstall_missing_dep_stubs,
)
from agentbisect.trace import trace_script


@pytest.fixture(autouse=True)
def _cleanup_auto_stub():
    try:
        yield
    finally:
        uninstall_missing_dep_stubs()


def _exec_as_workspace_file(ws: Path, rel_name: str, code: str) -> dict:
    """Execute Python source whose frame co_filename points inside ws."""
    target = ws / rel_name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(code, encoding="utf-8")
    ns: dict = {"__file__": str(target), "__name__": "__workspace_test__"}
    exec(compile(code, str(target), "exec"), ns)
    return ns


def test_missing_external_sdk_import_and_report(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    finder = install_missing_dep_stubs(ws)
    assert sys.meta_path[-1] is finder
    assert isinstance(finder, MissingDepStubFinder)

    ns = _exec_as_workspace_file(
        ws,
        "app.py",
        """
import nonexistent_cloud_sdk as ext
from nonexistent_cloud_sdk.v2 import Client

cli = Client(api_key="demo")
resp = cli.completions.create(model="x")
flag = bool(resp)
items = list(resp)
""",
    )
    assert isinstance(ns["ext"], AutoStubModule)
    assert isinstance(ns["cli"], AutoStubObject)
    assert ns["flag"] is False
    assert ns["items"] == []

    report = get_stub_report()
    by_mod = {entry["module"]: entry for entry in report}
    assert "nonexistent_cloud_sdk" in by_mod
    assert "nonexistent_cloud_sdk.v2" in by_mod
    v2 = by_mod["nonexistent_cloud_sdk.v2"]
    assert "Client" in v2["attributes"]
    assert v2["call_count"] >= 2

    log_file = tmp_path / "stub_report.json"
    written = flush_stub_log(log_file)
    assert written == log_file
    loaded = json.loads(log_file.read_text(encoding="utf-8"))
    assert loaded == report


def test_decorators_preserve_real_business_functions(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    install_missing_dep_stubs(ws)

    ns = _exec_as_workspace_file(
        ws,
        "tools.py",
        """
import missing_agent_framework as ext

@ext.tool
def double_value(x: int) -> int:
    return x * 2

@ext.tool(name="adder", retries=3)
def add_values(a: int, b: int) -> int:
    return a + b

@ext.router.post("/async")
async def async_multiply(x: int, y: int) -> int:
    return x * y
""",
    )

    assert not isinstance(ns["double_value"], AutoStubObject)
    assert ns["double_value"](21) == 42

    assert not isinstance(ns["add_values"], AutoStubObject)
    assert ns["add_values"](17, 25) == 42

    assert inspect.iscoroutinefunction(ns["async_multiply"])
    assert asyncio.run(ns["async_multiply"](6, 7)) == 42

    report = get_stub_report()
    entry = next(r for r in report if r["module"] == "missing_agent_framework")
    assert "tool" in entry["attributes"]
    assert entry["call_count"] >= 5


def test_subclassing_external_base_and_type_annotations(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    install_missing_dep_stubs(ws)

    ns = _exec_as_workspace_file(
        ws,
        "agents.py",
        """
from abc import ABC
from typing import Optional
import missing_orchestrator as ext

class WorkerAgent(ext.BaseAgent, ext.TracingMixin, ABC, table=True):
    def __init__(self, factor: int) -> None:
        super().__init__(name="worker")
        self.factor = factor

    def compute(self, x: int) -> int:
        self.emit_telemetry("compute")
        return x * self.factor

class GenericWorker(ext.GenericBase[str]):
    def ping(self) -> str:
        return "pong"

def annotate_union(c: ext.Client | None = None, opt: Optional[ext.Client] = None) -> int:
    return 1 if (c is None and opt is None) else 0
""",
    )

    worker = ns["WorkerAgent"](3)
    assert worker.compute(14) == 42
    assert ns["GenericWorker"]().ping() == "pong"
    assert ns["annotate_union"]() == 1


def test_with_context_and_business_exceptions_not_swallowed(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    install_missing_dep_stubs(ws)

    ns = _exec_as_workspace_file(
        ws,
        "ctx.py",
        """
import missing_tracer_sdk as ext

entered = False
with ext.start_span("op") as span:
    span.set_attribute("k", "v")
    entered = True

def fail_inside_with():
    with ext.start_span("failing"):
        raise ValueError("real business value error")

def divide_by_zero():
    return 1 / 0
""",
    )
    assert ns["entered"] is True

    with pytest.raises(ValueError, match="real business value error"):
        ns["fail_inside_with"]()

    with pytest.raises(ZeroDivisionError):
        ns["divide_by_zero"]()


def test_workspace_internal_missing_modules_still_raise(tmp_path: Path):
    ws = tmp_path / "repo"
    (ws / "local_pkg").mkdir(parents=True)
    (ws / "local_pkg" / "__init__.py").write_text("", encoding="utf-8")
    (ws / "local_helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    (ws / "src" / "src_pkg").mkdir(parents=True)
    (ws / "src" / "src_pkg" / "__init__.py").write_text("", encoding="utf-8")

    install_missing_dep_stubs(ws)

    sys.path.insert(0, str(ws))
    sys.path.insert(0, str(ws / "src"))
    try:
        with pytest.raises(ModuleNotFoundError):
            _exec_as_workspace_file(ws, "check1.py", "import local_pkg.does_not_exist\n")

        with pytest.raises(ModuleNotFoundError):
            _exec_as_workspace_file(ws, "check2.py", "import local_helper.nonexistent\n")

        with pytest.raises(ModuleNotFoundError):
            _exec_as_workspace_file(ws, "check3.py", "import src_pkg.missing_sub\n")
    finally:
        for p in (str(ws), str(ws / "src")):
            if p in sys.path:
                sys.path.remove(p)
        for mod in list(sys.modules):
            if mod == "local_pkg" or mod.startswith("local_pkg.") or mod == "local_helper" or mod == "src_pkg" or mod.startswith("src_pkg."):
                sys.modules.pop(mod, None)


def test_protected_stdlib_and_deny_list_never_stubbed(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    install_missing_dep_stubs(ws, deny_modules={"custom_denied_pkg"})

    for forbidden in (
        "json.nonexistent_submod",
        "agentbisect.nonexistent_submod",
        "pytest.nonexistent_submod",
        "pydantic.nonexistent_submod",
        "custom_denied_pkg.sub",
    ):
        with pytest.raises(ModuleNotFoundError):
            _exec_as_workspace_file(ws, "deny_check.py", f"import {forbidden}\n")


def test_site_packages_optional_dependency_probe_unaffected(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    fake_site_packages = tmp_path / "venv" / "Lib" / "site-packages"
    fake_site_packages.mkdir(parents=True)
    (fake_site_packages / "installed_third_party_probe.py").write_text(
        """
try:
    import optional_native_accel_xyz
    HAS_ACCEL = True
except ImportError:
    optional_native_accel_xyz = None
    HAS_ACCEL = False
""",
        encoding="utf-8",
    )

    install_missing_dep_stubs(ws, scope_to_workspace=True)
    sys.path.insert(0, str(fake_site_packages))
    try:
        ns = _exec_as_workspace_file(
            ws,
            "use_installed.py",
            """
import installed_third_party_probe as tp
import workspace_missing_sdk as ext

HAS_ACCEL = tp.HAS_ACCEL
ACCEL_OBJ = tp.optional_native_accel_xyz
EXT_MOD = ext
""",
        )
        assert ns["HAS_ACCEL"] is False
        assert ns["ACCEL_OBJ"] is None
        assert isinstance(ns["EXT_MOD"], AutoStubModule)
        stubbed_names = {entry["module"] for entry in get_stub_report()}
        assert "workspace_missing_sdk" in stubbed_names
        assert "optional_native_accel_xyz" not in stubbed_names
    finally:
        if str(fake_site_packages) in sys.path:
            sys.path.remove(str(fake_site_packages))
        sys.modules.pop("installed_third_party_probe", None)


def test_scope_to_workspace_false_and_uninstall_cleanup(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    install_missing_dep_stubs(ws, scope_to_workspace=False)

    mod = importlib.import_module("ephemeral_missing_pkg_12345")
    assert isinstance(mod, AutoStubModule)
    assert "ephemeral_missing_pkg_12345" in sys.modules

    uninstall_missing_dep_stubs()
    assert "ephemeral_missing_pkg_12345" not in sys.modules
    assert get_stub_report() == []
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("ephemeral_missing_pkg_12345")


def test_trace_script_end_to_end_auto_stub_enabled_and_disabled(tmp_path: Path):
    repo = tmp_path / "sample_repo"
    repo.mkdir()
    (repo / "my_local_pkg").mkdir()
    (repo / "my_local_pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "my_local_pkg" / "logic.py").write_text(
        """
import missing_vendor_sdk as vendor
from missing_vendor_sdk.tools import tool

@tool
def multiply(x: int) -> int:
    return x * 3

@tool(name="plus_one")
def plus_one(x: int) -> int:
    return x + 1

class CustomRunner(vendor.BaseRunner):
    def execute(self, n: int) -> int:
        with vendor.trace_ctx("run"):
            return plus_one(multiply(n))
""",
        encoding="utf-8",
    )
    (repo / "run_ok.py").write_text(
        """
from my_local_pkg.logic import CustomRunner

runner = CustomRunner(mode="demo")
print(f"RESULT={runner.execute(10)}")
""",
        encoding="utf-8",
    )
    (repo / "run_clean.py").write_text("print('CLEAN_OK')\n", encoding="utf-8")
    (repo / "run_internal_missing.py").write_text(
        "import my_local_pkg.typo_missing\n",
        encoding="utf-8",
    )
    (repo / "run_runtime_error.py").write_text(
        """
import missing_vendor_sdk as vendor
vendor.init()
raise ValueError("business failure after stub")
""",
        encoding="utf-8",
    )

    out_dir = tmp_path / "trace_out"

    # 1) Default auto_stub_missing=False still raises ModuleNotFoundError
    res_default = trace_script(
        repo,
        "run_ok.py",
        output_dir=out_dir,
        attach_rail=False,
    )
    assert res_default["returncode"] != 0
    assert "ModuleNotFoundError" in res_default["stderr"]
    assert "missing_vendor_sdk" in res_default["stderr"]
    assert res_default["stubbed_imports"] == []
    assert res_default["execution_env"] == "isolated_clean"

    # 2) auto_stub_missing=True isolates missing vendor SDK and runs real business logic
    res_stubbed = trace_script(
        repo,
        "run_ok.py",
        output_dir=out_dir,
        attach_rail=False,
        offline=True,
        auto_stub_missing=True,
    )
    assert res_stubbed["returncode"] == 0, res_stubbed["stderr"]
    assert "RESULT=31" in res_stubbed["stdout"]
    assert res_stubbed["execution_env"] == "isolated_with_missing_dep_stubs"
    by_mod = {entry["module"]: entry for entry in res_stubbed["stubbed_imports"]}
    assert "missing_vendor_sdk" in by_mod
    assert "missing_vendor_sdk.tools" in by_mod
    assert "BaseRunner" in by_mod["missing_vendor_sdk"]["attributes"]
    assert "tool" in by_mod["missing_vendor_sdk.tools"]["attributes"]
    assert by_mod["missing_vendor_sdk.tools"]["call_count"] >= 3
    # Ensure temp stub log did not pollute workspace file_diff
    assert res_stubbed["file_diff"]["added"] == []
    assert res_stubbed["file_diff"]["modified"] == []

    # 3) auto_stub_missing=True with no missing deps reports isolated_clean honestly
    res_clean = trace_script(
        repo,
        "run_clean.py",
        output_dir=out_dir,
        attach_rail=False,
        auto_stub_missing=True,
    )
    assert res_clean["returncode"] == 0, res_clean["stderr"]
    assert "CLEAN_OK" in res_clean["stdout"]
    assert res_clean["stubbed_imports"] == []
    assert res_clean["execution_env"] == "isolated_clean"

    # 4) Internal missing workspace module still raises ModuleNotFoundError under auto_stub_missing=True
    res_internal = trace_script(
        repo,
        "run_internal_missing.py",
        output_dir=out_dir,
        attach_rail=False,
        auto_stub_missing=True,
    )
    assert res_internal["returncode"] != 0
    assert "ModuleNotFoundError" in res_internal["stderr"]
    assert "my_local_pkg.typo_missing" in res_internal["stderr"]
    assert res_internal["stubbed_imports"] == []
    assert res_internal["execution_env"] == "isolated_clean"

    # 5) Business ValueError is NOT swallowed, and stubbed_imports is still flushed on exit
    res_err = trace_script(
        repo,
        "run_runtime_error.py",
        output_dir=out_dir,
        attach_rail=False,
        auto_stub_missing=True,
    )
    assert res_err["returncode"] != 0
    assert "ValueError: business failure after stub" in res_err["stderr"]
    assert res_err["execution_env"] == "isolated_with_missing_dep_stubs"
    assert any(e["module"] == "missing_vendor_sdk" for e in res_err["stubbed_imports"])
