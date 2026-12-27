"""Day 3 tests: behavioral EvolutionVerificationGate & tomato-reviewer bidirectional loop."""
from __future__ import annotations

import importlib.util
from pathlib import Path

from agentbisect.evolution_gate import EvolutionVerificationGate, PendingSkillChange


def test_evolution_gate_behavioral_acceptance_blocks_lazy_noop_and_missing_control(tmp_path: Path) -> None:
    repo = tmp_path / "skill_app"
    repo.mkdir()
    (repo / "SKILL.md").write_text("mode: buggy\n", encoding="utf-8")
    (repo / "runner.py").write_text(
        "import hashlib, os, sys\n"
        "from pathlib import Path\n"
        "case = sys.argv[1]\n"
        "p = Path(os.environ.get('AGENTBISECT_SKILL_PATH', 'SKILL.md'))\n"
        "txt = p.read_text(encoding='utf-8')\n"
        "sha = hashlib.sha256(txt.encode('utf-8')).hexdigest()[:16]\n"
        "print(f'SKILL_LOADED_SHA={sha}')\n"
        "if 'mode: precise' in txt:\n"
        "    print('RESULT=ok' if case == 'bug' else 'RESULT=normal_ok')\n"
        "elif 'mode: lazy_block' in txt:\n"
        "    print('RESULT=ok' if case == 'bug' else 'RESULT=blocked_normal')\n"
        "elif 'mode: already_ok' in txt:\n"
        "    print('RESULT=ok' if case == 'bug' else 'RESULT=normal_ok')\n"
        "else:\n"
        "    print('RESULT=bad' if case == 'bug' else 'RESULT=normal_ok')\n",
        encoding="utf-8",
    )

    # Missing normal-behavior control -> hold_insufficient_evidence
    gate_no_ctrl = EvolutionVerificationGate(
        repo,
        "runner.py",
        [{"name": "bug_only", "gate": "repro", "script_args": ["bug"], "assertions": [{"kind": "stdout_contains", "text": "RESULT=ok"}]}],
    )
    r_hold = gate_no_ctrl.verify_with_baseline(PendingSkillChange("SKILL.md", "mode: precise\n", mode="replace"))
    assert r_hold["decision"] == "hold_insufficient_evidence"
    assert r_hold["allow_write"] is False

    cases = [
        {"name": "bug_repro", "gate": "repro", "script_args": ["bug"], "assertions": [{"kind": "stdout_contains", "text": "RESULT=ok"}]},
        {"name": "normal_ctrl", "gate": "anti_lazy", "script_args": ["normal"], "assertions": [{"kind": "stdout_contains", "text": "RESULT=normal_ok"}]},
    ]
    gate = EvolutionVerificationGate(repo, "runner.py", cases)

    # Secret leak -> reject
    r_sec = gate.verify_with_baseline(PendingSkillChange("SKILL.md", "mode: precise\napi_key=sk-1234567890abcdef1234567890\n", mode="replace"))
    assert r_sec["decision"] == "reject"

    # Lazy blanket-block fixes bug but breaks normal control -> reject (normal_control_regressed)
    r_lazy = gate.verify_with_baseline(PendingSkillChange("SKILL.md", "mode: lazy_block\n", mode="replace"), require_skill_loaded_marker=True)
    assert r_lazy["decision"] == "reject"
    assert r_lazy["rejection_kind"] == "normal_control_regressed"

    # Precise skill loads, changes behavior, fixes bug, preserves normal control -> approve_for_human_review
    r_ok = gate.verify_with_baseline(PendingSkillChange("SKILL.md", "mode: precise\n", mode="replace"), require_skill_loaded_marker=True)
    assert r_ok["decision"] == "approve_for_human_review"
    assert r_ok["allow_write"] is True
    assert r_ok["skill_loaded_confirmed"] is True
    assert r_ok["behavior_changed"] is True
    assert r_ok["writes_original_repo"] is False
    assert (repo / "SKILL.md").read_text(encoding="utf-8") == "mode: buggy\n"

    # No-op edit when baseline already passes -> hold (no_behavior_delta)
    (repo / "SKILL.md").write_text("mode: already_ok\n", encoding="utf-8")
    r_noop = gate.verify_with_baseline(PendingSkillChange("SKILL.md", "mode: already_ok\n# cosmetic\n", mode="replace"))
    assert r_noop["decision"] == "hold_insufficient_evidence"
    assert r_noop["rejection_kind"] == "no_behavior_delta"


def test_tomato_day3_bidirectional_loop_offline(tmp_path: Path) -> None:
    script_path = Path(__file__).resolve().parents[1] / "tools" / "verify_tomato_day3_loop.py"
    spec = importlib.util.spec_from_file_location("verify_tomato_day3_loop", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    rep = mod.run_tomato_day3_loop(tmp_path / "out", host_paths=None)
    assert rep["passed"] is True
    assert rep["shadow_guard"]["real_external_writes"] == 0
    assert len(set(rep["verification_runs"].values())) == 3
    assert rep["patch_compete"]["winner"] == "validate_and_refresh"
    assert rep["held_out_expired_cache"]["baseline_passed"] is False
    assert rep["held_out_expired_cache"]["winner_passed"] is True
    assert rep["dual_export"]["pytest_guard"]["ci_gate_bug"] == "block"
    assert rep["dual_export"]["pytest_guard"]["ci_gate_fix"] == "allow"
    assert rep["dual_export"]["pytest_guard"]["ci_gate_revert"] == "block"
    assert rep["dual_export"]["rsi_cases"]["case_count"] == 2
    assert rep["evolution_gate_behavioral"]["lazy_force_redownload"]["rejection_kind"] == "normal_control_regressed"
    assert rep["evolution_gate_behavioral"]["valid_validate_and_refresh"]["decision"] == "approve_for_human_review"
    assert rep["evolution_gate_behavioral"]["valid_validate_and_refresh"]["skill_loaded_confirmed"] is True
    assert rep["evolution_gate_behavioral"]["valid_validate_and_refresh"]["behavior_changed"] is True
