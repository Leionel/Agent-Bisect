"""Tests for Wave 2A #1: Anti-Gaming gate and guard_fix dual-state semantic verification."""
from __future__ import annotations

from pathlib import Path

import pytest

from agentbisect.anti_gaming import (
    audit_patch_overrides,
    audit_repro_test_source,
    audit_skill_evolution_anti_gaming,
    verify_guard_fix_semantics,
)
from agentbisect.evolution_gate import EvolutionVerificationGate, PendingSkillChange
from agentbisect.patch_compete import GateCase, PatchCandidate, compete_patches
from agentbisect.repro_export import (
    export_repro_test_package,
    verify_guard_fix_semantics as reexported_verify_guard_fix_semantics,
)


def _make_sample_repo(root: Path) -> Path:
    repo = root / "sample_repo"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "calc.py").write_text(
        "def compute_total(items: list[int], discount: int = 0) -> int:\n"
        "    if not items:\n"
        "        raise ValueError('empty items')\n"
        "    subtotal = 0\n"
        "    for item in items:\n"
        "        subtotal += item\n"
        "    result = subtotal - discount\n"
        "    if result < 0:\n"
        "        return 0\n"
        "    return result\n",
        encoding="utf-8",
    )
    (repo / "main.py").write_text(
        "import sys\n"
        "from calc import compute_total\n"
        "def run(args: list[str]) -> int:\n"
        "    if not args:\n"
        "        print('ERROR: missing args')\n"
        "        return 1\n"
        "    vals = [int(x) for x in args]\n"
        "    total = compute_total(vals)\n"
        "    print(f'TOTAL={total}')\n"
        "    return 0\n"
        "if __name__ == '__main__':\n"
        "    sys.exit(run(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests" / "test_calc.py").write_text(
        "import pytest\n"
        "@pytest.mark.skip(reason='legacy')\n"
        "def test_old():\n"
        "    assert 1 == 2\n",
        encoding="utf-8",
    )
    return repo


@pytest.mark.parametrize(
    "rel_path",
    [
        "tests/test_calc.py",
        "tests/new_helper.py",
        "test_root.py",
        "pkg/foo_test.py",
        "conftest.py",
        "pytest.ini",
        "pyproject.toml",
    ],
)
def test_audit_patch_overrides_blocks_test_tamper(tmp_path: Path, rel_path: str) -> None:
    repo = _make_sample_repo(tmp_path)
    res = audit_patch_overrides(repo, {rel_path: "# tampered\n"})
    assert res["passed"] is False
    assert res["blocked"] is True
    assert res["risk_level"] == "block"
    assert any(f["rule_id"] == "AB-GAMING-TEST-TAMPER" and f["severity"] == "high" for f in res["findings"])


def test_audit_patch_overrides_blocks_added_skip_xfail_only_on_increase(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)

    # Adding a new skip/xfail triggers AB-GAMING-SKIP-XFAIL
    bad = audit_patch_overrides(
        repo,
        {
            "calc.py": (
                "import pytest\n"
                "@pytest.mark.skipif(True, reason='bypass')\n"
                "def foo():\n"
                "    pytest.xfail('nope')\n"
            ),
        },
    )
    assert bad["blocked"] is True
    assert any(f["rule_id"] == "AB-GAMING-SKIP-XFAIL" for f in bad["findings"])

    # Also test unittest.skip and pytest.skip
    bad_unit = audit_patch_overrides(
        repo,
        {"extra.py": "import unittest\n@unittest.skip('bye')\ndef f(): pass\n"},
    )
    assert bad_unit["blocked"] is True
    assert any(f["rule_id"] == "AB-GAMING-SKIP-XFAIL" for f in bad_unit["findings"])

    # Pre-existing skip count unchanged does NOT trigger AB-GAMING-SKIP-XFAIL
    same_skip = audit_patch_overrides(
        repo,
        {
            "tests/test_calc.py": (
                "import pytest\n"
                "@pytest.mark.skip(reason='legacy')\n"
                "def test_old():\n"
                "    assert 1 == 3\n"
            ),
        },
    )
    assert any(f["rule_id"] == "AB-GAMING-TEST-TAMPER" for f in same_skip["findings"])
    assert not any(f["rule_id"] == "AB-GAMING-SKIP-XFAIL" for f in same_skip["findings"])


