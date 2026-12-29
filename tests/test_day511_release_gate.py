"""A passing focused test cannot certify an unrelated tool deletion."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from eval_day511_live_after import verify_export_artifact  # noqa: E402


@pytest.mark.parametrize("keep_tool", [False, True], ids=["removed-tool", "preserved-tool"])
def test_release_requires_full_gate(tmp_path, keep_tool):
    repo = tmp_path / "fixture"
    repo.mkdir()
    helper = "def tool(fn): return fn\n@tool\ndef read_label(): return 'label'\n"
    original = helper + "def total(n): return n + 15\n"
    (repo / "billing.py").write_text(original, encoding="utf-8")
    guard = tmp_path / "test_total.py"
    guard.write_text(
        "import os, runpy\nfrom pathlib import Path\n"
        "EXPORT_INTENT = 'guard_fix'\n"
        "def test_amount():\n"
        "    path = Path(os.environ['AGENTBISECT_TARGET_REPO']) / 'billing.py'\n"
        "    assert runpy.run_path(str(path))['total'](73) == 73\n",
        encoding="utf-8",
    )
    candidate = (helper if keep_tool else "") + "def total(n): return n\n"
    result = verify_export_artifact(guard, repo, patched_overrides={"billing.py": candidate})
    assert result["standalone_unpatched"]["returncode"] == 1
    assert result["standalone_patched_isolated"]["returncode"] == 0
    assert result["ci_gate_unpatched"]["returncode"] == 1
    gate = result["ci_gate_patched_isolated"]
    assert gate["passed"] is keep_tool
    assert gate["checks"]["contract_diff"] == ("pass" if keep_tool else "fail")
    assert gate["returncode"] == (0 if keep_tool else 1)
    assert gate["repro_exit"] == 0
    assert (repo / "billing.py").read_text(encoding="utf-8") == original
    assert not (repo / ".git").exists()
