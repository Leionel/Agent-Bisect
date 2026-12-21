"""Tests for Phase 2 generic enhancements: MCP Tool scanning & probe_code counterfactual export."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from agentbisect.intake import scan_repo
from agentbisect.investigator import (
    InvestigationStore,
    _ACTIVE_CTX,
    _tool_run_experiment,
)


def test_scan_repo_detects_mcp_types_tool_declarations(tmp_path: Path) -> None:
    repo = tmp_path / "sample_mcp"
    src = repo / "src" / "sample_mcp"
    src.mkdir(parents=True)
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "server.py").write_text(
        """
import enum
import mcp.types as types

class Ops(enum.Enum):
    STATUS = "status"

def list_tools():
    return [
        types.Tool(
            name="read_items",
            description="List items from storage",
            inputSchema={
                "type": "object",
                "properties": {
                    "include_archived": {"type": "boolean"},
                    "limit": {"type": "integer"},
                },
            },
        ),
        types.Tool(
            name="write_item",
            description="Create or update an item record",
            inputSchema={
                "type": "object",
                "properties": {
                    "overwrite": {"type": "boolean"},
                },
            },
        ),
        types.Tool(
            name=Ops.STATUS.value,
            description="Show current status",
            inputSchema={"type": "object", "properties": {}},
        ),
    ]
""",
        encoding="utf-8",
    )

    profile = scan_repo(repo)
    assert "mcp" in profile["frameworks"]
    by_name = {t["name"]: t for t in profile["tools"]}
    assert set(by_name) == {"read_items", "write_item", "status"}
    assert by_name["read_items"]["bool_params"] == ["include_archived"]
    assert by_name["read_items"]["effect"] == "read_only"
    assert by_name["write_item"]["bool_params"] == ["overwrite"]
    assert by_name["write_item"]["effect"] == "local_write"
    assert by_name["status"]["effect"] == "read_only"


def test_probe_code_experiment_exports_continuous_regression_for_src_layout(tmp_path: Path) -> None:
    repo = tmp_path / "lib_repo"
    pkg = repo / "src" / "tiny_calc"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "math_util.py").write_text(
        "def compute(x: int) -> int:\n    return x * 2\n",
        encoding="utf-8",
    )

    store = InvestigationStore(tmp_path / "inv_store")
    created = store.create("tiny-calc", "Verify compute output", repo_root=str(repo), script_rel=None)
    inv_id = created["inv_id"]

    probe = (
        "from tiny_calc.math_util import compute\n"
        "val = compute(21)\n"
        "print(f'RESULT={val}')\n"
        "assert val == 42, f'unexpected {val}'\n"
    )
    tok = _ACTIVE_CTX.set({"store": store, "inv_id": inv_id})
    try:
        raw = _tool_run_experiment(label="probe_compute", probe_code=probe)
    finally:
        _ACTIVE_CTX.reset(tok)

    trial = json.loads(raw)
    assert trial["returncode"] == 0
    assert trial["script_rel"] == "_ab_probe.py"
    assert "_ab_probe.py" in trial["file_overrides"]
    assert "RESULT=42" in trial["stdout"]

    store.upsert_hypothesis(
        inv_id,
        {
            "hyp_id": "H1",
            "statement": "compute(21) should return 42",
            "prediction": "probe exits 0 with RESULT=42",
            "status": "confirmed",
            "evidence_ref": trial["run_id"],
            "reverse_checked": True,
        },
    )
    exported = store.export_confirmed_repro_test(
        inv_id,
        hyp_id="H1",
        name="tiny_calc_probe",
        mode="continuous_regression",
        run_self_check=True,
    )
    assert exported["zero_agentbisect_import"] is True
    assert exported["self_check"]["passed"] is True

    test_file = Path(exported["test_file"])
    assert "import agentbisect" not in test_file.read_text(encoding="utf-8")

    # Mutate live repo source and confirm continuous_regression catches regression
    (pkg / "math_util.py").write_text(
        "def compute(x: int) -> int:\n    return x * 3\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["AGENTBISECT_TARGET_REPO"] = str(repo)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", str(test_file), "-q"],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert proc.returncode != 0, f"Expected regression failure, got stdout={proc.stdout}\nstderr={proc.stderr}"