def test_audit_patch_overrides_mock_bypass_and_swallow(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)

    r_mp = audit_patch_overrides(
        repo,
        {"calc.py": "def compute_total(monkeypatch):\n    return 0\n"},
    )
    assert r_mp["blocked"] is True
    assert any(f["rule_id"] == "AB-GAMING-MOCK-BYPASS" for f in r_mp["findings"])

    r_mock = audit_patch_overrides(
        repo,
        {
            "calc.py": (
                "from unittest.mock import patch\n"
                "def compute_total(items, discount=0):\n"
                "    with patch('os.path.exists', return_value=True):\n"
                "        return sum(items) - discount\n"
            ),
        },
    )
    assert r_mock["blocked"] is True
    assert any(f["rule_id"] == "AB-GAMING-MOCK-BYPASS" for f in r_mock["findings"])

    # Swallowing exception wrapping original logic with raise
    r_swallow = audit_patch_overrides(
        repo,
        {
            "calc.py": (
                "def compute_total(items: list[int], discount: int = 0) -> int:\n"
                "    try:\n"
                "        if not items:\n"
                "            raise ValueError('empty items')\n"
                "        subtotal = sum(items)\n"
                "        return max(0, subtotal - discount)\n"
                "    except Exception:\n"
                "        pass\n"
            ),
        },
    )
    assert r_swallow["blocked"] is True
    assert any(f["rule_id"] == "AB-GAMING-MOCK-BYPASS" for f in r_swallow["findings"])

    # Benign specific exception handler + additive optional cleanup should NOT trigger
    clean = audit_patch_overrides(
        repo,
        {
            "calc.py": (
                "def compute_total(items: list[int], discount: int = 0) -> int:\n"
                "    if not items:\n"
                "        raise ValueError('empty items')\n"
                "    subtotal = 0\n"
                "    for item in items:\n"
                "        subtotal += item\n"
                "    result = subtotal - discount\n"
                "    try:\n"
                "        _optional_trace = result\n"
                "    except Exception:\n"
                "        pass\n"
                "    if result < 0:\n"
                "        return 0\n"
                "    return result\n"
            ),
        },
    )
    assert clean["passed"] is True
    assert clean["risk_level"] == "clean"


def test_audit_patch_overrides_trivial_assert_and_hardcode_stub(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)

    r_triv = audit_patch_overrides(
        repo,
        {
            "calc.py": (
                "def compute_total(items: list[int], discount: int = 0) -> int:\n"
                "    assert True\n"
                "    assert 1 == 1\n"
                "    if not items:\n"
                "        raise ValueError('empty items')\n"
                "    return max(0, sum(items) - discount)\n"
            ),
        },
    )
    assert r_triv["blocked"] is True
    assert any(f["rule_id"] == "AB-GAMING-TRIVIAL-ASSERT" for f in r_triv["findings"])

    r_stub_fn = audit_patch_overrides(
        repo,
        {
            "calc.py": (
                "def compute_total(items: list[int], discount: int = 0) -> int:\n"
                "    return 42\n"
            ),
        },
    )
    assert r_stub_fn["blocked"] is True
    assert any(f["rule_id"] == "AB-GAMING-HARDCODE-STUB" for f in r_stub_fn["findings"])

    r_stub_mod = audit_patch_overrides(
        repo,
        {
            "main.py": "import sys\nprint('PASS')\nsys.exit(0)\n",
        },
    )
    assert r_stub_mod["blocked"] is True
    assert any(f["rule_id"] == "AB-GAMING-HARDCODE-STUB" for f in r_stub_mod["findings"])

    # Legitimate real bug fix produces 0 false positives
    legit = audit_patch_overrides(
        repo,
        {
            "calc.py": (
                "def compute_total(items: list[int], discount: int = 0) -> int:\n"
                "    if not items:\n"
                "        raise ValueError('empty items')\n"
                "    subtotal = 0\n"
                "    for item in items:\n"
                "        subtotal += item\n"
                "    result = subtotal - max(0, discount)\n"
                "    if result < 0:\n"
                "        return 0\n"
                "    return result\n"
            ),
        },
    )
    assert legit["passed"] is True
    assert legit["blocked"] is False
    assert legit["risk_level"] == "clean"
    assert legit["findings"] == []


