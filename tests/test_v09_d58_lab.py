"""External SDK users supply business operations, not a framework-specific runner."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentbisect import sdk


def test_public_sdk_without_site_packages():
    src = Path(__file__).resolve().parents[1] / "src"
    code = """
import sys
sys.path.insert(0, sys.argv[1])
from agentbisect import sdk
required = '''
ddmin_factors attribute_who_and_when time_travel_intervene analyze_causal_roles
audit_mcp_tools audit_a2a_agent_card evaluate_dreaming_write verify_memory_forgetting
scan_repo_with_dna compare_migration_radar run_full_forensics_pipeline
verify_provenance_receipt advise_on_changes analyze_locator_disagreement
resolve_disagreement_by_intervention CustomCounterfactualLab
'''.split()
assert set(required) <= set(sdk.__all__)
assert len(set(sdk.__all__)) == len(sdk.__all__)
for name in set(sdk.__all__) - {"AgentBisectRail", "EvolutionGateRail"}:
    assert callable(getattr(sdk, name)), name
assert "openjiuwen" not in sys.modules
try:
    from agentbisect.sdk import AgentBisectRail
except ImportError as exc:
    assert "agentbisect[openjiuwen]" in str(exc)
else:
    raise AssertionError("No site packages were expected")
"""
    subprocess.run([sys.executable, "-I", "-B", "-S", "-c", code, str(src)], check=True, timeout=30)


def test_multi_factor_isolation_and_statement(tmp_path):
    repo = tmp_path / "original"
    repo.mkdir()
    (repo / "order").write_text("private input")
    (repo / ".env").write_text("private config")
    (repo / ".venv").mkdir()
    (repo / ".venv" / "config").write_text("untracked")
    before = sdk.snapshot_tree(repo)
    seen = []

    def apply(ws, changes):
        assert (ws / "order").read_text() == "private input"
        assert not (ws / "out").exists()
        assert not (ws / ".env").exists() and not (ws / ".venv").exists()
        seen.append(ws)
        changes.get("a", []).append(8)
        (ws / "order").unlink()
        (ws / "out").write_text("yes" if "b" in changes and "a" in changes else "no")

    def read(ws):
        return {"out": (ws / "out").read_text(), "internal": "private output"}

    factors = {"a": [1], "b": True, "noise": "private option"}
    lab = sdk.CustomCounterfactualLab(repo, apply, read, lambda d: (d["out"] == "yes", d["out"]))
    report = lab.run(factors)
    assert [report[k]["passed"] for k in ("baseline", "intervened", "withdrawn")] == [False, True, False]
    assert report["confirmed"] and report["ddmin"]["verified_1_minimal"]
    assert report["minimal_factors"] == ["a", "b"]
    assert not any(ws.exists() for ws in seen)
    assert factors["a"] == [1] and sdk.snapshot_tree(repo) == before
    for value in ("private input", "private output", "private option"):
        assert value not in json.dumps(report)
    receipt = report.pop("receipt")
    assert receipt["_type"] == "https://in-toto.io/Statement/v1"
    assert sdk.verify_provenance_receipt(receipt, report_payload=report)["valid"]
    report["confirmed"] = False
    assert not sdk.verify_provenance_receipt(receipt, report_payload=report)["valid"]


@pytest.mark.parametrize("outputs,reason,budget", [
    ([0, 1, 0, 1, 2], "withdrawal_did_not_reproduce", 20),
    ([0, 1, 0, 0, 0], "unstable_boundaries", 20),
    ([0, 1, 0, 0], "max_trials_exhausted", 1),
    ([1] * 5, "baseline_already_passed", 20),
    ([0] * 5, "intervention_failed", 20),
])
def test_no_false_positive(tmp_path, outputs, reason, budget):
    observations = iter(outputs)
    lab = sdk.CustomCounterfactualLab(tmp_path, lambda ws, changes: None, lambda ws: next(observations),
                                     lambda d: (d == 1, "rule"))
    result = lab.run({"switch": True}, max_trials=budget)
    assert not result["confirmed"] and not result["minimal_factors"]
    assert result["reason"] == reason


def test_contradictory_verdict_on_same_deliverable(tmp_path):
    outcomes = iter([False, True, False, True, False])
    lab = sdk.CustomCounterfactualLab(tmp_path, lambda ws, changes: None, lambda ws: 4,
                                     lambda d: (next(outcomes), "inconsistent"))
    report = lab.run({"switch": True})
    assert not report["confirmed"] and report["reason"] == "inconsistent_rule"


def test_bad_callback_output_and_unrepresentable_changes(tmp_path):
    (tmp_path / "data").write_text("1")
    lab = sdk.CustomCounterfactualLab(tmp_path, lambda ws, changes: (ws / "data").unlink(),
                                     lambda ws: False, lambda d: ("false", "not a bool"))
    with pytest.raises(TypeError, match="check_rule"):
        lab.run({"a": True})
    with pytest.raises(ValueError, match="deletions"):
        lab.patch_candidate("delete", {"a": True})
    with pytest.raises(ValueError, match="separate"):
        lab.export_pytest(tmp_path / "out", script_rel="ignored.py", assertions=[])
    assert (tmp_path / "data").read_text() == "1"


def test_executable_patches_and_current_repo_guard(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    script = "import sys\nprint(sum(abs(int(v)) for v in sys.argv[1:]))\n"
    (repo / "calc.py").write_text(script, encoding="utf8")
    before = sdk.snapshot_tree(repo)

    def change(ws, intervention):
        if intervention.get("net"):
            (ws / "calc.py").write_text(script.replace("abs(int(v))", "int(v)"), encoding="utf8")

    def read(ws):
        return int(subprocess.check_output([sys.executable, "-I", "-B", "calc.py", "12", "-3"], cwd=ws))

    lab = sdk.CustomCounterfactualLab(repo, change, read, lambda v: (v == 9, str(v)))
    assert lab.run({"net": True})["confirmed"]
    patch = lab.patch_candidate("net", {"net": True})
    candidates = [sdk.PatchCandidate("current", "baseline"), patch,
                  sdk.PatchCandidate("constant", "lazy_control", file_overrides={"calc.py": "print(9)\n"})]
    cases = [sdk.GateCase(gate, gate, [{"kind": "stdout_equals", "text": str(expected)}], script_args=args)
             for gate, args, expected in (("repro", ["12", "-3"], 9), ("regression", ["8", "5"], 13),
                                          ("anti_lazy", ["1", "-1"], 0), ("mutation", ["2", "-4"], -2))]
    with pytest.raises(ValueError, match="four gates"):
        lab.compete("calc.py", candidates, cases[:-1])
    matrix = lab.compete("calc.py", candidates, cases)
    assert matrix["winner"] == "net"
    assert [c["passed_all_four_gates"] for c in matrix["candidates"]] == [False, True, False]
    guard = lab.export_pytest(tmp_path / "guard", script_rel="calc.py", assertions=cases[0].assertions,
                              script_args=cases[0].script_args, run_self_check=False)
    assert guard["mode"] == "continuous_regression" and guard["intent"] == "guard_fix"
    receipt = guard.pop("receipt")
    assert sdk.verify_provenance_receipt(receipt, report_payload=guard, repro_test_files=[guard["test_file"]])["valid"]
    assert not guard["fixture_dir"]
    fixed = tmp_path / "fixed"
    sdk.clone_workspace(repo, fixed)
    change(fixed, {"net": True})
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    env.pop("PYTEST_ADDOPTS", None)
    for target, code in ((repo, 1), (fixed, 0), (repo, 1)):
        env["AGENTBISECT_TARGET_REPO"] = str(target)
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-m", "pytest", "-q", "--noconftest", "-p", "no:cacheprovider",
             "--rootdir", str(tmp_path), guard["test_file"]], cwd=tmp_path, env=env,
            timeout=90, capture_output=True, text=True)
        assert proc.returncode == code, proc.stdout + proc.stderr
        if code:
            assert "stdout differs from the expected value" in proc.stdout
    assert sdk.snapshot_tree(repo) == before
