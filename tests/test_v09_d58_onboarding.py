"""Fast negative controls for the offline installed-wheel acceptance script."""
import json
from pathlib import Path
import runpy
import shutil
from types import SimpleNamespace

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify_external_dev_onboarding.py"
onboarding = SimpleNamespace(**runpy.run_path(str(SCRIPT)))


def test_clean_worker_has_no_inherited_keys_or_source_paths(tmp_path, monkeypatch):
    for key in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "PYTHONPATH", "AGENTBISECT_TARGET_REPO"):
        monkeypatch.setenv(key, "do-not-inherit")
    env = onboarding.isolated_env(tmp_path, "cache")
    assert "do-not-inherit" not in env.values()
    assert env["UV_OFFLINE"] == "1" and env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"
    assert Path(env["HOME"]).parent == tmp_path
    assert len(set(onboarding.CHECKS)) == 7


def test_external_callback_example_rejects_different_withdrawal(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("buggy").mkdir()
    shutil.copyfile(onboarding.EXAMPLES / "freight.py", "buggy/freight.py")
    before = onboarding.digest(Path("buggy"))
    runpy.run_path(str(onboarding.EXAMPLES / "check_freight.py"), run_name="__main__")
    result = json.loads(Path("result.json").read_bytes())
    assert onboarding.validate_result("A", result) == (True, True)
    assert onboarding.digest(Path("buggy")) == before
    assert onboarding.digest(Path("fixed")) != before
    assert 'AGENTBISECT_TARGET_REPO' in Path("guard/test_freight.py").read_text("utf8")
    result["withdrawn"]["deliverable_sha256"] = "mismatch"
    assert not onboarding.validate_result("A", result)[1]


def test_rail_evidence_cannot_reuse_run_ids_or_drop_a_model_step():
    def pair(prefix):
        return [{"tool": name, "run_id": prefix + name, "calls": 2} for name in ("collect", "bill")]

    row = {"buggy": {"fare": 12, "handoff": {"units": 3}, "runs": pair("bad")},
           "fixed": {"fare": 6, "handoff": {"units": 3, "age": 11}, "runs": pair("ok")}}
    assert onboarding.validate_result("C", row) == (True, True)
    row["fixed"]["runs"][0]["calls"] = 0
    assert not any(onboarding.validate_result("C", row))
    row["fixed"]["runs"] = pair("bad")
    assert not any(onboarding.validate_result("C", row))
