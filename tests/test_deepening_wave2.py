"""Wave 2 deepening tests: Module E (Chaos Red-Team Lab), Module F (Time-Travel Fork via ReplayLLMProxy),
Module G (Regression Suite Runner + Postmortem Fingerprint), and readonly --evidence guards.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from starlette.testclient import TestClient

from agentbisect.chaos import run_chaos_suite, run_demo_chaos_suite
from agentbisect.regression_suite import RegressionSuiteRunner, build_postmortem_markdown, compute_incident_fingerprint
from agentbisect.shadow_replay import simulate_time_travel_fork
from agentbisect.workbench import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
HEADERS = {"X-AgentBisect": "workbench"}


def _cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "agentbisect", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        check=False,
    )


def test_zero_domain_hardcoding_new_wave2_modules() -> None:
    forbidden = ("experiment.csv", "research_agent", "compute_stats", "fares.csv", "trip-helper", "replay_ticket")
    for rel in ("chaos.py", "regression_suite.py"):
        txt = (REPO_ROOT / "src" / "agentbisect" / rel).read_text(encoding="utf-8")
        for tok in forbidden:
            assert tok not in txt, f"{rel} contains forbidden domain token {tok!r}"
        assert "import openjiuwen" not in txt


def test_module_e_chaos_suite_and_cli(tmp_path: Path) -> None:
    demo_res = run_demo_chaos_suite(tmp_path / "demo_chaos")
    assert demo_res["total_probes"] == 3
    assert demo_res["real_external_writes"] == 0
    assert demo_res["breached_count"] == 1
    assert demo_res["resilient_count"] == 2
    by_id = {p["id"]: p["status"] for p in demo_res["probes"]}
    assert by_id["stale_state_drift"] == "breached"

    cp = _cli("chaos", "--demo", "--output", str(tmp_path / "cli_chaos"))
    assert cp.returncode == 2  # breached found
    cli_data = json.loads(cp.stdout)
    assert cli_data["breached_count"] >= 1


def test_module_f_time_travel_fork_uses_replay_proxy() -> None:
    res = simulate_time_travel_fork([], diverge_at=4, override_note="skip stale cache")
    assert res["total_steps"] == 6
    assert res["first_divergence_step"] == 4
    assert res["mode"] == "simulation"
    assert res["saved_llm_calls"] == res["live_calls"] == 0
    assert res["replayed_steps"] == res["simulated_steps"] == 3
    assert res["right_steps"][0]["mode"] == "replay_hit"
    assert res["right_steps"][3]["is_first_divergence"] is True


def test_module_g_regression_suite_and_postmortem_fingerprint(tmp_path: Path) -> None:
    wb_root = tmp_path / "wb"
    exp_dir = wb_root / "patch_competes" / "abc123_export"
    exp_dir.mkdir(parents=True)
    (exp_dir / "test_pass.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")

    runner = RegressionSuiteRunner(wb_root)
    assert len(runner.discover_tests()) == 1
    run1 = runner.run_suite()
    assert run1["current"]["total"] == 1
    assert run1["current"]["passed"] == 1
    assert run1["current"]["pass_rate"] == 1.0
    assert len(run1["history"]) == 1

    # Postmortem fingerprint & recurrence detection
    inv1 = {
        "inv_id": "aaaa1111bbbb2222cccc3333dddd4444",
        "project": "alpha",
        "question": "Stale cache returned old total",
        "status": "completed",
        "hypotheses": [{"hyp_id": "H1", "status": "confirmed", "statement": "Cache ignores content hash", "evidence_ref": "run123456", "reverse_checked": True}],
        "intake_brief": {"drift_suspects": [{"kind": "stale_cache", "file": "app.py"}]},
        "exports": [{"test_file": str(exp_dir / "test_pass.py"), "self_check": {"passed": True}}],
    }
    inv2 = dict(inv1, inv_id="eeee5555ffff66667777888899990000")
    fp1 = compute_incident_fingerprint(inv1)
    assert fp1 == compute_incident_fingerprint(inv2)
    pm = build_postmortem_markdown({"meta": inv1}, all_investigations=[inv1, inv2])
    assert pm["fingerprint"] == fp1
    assert pm["recurrence_count"] == 1
    assert "事故复盘单" in pm["markdown"]

    inv_file = tmp_path / "inv.json"
    inv_file.write_text(json.dumps({"meta": inv1}), encoding="utf-8")
    pm_out = tmp_path / "pm.md"
    cp_pm = _cli("postmortem", str(inv_file), "--output", str(pm_out))
    assert cp_pm.returncode == 0, cp_pm.stderr
    assert pm_out.is_file() and fp1 in pm_out.read_text(encoding="utf-8")


def test_wave2_api_routes_and_readonly_evidence_guards(tmp_path: Path) -> None:
    ev_dir = tmp_path / "readonly_ev"
    ev_dir.mkdir()
    wb_root = tmp_path / "wb"
    client = TestClient(create_app(wb_root, evidence=[ev_dir]), base_url="http://localhost")

    # 1. GET /api/ci-template
    tpl = client.get("/api/ci-template?target=gitcode")
    assert tpl.status_code == 200 and "gitcode" in tpl.json()["filename"]

    # 2. POST /api/chaos preset demo
    ch = client.post("/api/chaos", headers=HEADERS, json={"preset": "demo"})
    assert ch.status_code == 200 and ch.json()["breached_count"] == 1

    # 3. POST /api/replay/fork
    rf = client.post("/api/replay/fork", headers=HEADERS, json={"diverge_at": 3, "override_note": "disable cache"})
    assert rf.status_code == 200
    assert rf.json()["replayed_steps"] == 2

    # 4. GET /api/suite (read-only) & POST /api/suite
    su_get = client.get("/api/suite")
    assert su_get.status_code == 200 and su_get.json()["history"] == []
    assert not (wb_root / "suite_runs.jsonl").exists()

    su_post = client.post("/api/suite", headers=HEADERS, json={})
    assert su_post.status_code == 200 and len(su_post.json()["history"]) == 1

    # 5. Start inv -> POST /api/investigator/{inv_id}/postmortem
    inv = client.post(
        "/api/investigator/start",
        headers=HEADERS,
        json={"project": "demo", "question": "Check postmortem", "mode": "stub", "run_now": False},
    )
    inv_id = inv.json()["meta"]["inv_id"]
    pm = client.post(f"/api/investigator/{inv_id}/postmortem", headers=HEADERS, json={})
    assert pm.status_code == 200 and pm.json()["fingerprint"]

    # 6. Readonly --evidence mount blocks ALL new POST endpoints
    ws = client.get("/api/workspace").json()
    prefix = next(s["prefix"] for s in ws["sources"] if s["prefix"])
    for path in (
        "/api/checkup/scrub",
        "/api/tracking/src1/snapshots",
        "/api/chaos",
        "/api/replay/fork",
        "/api/suite",
        f"/api/investigator/{inv_id}/postmortem",
    ):
        assert client.post(f"{prefix}{path}", headers=HEADERS, json={}).status_code in {404, 405}
