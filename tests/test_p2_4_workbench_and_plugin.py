"""Tests for P2-A Batch 2: workbench P2 routes, readonly mount guard, and plugin EvolutionGateRail."""
from __future__ import annotations

import ast
import json
from pathlib import Path
from zipfile import ZipFile

from starlette.testclient import TestClient

from agentbisect.workbench import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
HEADERS = {"X-AgentBisect": "workbench"}


def _make_client(tmp_path: Path, evidence: list[Path] | None = None) -> TestClient:
    app = create_app(tmp_path / "work", evidence=evidence or [])
    return TestClient(app, base_url="http://localhost")


def test_memory_crud_and_supersede(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    r0 = client.get("/api/memory")
    assert r0.status_code == 200
    assert r0.json()["total"] == 0

    r1 = client.post(
        "/api/memory",
        headers=HEADERS,
        json={
            "action": "add",
            "rule_id": "rule-quote-01",
            "summary": "报价表禁止包含内部成本批注",
            "affected_files": ["quote.xlsx"],
            "body": "发给客户前必须清理批注。",
        },
    )
    assert r1.status_code == 200
    assert r1.json()["rule"]["rule_id"] == "rule-quote-01"

    rq = client.get("/api/memory?q=报价表")
    assert rq.status_code == 200
    assert any(row["rule_id"] == "rule-quote-01" for row in rq.json()["rules"])

    r2 = client.post(
        "/api/memory",
        headers=HEADERS,
        json={
            "action": "supersede",
            "old_rule_id": "rule-quote-01",
            "rule_id": "rule-quote-02",
            "summary": "报价表禁止包含内部批注与隐藏成本页",
            "affected_files": ["quote.xlsx"],
        },
    )
    assert r2.status_code == 200
    body = r2.json()
    assert body["old_rule"]["status"] == "superseded"
    assert body["old_rule"]["superseded_by"] == "rule-quote-02"
    assert body["new_rule"]["status"] == "active"


def test_checkup_text_and_container_and_multipart(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    # 1. Clean text -> green
    clean = client.post(
        "/api/checkup",
        headers=HEADERS,
        json={"filename": "note.txt", "content": "你好，这是本季度的公开汇总报告。"},
    )
    assert clean.status_code == 200
    assert clean.json()["status"] == "green"
    assert clean.json()["findings"] == []

    # 2. Secret leak -> red, raw secret never echoed in sanitized_preview
    fake_secret = "sk-" + "aB3dE5fG7hI9jK1lM3nO5pQ7rS9tU1vW"
    leaked = client.post(
        "/api/checkup",
        headers=HEADERS,
        json={"filename": "draft.txt", "content": f"请使用 OPENAI_API_KEY={fake_secret} 调用接口"},
    )
    assert leaked.status_code == 200
    data = leaked.json()
    assert data["status"] == "red"
    assert fake_secret not in data["sanitized_preview"]
    assert "<REDACTED_" in data["sanitized_preview"]

    # 3. Multipart upload of a zip container with a comment/xml secret
    zp = tmp_path / "sample.pptx"
    with ZipFile(zp, "w") as zf:
        zf.writestr("ppt/comments/comment1.xml", "<cm>INTERNAL REVIEW: do not share</cm>")
        zf.writestr("ppt/slides/slide1.xml", f"<t>api_key={fake_secret}</t>")

    with zp.open("rb") as fh:
        up = client.post(
            "/api/checkup",
            headers=HEADERS,
            files={"file": ("sample.pptx", fh, "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
        )
    assert up.status_code == 200
    up_data = up.json()
    assert up_data["status"] == "red"
    assert any(f["kind"].startswith("secret:") for f in up_data["findings"])


def test_investigator_bundle_and_ci_gate_and_readonly_mount(tmp_path: Path) -> None:
    # Prepare a tiny local repo with a weak cache pattern
    sample_repo = tmp_path / "demo_repo"
    sample_repo.mkdir()
    (sample_repo / "app.py").write_text(
        "def run(x):\n    return x * 2\n",
        encoding="utf-8",
    )

    ev_dir = tmp_path / "readonly_ev"
    ev_dir.mkdir()

    client = _make_client(tmp_path, evidence=[ev_dir])

    # 1. Start a stub investigation & export offline HTML bundle
    started = client.post(
        "/api/investigator/start",
        headers=HEADERS,
        json={"project": "demo", "question": "检查输出是否一致", "mode": "stub"},
    )
    assert started.status_code == 200
    inv_id = started.json()["meta"]["inv_id"]

    bundled = client.post(
        f"/api/investigator/{inv_id}/bundle",
        headers=HEADERS,
        json={"redact": True},
    )
    assert bundled.status_code == 200
    bdata = bundled.json()
    assert bdata["inv_id"] == inv_id
    assert "<!doctype html>" in bdata["html"].lower()
    assert "https://cdn" not in bdata["html"].lower()
    assert bdata["bundle_path"] and Path(bdata["bundle_path"]).is_file()

    # 2. Track local repo and run /api/ci-gate
    tracked = client.post(
        "/api/tracking",
        headers=HEADERS,
        json={"action": "add", "project": "new", "title": "DemoRepo", "kind": "local", "target": str(sample_repo)},
    )
    assert tracked.status_code == 200
    src_id = tracked.json()["id"]

    gate = client.post("/api/ci-gate", headers=HEADERS, json={"id": src_id})
    assert gate.status_code == 200
    report = gate.json()["report"]
    assert report["executed_probes"] >= 1
    assert report["verdict"]["release"] in {"allow", "hold", "block"}
    assert "AgentBisect CI Gate" in report["markdown"]

    # 3. Verify readonly --evidence mount strips all new POST routes
    ws = client.get("/api/workspace").json()
    ev_src = next(s for s in ws["sources"] if s["prefix"])
    prefix = ev_src["prefix"]

    assert client.get(f"{prefix}/api/memory").status_code == 200
    assert client.post(f"{prefix}/api/memory", headers=HEADERS, json={"summary": "x"}).status_code == 405
    assert client.post(f"{prefix}/api/checkup", headers=HEADERS, json={"content": "x"}).status_code in {404, 405}
    assert client.post(f"{prefix}/api/ci-gate", headers=HEADERS, json={"id": src_id}).status_code in {404, 405}
    assert client.post(f"{prefix}/api/investigator/{inv_id}/bundle", headers=HEADERS, json={}).status_code in {404, 405}


def test_flight_recorder_plugin_registers_evolution_gate_rail() -> None:
    plugin_root = REPO_ROOT / "plugins" / "flight-recorder"
    manifest = json.loads((plugin_root / "manifest.json").read_text(encoding="utf-8"))
    rails = manifest.get("rails") or []
    rail_classes = {r["class"]: r["file"] for r in rails}
    assert "FlightRecorderRail" in rail_classes
    assert "FlightEvolutionGateRail" in rail_classes

    gate_file = plugin_root / rail_classes["FlightEvolutionGateRail"]
    assert gate_file.is_file()
    source = gate_file.read_text(encoding="utf-8")
    tree = ast.parse(source)
    cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "FlightEvolutionGateRail"
    )
    priority_val = None
    for stmt in cls.body:
        if isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "priority":
                    priority_val = ast.literal_eval(stmt.value)
    assert priority_val == 88
    assert "EVOLUTION_GATE" in source


def test_flight_recorder_plugin_review_fixes_regression(tmp_path: Path) -> None:
    import asyncio
    import importlib.util
    from types import SimpleNamespace
    import pytest

    pytest.importorskip("openjiuwen")
    plugin_root = REPO_ROOT / "plugins" / "flight-recorder"

    def _load(name: str, rel: str):
        spec = importlib.util.spec_from_file_location(name, plugin_root / rel)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    fr_mod = _load("ab_fr_rail", "rails/flight_recorder_rail.py")
    eg_mod = _load("ab_eg_rail", "rails/evolution_gate_rail.py")
    check_mod = _load("ab_check_tool", "tools/check_delivery_tool.py")
    sql_mod = _load("ab_sql_tool", "tools/sqlite_readback_tool.py")

    # 1. FlightRecorderRail delegates all 6 model/tool hooks without NameError and clears state on uninit.
    rail = fr_mod.FlightRecorderRail(store_dir=tmp_path / "fr_store", workspace=tmp_path)
    agent = SimpleNamespace(card=SimpleNamespace(id="test-agent"), workspace=tmp_path)
    ctx = SimpleNamespace(
        inputs=SimpleNamespace(query="ping", messages=[]),
        outputs=SimpleNamespace(answer="pong", messages=[]),
        exception=None,
    )

    async def _run_hooks() -> None:
        rail.init(agent)
        assert rail._inner is not None
        await rail.before_invoke(ctx)
        await rail.before_model_call(ctx)
        await rail.after_model_call(ctx)
        await rail.on_model_exception(ctx)
        await rail.before_tool_call(ctx)
        await rail.after_tool_call(ctx)
        await rail.on_tool_exception(ctx)
        await rail.after_invoke(ctx)
        rail.uninit(agent)

    asyncio.run(_run_hooks())
    assert rail._inner is None
    assert rail._agent is None

    # 2. FlightEvolutionGateRail rejects half-configured script_rel/cases pairs.
    with pytest.raises(ValueError, match="script_rel and cases"):
        eg_mod.FlightEvolutionGateRail(
            workspace=tmp_path,
            script_rel="agent.py",
            store_dir=tmp_path / "eg_s1",
        )._ensure_inner()
    with pytest.raises(ValueError, match="script_rel and cases"):
        eg_mod.FlightEvolutionGateRail(
            workspace=tmp_path,
            cases=[{"name": "c1"}],
            store_dir=tmp_path / "eg_s2",
        )._ensure_inner()

    # 3. RecorderCheckDeliveryTool validates forbidden_patterns and catches corrupt zip files.
    check_tool = check_mod.RecorderCheckDeliveryTool()
    for bad in ("secret", ["x"] * 17, [123], [""]):
        assert asyncio.run(check_tool.invoke({"file_path": "x.pptx", "forbidden_patterns": bad}))["success"] is False
    bad_zip = tmp_path / "bad.pptx"
    bad_zip.write_text("not a zip", encoding="utf-8")
    res_zip = asyncio.run(check_tool.invoke({"file_path": str(bad_zip)}))
    assert res_zip["success"] is False

    # 4. RecorderSqliteReadbackTool catches sqlite3.Error for corrupt DB files.
    sql_tool = sql_mod.RecorderSqliteReadbackTool()
    bad_db = tmp_path / "bad.db"
    bad_db.write_bytes(b"not a sqlite db")
    res_db = asyncio.run(sql_tool.invoke({"db_path": str(bad_db)}))
    assert res_db["success"] is False