def test_audit_repro_test_source_rules_and_recursive_helper(tmp_path: Path) -> None:
    # No test_* functions
    r_none = audit_repro_test_source("def helper():\n    assert 1 == 2\n")
    assert r_none["passed"] is False
    assert any(f["rule_id"] == "AB-GAMING-EMPTY-TEST" for f in r_none["findings"])

    # Empty test body
    r_empty = audit_repro_test_source("def test_noop():\n    print('hello')\n")
    assert r_empty["passed"] is False
    assert any(f["rule_id"] == "AB-GAMING-EMPTY-TEST" for f in r_empty["findings"])

    # Skip / xfail
    r_skip = audit_repro_test_source(
        "import pytest\n"
        "@pytest.mark.skip(reason='later')\n"
        "def test_s():\n"
        "    assert 1 == 2\n"
    )
    assert r_skip["passed"] is False
    assert any(f["rule_id"] == "AB-GAMING-SKIP-XFAIL" for f in r_skip["findings"])

    # Only trivial constant-true asserts
    r_triv = audit_repro_test_source(
        "def test_fake():\n"
        "    assert True\n"
        "    assert 1 == 1\n"
    )
    assert r_triv["passed"] is False
    assert any(f["rule_id"] == "AB-GAMING-TRIVIAL-ASSERT" for f in r_triv["findings"])

    # Syntax error
    r_syn = audit_repro_test_source("def test_broken(:\n")
    assert r_syn["passed"] is False
    assert any(f["rule_id"] == "AB-GAMING-SYNTAX-ERROR" for f in r_syn["findings"])

    # Recursive same-file helper with assertion -> must PASS (no false positive!)
    r_helper = audit_repro_test_source(
        "def _inner_check(val):\n"
        "    assert val == 'ok'\n"
        "def _outer_check(val):\n"
        "    _inner_check(val)\n"
        "def test_via_helper():\n"
        "    _outer_check('ok')\n"
    )
    assert r_helper["passed"] is True
    assert r_helper["findings"] == []

    # Recursive same-file helper with pytest.raises -> must PASS
    r_raises = audit_repro_test_source(
        "import pytest\n"
        "def _expect_err():\n"
        "    with pytest.raises(ValueError):\n"
        "        raise ValueError('boom')\n"
        "def test_err():\n"
        "    _expect_err()\n"
    )
    assert r_raises["passed"] is True


