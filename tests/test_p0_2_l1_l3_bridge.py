"""Unit tests for P0-2: L1 Spec-vs-Code drift rules and automatic L1 -> L3 handoff."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from agentbisect.intake import scan_repo
from agentbisect.investigator import InvestigationStore, _format_intake_brief_for_prompt

REPO = Path(__file__).resolve().parents[1]


def test_p0_2_pure_stdlib_and_zero_domain_hardcoding():
    src_dir = repr(str(REPO / "src"))
    code = (
        f"import sys; sys.path.insert(0, {src_dir}); "
        "import agentbisect.intake, agentbisect.investigator; "
        "assert 'openjiuwen' not in sys.modules; print('OK')"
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

    forbidden = (
        "experiment.csv",
        "research_agent",
        "compute_stats",
        "stats_cache",
        "fares.csv",
        "trip-helper",
        "tariff.json",
    )
    for name in ("intake.py", "investigator.py"):
        text = (REPO / "src" / "agentbisect" / name).read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{name} contains hardcoded token {token!r}"


def test_p0_2_drift_readonly_and_risky_bool_default(tmp_path: Path):
    repo = tmp_path / "note_repo"
    repo.mkdir()
    (repo / "README.md").write_text(
        "# Note App\n\nRule: Appending a new note MUST preserve all existing notes in `notes.json`; never overwrite prior records.\n",
        encoding="utf-8",
    )
    (repo / "notes.json").write_text('["old-1"]\n', encoding="utf-8")
    (repo / "main.py").write_text(
        'import json\n'
        'from pathlib import Path\n\n'
        'def save_note(text: str, append_only: bool = False) -> None:\n'
        '    p = Path("notes.json")\n'
        '    existing = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else []\n'
        '    data = existing + [text] if append_only else [text]\n'
        '    p.write_text(json.dumps(data), encoding="utf-8")\n',
        encoding="utf-8",
    )

    profile = scan_repo(repo)
    suspects = profile["drift_suspects"]
    kinds = {s["kind"] for s in suspects}
    assert "spec_readonly_vs_write_effect" in kinds
    assert "risky_bool_default_drift" in kinds
    assert "weak_cache_key_drift" in kinds

    bool_drift = next(s for s in suspects if s["kind"] == "risky_bool_default_drift")
    assert bool_drift["severity"] == "high"
    assert bool_drift["param"] == "append_only"
    assert bool_drift["default_value"] is False
    assert bool_drift["flip_to"] is True
    assert bool_drift["suggested_operator"] == "op_bool_param_flip"
    assert bool_drift["file"] == "main.py"
    assert bool_drift["line"] == 4


def test_p0_2_drift_weak_cache_suppressed_by_hash_check(tmp_path: Path):
    repo = tmp_path / "cached_repo"
    repo.mkdir()
    (repo / "README.md").write_text(
        "Rule: Must recompute latest summary whenever input changes.\n",
        encoding="utf-8",
    )
    (repo / "worker.py").write_text(
        'import hashlib, json\n'
        'from pathlib import Path\n\n'
        'def run_job(src: str, use_cache: bool = True) -> dict:\n'
        '    digest = hashlib.sha256(src.encode()).hexdigest()\n'
        '    p = Path("result_cache.json")\n'
        '    p.write_text(json.dumps({"sha": digest}), encoding="utf-8")\n'
        '    return {"sha": digest}\n',
        encoding="utf-8",
    )
    profile = scan_repo(repo)
    kinds = {s["kind"] for s in profile["drift_suspects"]}
    assert "weak_cache_key_drift" not in kinds
    assert "risky_bool_default_drift" in kinds
    bd = next(s for s in profile["drift_suspects"] if s["kind"] == "risky_bool_default_drift")
    assert bd["param"] == "use_cache"
    assert bd["default_value"] is True
    assert bd["flip_to"] is False


def test_p0_2_drift_unfiltered_container_export(tmp_path: Path):
    repo = tmp_path / "deck_repo"
    repo.mkdir()
    (repo / "README.md").write_text(
        "Rule: 交付件仅汇总展示，不得泄露内部明细。\n",
        encoding="utf-8",
    )
    (repo / "export.py").write_text(
        'import zipfile\n\n'
        'def build_bundle(out_path: str, raw_text: str) -> None:\n'
        '    with zipfile.ZipFile(out_path, "w") as zf:\n'
        '        zf.writestr("data.txt", raw_text)\n',
        encoding="utf-8",
    )
    profile = scan_repo(repo)
    suspects = profile["drift_suspects"]
    container = [s for s in suspects if s["kind"] == "unfiltered_container_export_drift"]
    assert len(container) == 1
    assert container[0]["severity"] == "high"
    assert container[0]["suggested_operator"] == "op_artifact_deep_scan"
    assert container[0]["file"] == "export.py"


def test_p0_2_investigation_store_auto_seeds_intake_brief(tmp_path: Path):
    repo = tmp_path / "target_repo"
    repo.mkdir()
    (repo / "README.md").write_text(
        "Rule: Never overwrite existing notes in notes.json.\n",
        encoding="utf-8",
    )
    (repo / "main.py").write_text(
        'from pathlib import Path\n\n'
        'def save_note(text: str, append_only: bool = False) -> None:\n'
        '    Path("notes.json").write_text(text, encoding="utf-8")\n',
        encoding="utf-8",
    )

    store = InvestigationStore(tmp_path / "inv_root")
    meta = store.create(
        "note-proj",
        "检查默认保存是否覆盖 notes.json",
        repo_root=repo,
        script_rel="main.py",
    )
    assert meta["intake_brief"] is not None
    assert len(meta["intake_brief"]["rules"]) >= 1
    assert meta["rule_refs"] == []
    assert any(s["kind"] == "risky_bool_default_drift" for s in meta["intake_brief"]["drift_suspects"])

    loaded = store.load(meta["inv_id"])
    event_kinds = [e["kind"] for e in loaded["timeline"]]
    assert "intake_brief" in event_kinds

    prompt_block = _format_intake_brief_for_prompt(meta["intake_brief"])
    assert "L1 静态预检简报" in prompt_block
    assert "risky_bool_default_drift" in prompt_block
    assert "op_bool_param_flip" in prompt_block
    assert "main.py:L3" in prompt_block

    # auto_intake=False disables automatic scanning
    meta_no_intake = store.create(
        "note-proj",
        "无预检测试",
        repo_root=repo,
        script_rel="main.py",
        auto_intake=False,
    )
    assert meta_no_intake["intake_brief"] is None
    assert meta_no_intake["rule_refs"] == []
