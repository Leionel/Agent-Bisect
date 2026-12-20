"""Stage 1 integration tests: L1->L3 handoff, bisect route, patch-compete CLI/Web/repeat, safe-rehearse."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from starlette.testclient import TestClient

from agentbisect.patch_compete import GateCase, PatchCandidate, compete_patches
from agentbisect.workbench import create_app

REPO = Path(__file__).resolve().parents[1]
HEADERS = {"X-AgentBisect": "workbench"}


def _init_git_regression_repo(repo: Path) -> tuple[str, str]:
    repo.mkdir(parents=True, exist_ok=True)
    def git(*args: str) -> str:
        p = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True)
        return p.stdout.strip()
    git("init")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (repo / "calc.py").write_text("print('RESULT:OK')\n", encoding="utf-8")
    git("add", "calc.py")
    git("commit", "-m", "good base")
    good_sha = git("rev-parse", "HEAD")

    (repo / "calc.py").write_text("print('RESULT:OK')\n# step1\n", encoding="utf-8")
    git("add", "calc.py")
    git("commit", "-m", "benign comment")

    (repo / "calc.py").write_text("print('RESULT:BROKEN')\n", encoding="utf-8")
    git("add", "calc.py")
    git("commit", "-m", "introduce regression")

    (repo / "calc.py").write_text("print('RESULT:BROKEN')\n# later\n", encoding="utf-8")
    git("add", "calc.py")
    git("commit", "-m", "later commit")
    bad_sha = git("rev-parse", "HEAD")
    return good_sha, bad_sha


def test_zero_domain_hardcoding_stage1_assets():
    forbidden = ("experiment.csv", "research_agent", "compute_stats", "fares.csv", "trip-helper", "replay_ticket")
    for fp in (
        REPO / "src" / "agentbisect" / "web" / "patch_compete_panel.js",
        REPO / "src" / "agentbisect" / "patch_compete.py",
    ):
        txt = fp.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in txt, f"{fp.name} contains forbidden domain token {token!r}"


def test_patch_compete_repeat_and_cli(tmp_path: Path):
    repo = tmp_path / "mini"
    repo.mkdir()
    (repo / "svc.py").write_text(
        "import json, pathlib, sys\n"
        "cfg = json.loads(pathlib.Path('cfg.json').read_text(encoding='utf-8'))\n"
        "mode = sys.argv[1]\n"
        "if cfg.get('block'): print('BLOCKED')\n"
        "elif cfg.get('stale') and mode == 'warm': print('VAL:10')\n"
        "else: print('VAL:25')\n",
        encoding="utf-8",
    )
    (repo / "cfg.json").write_text('{"stale": true, "block": false}', encoding="utf-8")
    cands = [
        PatchCandidate(name="base", kind="baseline"),
        PatchCandidate(name="lazy", kind="lazy_control", file_overrides={"cfg.json": '{"stale": false, "block": true}'}),
        PatchCandidate(name="fix", kind="code_patch", file_overrides={"cfg.json": '{"stale": false, "block": false}'}),
    ]
    cases = [
        GateCase(gate="regression", name="fresh", script_args=["fresh"], assertions=[{"kind": "stdout_contains", "text": "VAL:25"}]),
        GateCase(gate="repro", name="warm", script_args=["warm"], assertions=[{"kind": "stdout_contains", "text": "VAL:25"}]),
        GateCase(gate="anti_lazy", name="not_blocked", script_args=["warm"], assertions=[{"kind": "stdout_not_contains", "text": "BLOCKED"}]),
        GateCase(gate="mutation", name="warm_mut", script_args=["warm"], assertions=[{"kind": "returncode", "equals": 0}, {"kind": "stdout_contains", "text": "VAL:25"}]),
    ]
    res = compete_patches(repo, "svc.py", cands, cases, repeat=2, run_self_check=False)
    assert res["winner"] == "fix"
    assert res["repeat"] == 2
    assert res["has_flaky"] is False
    fix_row = next(c for c in res["candidates"] if c["name"] == "fix")
    assert fix_row["stability"] == "stable_pass"
    assert fix_row["pass_pow_k"] == 1.0

    spec_file = tmp_path / "spec.json"
    spec_file.write_text(
        json.dumps({
            "script_rel": "svc.py",
            "candidates": [{"name": c.name, "kind": c.kind, "file_overrides": c.file_overrides} for c in cands],
            "cases": [{"gate": g.gate, "name": g.name, "script_args": g.script_args, "assertions": g.assertions} for g in cases],
        }),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, "-m", "agentbisect", "patch-compete", str(repo), "--spec", str(spec_file), "--repeat", "2"],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    cli_out = json.loads(proc.stdout)
    assert cli_out["winner"] == "fix"


def test_workbench_stage1_routes_and_memory_bridge(tmp_path: Path):
    wb_out = tmp_path / "wb"
    git_repo = tmp_path / "git_proj"
    good_sha, bad_sha = _init_git_regression_repo(git_repo)
    app = create_app(wb_out)
    client = TestClient(app, base_url="http://127.0.0.1:8765")

    # 1. Safe rehearse: 0 real external writes + secret detection
    r_reh = client.post("/api/safe-rehearse", json={"scenario": "risky_mail"}, headers=HEADERS)
    assert r_reh.status_code == 200
    reh = r_reh.json()
    assert reh["blast_radius"]["real_external_writes"] == 0
    assert reh["blast_radius"]["outbound_actions"] >= 1
    assert reh["blast_radius"]["secret_alerts_count"] >= 1
    assert "sk-live-9f8e" not in json.dumps(reh["actions"])

    # 2. Safe Mode writes rule -> Pro Mode reads same memory store & supersedes
    r_add = client.post(
        "/api/memory",
        json={"action": "add", "summary": "外发邮件前禁止携带接口凭证", "affected_files": ["quote.xlsx"]},
        headers=HEADERS,
    )
    assert r_add.status_code == 200
    old_id = r_add.json()["rule"]["rule_id"]

    r_mem = client.get("/api/memory?include_superseded=1")
    assert r_mem.status_code == 200
    assert any(x["rule_id"] == old_id for x in r_mem.json()["rules"])

    # Rehearse again matches newly saved rule!
    r_reh2 = client.post("/api/safe-rehearse", json={"scenario": "risky_mail"}, headers=HEADERS)
    assert any(x["rule_id"] == old_id for x in r_reh2.json()["matched_rules"])

    r_sup = client.post(
        "/api/memory",
        json={"action": "supersede", "old_rule_id": old_id, "summary": "外发邮件前必须清除所有凭证并留存演习回执"},
        headers=HEADERS,
    )
    assert r_sup.status_code == 200
    rules_after = client.get("/api/memory?include_superseded=1").json()["rules"]
    assert any(x["rule_id"] == old_id and x.get("status") == "superseded" for x in rules_after)

    # 3. Track local git repo -> L1 initial_hypotheses -> L3 -> bisect route
    r_tr = client.post("/api/tracking", json={"action": "add", "project": "new", "kind": "local", "title": "GitProj", "target": str(git_repo)}, headers=HEADERS)
    assert r_tr.status_code == 200
    src_id = r_tr.json()["id"]
    proj_id = r_tr.json()["project"]

    r_inv = client.post(
        "/api/investigator/start",
        json={
            "project": proj_id,
            "source_id": src_id,
            "question": "Check regression commit",
            "script_rel": "calc.py",
            "mode": "stub",
            "run_now": False,
            "initial_hypotheses": [{"hyp_id": "H1", "statement": "Regression introduced after good base", "prediction": "bisect finds commit"}],
            "shadow_events": [{"tool_name": "send_email", "blocked": True, "reason": "dry run"}],
        },
        headers=HEADERS,
    )
    assert r_inv.status_code == 200
    inv_meta = r_inv.json()["meta"]
    inv_id = inv_meta["inv_id"]
    assert inv_meta["hypotheses"][0]["hyp_id"] == "H1"
    assert inv_meta["hypotheses"][0]["status"] == "pending"
    assert len(inv_meta["shadow_events"]) == 1

    r_bi = client.post(
        f"/api/investigator/{inv_id}/bisect",
        json={
            "good_ref": good_sha,
            "bad_ref": bad_sha,
            "script_rel": "calc.py",
            "assertions": [{"kind": "stdout_contains", "text": "RESULT:OK"}],
        },
        headers=HEADERS,
    )
    assert r_bi.status_code == 200, r_bi.text
    bi_res = r_bi.json()["bisect"]
    assert bi_res["status"] == "found"
    assert bi_res["first_bad_commit"] is not None
    assert client.get(f"/api/investigator/{inv_id}").json()["meta"]["bisect_result"]["status"] == "found"

    # 4. Patch-compete demo_l4 preset & persistence
    r_pc = client.post("/api/patch-compete", json={"project": proj_id, "preset": "demo_l4", "repeat": 2}, headers=HEADERS)
    assert r_pc.status_code == 200, r_pc.text
    pc = r_pc.json()
    assert pc["result"]["winner"] == "code_minimal_fix"
    assert pc["result"]["repeat"] == 2
    assert len(client.get("/api/patch-compete").json()["runs"]) == 1
    assert client.get(f"/api/patch-compete/{pc['uid']}").status_code == 200

    # 5. Missing header blocked
    assert client.post("/api/safe-rehearse", json={"scenario": "risky_mail"}).status_code in (400, 403)
