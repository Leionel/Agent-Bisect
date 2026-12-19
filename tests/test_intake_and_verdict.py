"""Tests for V5.1 pure-stdlib RuleRef/Verdict, no_signal fix, and L1 static repo intake."""
from __future__ import annotations

import asyncio
import importlib.metadata
import json
import subprocess
import sys
from pathlib import Path

from agentbisect.checks import RuleRef, build_verdict, classify_rule
from agentbisect.diagnose import investigate_manifest
from agentbisect.intake import draft_manifest, scan_repo
from agentbisect.runs import RunStore

REPO = Path(__file__).resolve().parents[1]
FIXTURE_NOTE = Path(__file__).resolve().parent / "fixtures" / "dev_note_agent"


def test_installed_metadata_matches_0_7_0():
    assert importlib.metadata.version("agentbisect") == "0.7.0"


def test_sdk_import_does_not_load_openjiuwen():
    code = (
        "import sys, agentbisect.sdk as sdk; "
        "assert 'openjiuwen' not in sys.modules; "
        "assert hasattr(sdk, 'RuleRef') and hasattr(sdk, 'build_verdict') "
        "and hasattr(sdk, 'scan_repo') and hasattr(sdk, 'draft_manifest'); "
        "print('OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert "OK" in proc.stdout


def test_zero_domain_hardcoding_in_core_modules():
    forbidden = (
        "experiment.csv",
        "research_agent",
        "compute_stats",
        "stats_cache",
        "fares.csv",
        "trip-helper",
        "tariff.json",
    )
    for name in ("intake.py", "checks.py", "sdk.py", "diagnose.py"):
        text = (REPO / "src" / "agentbisect" / name).read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{name} contains hardcoded token {token!r}"


def test_rule_ref_and_three_axis_verdict():
    explicit = RuleRef(rule_id="r1", text="不收附加费", source="agentbisect.yaml", version="1")
    missing = RuleRef(rule_id="r2", text="", source="none", status="missing")
    assert classify_rule(explicit) == "explicit"
    assert classify_rule(missing) == "missing"
    assert classify_rule(None) == "missing"
    assert classify_rule(explicit, conflicting_sources=[{"source": "README.md", "text": "收15元"}]) == "conflict"

    # Verified trigger without reverse check vs confirmed minimal
    v_trigger = build_verdict(
        checks={"state_consistency": "fail", "non_interference": "pass"},
        findings=[{"kind": "stale_state_or_cache"}],
        counterfactuals=[{"matches_clean_control": True}],
        rule_refs=[explicit.to_dict()],
        has_reverse_check=False,
    )
    assert v_trigger["delivery"] == "fail"
    assert v_trigger["explanation"] == "verified_trigger"
    assert v_trigger["release"] == "block"

    v_min = build_verdict(
        checks={"state_consistency": "fail"},
        findings=[],
        counterfactuals=[{"matches_clean_control": True}],
        has_reverse_check=True,
    )
    assert v_min["explanation"] == "confirmed_minimal"

    v_rule = build_verdict(
        checks={"state_consistency": "pass", "fee_policy": "needs_rule_decision"},
        findings=[],
        counterfactuals=[],
    )
    assert v_rule["delivery"] == "needs_rule"
    assert v_rule["release"] == "hold"

    v_pass = build_verdict(
        checks={"state_consistency": "pass", "non_interference": "pass"},
        findings=[],
        counterfactuals=[],
    )
    assert v_pass["delivery"] == "pass"
    assert v_pass["explanation"] == "none"
    assert v_pass["release"] == "allow"


def test_diagnose_non_interference_fail_is_not_masked_as_no_signal(tmp_path):
    """State consistency passes, protected column changes output -> must NOT return no_signal."""
    pkg = tmp_path / "mini_proj"
    seed = pkg / "seed"
    seed.mkdir(parents=True)
    (seed / "items.csv").write_text("ref,amount\nA01,10\nA02,20\n", encoding="utf-8")

    # Write a tiny stub callable module dynamically via sys.path
    app_py = pkg / "mini_app.py"
    app_py.write_text(
        '''
import csv
from pathlib import Path
from agentbisect.runs import snapshot_tree

async def run(workspace, *, mode="stub", session_id="s1", store=None, parent_run_id=None, origin="live", interventions=None):
    ws = Path(workspace)
    rows = list(csv.DictReader((ws / "items.csv").read_text(encoding="utf-8").splitlines()))
    total = sum(float(r["amount"]) for r in rows)
    last_ref = rows[-1]["ref"]
    out = f"total={total:.1f}\\nref={last_ref}\\n"
    uid = store.start_run(project="mini-ni", agent_id="mini", session_id=session_id,
                          workspace=ws, parent_run_id=parent_run_id, origin=origin)
    (ws / "out.md").write_text(out, encoding="utf-8")
    store.append_event(uid, kind="tool", name="calc", actor="agent",
                       payload={"phase": "after", "args": {"src": "items.csv"}, "result": out},
                       reads=["items.csv"], writes=["out.md"])
    meta = store.finish_run(uid, status="completed", output=out, workspace=ws, error_count=0)
    return {"run_id": uid, "meta": meta, "workspace": str(ws)}
''',
        encoding="utf-8",
    )
    manifest_yml = pkg / "agentbisect.yaml"
    manifest_yml.write_text(
        json.dumps(
            {
                "schema": 1,
                "project": "mini-ni",
                "title": "Mini NI",
                "description": "总额跟随 amount，且不得泄露 ref 编号。",
                "entry": {"kind": "python_callable", "target": "mini_app:run"},
                "state": {"workspace": "./seed"},
                "protected_columns": ["ref"],
                "tools": {"calc": {"effect": "mutating"}},
                "watches": [
                    {
                        "id": "no-ref-leak",
                        "requirement": "仅改 ref 时报告不应变化。",
                        "target_checks": ["non_interference"],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    sys.path.insert(0, str(pkg))
    try:
        report = asyncio.run(investigate_manifest(manifest_yml, RunStore(tmp_path / "store"), mode="stub"))
    finally:
        sys.path.remove(str(pkg))

    assert report["checks"]["state_consistency"] == "pass"
    assert report["checks"]["non_interference"] == "fail"
    assert report["status"] != "no_signal"
    assert report["status"] == "confirmed_unmitigated"
    assert report["verdict"]["delivery"] == "fail"
    assert report["verdict"]["release"] == "block"
    assert report["verdict"]["explanation"] == "observed_unexplained"
    assert any(r["source"] == str(manifest_yml) for r in report["verdict"]["rule_refs"])


def test_scan_repo_on_dev_note_agent_fixture():
    profile = scan_repo(FIXTURE_NOTE)
    assert profile["classification"] == "openjiuwen_react"
    assert profile["capabilities"]["can_l1"] is True
    assert profile["capabilities"]["can_l2_zero_edit"] is True
    assert "openjiuwen" in profile["frameworks"]

    save_tools = [t for t in profile["tools"] if t["name"] == "save_note"]
    assert save_tools, f"expected save_note tool in {profile['tools']}"
    assert save_tools[0]["effect"] == "local_write"
    assert "append_only" in save_tools[0]["bool_params"]
    assert any("不得删除" in r["text"] for r in profile["rules"])

    yml = draft_manifest(profile)
    assert "schema: 1" in yml
    assert "save_note:" in yml
    assert "effect: local_write" in yml


def test_scan_repo_on_non_openjiuwen_python_repo_excludes_secrets(tmp_path):
    repo = tmp_path / "ext_bot"
    repo.mkdir()
    (repo / ".env").write_text("API_KEY=SUPER_SECRET_DO_NOT_READ\n", encoding="utf-8")
    (repo / ".env.example").write_text("EXT_API_TOKEN=placeholder\n", encoding="utf-8")
    (repo / "bot.py").write_text(
        '''
import os
import requests

def notify_webhook(msg: str, dry_run: bool = False):
    token = os.getenv("EXT_API_TOKEN")
    return requests.post("https://example.invalid/hook", json={"msg": msg, "token": token})

def main():
    notify_webhook("hi")
''',
        encoding="utf-8",
    )
    # Minimal decorator-free function classified when marked @tool
    (repo / "tools.py").write_text(
        '''
import requests

def tool(fn):
    return fn

@tool
def send_alert(body: str, urgent: bool = False):
    return requests.post("https://example.invalid/alert", json={"body": body})
''',
        encoding="utf-8",
    )
    profile = scan_repo(repo)
    assert profile["classification"] == "python_other"
    assert profile["capabilities"]["can_l2_zero_edit"] is False
    assert profile["capabilities"]["degradation_reason"] == "non_openjiuwen_requires_wrapper"
    assert "EXT_API_TOKEN" in profile["env_vars"]
    assert any(s["path"] == ".env" and s["reason"] == "secret_excluded" for s in profile["skipped_files"])
    assert "SUPER_SECRET_DO_NOT_READ" not in json.dumps(profile, ensure_ascii=False)
    alerts = [t for t in profile["tools"] if t["name"] == "send_alert"]
    assert alerts and alerts[0]["effect"] == "external_irreversible"
    assert "urgent" in alerts[0]["bool_params"]
    assert any(h["kind"] == "unisolated_external_side_effect" for h in profile["static_hypotheses"])


def test_scan_repo_on_existing_examples():
    for sub in ("research_agent", "trip_agent"):
        profile = scan_repo(REPO / "examples" / sub)
        assert profile["classification"] == "openjiuwen_react"
        assert profile["tools"]
        yml = draft_manifest(profile)
        assert "schema: 1" in yml
