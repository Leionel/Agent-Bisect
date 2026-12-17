"""Compare the original 27 synthetic PPTX samples against their recorded oracle."""
import argparse
import json
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

from agentbisect.parts import compare, inspect, sha


def audit(archive):
    markers = {"X": "Q-AB5DCC07", "Y": "Q-B683B097", "Z": "Q-AB2B27C1"}
    data, checks = {}, {}
    with ZipFile(archive) as z:
        if len(z.infolist()) > 128 or sum(i.file_size for i in z.infolist()) > 8_000_000:
            raise ValueError("Unexpected corpus size")
        oracle = json.loads(z.read("results.json"))
        for k, expected in sorted(oracle.items()):
            group = k[0]
            data[k] = z.read(f"{group}/{k}.pptx")
            report = inspect(data[k], markers[group])
            hits = len(report["hits"])
            chart = report["charts"][0]["values"]
            checks[k] = dict(sha256=sha(data[k]), hits=hits, chart=chart,
                             matches=hits == expected[0] and chart == expected[3],
                             uninspected=report["uninspected"])
    comparisons = {}
    for pair in ("XY", "XZ"):
        rows = {k[2:]: compare(data[k], data[pair[1] + k[1:]]) for k in checks if k[0] == pair[0]}
        comparisons[pair] = dict(counts=dict(Counter(r["status"] for r in rows.values())), rows=rows)
    valid = (len(data) == 27 and all(v["matches"] for v in checks.values())
             and comparisons["XY"]["counts"].get("changed") == 3
             and all("ppt/charts/chart1.xml" in r["changed"] for r in comparisons["XZ"]["rows"].values()))
    return dict(passed=valid, cases=checks, comparisons=comparisons)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = audit(args.archive)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    print({p: row["counts"] for p, row in result["comparisons"].items()})
    if not result["passed"]:
        raise SystemExit(1)
