"""Offline paired evaluation on pinned public traces. Never run their contents."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from time import perf_counter

from agentbisect import upstream
from agentbisect.sanitize import sanitize_payload
from agentbisect.whowhen_adapter import (
    normalize_whowhen_record, predict_last_step_baseline, predict_signal_attribution, wilson_ci_95,
)

MANIFEST = Path(__file__).resolve().parents[1] / "docs/evidence/day5c/selection.json"


def evaluate(root):
    frozen = json.loads(MANIFEST.read_bytes())
    method = Path(upstream.__file__).read_text(encoding="utf8")
    if hashlib.sha256(method.encode()).hexdigest() != frozen["predictor_sha256"]:
        raise ValueError("The upstream predictor changed since the freeze")
    files = frozen["paths"]
    if len(set(files)) != 40 or set(files) & set(frozen["previous"]):
        raise ValueError("Invalid or overlapping split")
    rows = []
    skipped = {}
    start = perf_counter()
    for path in files:
        body = (root / path).read_bytes()
        if hashlib.sha256(body).hexdigest() != frozen["sha256"][path]:
            raise ValueError(f"Dataset hash mismatch: {path}")
        r = normalize_whowhen_record(json.loads(body), step_index_base=0)
        if any(r["case_id"].startswith(p) for p in frozen["excluded_preview_question_prefixes"]):
            skipped[path] = "preview"
            continue
        truth, actor = r["ground_truth_step"], r["ground_truth_agent"]
        if not truth or not actor:
            skipped[path] = "missing label"
            continue
        # All three receive the identical allowlist. The label is used only below for scoring.
        steps = [{"step_index": s["step_index"], "content": s["content"],
                  "actor": re.sub(r"\s+\((?:thought|->[^)]*)\)$", "", s["actor"])} for s in r["steps"]]
        blind = {"question": r["question"], "steps": steps}
        row = {"file": path, "steps": len(steps), "target": truth}
        for name, fn in (("last", predict_last_step_baseline), ("signal", predict_signal_attribution),
                         ("upstream", upstream.predict_upstream_attribution)):
            pred = fn(blind)
            top = pred["predicted_step"]
            ranked = [c["step"] for c in pred.get("candidates", [])]
            if name == "signal":
                ranked = [s["step_index"] for s in sorted(pred["step_scores"],
                          key=lambda s: -s["attribution_score"]) if s["attribution_score"] > 0][:3]
            if not ranked and top is not None:
                ranked = [top]
            row[name] = {"ranked": ranked, "hit": top == truth, "top3": truth in ranked,
                         "agent": (pred["predicted_agent"] or "").strip().lower() == actor.strip().lower(),
                         "within1": top is not None and abs(top - truth) <= 1, "covered": top is not None}
        rows.append(row)
    totals = {}
    for group in ("all", "Hand-Crafted", "Algorithm-Generated"):
        sub = [r for r in rows if group == "all" or r["file"].split("/")[1] == group]
        totals[group] = {"n": len(sub)}
        for name in ("last", "signal", "upstream"):
            result = {k: sum(row[name][k] for row in sub) for k in ("hit", "agent", "top3", "within1", "covered")}
            result["step_ci95"] = wilson_ci_95(result["hit"], len(sub))
            totals[group][name] = result
        totals[group]["paired_vs_signal"] = {
            "wins": sum(r["upstream"]["hit"] and not r["signal"]["hit"] for r in sub),
            "losses": sum(r["signal"]["hit"] and not r["upstream"]["hit"] for r in sub),
        }
    report = {"revision": frozen["revision"], "attempted": len(files), "skipped": skipped,
              "elapsed_s": round(perf_counter() - start, 3), "model_calls": 0, "totals": totals, "rows": rows}
    clean, receipt = sanitize_payload(report)
    if receipt["total_redactions"] or clean != report:
        raise ValueError("Unexpected sensitive data")
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    data = evaluate(args.root)
    args.out.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(data["totals"], data["skipped"])
