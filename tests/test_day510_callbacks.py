import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from agentbisect.sdk import CustomCounterfactualLab, GateCase, PatchCandidate


async def change(ws, factors):
    await asyncio.sleep(0)
    if "number" in factors:
        (ws / "data.json").write_text(json.dumps(factors["number"]))


async def read(ws):
    await asyncio.sleep(0)
    return json.loads((ws / "data.json").read_bytes())


async def check(value):
    return all(json.loads(str(x)) == 100 for x in [value]), f"Invoice was {value}"


def test_async_bidirectional_and_independent_guard(tmp_path):
    repo = tmp_path / "source"
    repo.mkdir()
    entry = repo / "data.json"
    entry.write_text("115")
    lab = CustomCounterfactualLab(repo, change, read, check)
    proof = asyncio.run(lab.run_async({"other": 1, "number": 100}, repeats=2))
    assert proof["confirmed"] and proof["minimal_factors"] == ["number"]
    assert proof["trials_executed"] == 2 * len(proof["observations"])
    assert proof["trials_executed"] <= 64 + 6
    assert lab.run({"number": 100}, mode="break")["reason"] == "baseline_already_failed"
    entry.write_text("100")
    broken = lab.run({"other": 1, "number": 115}, mode="break", repeats=3)
    assert broken["confirmed"] and broken["minimal_factors"] == ["number"]
    assert entry.read_text() == "100"
    guard = lab.export_pytest(tmp_path / "guard")
    assert guard["callbacks_preserved"] and guard["self_check"]["passed"], guard
    assert "import agentbisect" not in Path(guard["test_file"]).read_text("utf8")
    entry.write_text("115")
    env = {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    env.pop("AGENTBISECT_TARGET_REPO", None)
    args = [sys.executable, "-I", "-B", "-m", "pytest", "-q", "--noconftest",
            "-p", "no:cacheprovider", guard["test_file"]]
    for target, code, why in [(None, 2, "AGENTBISECT_TARGET_REPO"), (repo, 1, "Invoice was 115")]:
        if target:
            env["AGENTBISECT_TARGET_REPO"] = str(target)
        proc = subprocess.run(args, cwd=tmp_path, env=env, text=True, capture_output=True, timeout=90)
        assert proc.returncode == code and why in proc.stdout, proc.stdout + proc.stderr


def test_flaky_repeats_and_nonportable_closure(tmp_path):
    repo = tmp_path / "src"
    repo.mkdir()
    counter = iter([100, 101] * 8)

    def unstable(_ws):
        return next(counter)

    lab = CustomCounterfactualLab(repo, change, unstable, check)
    proof = lab.run({"number": 100}, repeats=2)
    assert proof["reason"] == "unstable_repeats" and not proof["confirmed"] and not proof["minimal_factors"]
    with pytest.raises(ValueError, match="dependency"):
        lab.export_pytest(tmp_path / "guard")
    for params in ({"repeats": True}, {"mode": "unknown"}, {"repeats": 3, "max_trials": 2}):
        with pytest.raises(ValueError):
            lab.run({"number": 100}, **params)


def test_custom_rule_vetoes_script_only_pass(tmp_path):
    repo = tmp_path / "src"
    repo.mkdir()
    (repo / "data.json").write_text("115")
    (repo / "run.py").write_text("print('ready')\n")
    lab = CustomCounterfactualLab(repo, change, read, check)
    bad = PatchCandidate("misleading", "code_patch", file_overrides={"data.json": "114"})
    good = lab.patch_candidate("correct", {"number": 100})
    gates = [GateCase(g, g, [dict(kind="stdout_equals", text="ready")])
             for g in ("regression", "repro", "mutation", "anti_lazy")]
    result = lab.compete("run.py", [bad, good], gates, export_dir=tmp_path / "output")
    assert result["winner"] == "correct" and result["export"]["self_check"]["passed"], result
    assert result["candidates"][0]["rejection_reason"].startswith("custom_rule_failed")
