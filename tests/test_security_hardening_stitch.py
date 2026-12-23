"""Security regression tests for Stitch Loop P0/P1/P2 findings."""
from __future__ import annotations

import asyncio
import io
import json
import zipfile
from pathlib import Path

import pytest

from agentbisect.artifacts import inspect_container
from agentbisect.bisect_git import bisect_commits, make_script_predicate
from agentbisect.contract_diff import diff_git_contracts
from agentbisect.evolution_gate import EvolutionVerificationGate, PendingSkillChange
from agentbisect.parts import Package
from agentbisect.repro_export import (
    evaluate_assertions,
    export_repro_test_package,
    safe_workspace_path,
    validate_rel_assertion_path,
)


def test_p0_export_repro_self_check_strips_host_secrets_and_mcp_requires_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(
        "import os\n"
        "print('LEAK=' + os.environ.get('SUPER_SECRET_HOST_TOKEN', 'NONE'))\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SUPER_SECRET_HOST_TOKEN", "sk-host-canary-999999999999")

    # 1. Self-check must NEVER receive host secrets in env
    exported = export_repro_test_package(
        name="secret_strip_check",
        repo_path=repo,
        script_rel="app.py",
        assertions=[
            {"kind": "returncode", "equals": 0},
            {"kind": "stdout_contains", "text": "LEAK=NONE"},
            {"kind": "stdout_not_contains", "text": "sk-host-canary"},
        ],
        output_dir=tmp_path / "exp_clean",
        run_self_check=True,
        mode="continuous_regression",
        intent="guard_fix",
    )
    assert exported["self_check"]["ran"] is True
    assert exported["self_check"]["passed"] is True, exported["self_check"]["output"]

    # 2. MCP export_repro_test refuses unconfirmed run_self_check=True
    from mcp.shared.memory import create_connected_server_and_client_session
    from agentbisect.connector import server

    srv = server(tmp_path / "mcp_runs", allow_roots=[repo, tmp_path / "mcp_out"], universal=True)
    (tmp_path / "mcp_out").mkdir()

    async def _check() -> None:
        async with create_connected_server_and_client_session(srv._mcp_server) as client:
            res = await client.call_tool(
                "export_repro_test",
                {
                    "name": "unconfirmed_self_check",
                    "repo_path": str(repo),
                    "script_rel": "app.py",
                    "assertions": [{"kind": "returncode", "equals": 0}],
                    "output_dir": str(tmp_path / "mcp_out" / "u1"),
                    "run_self_check": True,
                },
            )
            assert not res.isError
            data = json.loads(res.content[0].text)
            assert data["self_check"]["ran"] is False
            assert data["self_check"]["skipped_reason"] == "confirmation_required"

    asyncio.run(_check())


def test_p1_git_bisect_script_and_ref_block_traversal_and_option_injection(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Invalid script_rel"):
        make_script_predicate("../escape.py")
    with pytest.raises(ValueError, match="Invalid script_rel"):
        make_script_predicate(str(tmp_path / "abs.py"))
    with pytest.raises(ValueError, match="secret"):
        make_script_predicate(".env")

    repo = tmp_path / "fake_repo"
    repo.mkdir()
    with pytest.raises(ValueError, match="Invalid Git ref"):
        bisect_commits(repo, "--exec=calc", "HEAD", lambda _w: True)
    with pytest.raises(ValueError, match="Invalid Git ref"):
        bisect_commits(repo, "HEAD~1", "--output=/tmp/x", lambda _w: True)


def test_p1_p2_file_assertions_and_evolution_overrides_block_traversal_and_secrets(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "canary.txt"
    outside.write_text("SECRET_CANARY", encoding="utf-8")

    for bad in ("../canary.txt", str(outside), ".env", "sub/.env.local"):
        with pytest.raises(ValueError):
            validate_rel_assertion_path(bad)
        with pytest.raises(ValueError):
            safe_workspace_path(ws, bad)
        with pytest.raises(ValueError):
            evaluate_assertions(
                [{"kind": "file_contains", "path": bad, "text": "SECRET"}],
                returncode=0,
                workspace=ws,
            )

    # Evolution gate must reject traversing file_overrides
    (ws / "app.py").write_text("print('ok')\n", encoding="utf-8")
    (ws / "SKILL.md").write_text("# base\n", encoding="utf-8")
    gate = EvolutionVerificationGate(
        ws,
        "app.py",
        [{"name": "escape", "gate": "repro", "file_overrides": {"../pwn.txt": "boom"}, "assertions": [{"kind": "returncode", "equals": 0}]}],
    )
    with pytest.raises(ValueError):
        gate.verify(PendingSkillChange("SKILL.md", "# updated\n", mode="replace"))


def test_p2_contract_diff_blocks_git_option_injection(tmp_path: Path) -> None:
    repo = tmp_path / "r"
    (repo / ".git").mkdir(parents=True)
    with pytest.raises(ValueError, match="Invalid Git ref"):
        diff_git_contracts(repo, base_ref="--output=pwn.tar", head_ref="HEAD")
    with pytest.raises(ValueError, match="Invalid Git ref"):
        diff_git_contracts(repo, base_ref="HEAD~1", head_ref="--exec=id")


def test_p2_streaming_zip_decompression_enforces_budget(tmp_path: Path) -> None:
    # Build a valid small zip then test tiny budget enforcement in both artifacts and parts
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("notes.txt", "A" * 200_000)
    raw = buf.getvalue()

    # Valid under default budget
    res = inspect_container(raw)
    assert res["part_count"] == 1

    # Enforced during streaming read when budget is small
    pkg = Package(limit=50_000)
    with pytest.raises(ValueError, match="oversized|size exceeded"):
        pkg.read(raw)
