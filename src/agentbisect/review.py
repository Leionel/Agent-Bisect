"""Local, self-contained policy review. Never interpolate file content into markup."""
import json
from pathlib import Path


def render(root, report):
    plan = report["plan"]
    data = dict(first=plan["grid"]["first"], order=plan["order"], cap=plan["case"]["cap"],
                budget=plan["case"]["budget"], explored=plan["grid"]["explored"],
                seed=plan["seed"], base=plan["case"]["base"], tasks=plan["tasks"],
                candidates=plan["candidates"], outcomes=report["outcomes"],
                calibration=report["calibration"], baseline=report["baseline"],
                excel=plan["excel"], elapsed=report["elapsed_ms"])
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    template = Path(__file__).with_name("review.html").read_text(encoding="utf8")
    (root / "report.html").write_text(template.replace("__DATA__", payload), encoding="utf8")
