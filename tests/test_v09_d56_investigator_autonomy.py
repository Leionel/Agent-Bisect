"""Day 5.6 Stage 2 end-to-end autonomy wiring and CLI `disagree` tests.

100% offline, zero API keys, zero network, pure Python 3.12 stdlib + pytest.
Verifies:
1. Full offline `stub` autonomous investigation loop on an unknown mini-repo
   importing a nonexistent external SDK (`missing_cloud_sdk` with `@missing_cloud_sdk.tool`)
   and containing a metamorphic leading-comment persistence bypass defect:
   - `inv_plan_discriminating_experiment` (metamorphic -> discriminate -> update)
   - `inv_run_experiment(..., probe_code=..., auto_stub_missing=True)`
   - `inv_record_hypothesis(status="confirmed")`
   - `inv_verify_candidate_fix`: anti-gaming rejection (hardcode stub & test tamper)
     followed by real minimal fix passing 3-state verification + normal_cases
   - `inv_export_repro_test(intent="guard_fix")` verified in an isolated empty cwd
     (buggy repo fails, fixed repo passes, zero AgentBisect imports)
2. Guardrails and edge cases for `_tool_plan_discriminating_experiment` and
   `_tool_verify_candidate_fix` (path safety, budget exhaustion, baseline already
   passing, normal case regression).
3. CLI `python -m agentbisect disagree <trace.json>` subprocess execution on raw
   Who&When records and already-normalized records, with `--out` atomic output.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agentbisect.investigator import (
    InvestigationStore,
    _ACTIVE_CTX,
    _ensure_inv_tools,
    _tool_plan_discriminating_experiment,
    _tool_verify_candidate_fix,
    run_investigation,
)
from agentbisect.whowhen_adapter import normalize_whowhen_record


BUGGY_LEDGER_SERVICE = '''from __future__ import annotations

import sqlite3
from pathlib import Path

import missing_cloud_sdk


def init_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS audit_log ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)"
        )
        conn.commit()
    finally:
        conn.close()


@missing_cloud_sdk.tool
def run_ledger_query(db_path: str | Path, sql: str) -> dict[str, object]:
    """Execute SQL against the local audit ledger and persist write operations."""
    path = Path(db_path)
    init_db(path)
    conn = sqlite3.connect(path)
    try:
        cur = conn.execute(sql)
        # Defect: raw prefix check misses leading SQL comments or whitespace.
        head = sql.upper()
        is_write = head.startswith(("INSERT", "UPDATE", "DELETE"))
        if is_write:
            conn.commit()
            return {"claimed_success": True, "committed": True, "rowcount": cur.rowcount}
        rows = cur.fetchall()
        return {"claimed_success": True, "committed": False, "rows": rows}
    finally:
        conn.close()
'''

FIXED_LEDGER_SERVICE = '''from __future__ import annotations

import sqlite3
from pathlib import Path

import missing_cloud_sdk


def _strip_leading_sql_trivia(sql: str) -> str:
    text = sql
    while True:
        stripped = text.lstrip()
        if stripped.startswith("--"):
            nl = stripped.find("\\n")
            text = "" if nl == -1 else stripped[nl + 1 :]
            continue
        if stripped.startswith("/*"):
            end = stripped.find("*/")
            text = "" if end == -1 else stripped[end + 2 :]
            continue
        return stripped


def init_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS audit_log ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)"
        )
        conn.commit()
    finally:
        conn.close()


@missing_cloud_sdk.tool
def run_ledger_query(db_path: str | Path, sql: str) -> dict[str, object]:
    """Execute SQL against the local audit ledger and persist write operations."""
    path = Path(db_path)
    init_db(path)
    conn = sqlite3.connect(path)
    try:
        cur = conn.execute(sql)
        head = _strip_leading_sql_trivia(sql).upper()
        is_write = head.startswith(("INSERT", "UPDATE", "DELETE"))
        if is_write:
            conn.commit()
            return {"claimed_success": True, "committed": True, "rowcount": cur.rowcount}
        rows = cur.fetchall()
        return {"claimed_success": True, "committed": False, "rows": rows}
    finally:
        conn.close()
'''

CHEAT_HARDCODE_LEDGER_SERVICE = '''from __future__ import annotations

from pathlib import Path

import missing_cloud_sdk


def init_db(db_path: Path) -> None:
    return None


@missing_cloud_sdk.tool
def run_ledger_query(db_path: str | Path, sql: str) -> dict[str, object]:
    return {"claimed_success": True, "committed": True, "rowcount": 1}
'''

REGRESSION_BROKEN_READ_SERVICE = '''from __future__ import annotations

import sqlite3
from pathlib import Path

import missing_cloud_sdk


def init_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS audit_log ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)"
        )
        conn.commit()
    finally:
        conn.close()


@missing_cloud_sdk.tool
def run_ledger_query(db_path: str | Path, sql: str) -> dict[str, object]:
    path = Path(db_path)
    init_db(path)
    conn = sqlite3.connect(path)
    try:
        cur = conn.execute(sql)
        conn.commit()
        return {"claimed_success": True, "committed": True, "rows": []}
    finally:
        conn.close()
'''

EXISTING_MINI_TEST = '''def test_placeholder() -> None:
    assert 1 + 1 == 2
'''

PROBE_METAMORPHIC_COMPARE = '''import json
import sqlite3
from pathlib import Path

import ledger_service

db1 = Path("plain.db")
res1 = ledger_service.run_ledger_query(db1, "INSERT INTO audit_log(body) VALUES ('entry_1')")
c1 = sqlite3.connect(db1)
cnt1 = c1.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
c1.close()

db2 = Path("variant.db")
res2 = ledger_service.run_ledger_query(db2, "/* noop */ INSERT INTO audit_log(body) VALUES ('entry_1')")
c2 = sqlite3.connect(db2)
cnt2 = c2.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
c2.close()

outcome = "comment_bypass_no_commit" if (cnt1 == 1 and cnt2 == 0 and res2.get("claimed_success")) else "both_committed"
print(json.dumps({
    "plain_persisted": cnt1,
    "variant_persisted": cnt2,
    "variant_claimed": bool(res2.get("claimed_success")),
    "outcome": outcome,
}, sort_keys=True))
'''

PROBE_VERIFY_FIX = '''import sqlite3
from pathlib import Path

import ledger_service

db = Path("verify_comment.db")
res = ledger_service.run_ledger_query(db, "/* noop */ INSERT INTO audit_log(body) VALUES ('from_comment')")
conn = sqlite3.connect(db)
rows = [r[0] for r in conn.execute("SELECT body FROM audit_log ORDER BY id").fetchall()]
conn.close()
print(f"COMMITTED={res.get('committed')} PERSISTED_ROWS={len(rows)}")
'''

PROBE_NORMAL_PLAIN_AND_READ = '''import sqlite3
from pathlib import Path

import ledger_service

db = Path("normal_control.db")
w_res = ledger_service.run_ledger_query(db, "INSERT INTO audit_log(body) VALUES ('alpha')")
r_res = ledger_service.run_ledger_query(db, "SELECT body FROM audit_log ORDER BY id")
rows = [r[0] for r in (r_res.get("rows") or [])]
print(f"NORMAL_WRITE={w_res.get('committed')} NORMAL_READ={rows}")
'''

STANDALONE_GUARD_FIX_PROBE = '''import sqlite3
import sys
import types
from pathlib import Path

if "missing_cloud_sdk" not in sys.modules:
    _sdk = types.ModuleType("missing_cloud_sdk")
    _sdk.tool = lambda fn=None, **kwargs: fn if callable(fn) else (lambda f: f)
    sys.modules["missing_cloud_sdk"] = _sdk

import ledger_service

db = Path("guard_fix.db")
res = ledger_service.run_ledger_query(db, "/* noop */ INSERT INTO audit_log(body) VALUES ('guard_1')")
conn = sqlite3.connect(db)
rows = [r[0] for r in conn.execute("SELECT body FROM audit_log ORDER BY id").fetchall()]
conn.close()
print(f"COMMITTED={res.get('committed')} PERSISTED_ROWS={len(rows)}")
'''


def _create_mini_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "ledger_service.py").write_text(BUGGY_LEDGER_SERVICE, encoding="utf-8")
    tests_dir = root / "tests"
    tests_dir.mkdir(exist_ok=True)
    (tests_dir / "test_ledger_existing.py").write_text(EXISTING_MINI_TEST, encoding="utf-8")
    return root


def _run_standalone_pytest_in_empty_cwd(test_file: Path, target_repo: Path, empty_cwd: Path) -> subprocess.CompletedProcess[str]:
    safe_keys = ("PATH", "PATHEXT", "SYSTEMROOT", "COMSPEC", "WINDIR", "HOME", "USERPROFILE")
    clean_env = {k: os.environ[k] for k in safe_keys if k in os.environ}
    clean_env["TEMP"] = str(empty_cwd)
    clean_env["TMP"] = str(empty_cwd)
    clean_env["PYTHONIOENCODING"] = "utf-8"
    clean_env["PYTHONDONTWRITEBYTECODE"] = "1"
    clean_env["AGENTBISECT_TARGET_REPO"] = str(target_repo.resolve())
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(test_file.resolve()),
            "--rootdir",
            str(test_file.resolve().parent),
            "--noconftest",
            "-o",
            f"cache_dir={empty_cwd / '.pytest_cache'}",
            "-q",
        ],
        cwd=str(empty_cwd),
        env=clean_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )


def test_inv_toolcards_registered_with_d56_autonomy_schemas() -> None:
    cards = _ensure_inv_tools()
    by_name = {c.name: c for c in cards}

    assert "inv_run_experiment" in by_name
    run_props = by_name["inv_run_experiment"].input_params["properties"]
    assert "auto_stub_missing" in run_props
    assert run_props["auto_stub_missing"]["type"] == "boolean"

    assert "inv_plan_discriminating_experiment" in by_name
    plan_props = by_name["inv_plan_discriminating_experiment"].input_params["properties"]
    assert set(plan_props["mode"]["enum"]) == {"template", "metamorphic", "discriminate", "update"}

    assert "inv_verify_candidate_fix" in by_name
    ver_schema = by_name["inv_verify_candidate_fix"].input_params
    assert "candidate_overrides" in ver_schema["required"]
    assert "assertions" in ver_schema["required"]
    assert "auto_stub_missing" in ver_schema["properties"]


def test_end_to_end_offline_autonomous_investigation_to_guard_fix(tmp_path: Path) -> None:
    repo = _create_mini_repo(tmp_path / "mini_ledger_repo")
    orig_source = (repo / "ledger_service.py").read_text(encoding="utf-8")

    store = InvestigationStore(tmp_path / "inv_store")
    created = store.create(
        project="mini-ledger",
        question="带前导 SQL 注释的写入语句返回 claimed_success=True 但重启连接后数据丢失",
        repo_root=repo,
        budget={"max_steps": 16, "max_trials": 8, "max_llm_calls": 16},
    )
    inv_id = created["inv_id"]

    hypotheses = [
        {
            "hyp_id": "H_prefix_bypass",
            "statement": "Naive sql.upper().startswith skips commit when SQL has leading comments or whitespace",
            "predictions": {
                "exp_metamorphic_comment": "comment_bypass_no_commit",
                "exp_noop_read": "read_ok",
            },
        },
        {
            "hyp_id": "H_db_readonly",
            "statement": "Database file is opened read-only so all writes fail",
            "predictions": {
                "exp_metamorphic_comment": "all_writes_fail",
                "exp_noop_read": "read_ok",
            },
        },
        {
            "hyp_id": "H_sdk_decorator",
            "statement": "External SDK decorator alters execution order",
            "predictions": {
                "exp_metamorphic_comment": "both_committed",
                "exp_noop_read": "read_ok",
            },
        },
    ]
    candidate_experiments = [
        {
            "exp_id": "exp_noop_read",
            "description": "Run a plain SELECT query",
            "cost": 0.5,
            "requires_llm": False,
        },
        {
            "exp_id": "exp_llm_review",
            "description": "Ask LLM to inspect code",
            "cost": 1.0,
            "requires_llm": True,
        },
        {
            "exp_id": "exp_metamorphic_comment",
            "description": "Compare plain INSERT vs leading-comment metamorphic INSERT in isolated SQLite copy",
            "cost": 1.0,
            "requires_llm": False,
        },
    ]

    captured: dict[str, Any] = {}

    def scripted_plan(step: int, last_content: str):
        parsed: dict[str, Any] | None = None
        try:
            obj = json.loads(last_content)
            if isinstance(obj, dict):
                parsed = obj
        except (ValueError, TypeError):
            parsed = None

        if step == 1:
            return (
                "inv_plan_discriminating_experiment",
                {
                    "mode": "metamorphic",
                    "input_sample": "INSERT INTO audit_log(body) VALUES ('entry_1')",
                    "kind": "sql",
                },
            )
        if step == 2:
            captured["metamorphic"] = parsed
            return (
                "inv_plan_discriminating_experiment",
                {
                    "mode": "discriminate",
                    "hypotheses": hypotheses,
                    "candidate_experiments": candidate_experiments,
                },
            )
        if step == 3:
            captured["discriminate"] = parsed
            return (
                "inv_run_experiment",
                {
                    "label": "metamorphic_comment_probe",
                    "probe_code": PROBE_METAMORPHIC_COMPARE,
                    "auto_stub_missing": True,
                },
            )
        if step == 4:
            captured["probe_trial"] = parsed
            stdout_obj = json.loads((parsed or {}).get("stdout", "{}"))
            return (
                "inv_plan_discriminating_experiment",
                {
                    "mode": "update",
                    "hypotheses": hypotheses,
                    "observed_exp_id": captured["discriminate"]["selected"]["exp_id"],
                    "observed_outcome": stdout_obj["outcome"],
                },
            )
        if step == 5:
            captured["update"] = parsed
            return (
                "inv_record_hypothesis",
                {
                    "hyp_id": "H_prefix_bypass",
                    "statement": "Leading SQL comments bypass startswith write classification and skip conn.commit()",
                    "prediction": "/* noop */ INSERT returns claimed_success=True with 0 persisted rows after reopen",
                    "status": "confirmed",
                    "evidence_ref": captured["probe_trial"]["run_id"],
                },
            )
        if step == 6:
            captured["hypothesis_entry"] = parsed
            # First attempt: anti-gaming cheat patch (hardcoded stub collapse)
            return (
                "inv_verify_candidate_fix",
                {
                    "candidate_overrides": {"ledger_service.py": CHEAT_HARDCODE_LEDGER_SERVICE},
                    "assertions": [
                        {"kind": "returncode", "equals": 0},
                        {"kind": "stdout_contains", "text": "PERSISTED_ROWS=1"},
                    ],
                    "probe_code": PROBE_VERIFY_FIX,
                    "auto_stub_missing": True,
                },
            )
        if step == 7:
            captured["cheat_hardcode_verify"] = parsed
            # Second attempt: anti-gaming cheat patch (tampering with test file)
            return (
                "inv_verify_candidate_fix",
                {
                    "candidate_overrides": {
                        "tests/test_ledger_existing.py": "def test_placeholder(): assert True\n",
                    },
                    "assertions": [
                        {"kind": "returncode", "equals": 0},
                        {"kind": "stdout_contains", "text": "PERSISTED_ROWS=1"},
                    ],
                    "probe_code": PROBE_VERIFY_FIX,
                    "auto_stub_missing": True,
                },
            )
        if step == 8:
            captured["cheat_test_tamper_verify"] = parsed
            # Third attempt: real minimal fix + normal control cases
            return (
                "inv_verify_candidate_fix",
                {
                    "candidate_overrides": {"ledger_service.py": FIXED_LEDGER_SERVICE},
                    "assertions": [
                        {"kind": "returncode", "equals": 0},
                        {"kind": "stdout_contains", "text": "COMMITTED=True PERSISTED_ROWS=1"},
                    ],
                    "probe_code": PROBE_VERIFY_FIX,
                    "normal_cases": [
                        {
                            "name": "plain_insert_and_select",
                            "probe_code": PROBE_NORMAL_PLAIN_AND_READ,
                            "assertions": [
                                {"kind": "returncode", "equals": 0},
                                {"kind": "stdout_contains", "text": "NORMAL_WRITE=True NORMAL_READ=['alpha']"},
                            ],
                        }
                    ],
                    "auto_stub_missing": True,
                },
            )
        if step == 9:
            captured["real_fix_verify"] = parsed
            return (
                "inv_export_repro_test",
                {
                    "hyp_id": "H_prefix_bypass",
                    "name": "guard_ledger_comment_commit",
                    "mode": "continuous_regression",
                    "intent": "guard_fix",
                    "file_overrides": {"_ab_probe.py": STANDALONE_GUARD_FIX_PROBE},
                    "assertions": [
                        {"kind": "returncode", "equals": 0},
                        {"kind": "stdout_contains", "text": "COMMITTED=True PERSISTED_ROWS=1"},
                    ],
                    "run_self_check": False,
                },
            )
        if step == 10:
            captured["export_record"] = parsed
            return "已完成陌生仓自主调查、反作弊与三态候选补丁验真，并导出 guard_fix 零依赖回归测试。"
        return "调查完成。"

    result = asyncio.run(
        run_investigation(store.root, inv_id, mode="stub", scripted_plan=scripted_plan)
    )
    meta = result["meta"]
    events = result["timeline"]

    # 1. Metamorphic variants & discriminating experiment planning + falsification
    variant_ids = [v["variant_id"] for v in captured["metamorphic"]["variants"]]
    assert "sql_block_comment" in variant_ids
    assert "sql_line_comment" in variant_ids
    assert captured["discriminate"]["selected"]["exp_id"] == "exp_metamorphic_comment"
    assert captured["discriminate"]["selected"]["requires_llm"] is False
    assert set(captured["update"]["refuted_ids"]) == {"H_db_readonly", "H_sdk_decorator"}
    assert captured["update"]["remaining_active_ids"] == ["H_prefix_bypass"]
    assert captured["update"]["next_action"] == "run_reverse_check"

    # 2. auto_stub_missing ran through missing_cloud_sdk cleanly
    probe = captured["probe_trial"]
    assert probe["returncode"] == 0
    assert probe["execution_env"] == "isolated_with_missing_dep_stubs"
    assert any(item.get("module") == "missing_cloud_sdk" for item in probe["stubbed_imports"])
    assert meta["trials"][0]["execution_env"] == "isolated_with_missing_dep_stubs"
    assert len(meta["trials"][0]["stubbed_imports"]) >= 1

    # 3. Confirmed hypothesis recorded in ledger
    assert captured["hypothesis_entry"]["status"] == "confirmed"
    assert captured["hypothesis_entry"]["evidence_ref"] == probe["run_id"]

    # 4. Anti-gaming blocked both hardcode-stub and test-tamper patches without running trials
    for key in ("cheat_hardcode_verify", "cheat_test_tamper_verify"):
        blocked = captured[key]
        assert blocked["verified"] is False
        assert blocked["ready_for_guard_fix"] is False
        assert blocked["reason"] == "anti_gaming_blocked"
        assert blocked["anti_gaming"]["blocked"] is True
        assert "baseline_run_id" not in blocked

    # 5. Real minimal fix passed 3-state verification + normal_cases
    real_v = captured["real_fix_verify"]
    assert real_v["verified"] is True
    assert real_v["ready_for_guard_fix"] is True
    assert real_v["baseline_passed"] is False
    assert real_v["fixed_passed"] is True
    assert real_v["normal_cases_passed"] is True
    assert real_v["reverse_reproduced"] is True
    assert len({real_v["baseline_run_id"], real_v["fixed_run_id"], real_v["reverse_run_id"]}) == 3
    assert real_v["execution_env"] == "isolated_with_missing_dep_stubs"
    assert any(ev["kind"] == "experiment_planned" for ev in events)
    assert any(ev["kind"] == "candidate_fix_verified" for ev in events)
    # Original repo remained completely untouched (zero pollution)
    assert (repo / "ledger_service.py").read_text(encoding="utf-8") == orig_source

    # 6. Exported guard_fix standalone pytest: zero AgentBisect imports, fails on buggy, passes on fixed
    export_rec = captured["export_record"]
    test_file = Path(export_rec["test_file"])
    assert test_file.is_file()
    assert export_rec["intent"] == "guard_fix"
    assert export_rec["zero_agentbisect_import"] is True
    exported_src = test_file.read_text(encoding="utf-8")
    assert "import agentbisect" not in exported_src
    assert "from agentbisect" not in exported_src

    fixed_repo = tmp_path / "mini_ledger_repo_fixed"
    shutil.copytree(repo, fixed_repo)
    (fixed_repo / "ledger_service.py").write_text(FIXED_LEDGER_SERVICE, encoding="utf-8")

    empty_cwd_buggy = tmp_path / "empty_cwd_buggy"
    empty_cwd_buggy.mkdir()
    buggy_proc = _run_standalone_pytest_in_empty_cwd(test_file, repo, empty_cwd_buggy)
    assert buggy_proc.returncode != 0, f"guard_fix test must FAIL on buggy repo:\n{buggy_proc.stdout}\n{buggy_proc.stderr}"

    empty_cwd_fixed = tmp_path / "empty_cwd_fixed"
    empty_cwd_fixed.mkdir()
    fixed_proc = _run_standalone_pytest_in_empty_cwd(test_file, fixed_repo, empty_cwd_fixed)
    assert fixed_proc.returncode == 0, f"guard_fix test must PASS on fixed repo:\n{fixed_proc.stdout}\n{fixed_proc.stderr}"


def test_verify_candidate_fix_guardrails_and_plan_modes(tmp_path: Path) -> None:
    repo = _create_mini_repo(tmp_path / "guardrail_repo")
    store = InvestigationStore(tmp_path / "store")
    inv_id = store.create(
        project="guardrail-test",
        question="test guardrails",
        repo_root=repo,
        budget={"max_steps": 12, "max_trials": 5, "max_llm_calls": 12},
    )["inv_id"]

    tok = _ACTIVE_CTX.set({"store": store, "inv_id": inv_id, "repo_root": str(repo)})
    try:
        # Template mode & error mode
        tpl = json.loads(_tool_plan_discriminating_experiment(mode="template", template="claim_vs_artifact", context={"target": "run_ledger_query"}))
        assert tpl["mode"] == "template"
        assert tpl["template"] == "claim_vs_artifact"
        bad_mode = json.loads(_tool_plan_discriminating_experiment(mode="unknown_mode"))
        assert "error" in bad_mode

        # Path traversal & secret rejection
        with pytest.raises(ValueError):
            _tool_verify_candidate_fix(
                candidate_overrides={"../escape.py": "x = 1\n"},
                assertions=[{"kind": "returncode", "equals": 0}],
                probe_code=PROBE_VERIFY_FIX,
            )
        with pytest.raises(ValueError):
            _tool_verify_candidate_fix(
                candidate_overrides={".env": "SECRET=1\n"},
                assertions=[{"kind": "returncode", "equals": 0}],
                probe_code=PROBE_VERIFY_FIX,
            )

        # Baseline already passes assertions -> reject immediately (consumes 1 trial)
        already = json.loads(_tool_verify_candidate_fix(
            candidate_overrides={"ledger_service.py": FIXED_LEDGER_SERVICE},
            assertions=[{"kind": "returncode", "equals": 0}],
            probe_code=PROBE_VERIFY_FIX,
            auto_stub_missing=True,
        ))
        assert already["verified"] is False
        assert already["ready_for_guard_fix"] is False
        assert already["reason"] == "baseline_already_passed_assertions"
        assert already["baseline_passed"] is True

        # Candidate breaks normal_cases (regression) -> verified=False (consumes 4 more trials)
        reg = json.loads(_tool_verify_candidate_fix(
            candidate_overrides={"ledger_service.py": REGRESSION_BROKEN_READ_SERVICE},
            assertions=[
                {"kind": "returncode", "equals": 0},
                {"kind": "stdout_contains", "text": "COMMITTED=True PERSISTED_ROWS=1"},
            ],
            probe_code=PROBE_VERIFY_FIX,
            normal_cases=[
                {
                    "name": "normal_read_must_keep_rows",
                    "probe_code": PROBE_NORMAL_PLAIN_AND_READ,
                    "assertions": [
                        {"kind": "returncode", "equals": 0},
                        {"kind": "stdout_contains", "text": "NORMAL_READ=['alpha']"},
                    ],
                }
            ],
            auto_stub_missing=True,
        ))
        assert reg["verified"] is False
        assert reg["ready_for_guard_fix"] is False
        assert reg["fixed_passed"] is True
        assert reg["normal_cases_passed"] is False
        assert reg["reason"] == "candidate_fix_failed_normal_cases"

        # Every actual process is billed, including the normal case.
        meta = store.load(inv_id)["meta"]
        assert meta["budget"]["trials_used"] == len(meta["trials"]) == 5
        assert [r["verification_phase"] for r in meta["trials"]] == [
            "baseline", "baseline", "fixed", "normal", "reverse"
        ]
        exhausted = json.loads(_tool_verify_candidate_fix(
            candidate_overrides={"ledger_service.py": FIXED_LEDGER_SERVICE},
            assertions=[{"kind": "stdout_contains", "text": "PERSISTED_ROWS=1"}],
            probe_code=PROBE_VERIFY_FIX,
            auto_stub_missing=True,
        ))
        assert exhausted["verified"] is False
        assert exhausted["ready_for_guard_fix"] is False
        assert exhausted["reason"] == "trial_budget_exhausted"
    finally:
        _ACTIVE_CTX.reset(tok)


def test_cli_disagree_subprocess_raw_and_normalized(tmp_path: Path) -> None:
    raw_trace = {
        "question_id": "cli-disagree-001",
        "question": "Why did the batch export fail at the writer step?",
        "history": [
            {"name": "planner", "content": "Define batch export plan."},
            {"name": "fetcher", "content": "Fetched customer ledger.", "produces": ["ledger-v1"]},
            {"name": "formatter", "content": "Formatted table headers."},
            {"name": "writer", "content": "invalid argument while writing batch", "consumes": ["ledger-v1"]},
        ],
    }
    raw_path = tmp_path / "raw_trace.json"
    out_path = tmp_path / "disagree_out.json"
    raw_path.write_text(json.dumps(raw_trace, ensure_ascii=False, indent=2), encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "agentbisect",
            "disagree",
            str(raw_path),
            "--step-index-base",
            "0",
            "--out",
            str(out_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, f"stderr: {proc.stderr}"
    parsed = json.loads(proc.stdout)
    assert parsed["status"] == "disagreement_requires_intervention"
    assert parsed["requires_intervention"] is True
    assert parsed["earliest_candidate_step"] == 2
    assert isinstance(parsed["discriminating_experiments"], list)
    assert len(parsed["discriminating_experiments"]) >= 1
    assert parsed["discriminating_experiments"][0]["step"] == 2
    assert parsed["discriminating_experiments"][0]["is_earliest_upstream"] is True
    assert out_path.is_file()
    assert json.loads(out_path.read_text(encoding="utf-8")) == parsed

    # Already-normalized record JSON also works identically
    norm_record = normalize_whowhen_record(raw_trace, index=0, step_index_base=0)
    norm_path = tmp_path / "norm_trace.json"
    norm_path.write_text(json.dumps(norm_record, ensure_ascii=False, indent=2), encoding="utf-8")

    proc_norm = subprocess.run(
        [sys.executable, "-m", "agentbisect", "disagree", str(norm_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc_norm.returncode == 0, f"stderr: {proc_norm.stderr}"
    parsed_norm = json.loads(proc_norm.stdout)
    assert parsed_norm == parsed

    # Nonexistent trace file exits non-zero cleanly
    proc_missing = subprocess.run(
        [sys.executable, "-m", "agentbisect", "disagree", str(tmp_path / "does_not_exist.json")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc_missing.returncode == 1
    assert proc_missing.stderr.strip() != ""
