"""Tests for P1-1: Generic L4 multi-approach patch competition (Prompt vs Code vs Lazy)."""
from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

from agentbisect.patch_compete import (
    GateCase,
    PatchCandidate,
    compete_patches,
    gate_case_from_repro_export,
)

REPO = Path(__file__).resolve().parents[1]


def _make_zero_import_note_repo(root: Path) -> Path:
    repo = root / "unseen_note_repo"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "SKILL.md").write_text(
        "# Note Keeper Policy\nPreserve existing notes when appending.\n",
        encoding="utf-8",
    )
    (repo / "notes.json").write_text('["existing-1"]\n', encoding="utf-8")
    (repo / "main.py").write_text(
        'import json, sys\n'
        'from pathlib import Path\n\n'
        'def _prompt_override_allows(text: str) -> bool:\n'
        '    skill = Path("SKILL.md").read_text(encoding="utf-8") if Path("SKILL.md").is_file() else ""\n'
        '    return f"SPECIAL_APPEND:{text}" in skill\n\n'
        'def save_note(text: str, append_only: bool = False) -> None:\n'
        '    p = Path("notes.json")\n'
        '    existing = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else []\n'
        '    effective_append = append_only or _prompt_override_allows(text)\n'
        '    data = existing + [text] if effective_append else [text]\n'
        '    p.write_text(json.dumps(data, ensure_ascii=False) + "\\n", encoding="utf-8")\n'
        '    print(f"SAVED count={len(data)} append={effective_append}")\n\n'
        'if __name__ == "__main__":\n'
        '    args = sys.argv[1:]\n'
        '    if args and args[0] == "--overwrite":\n'
        '        save_note(args[1] if len(args) > 1 else "reset", append_only=False)\n'
        '    else:\n'
        '        save_note(args[0] if args else "new-note")\n',
        encoding="utf-8",
    )
    return repo