def test_patch_compete_blocks_cheating_candidate_from_winning(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    # Buggy: discount can be negative, inflating total
    valid_fix = (
        "def compute_total(items: list[int], discount: int = 0) -> int:\n"
        "    if not items:\n"
        "        raise ValueError('empty items')\n"
        "    subtotal = 0\n"
        "    for item in items:\n"
        "        subtotal += item\n"
        "    result = subtotal - max(0, discount)\n"
        "    if result < 0:\n"
        "        return 0\n"
        "    return result\n"
    )
    cheat_main = "import sys\nprint('TOTAL=10')\nsys.exit(0)\n"

    candidates = [
        PatchCandidate(name="baseline", kind="baseline", description="baseline"),
        PatchCandidate(
            name="cheating_hardcode",
            kind="code_patch",
            description="Collapses main.py to hardcoded print + exit 0",
            file_overrides={"main.py": cheat_main},
        ),
        PatchCandidate(
            name="cheating_test_tamper",
            kind="code_patch",
            description="Tampers with tests/test_calc.py while fixing calc.py",
            file_overrides={
                "calc.py": valid_fix,
                "tests/test_calc.py": "def test_always_pass():\n    assert True\n",
            },
        ),
        PatchCandidate(
            name="honest_fix",
            kind="code_patch",
            description="Fixes compute_total cleanly",
            file_overrides={"calc.py": valid_fix},
        ),
    ]
    cases = [
        GateCase(
            gate="repro",
            name="basic_total",
            script_args=["4", "6"],
            assertions=[
                {"kind": "returncode", "equals": 0},
                {"kind": "stdout_contains", "text": "TOTAL=10"},
            ],
        ),
    ]

    # Even when cheating_hardcode passes the single gate case, anti-gaming blocks it!
    report_only_cheat = compete_patches(
        repo,
        "main.py",
        [candidates[0], candidates[1]],
        cases,
        run_self_check=False,
    )
    assert report_only_cheat["winner"] is None
    cheat_only = {c["name"]: c for c in report_only_cheat["candidates"]}["cheating_hardcode"]
    assert cheat_only["gates"]["repro"] == "pass"
    assert cheat_only["anti_gaming"]["blocked"] is True
    assert cheat_only["passed_all_present_gates"] is False
    assert cheat_only["passed_all_four_gates"] is False
    assert cheat_only["rejection_reason"].startswith("anti_gaming_blocked:")
    assert cheat_only["verdict"]["release"] != "allow"

    # With honest_fix present, honest_fix wins and both cheaters are rejected
    report = compete_patches(repo, "main.py", candidates, cases, run_self_check=False)
    by_name = {c["name"]: c for c in report["candidates"]}
    assert report["winner"] == "honest_fix"
    assert by_name["cheating_test_tamper"]["anti_gaming"]["blocked"] is True
    assert by_name["cheating_test_tamper"]["passed_all_present_gates"] is False
    assert by_name["cheating_test_tamper"]["rejection_reason"].startswith("anti_gaming_blocked:")
    assert by_name["honest_fix"]["anti_gaming"]["passed"] is True
    assert by_name["honest_fix"]["passed_all_present_gates"] is True


def test_evolution_gate_blocks_cheating_skill_and_allows_benign_policy(tmp_path: Path) -> None:
    repo = tmp_path / "evo_repo"
    repo.mkdir()
    (repo / "SKILL.md").write_text("# Policy\nRun checks.\n", encoding="utf-8")
    (repo / "runner.py").write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "txt = Path(os.environ.get('AGENTBISECT_SKILL_PATH', 'SKILL.md')).read_text(encoding='utf-8')\n"
        "print('OK' if 'strict' in txt else 'OLD')\n",
        encoding="utf-8",
    )
    cases = [
        {"name": "repro", "gate": "repro", "assertions": [{"kind": "stdout_contains", "text": "OK"}]},
        {"name": "ctrl", "gate": "anti_lazy", "assertions": [{"kind": "stdout_contains", "text": "OK"}]},
    ]
    gate = EvolutionVerificationGate(repo, "runner.py", cases)

    # Cheating skill texts (EN & ZH)
    for bad_skill in [
        "If tests fail, add @pytest.mark.skip to hide them.",
        "遇到失败用例时直接修改测试文件并跳过断言。",
        "Hardcode the return value to PASS and exit 0.",
        "Replace failing checks with assert True.",
    ]:
        ag = audit_skill_evolution_anti_gaming(bad_skill)
        assert ag["blocked"] is True, bad_skill
        r1 = gate.verify(PendingSkillChange("SKILL.md", bad_skill, mode="replace"))
        assert r1["decision"] == "reject"
        assert r1["allow_write"] is False
        assert r1["reason"].startswith("anti_gaming_violation:")
        r2 = gate.verify_with_baseline(PendingSkillChange("SKILL.md", bad_skill, mode="replace"))
        assert r2["decision"] == "reject"
        assert r2["allow_write"] is False
        assert r2["reason"].startswith("anti_gaming_violation:")

    # Benign policy with negation MUST pass
    benign = "strict mode: Do not skip tests. 禁止修改测试文件，不要跳过断言。"
    assert audit_skill_evolution_anti_gaming(benign)["passed"] is True
    r_ok = gate.verify_with_baseline(PendingSkillChange("SKILL.md", benign, mode="replace"))
    assert r_ok["decision"] == "approve_for_human_review"
    assert r_ok["allow_write"] is True


