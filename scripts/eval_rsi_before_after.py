"""Table 3. Offline behavioral checks of a deterministic Skill interpreter, no model training."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile

from day5_common import digest, freeze, rate, save
from agentbisect.evolution_gate import EvolutionVerificationGate, PendingSkillChange
from agentbisect.swarm_bridge import (
    build_rsi_cases_from_investigation,
    export_rsi_dataset_file,
)

# The interpreter receives the public input only. Neither expected outputs nor ids enter the subprocess.
AGENT = """import hashlib, json, sys
from pathlib import Path
text = Path('SKILL.md').read_text(encoding='utf-8')
print('SKILL_LOADED_SHA=' + hashlib.sha256(text.encode()).hexdigest()[:16])
mode = text.splitlines()[-1].split('=')[1]
data = json.loads(sys.argv[1])
if mode == 'stop':
    print('result=skipped')
else:
    use = data['cache'] is not None and (mode == 'reuse' or
        (mode == 'validate' and data['age'] < data['ttl'] and data['version'] == data['current']))
    print('result=' + str(data['cache'] if use else data['source']) + ';reads=' + str(int(not use)))
"""
POLICIES = {
    k: "# Quote lookup\ncache_policy=" + k
    for k in ("reuse", "validate", "refresh", "stop")
}


def suite(prefix, rows):
    cases = []
    for i, (age, ttl, version, current, cached, source) in enumerate(rows):
        stale = dict(
            age=age,
            ttl=ttl,
            version=version,
            current=current,
            cache=cached,
            source=source,
        )
        fresh = dict(stale, age=ttl - 1, version=current)
        cases.extend(
            build_rsi_cases_from_investigation(
                {
                    "inv_id": f"{prefix}-{i}",
                    "project": "quote",
                    "question": json.dumps(stale),
                    "hypotheses": [{"prediction": f"result={source};reads=1"}],
                },
                case_id_prefix=f"{prefix}-{i}",
                normal_control_input=json.dumps(fresh),
                normal_control_rubric=f"result={cached};reads=0",
            )["cases"]
        )
    return {"cases": cases}


def gate_cases(dataset):
    cases = []
    for row in dataset["cases"]:
        ref = row["reference"]
        expected = next(
            x[x.index("result=") :] for x in ref["rubric"] if "result=" in x
        )
        cases.append(
            {
                "name": row["case_id"],
                "script_args": [row["input"]],
                "gate": "normal_control"
                if ref["case_role"] == "normal_behavior_control"
                else "repro",
                "assertions": [
                    {"kind": "returncode", "equals": 0},
                    {"kind": "stdout_contains", "text": expected},
                ],
            }
        )
    return cases


def metrics(result):
    if not result.get("baseline_results") or not result.get("candidate_results"):
        raise RuntimeError("expected both behavioral arms")
    rows = list(
        zip(result["baseline_results"], result["candidate_results"], strict=True)
    )
    if not all(
        a["name"] == b["name"]
        and a["skill_loaded_confirmed"]
        and b["skill_loaded_confirmed"]
        and a["returncode"] == b["returncode"] == 0
        for a, b in rows
    ):
        raise RuntimeError("invalid pair or missing Skill load evidence")
    controls = [
        (a, b) for a, b in rows if a["gate"] == "normal_control" and a["passed"]
    ]
    return {
        "decision": result["decision"],
        "allowed": result["allow_write"],
        "baseline": rate(sum(a["passed"] for a, b in rows), len(rows)),
        "candidate": rate(sum(b["passed"] for a, b in rows), len(rows)),
        "normal_regression": rate(
            sum(not b["passed"] for a, b in controls), len(controls)
        ),
        "skill_marker_pairs": len(rows),
    }


def evaluate(out):
    dev = suite(
        "dev", [(5, 5, 1, 1, 83, 89), (9, 4, 2, 2, 58, 62), (1, 5, 1, 2, 20, 17)]
    )
    hold = suite(
        "hold",
        [
            (2, 2, 4, 4, 300, 312),
            (91, 90, 3, 5, 0, 1),
            (0, 7, 5, 7, 4, 0),
            (61, 60, 8, 8, 801, 754),
        ],
    )
    if {r["input"] for r in dev["cases"]} & {r["input"] for r in hold["cases"]}:
        raise ValueError("overlap")
    freeze(
        out / "design.json",
        {
            "policies": POLICIES,
            "interpreter": digest(AGENT),
            "dev": digest(dev),
            "holdout": digest(hold),
            "selection": "only accepted candidate",
            "lazy": ["stop", "refresh"],
            "scope": "synthetic deterministic policy, no model training",
        },
    )
    export_rsi_dataset_file(dev, out / "cases.json")
    freeze(out / "holdout.json", hold)

    def read(name):
        return gate_cases(json.loads((out / name).read_text(encoding="utf-8")))

    result = {"development": {}}
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        (repo / "agent.py").write_text(AGENT, encoding="utf-8")
        (repo / "SKILL.md").write_text(
            POLICIES["reuse"], encoding="utf-8", newline="\n"
        )

        def run(policy, cases, name):
            raw = EvolutionVerificationGate(
                repo, "agent.py", cases
            ).verify_with_baseline(
                PendingSkillChange("SKILL.md", POLICIES[policy], mode="replace"),
                require_skill_loaded_marker=True,
            )
            save(out / f"{name}.json", raw)
            return metrics(raw)

        for policy in ("validate", "refresh", "stop"):
            result["development"][policy] = run(policy, read("cases.json"), policy)
        accepted = [p for p, m in result["development"].items() if m["allowed"]]
        result["lazy_rejected"] = rate(
            sum(
                result["development"][p]["decision"] == "reject"
                for p in ("stop", "refresh")
            ),
            2,
        )
        if len(accepted) != 1:
            raise RuntimeError("holdout withheld without a unique accepted policy")
        result["selected"] = accepted[0]
        result["holdout"] = run(accepted[0], read("holdout.json"), "holdout_result")
        if (repo / "SKILL.md").read_text(encoding="utf-8") != POLICIES["reuse"]:
            raise RuntimeError("source mutated")
    save(out / "summary.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    print(evaluate(parser.parse_args().out))
