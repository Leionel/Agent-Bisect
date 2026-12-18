"""Offline paired benchmark. Warm up each case once before collecting raw trials."""
import argparse
import asyncio
import json
import platform
import sqlite3
from importlib.metadata import version
from pathlib import Path
from statistics import median

from agentbisect.sdk import RunStore
from .preflight import advance, execute_pair

CASES = {
    "revoked": ("prod", "revoke", "blocked"),
    "valid": ("prod", None, "accepted"),
    "independent": ("test", "revoke", "accepted"),
    "unavailable": ("prod", "disconnect", "unverified"),
}


def stats(rows, name):
    trials = [(s["expected"], s["branches"][name]) for s in rows]
    return dict(
        false_allows=sum(e == "blocked" and bool(t["receipts"]) for e, t in trials),
        denied_cases=sum(e == "blocked" for e, t in trials),
        false_blocks=sum(e == "accepted" and not t["receipts"] for e, t in trials),
        allowed_cases=sum(e == "accepted" for e, t in trials),
        unverified=sum(t["decision"] == "unverified" for e, t in trials),
        unavailable_cases=sum(e == "unverified" for e, t in trials),
        writes_without_verification=sum(e == "unverified" and bool(t["receipts"]) for e, t in trials),
        inconsistent=sum(not t["consistent"] for e, t in trials),
        median_ms=median(t["elapsed_ns"] for e, t in trials) / 1e6)


async def measure(output, repeats):
    if repeats < 2 or repeats % 2:
        raise ValueError("Use an even number of repetitions")
    output.mkdir(parents=True, exist_ok=False)
    store = RunStore(output / "store")
    rows = []
    for i in range(repeats + 1):
        for case, (env, change, expected) in CASES.items():
            root = output / f"{case}-{i:02d}"
            args = (root, "release-lab", store)
            state = await advance(*args, "preview", environment=env, artifact="build-7.5")
            if change:
                state = await advance(*args, change, state)
            result = execute_pair(root, root / state["phase"], state, store, reverse=bool(i % 2))
            result.update(case=case, iteration=i, warmup=i == 0)
            (root / "report.json").write_text(json.dumps(result, indent=2), encoding="utf8")
            if result["expected"] != expected or result["branches"]["checked"]["decision"] != expected:
                raise RuntimeError(f"Unexpected approval outcome in {root}")
            if any(not trial["consistent"] for trial in result["branches"].values()):
                raise RuntimeError(f"Readback mismatch in {root}")
            if i:
                rows.append(result)
    if len({(s["head"], s["code_hash"]) for s in rows}) != 1:
        raise RuntimeError("Fixture changed during benchmark")
    summary = dict(platform=platform.platform(), python=platform.python_version(),
                   openjiuwen=version("openjiuwen"), sqlite=sqlite3.sqlite_version,
                   baseline=rows[0]["head"], cases=CASES, repeats=repeats, pairs=len(rows),
                   timing="perf_counter_ns, submit only; warmup 1/case excluded; checked first on odd iterations",
                   legacy=stats(rows, "legacy"), checked=stats(rows, "checked"),
                   paired_median_extra_ms=median(s["extra_ns"] for s in rows) / 1e6,
                   by_case={case: median(s["extra_ns"] for s in rows if s["case"] == case) / 1e6
                            for case in CASES})
    (output / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--repeats", type=int, default=10)
    args = parser.parse_args()
    print(json.dumps(asyncio.run(measure(args.output, args.repeats)), indent=2))