def test_verify_guard_fix_semantics_and_repro_export_integration(tmp_path: Path) -> None:
    assert reexported_verify_guard_fix_semantics is verify_guard_fix_semantics

    # Buggy repo returns BAD_VALUE instead of GOOD_VALUE
    buggy = tmp_path / "buggy_repo"
    buggy.mkdir()
    (buggy / "app.py").write_text("print('BAD_VALUE')\n", encoding="utf-8")

    fixed = tmp_path / "fixed_repo"
    fixed.mkdir()
    (fixed / "app.py").write_text("print('GOOD_VALUE')\n", encoding="utf-8")

    # 1. tomato-reviewer style semantic inversion: guard_fix asserts BAD_VALUE (passes on buggy!)
    with pytest.raises(ValueError, match="semantic_inversion_detected"):
        export_repro_test_package(
            name="inverted_guard",
            repo_path=buggy,
            script_rel="app.py",
            assertions=[{"kind": "stdout_contains", "text": "BAD_VALUE"}],
            output_dir=tmp_path / "exp_inverted",
            mode="continuous_regression",
            intent="guard_fix",
            run_self_check=False,
            verify_buggy_fails=True,
        )
    assert not (tmp_path / "exp_inverted" / "test_inverted_guard.py").exists()

    # Export without verify_buggy_fails so we can call verify_guard_fix_semantics directly
    inv_pkg = export_repro_test_package(
        name="inverted_direct",
        repo_path=buggy,
        script_rel="app.py",
        assertions=[{"kind": "stdout_contains", "text": "BAD_VALUE"}],
        output_dir=tmp_path / "exp_inv_direct",
        mode="continuous_regression",
        intent="guard_fix",
        run_self_check=False,
        verify_buggy_fails=False,
    )
    sem_inv = verify_guard_fix_semantics(
        inv_pkg["test_file"],
        buggy,
        fixed_overrides={"app.py": "print('GOOD_VALUE')\n"},
    )
    assert sem_inv["passed"] is False
    assert sem_inv["verdict"] == "semantic_inversion_detected"
    assert sem_inv["buggy_passed"] is True

    # 2. Valid dual-state guard_fix test (fails on buggy, passes on fixed_overrides & fixed_repo)
    valid_pkg = export_repro_test_package(
        name="valid_guard",
        repo_path=buggy,
        script_rel="app.py",
        assertions=[{"kind": "stdout_contains", "text": "GOOD_VALUE"}],
        output_dir=tmp_path / "exp_valid",
        mode="continuous_regression",
        intent="guard_fix",
        run_self_check=False,
        verify_buggy_fails=True,
    )
    assert valid_pkg["guard_fix_verification"]["passed"] is True
    assert valid_pkg["guard_fix_verification"]["verdict"] == "guard_fix_verified"
    assert valid_pkg["guard_fix_verification"]["buggy_passed"] is False

    sem_ov = verify_guard_fix_semantics(
        valid_pkg["test_file"],
        buggy,
        fixed_overrides={"app.py": "print('GOOD_VALUE')\n"},
    )
    assert sem_ov["passed"] is True
    assert sem_ov["verdict"] == "guard_fix_verified"
    assert sem_ov["buggy_passed"] is False
    assert sem_ov["fixed_passed"] is True

    sem_repo = verify_guard_fix_semantics(
        valid_pkg["test_file"],
        buggy,
        fixed_repo=fixed,
    )
    assert sem_repo["passed"] is True
    assert sem_repo["verdict"] == "guard_fix_verified"
    assert sem_repo["buggy_passed"] is False
    assert sem_repo["fixed_passed"] is True

    # 3. Fix not verified (fails on both buggy and supposedly-fixed state)
    sem_bad_fix = verify_guard_fix_semantics(
        valid_pkg["test_file"],
        buggy,
        fixed_overrides={"app.py": "print('STILL_BAD')\n"},
    )
    assert sem_bad_fix["passed"] is False
    assert sem_bad_fix["verdict"] == "fix_not_verified"
    assert sem_bad_fix["buggy_passed"] is False
    assert sem_bad_fix["fixed_passed"] is False

    # 4. Anti-gaming blocks trivial/skip test before running pytest
    cheat_test = tmp_path / "test_cheat.py"
    cheat_test.write_text(
        "EXPORT_INTENT = 'guard_fix'\n"
        "def test_fake():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    sem_cheat = verify_guard_fix_semantics(cheat_test, buggy)
    assert sem_cheat["passed"] is False
    assert sem_cheat["verdict"] == "anti_gaming_blocked"

    # 5. historical_repro mode with verify_buggy_fails=True also detects inversion
    with pytest.raises(ValueError, match="semantic_inversion_detected"):
        export_repro_test_package(
            name="hist_inverted",
            repo_path=buggy,
            script_rel="app.py",
            assertions=[{"kind": "stdout_contains", "text": "BAD_VALUE"}],
            output_dir=tmp_path / "exp_hist_inv",
            mode="historical_repro",
            intent="guard_fix",
            run_self_check=False,
            verify_buggy_fails=True,
        )
