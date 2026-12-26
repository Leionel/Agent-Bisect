"""Run in the acceptance workspace containing a buggy/ project and a clean SDK."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

from agentbisect.sdk import CustomCounterfactualLab


def change(ws, factors):
    code = ws / "freight.py"
    if factors.get("round_up"):
        code.write_text(code.read_text("utf8").replace("grams //", "(grams + 999) //"), encoding="utf8")
    if factors.get("language"):
        (ws / "locale.txt").write_text("en", encoding="utf8")


def read(ws):
    return json.loads(subprocess.check_output([sys.executable, "-I", "-B", "freight.py"], cwd=ws))


def check(result):
    return result == [0, 5, 10, 15], f"Freight quotes: {result}"


if __name__ == "__main__":
    lab = CustomCounterfactualLab(Path("buggy"), change, read, check)
    report = lab.run({"round_up": True, "language": True})
    Path("result.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    fixed = shutil.copytree("buggy", "fixed")
    change(Path(fixed), {"round_up": True})
    lab.export_pytest("guard", script_rel="freight.py", name="freight", run_self_check=False,
                      assertions=[{"kind": "stdout_equals", "text": "[0, 5, 10, 15]"}])