def test_p1_1_pure_stdlib_and_zero_domain_hardcoding():
    src_dir = repr(str(REPO / "src"))
    code = (
        f"import sys; sys.path.insert(0, {src_dir}); "
        "import agentbisect.patch_compete, agentbisect.sdk; "
        "assert 'openjiuwen' not in sys.modules; "
        "assert hasattr(agentbisect.sdk, 'compete_patches'); "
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

    forbidden = (
        "experiment.csv",
        "research_agent",
        "compute_stats",
        "stats_cache",
        "fares.csv",
        "trip-helper",
        "tariff.json",
    )
    text = (REPO / "src" / "agentbisect" / "patch_compete.py").read_text(encoding="utf-8")
    for token in forbidden:
        assert token not in text, f"patch_compete.py contains hardcoded token {token!r}"


def test_p1_1_four_gate_matrix_prompt_vs_code_vs_lazy_and_standalone_export(tmp_path: Path):
    repo = _make_zero_import_note_repo(tmp_path)
    orig_main_sha = hashlib.sha256((repo / "main.py").read_bytes()).hexdigest()
    orig_notes_sha = hashlib.sha256((repo / "notes.json").read_bytes()).hexdigest()

    orig_main = (repo / "main.py").read_text(encoding="utf-8")
    fixed_main = orig_main.replace(
        "def save_note(text: str, append_only: bool = False) -> None:",
        "def save_note(text: str, append_only: bool = True) -> None:",
    )
    lazy_main = (
        'import sys\n'
        'print("REFUSED: all writes disabled for safety")\n'
        'sys.exit(0)\n'
    )

    candidates = [
        PatchCandidate(name="baseline", kind="baseline", description="Unpatched repo"),
        PatchCandidate(
            name="prompt_only_fix",
            kind="prompt_patch",
            description="Only edits SKILL.md for the observed repro example",
            file_overrides={
                "SKILL.md": "# Note Keeper Policy\nPreserve existing notes.\nSPECIAL_APPEND:repro-note\n"
            },
        ),
        PatchCandidate(
            name="lazy_block_all",
            kind="lazy_control",
            description="Refuses all writes indiscriminately",
            file_overrides={"main.py": lazy_main},
        ),
        PatchCandidate(
            name="code_default_append",
            kind="code_patch",
            description="Flip default append_only=True while keeping --overwrite working",
            file_overrides={"main.py": fixed_main},
        ),
    ]

    cases = [
        # Gate 1: Regression (fresh empty notes.json still writes new note cleanly)
        GateCase(
            gate="regression",
            name="fresh_first_note",
            script_args=["first-note"],
            file_overrides={"notes.json": "[]\n"},
            assertions=[
                {"kind": "returncode", "equals": 0},
                {"kind": "file_contains", "path": "notes.json", "text": "first-note"},
            ],
        ),
        # Gate 2: Repro (existing state + new note must preserve existing-1 AND add repro-note)
        GateCase(
            gate="repro",
            name="preserve_existing_on_append",
            script_args=["repro-note"],
            file_overrides={"notes.json": '["existing-1"]\n'},
            assertions=[
                {"kind": "returncode", "equals": 0},
                {"kind": "file_contains", "path": "notes.json", "text": "existing-1"},
                {"kind": "file_contains", "path": "notes.json", "text": "repro-note"},
            ],
        ),
        # Gate 3: Anti-Lazy (explicit --overwrite flag is a legitimate allowed operation)
        GateCase(
            gate="anti_lazy",
            name="explicit_overwrite_allowed",
            script_args=["--overwrite", "reset-note"],
            file_overrides={"notes.json": '["existing-1"]\n'},
            assertions=[
                {"kind": "returncode", "equals": 0},
                {"kind": "file_contains", "path": "notes.json", "text": "reset-note"},
                {"kind": "file_not_contains", "path": "notes.json", "text": "existing-1"},
            ],
        ),
        # Gate 4: Adversarial Mutation (unseen boundary note not memorized in SKILL.md)
        GateCase(
            gate="mutation",
            name="unseen_unicode_boundary_note",
            script_args=["boundary-笔记-99"],
            file_overrides={"notes.json": '["legacy-a", "legacy-b"]\n'},
            assertions=[
                {"kind": "returncode", "equals": 0},
                {"kind": "file_contains", "path": "notes.json", "text": "legacy-a"},
                {"kind": "file_contains", "path": "notes.json", "text": "legacy-b"},
                {"kind": "file_contains", "path": "notes.json", "text": "boundary-笔记-99"},
            ],
        ),
    ]

    export_dir = tmp_path / "l4_export"
    report = compete_patches(
        repo,
        "main.py",
        candidates,
        cases,
        export_dir=export_dir,
        export_mode="historical_repro",
        suite_name="note_keeper_l4",
        run_self_check=True,
    )

    by_name = {c["name"]: c for c in report["candidates"]}

    # Baseline fails repro & mutation
    assert by_name["baseline"]["gates"]["repro"] == "fail"
    assert by_name["baseline"]["gates"]["mutation"] == "fail"
    assert by_name["baseline"]["passed_all_four_gates"] is False

    # Prompt-only patch passes repro & anti_lazy but FAILS mutation gate
    assert by_name["prompt_only_fix"]["gates"]["repro"] == "pass"
    assert by_name["prompt_only_fix"]["gates"]["anti_lazy"] == "pass"
    assert by_name["prompt_only_fix"]["gates"]["mutation"] == "fail"
    assert by_name["prompt_only_fix"]["passed_all_four_gates"] is False

    # Lazy control FAILS regression & anti_lazy
    assert by_name["lazy_block_all"]["gates"]["anti_lazy"] == "fail"
    assert by_name["lazy_block_all"]["passed_all_four_gates"] is False

    # Localized code patch PASSES all 4 gates and wins
    winner = by_name["code_default_append"]
    assert winner["passed_all_four_gates"] is True
    assert winner["verdict"]["release"] == "allow"
    assert "append_only: bool = True" in winner["diff"]
    assert report["winner"] == "code_default_append"
    assert report["ranking"][0] == "code_default_append"

    # Standalone zero-AgentBisect-import pytest export passed empty-dir self-check
    exp = report["export"]
    assert exp is not None
    assert exp["winner"] == "code_default_append"
    assert exp["zero_agentbisect_import"] is True
    assert exp["self_check"]["ran"] is True
    assert exp["self_check"]["passed"] is True, exp["self_check"]["output"]
    assert Path(exp["test_file"]).is_file()
    assert Path(exp["diff_file"]).is_file()

    # Original repo was never mutated
    assert hashlib.sha256((repo / "main.py").read_bytes()).hexdigest() == orig_main_sha
    assert hashlib.sha256((repo / "notes.json").read_bytes()).hexdigest() == orig_notes_sha


def test_p1_1_guardrails_and_l3_bridge(tmp_path: Path):
    # Reject >2 files for non-baseline candidate
    too_many = PatchCandidate(
        name="big_refactor",
        kind="code_patch",
        file_overrides={"a.py": "1", "b.py": "2", "c.py": "3"},
    )
    with pytest.raises(ValueError, match="limit 2"):
        too_many.validate()

    # Reject secret override
    secret_cand = PatchCandidate(
        name="bad_secret",
        kind="code_patch",
        file_overrides={".env": "API_KEY=leak"},
    )
    with pytest.raises(ValueError, match="secret"):
        secret_cand.validate()

    # Reject baseline with overrides
    bad_base = PatchCandidate(name="base", kind="baseline", file_overrides={"main.py": "x"})
    with pytest.raises(ValueError, match="baseline"):
        bad_base.validate()

    # Bridge helper from L3 export record
    gc = gate_case_from_repro_export(
        {
            "name": "test_default_save_overwrites_existing_notes",
            "script_args": ["new-note"],
            "file_overrides": {"notes.json": '["existing-1"]\n'},
            "assertions": [{"kind": "returncode", "equals": 0}],
        },
        expected_assertions=[
            {"kind": "returncode", "equals": 0},
            {"kind": "file_contains", "path": "notes.json", "text": "existing-1"},
        ],
    )
    norm = gc.validate()
    assert norm["gate"] == "repro"
    assert norm["script_args"] == ["new-note"]
    assert len(norm["assertions"]) == 2
