"""Run with Python alone. Add --pytest to also execute the standalone guard."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def recheck(root: Path, *, pytest=False):
    root = root.resolve()
    for line in (root / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", 1)
        path = (root / name).resolve()
        if not path.is_relative_to(root) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Integrity check failed for {name}")
    report = json.loads((root / "incident.json").read_bytes())
    results = {}
    with tempfile.TemporaryDirectory() as folder:
        for key in ("baseline", "origin", "guard", "combined", "refuse", "withdrawn"):
            target = root / "policies" / key
            command = [sys.executable, "-I", "-S", "-B", "-c",
                       "import sys;sys.path.insert(0,sys.argv[1]);from business import run_pipeline;"
                       "import json;print(json.dumps([run_pipeline(c) for c in sys.argv[2:]]))",
                       str(target), *report["cases"]]
            proc = subprocess.run(command, cwd=folder, capture_output=True, text=True, timeout=30, check=True)
            states = json.loads(proc.stdout)
            rows = [[s["order_id"], s["revision"], s["total"], s["delivered_total"], s["delivery"], s["approved"]]
                    for s in states]
            if json.dumps(rows) != json.dumps(report["receipts"]["baseline" if key == "withdrawn" else key]):
                raise ValueError(f"Independent readback changed for {key}")
            passing = [json.dumps(row) == json.dumps(expected) for row, expected in
                       zip(rows, report["expectations"], strict=True)]
            results[key] = sum(passing)
            if pytest:
                env = {**os.environ, "AGENTBISECT_TARGET_REPO": str(target), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
                for k in ("PYTEST_ADDOPTS", "PYTHONPATH"):
                    env.pop(k, None)
                result = subprocess.run(
                    [sys.executable, "-I", "-B", "-m", "pytest", "-q", "--noconftest", "-p", "no:cacheprovider",
                     "--rootdir", folder, str(root / "guard/test_swarm_receipt.py")],
                    cwd=folder, capture_output=True, text=True, env=env, timeout=150)
                if (result.returncode != (0 if all(passing) else 1)
                        or (not all(passing) and "stdout differs from the expected value" not in result.stdout)):
                    raise RuntimeError((result.stdout + result.stderr)[-1000:])
    if results != {"baseline": 2, "origin": 4, "guard": 2, "combined": 4, "refuse": 0, "withdrawn": 2}:
        raise ValueError("Regression results disagree with the recorded matrix")
    return results


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pytest", action="store_true")
    print(json.dumps(recheck(Path(__file__).resolve().parent, **vars(p.parse_args()))))
