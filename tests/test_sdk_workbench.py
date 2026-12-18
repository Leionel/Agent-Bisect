"""Tests for generic Runner, autonomous diagnose loop, and SDK Workbench routes."""
import asyncio
from pathlib import Path

from starlette.testclient import TestClient

from agentbisect.diagnose import investigate_manifest
from agentbisect.runs import RunStore
from agentbisect.workbench import create_app

REPO = Path(__file__).resolve().parents[1]
MANIFEST = REPO / "examples" / "research_agent" / "agentbisect.yaml"


def test_generic_modules_have_zero_research_hardcoding():
    forbidden = ("experiment.csv", "research_agent", "research-analyst", "compute_stats", "stats_cache")
    targets = [
        REPO / "src" / "agentbisect" / "runs.py",
        REPO / "src" / "agentbisect" / "rail.py",
        REPO / "src" / "agentbisect" / "sdk.py",
        REPO / "src" / "agentbisect" / "runner.py",
        REPO / "src" / "agentbisect" / "diagnose.py",
        REPO / "src" / "agentbisect" / "workbench.py",
        REPO / "src" / "agentbisect" / "web" / "sdk_view.js",
    ]
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{path.name} must stay domain-agnostic (found {token!r})"


def test_autonomous_investigate_manifest_finds_and_mitigates_stale_cache(tmp_path):
    store = RunStore(tmp_path / "store")
    report = asyncio.run(investigate_manifest(MANIFEST, store, mode="stub"))
    assert report["project"] == "research-analyst"
    assert report["status"] == "confirmed_and_mitigated"
    assert any(f["kind"] == "stale_state_or_cache" for f in report["findings"])
    assert any(a["kind"] == "fix_proposal" and a.get("status") == "adopted_hit" for a in report["advices"])
    assert any(t.get("matches_clean_control") for t in report["trials"])

    # Verify stored diagnosis JSON and six runs including repeat and protected input
    runs = store.list_runs(project="research-analyst")
    assert len(runs) == 6
    diag_files = list((store.root / "diagnoses").glob("*.json"))
    assert len(diag_files) == 1


def test_workbench_sdk_routes(tmp_path):
    with TestClient(
        create_app(tmp_path / "runs", manifests_root=REPO / "examples"),
        base_url="http://127.0.0.1",
        headers={"X-AgentBisect": "workbench"},
    ) as client:
        # Static SDK view loads cleanly
        assert client.get("/sdk_view.js").is_success

        manifests = client.get("/api/sdk/manifests").json()
        assert len(manifests) == 2
        assert {row["project"] for row in manifests} == {"research-analyst", "trip-helper"}

        # Launch autonomous investigation via API
        diag = client.post(
            "/api/sdk/investigate",
            json={"project": "research-analyst", "mode": "stub"},
        ).json()
        assert diag["status"] == "confirmed_and_mitigated"
        base_id = diag["baseline_run_id"]
        carried_id = diag["trials"][0]["run_id"]

        listed = client.get("/api/sdk/runs?project=research-analyst").json()
        assert len(listed["runs"]) == 6
        assert len(listed["diagnoses"]) == 1

        detail = client.get(f"/api/sdk/runs/{carried_id}").json()
        assert detail["meta"]["run_id"] == carried_id
        assert detail["audit"]["tool_count"] == 2

        diff = client.get(f"/api/sdk/runs/{base_id}/diff/{carried_id}").json()
        assert "experiment.csv" in diff["input_files"]["modified"]

        preview = client.get(f"/api/sdk/runs/{carried_id}/artifact/after/report.md?preview=1").json()
        assert "16.0" in preview["text"]

        import shutil
        shutil.rmtree(client.get(f"/api/sdk/runs/{base_id}").json()["meta"]["workspace"])
        restored = client.post("/api/sdk/fork", json={"project": diag["project"], "source_run_id": base_id})
        assert "stats_cache.json" in restored.json()["run"]["meta"]["files_before"]
        assert client.get(f"/api/sdk/regression/{diag['diag_id']}").is_success
        # Manual checkpoint fork from base_id with edited CSV + use_cache=False override
        csv_text = (REPO / "examples" / "research_agent" / "seed_workspace" / "experiment.csv").read_text(
            encoding="utf-8"
        )
        edited_csv = csv_text.replace("S6,treatment,16.0", "S6,treatment,46.0")
        forked = client.post(
            "/api/sdk/fork",
            json={
                "project": "research-analyst",
                "source_run_id": base_id,
                "mode": "stub",
                "file_override": {"path": "experiment.csv", "content": edited_csv},
                "tool_arg_overrides": {"compute_stats": {"use_cache": False}},
            },
        ).json()
        fork_id = forked["run"]["meta"]["run_id"]
        fork_preview = client.get(f"/api/sdk/runs/{fork_id}/artifact/after/report.md?preview=1").json()
        assert "26.0" in fork_preview["text"]

        # Security guardrails
        assert client.get(f"/api/sdk/runs/{carried_id}/artifact/after/../run.json").status_code in (400, 404)
        assert (
            client.post(
                "/api/sdk/investigate",
                json={"project": "research-analyst", "mode": "stub"},
                headers={"origin": "https://evil.invalid"},
            ).status_code
            == 403
        )
