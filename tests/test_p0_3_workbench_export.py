"""P0-3 Workbench API tests for L1 intake_brief + one-click confirmed pytest export."""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient

from agentbisect.investigator import InvestigationStore
from agentbisect.runs import RunStore
from agentbisect.workbench import create_app


def _make_buggy_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text(
        "# Note App\n\nRule: Appending a new note MUST preserve all existing notes in `notes.json`; never overwrite prior records.\n",
        encoding="utf-8",
    )
    (repo / "notes.json").write_text('["existing-note-1"]\n', encoding="utf-8")
    (repo / "main.py").write_text(
        'import json, sys\n'
        'from pathlib import Path\n\n'
        'def save_note(text: str, append_only: bool = False) -> None:\n'
        '    p = Path("notes.json")\n'
        '    existing = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else []\n'
        '    data = existing + [text] if append_only else [text]\n'
        '    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")\n'
        '    print(f"SAVED count={len(data)} append_only={append_only}")\n\n'
        'if __name__ == "__main__":\n'
        '    note = sys.argv[1] if len(sys.argv) > 1 else "new-note"\n'
        '    save_note(note)\n',
        encoding="utf-8",
    )


def test_p0_3_workbench_export_repro_endpoint(tmp_path: Path):
    bench_root = tmp_path / "bench"
    bench_root.mkdir()
    store_root = bench_root / "sdk_store"
    repo = tmp_path / "buggy_note_repo"
    _make_buggy_repo(repo)

    store = InvestigationStore(store_root)
    meta = store.create(
        "buggy-note",
        "检查默认保存是否覆盖既有 notes.json",
        repo_root=repo,
        script_rel="main.py",
    )
    inv_id = meta["inv_id"]

    app = create_app(bench_root)
    with TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"X-AgentBisect": "workbench"},
    ) as client:
        # 1. GET detail includes auto-seeded L1 intake_brief drift_suspects
        r_get = client.get(f"/api/investigator/{inv_id}")
        assert r_get.status_code == 200, r_get.text
        detail = r_get.json()
        suspects = (detail["meta"].get("intake_brief") or {}).get("drift_suspects") or []
        assert any(s["kind"] == "risky_bool_default_drift" for s in suspects)

        # 2. POST export-repro before any confirmed hypothesis -> 400
        r_unconfirmed = client.post(f"/api/investigator/{inv_id}/export-repro", json={})
        assert r_unconfirmed.status_code == 400

        # 3. Record a real RunStore run + trial + confirmed hypothesis
        rs = RunStore(store_root)
        run_id = rs.start_run(project="buggy-note", origin="isolated_trial", workspace=repo)
        rs.finish_run(run_id, output="SAVED count=1 append_only=False")
        store.record_trial(
            inv_id,
            {
                "label": "default-overwrite",
                "run_id": run_id,
                "returncode": 0,
                "script_args": ["new-note"],
                "file_overrides": {},
                "file_diff": {"modified": ["notes.json"], "added": [], "removed": []},
                "stdout": "SAVED count=1 append_only=False",
                "runs": [{"run_id": run_id}],
            },
        )
        store.upsert_hypothesis(
            inv_id,
            {
                "hyp_id": "H1",
                "statement": "save_note 默认 append_only=False 导致覆盖既有记录",
                "prediction": "notes.json 仅保留 new-note",
                "status": "confirmed",
                "evidence_ref": run_id,
                "reverse_checked": True,
                "claim_minimal": True,
            },
        )

        # 4. POST export-repro succeeds and passes zero-import pytest self-check
        r_ok = client.post(
            f"/api/investigator/{inv_id}/export-repro",
            json={"hyp_id": "H1", "name": "test_wb_note_overwrite", "run_self_check": True},
        )
        assert r_ok.status_code == 200, r_ok.text
        payload = r_ok.json()
        exp = payload["export"]
        assert exp["zero_agentbisect_import"] is True
        assert exp["self_check"]["ran"] is True
        assert exp["self_check"]["passed"] is True
        assert Path(exp["test_file"]).is_file()
        assert len(payload["meta"]["exports"]) == 1
        assert payload["filename"].endswith(".py") and payload["zip_base64"] is None
        assert "AGENTBISECT_TARGET_REPO" in payload["content"]

        import base64
        from io import BytesIO
        from zipfile import ZipFile
        (repo / "main.py").unlink()
        archived = client.post(f"/api/investigator/{inv_id}/export-repro",
                               json={"hyp_id": "H1", "mode": "historical_repro"})
        assert archived.status_code == 200, archived.text
        data = archived.json()
        assert data["filename"].endswith(".zip") and data["export"]["self_check"]["passed"]
        with ZipFile(BytesIO(base64.b64decode(data["zip_base64"]))) as package:
            assert {"fixture/main.py", "fixture/notes.json", Path(data["export"]["test_file"]).name} <= set(package.namelist())
