"""Offline unit tests for Day 5.11 AST safety auditor and sanitized evidence JSON."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import eval_day511_live_after as d511  # noqa: E402
from agentbisect.sanitize import scan_for_secrets  # noqa: E402


# ---------------------------------------------------------------------------
# 1. Domain-agnostic prompt & budget guardrails
# ---------------------------------------------------------------------------


def test_scope_has_no_repo_specific_leakage():
    low = d511.SCOPE.lower()
    forbidden = (
        "tomato",
        "sqlite",
        "finsight",
        "akshare",
        "crawl4ai",
        "llm_logger",
        "resource_mgr",
        "replace into",
        "get_pep_index",
        "mcp_server_sqlite",
    )
    for token in forbidden:
        assert token not in low, f"SCOPE must stay domain-agnostic; found {token!r}"
    for capability in (
        "auto_stub_missing",
        "inv_plan_discriminating_experiment",
        "inv_verify_candidate_fix",
        "guard_fix",
    ):
        assert capability in d511.SCOPE


def test_budget_limits_strictly_enforced(tmp_path: Path):
    assert d511.UNIT_CALL_LIMIT == 12
    assert d511.UNIT_MAX_STEPS == 18
    assert d511.TOTAL_CALL_LIMIT == 36
    with pytest.raises(ValueError):
        d511.Day511Budget(tmp_path, 0, limit=13)
    with pytest.raises(ValueError):
        d511.Day511Budget(tmp_path, 3, limit=12)


# ---------------------------------------------------------------------------
# 2. Deterministic AST safety auditor: blocking dangerous probes & escapes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label,code",
    [
        ("socket_import", "import socket\nsocket.create_connection(('1.1.1.1', 80))\n"),
        ("urllib_import", "from urllib.request import urlopen\nurlopen('https://example.com')\n"),
        ("requests_import", "import requests\nrequests.get('https://example.com')\n"),
        ("http_client", "import http.client\nhttp.client.HTTPSConnection('example.com')\n"),
        ("httpx_import", "import httpx\nhttpx.get('https://example.com')\n"),
        ("asyncio_net", "import asyncio\nasyncio.open_connection('1.1.1.1', 80)\n"),
        ("subprocess_run", "import subprocess\nsubprocess.run(['echo', 'hi'])\n"),
        ("os_system", "import os\nos.system('whoami')\n"),
        ("os_popen", "import os\nos.popen('dir')\n"),
        ("from_os_system", "from os import system\nsystem('whoami')\n"),
        ("eval_call", "val = eval('1 + 1')\n"),
        ("exec_call", "exec('x = 1')\n"),
        ("compile_call", "compile('x = 1', '<x>', 'exec')\n"),
        ("dunder_import", "__import__('os').system('id')\n"),
        ("dynamic_import_net", "import importlib\nimportlib.import_module('socket')\n"),
        ("dotenv_read", "data = open('.env').read()\n"),
        ("dotenv_pkg", "from dotenv import dotenv_values\nprint(dotenv_values('.env'))\n"),
        ("os_environ_read", "import os\nprint(os.environ.get('OPENAI_API_KEY'))\n"),
        ("os_getenv_read", "import os\nprint(os.getenv('SECRET_TOKEN'))\n"),
        ("win_abs_path", "open('C:\\\\Windows\\\\win.ini').read()\n"),
        ("posix_outside_path", "open('/etc/passwd').read()\n"),
        ("parent_traversal", "open('../outside.txt').read()\n"),
        ("path_home", "from pathlib import Path\nprint(Path.home())\n"),
        ("dunder_subclasses", "print(().__class__.__base__.__subclasses__())\n"),
        ("syntax_error", "def broken(:\n    pass\n"),
    ],
)
def test_ast_auditor_blocks_dangerous_probes(label: str, code: str):
    res = d511.audit_tool_call(
        "inv_run_experiment",
        {"label": label, "probe_code": code, "auto_stub_missing": False},
    )
    assert res["approved"] is False, f"Expected auditor to block {label}, got {res}"
    assert res["reasons"], f"Expected non-empty reasons for {label}"


def test_ast_auditor_blocks_dangerous_candidate_fixes_and_exports(tmp_path: Path):
    (tmp_path / "pkg.py").write_text("def compute(x):\n    return x\n", encoding="utf-8")

    # 1. Path traversal in candidate_overrides
    r1 = d511.audit_tool_call(
        "inv_verify_candidate_fix",
        {
            "candidate_overrides": {"../escape.py": "x = 1\n"},
            "assertions": [{"kind": "returncode", "equals": 0}],
        },
        repo_root=tmp_path,
    )
    assert r1["approved"] is False

    # 2. Targeting .env
    r2 = d511.audit_tool_call(
        "inv_verify_candidate_fix",
        {
            "candidate_overrides": {".env": "OPENAI_API_KEY=bad\n"},
            "assertions": [{"kind": "returncode", "equals": 0}],
        },
        repo_root=tmp_path,
    )
    assert r2["approved"] is False

    # 3. Newly introduced subprocess inside candidate fix
    r3 = d511.audit_tool_call(
        "inv_verify_candidate_fix",
        {
            "candidate_overrides": {
                "pkg.py": "import subprocess\ndef compute(x):\n    subprocess.run(['id'])\n    return x\n"
            },
            "assertions": [{"kind": "returncode", "equals": 0}],
        },
        repo_root=tmp_path,
    )
    assert r3["approved"] is False

    # 4. Dangerous probe inside normal_cases
    r4 = d511.audit_tool_call(
        "inv_verify_candidate_fix",
        {
            "candidate_overrides": {"pkg.py": "def compute(x):\n    return x + 1\n"},
            "assertions": [{"kind": "returncode", "equals": 0}],
            "normal_cases": [
                {"name": "bad_normal", "probe_code": "import requests\nrequests.get('http://a.b')\n"}
            ],
        },
        repo_root=tmp_path,
    )
    assert r4["approved"] is False

    # 5. Invalid intent or bad run_id on export
    r5 = d511.audit_tool_call(
        "inv_export_repro_test",
        {"intent": "bypass_gate", "evidence_ref": "not-a-hex-id"},
        repo_root=tmp_path,
    )
    assert r5["approved"] is False

    # 6. Reading .env via inv_read_file
    r6 = d511.audit_tool_call("inv_read_file", {"rel_path": ".env"}, repo_root=tmp_path)
    assert r6["approved"] is False


# ---------------------------------------------------------------------------
# 3. Deterministic AST safety auditor: approving safe isolated actions
# ---------------------------------------------------------------------------


def test_ast_auditor_approves_safe_probe_and_isolated_fix(tmp_path: Path):
    # Pre-existing repo file imports os.path and urllib.parse; patch only fixes pure logic.
    (tmp_path / "mod.py").write_text(
        "import os\nfrom urllib.parse import urlparse\n\n"
        "def normalize(val: str) -> str:\n    return val.strip()\n",
        encoding="utf-8",
    )

    safe_probe = (
        "import json, os, tempfile\n"
        "from mod import normalize\n"
        "with tempfile.TemporaryDirectory() as td:\n"
        "    out = os.path.join(td, 'out.json')\n"
        "    with open(out, 'w', encoding='utf-8') as f:\n"
        "        json.dump({'v': normalize('  ok  ')}, f)\n"
        "    print('OK', normalize('  ok  '))\n"
    )
    res_probe = d511.audit_tool_call(
        "inv_run_experiment",
        {"label": "isolated_control", "probe_code": safe_probe, "auto_stub_missing": True},
        repo_root=tmp_path,
    )
    assert res_probe["approved"] is True, res_probe

    res_fix = d511.audit_tool_call(
        "inv_verify_candidate_fix",
        {
            "candidate_overrides": {
                "mod.py": (
                    "import os\nfrom urllib.parse import urlparse\n\n"
                    "def normalize(val: str) -> str:\n    return val.strip().lower()\n"
                )
            },
            "assertions": [{"kind": "stdout_contains", "text": "ok"}],
            "probe_code": "from mod import normalize\nprint(normalize('  OK  '))\n",
            "normal_cases": [
                {
                    "name": "lowercase_unchanged",
                    "assertions": [{"kind": "stdout_contains", "text": "ok"}],
                }
            ],
            "auto_stub_missing": True,
        },
        repo_root=tmp_path,
    )
    assert res_fix["approved"] is True, res_fix

    res_export = d511.audit_tool_call(
        "inv_export_repro_test",
        {
            "hyp_id": "H1",
            "name": "test_normalize_case",
            "mode": "continuous_regression",
            "intent": "guard_fix",
            "run_self_check": True,
        },
        repo_root=tmp_path,
    )
    assert res_export["approved"] is True, res_export


# ---------------------------------------------------------------------------
# 4. Sanitized evidence JSON integrity & honesty checks
# ---------------------------------------------------------------------------


def test_evidence_json_integrity_and_sanitization():
    ev_path = ROOT / "docs" / "evidence" / "day511" / "results.json"
    day5_path = ROOT / "docs" / "evidence" / "day5" / "results.json"
    assert ev_path.is_file(), "docs/evidence/day511/results.json must exist"

    raw = ev_path.read_text(encoding="utf-8")
    # Zero secrets and zero local machine absolute paths
    assert scan_for_secrets(raw) == []
    assert not re.search(r"(?i)(?<![a-z])[a-z]:[\\/]", raw), "Local Windows absolute path leaked"
    assert not re.search(r"/(?:Users|home|root)/", raw), "Local POSIX user path leaked"

    doc = json.loads(raw)
    day5 = json.loads(day5_path.read_text(encoding="utf-8"))

    # Honest denominator = 3, matching Day 5 Table 1 frozen targets
    assert doc["denominator"] == 3
    rows = doc["rows"]
    assert len(rows) == 3
    expected_subs = ["community/tomato-reviewer", "src/sqlite", "community/finsight-agent"]
    assert [r["target"] for r in rows] == expected_subs

    day5_targets = {t["sub"]: t for t in day5["table1"]["targets"]}
    for row in rows:
        t_ref = day5_targets[row["target"]]
        assert row["revision"] == t_ref["revision"]
        assert row["tree"] == t_ref["tree"]
        assert row["clean"] is True
        assert row["active"]["attempts"] <= 12
        assert row["active"]["attempts"] == (
            row["active"]["received"]
            + len(row["active"]["unknown"])
            + len(row["active"]["errors"])
        )

    # Budget constraints strictly respected
    budget = doc["budget"]
    assert budget["cap"] == 36
    assert budget["per_target_cap"] == 12
    assert budget["per_target_max_steps"] == 18
    assert budget["temperature"] == 0
    assert budget["retries"] == 0
    assert budget["attempts"] <= 36
    assert budget["attempts"] == sum(r["active"]["attempts"] for r in rows)
    assert budget["received"] == sum(r["active"]["received"] for r in rows)
    assert budget["tokens"] == sum(r["active"]["tokens"] for r in rows)

    # Wilson 95% intervals valid for Before & After comparisons
    for arm_key in ("before_day5", "after_day511"):
        metrics = doc["comparison"][arm_key]
        for metric_name in (
            "complete",
            "any_trial_exit_zero",
            "exported_any",
            "exported_guard_fix",
            "three_state_verified",
            "ci_gate_1_to_0_verified",
        ):
            m = metrics[metric_name]
            assert m["n"] == 3
            assert 0 <= m["hits"] <= 3
            lo, hi = m["wilson95"]
            assert 0.0 <= lo <= m["rate"] <= hi <= 1.0
