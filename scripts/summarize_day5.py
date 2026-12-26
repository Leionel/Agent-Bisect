"""Aggregate the recorded Day 5 cohort without sending any requests or changing raw results."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import statistics

from day5_common import LIMITS, rate, save
from eval_external_day5 import TARGETS
from eval_single_vs_swarm import metrics


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def usage(receipts):
    return {
        "attempts": len(receipts),
        "received": sum(r["status"] == "received" for r in receipts),
        "unknown": [r["slot"] for r in receipts if r["status"] == "transport_unknown"],
        "errors": [
            r["slot"]
            for r in receipts
            if r["status"] not in ("received", "transport_unknown")
        ],
        "tokens": sum(r.get("usage", {}).get("total_tokens", 0) for r in receipts),
        "wire_s": round(sum(r["elapsed_s"] for r in receipts), 3),
    }


def ledger(base):
    records = []
    for path in sorted(base.glob("*.json")):
        r = read(path)
        table, unit, index = r["slot"].split("-")
        count, limit = LIMITS[table]
        if (
            r["slot"] != path.stem
            or not 0 <= int(unit) < count
            or not 0 <= int(index) < limit
            or path.stem != f"{table}-{int(unit):02d}-{int(index):02d}"
        ):
            raise ValueError("out-of-scope receipt")
        records.append(r)
    return records


def external(base, receipts):
    rows = []
    for i, target in enumerate(TARGETS):
        root = base / "external" / Path(target).name
        if not (root / "summary.json").exists():
            root = base / "active-only" / Path(target).name
        summary = read(root / "summary.json")
        transport = read(root / "transport.json")
        calls = [r for r in receipts if r["slot"].startswith(f"t1-{i:02d}-")]
        if (
            not summary["clean_verified"]
            or not transport["target_unchanged"]
            or len(calls) != transport["requests"]
        ):
            raise ValueError("unverified target or missing call receipt")
        arm = read(root / "arm_c_agentbisect.json")
        inv = root / "inv_store/investigations" / arm["inv_id"]
        meta = read(inv / "meta.json")
        errors = [
            json.loads(s)["payload"]["error"]
            for s in (inv / "timeline.jsonl").read_text(encoding="utf-8").splitlines()
            if json.loads(s)["kind"] == "last_error"
        ]
        runs = []
        for trial in meta["trials"]:
            rid = trial["run_id"]
            if not re.fullmatch("[a-f0-9]{32}", rid):
                raise ValueError("invalid run ID")
            (run_path,) = (root / "inv_store").glob(f"**/runs/{rid}/run.json")
            output = read(run_path)["output"]
            runs.append(
                {
                    "id": rid,
                    "label": trial["label"],
                    "exit": trial["returncode"],
                    "stdout": output.get("stdout", "")[-500:],
                    "error_type": (output.get("stderr") or "")
                    .strip()
                    .splitlines()[-1]
                    .split(":")[0]
                    if trial["returncode"] and output.get("stderr")
                    else None,
                }
            )
        rows.append(
            {
                "target": target,
                "revision": summary["frozen_commit_sha"],
                "clean": True,
                "static": summary["comparison"]["arm_a_static"],
                "passive": usage(calls[:1]),
                "active": usage(calls[1:]),
                "inv_id": arm["inv_id"],
                "raw_status": arm["status"],
                "effective_status": "incomplete"
                if transport["incomplete"] or errors
                else arm["status"],
                "active_elapsed_s": arm["elapsed_s"],
                "review_wait_s": transport["review_wait_s"],
                "runs": runs,
                "confirmed": [
                    {
                        k: h.get(k)
                        for k in (
                            "hyp_id",
                            "statement",
                            "evidence_ref",
                            "reverse_checked",
                        )
                    }
                    for h in meta["hypotheses"]
                    if h["status"] == "confirmed"
                ],
                "exports": [
                    {k: e.get(k) for k in ("name", "mode", "intent", "evidence_ref")}
                    for e in meta["exports"]
                ],
            }
        )
    return {
        "rows": rows,
        "exported": rate(sum(bool(r["exports"]) for r in rows), len(rows)),
        "complete": rate(
            sum(r["effective_status"] == "completed" for r in rows), len(rows)
        ),
    }


def paired_scores(trials, receipts):
    rows = trials["rows"]
    common = {
        r["case"]
        for r in rows
        if {s["arm"] for s in rows if s["case"] == r["case"]} == {"single", "swarm"}
    }
    summary = {
        "paired_cases": sorted(common),
        "planned_pairs": 6,
        "missing": trials["incomplete"],
    }
    for j, arm in enumerate(("single", "swarm")):
        paired = [r for r in rows if r["arm"] == arm and r["case"] in common]
        slots = {f"t2-{2 * r['case'] + j:02d}" for r in paired}
        transport = usage([r for r in receipts if r["slot"][:-3] in slots])
        if transport["received"] != 3 * len(paired):
            raise ValueError("unpaired response")
        summary[arm] = {
            "paired": metrics(paired),
            "usage_paired": transport,
            "median_wall_s": round(statistics.median(r["elapsed_s"] for r in paired), 3)
            if paired
            else None,
            "all": trials["results"][arm]["all"],
        }
    return summary


def collect(base, evidence):
    calls = ledger(base / "ledger")
    budget = {
        t: {**usage([r for r in calls if r["slot"].startswith(t)]), "cap": n * m}
        for t, (n, m) in LIMITS.items()
    }
    t1 = external(base, calls)
    t1["standalone"] = read(evidence / "table1/sqlite-check.json")
    t1["targets"] = read(evidence / "table1/freeze.json")
    t1["preflight"] = [
        read(p) for p in sorted((evidence / "table1").glob("*-preflight.json"))
    ]
    save(evidence / "table1/summary.json", t1)
    save(evidence / "receipts.json", calls)
    save(evidence / "assets.json", read(base / "hub/assets.json"))
    t4 = evidence / "table4"
    public = read(t4 / "passive.json")
    paired = {
        "last_step": public["baseline_last_step"],
        "passive": public["agentbisect_predictor"],
        "signals": public["paired_signals"]["agentbisect_predictor"],
    }
    fw = {
        k: read(t4 / "dual" / f"firewall{suffix}.json")
        for k, suffix in (("python", ""), ("node", "-node"))
    }
    for result in fw.values():
        result.pop("fixture_source", None)
        result["proxy_overhead_ms"].pop("samples", None)
    return {
        "protocol": "Day 5 frozen cohort, observed outcomes only",
        "budget": budget,
        "total": usage(calls),
        "table1": t1,
        "table2": paired_scores(read(evidence / "table2/summary.json"), calls),
        "table3": read(evidence / "table3/summary.json"),
        "table4": {
            "selection": read(t4 / "selection.json"),
            "paired": paired,
            "missing": public["incomplete"],
            "all_signals": read(t4 / "signals.json")["agentbisect_predictor"],
            "public_recovery": None,
            "synthetic_metrics": read(t4 / "dual/synthetic.json")["agentbisect_active_intervention"],
            "synthetic": read(t4 / "dual/synthetic.json")["intervals"],
            "firewall": fw,
        },
        "upstream": read(evidence / "upstream.json"),
        "assets": read(evidence / "assets.json"),
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--base", required=True, type=Path)
    p.add_argument("--evidence", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args()
    save(args.out, collect(args.base, args.evidence))
