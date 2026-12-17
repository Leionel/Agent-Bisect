"""Run two committed office policies, one at a time, from a verified checkpoint."""
import csv
import io
import json
import random
import re
import secrets
import sqlite3
from contextlib import closing
from time import perf_counter_ns

from .checkpoint import local_path, require_same, write_json
from .excel import engine
from .judge import judge, search, verdict
from .lineage import DELIVERY, Trace
from .office import Office, aggregate, deck, workbook
from .parts import compare, inspect, sha
from .policy import formulas, read_candidates, unique
from .replay import elapsed


def load_case(path):
    cfg = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    if not isinstance(cfg, dict) or set(cfg) != {"source", "checkpoint", "base", "cap", "budget"}:
        raise ValueError("Require one source, checkpoint, base, approved cap and per-patch budget")
    if (not isinstance(cfg["source"], str) or not cfg["source"]
            or type(cfg["cap"]) is not int or not 1 <= cfg["cap"] <= 8
            or type(cfg["budget"]) is not int or not 1 <= cfg["budget"] <= 5
            or not re.fullmatch("[a-f0-9]{40}", str(cfg["base"]))
            or not re.fullmatch("[a-f0-9]{64}", str(cfg["checkpoint"]))):
        raise ValueError("Invalid pinned case or missing approved rule")
    return cfg


def placements(original, marker):
    """Single-cell interventions on occupied rows and the first unused column."""
    sheets = inspect(original, marker)["books"][0]["sheets"]
    cells = next(s["cells"] for s in sheets if s["name"] == "Sheet1")
    coords = sorted(c for c in cells if re.fullmatch("[A-Z][2-9]", c) and cells[c]["value"])
    if not coords or max(c[0] for c in coords) != "D":
        raise ValueError("Unsupported summary template for intervention")
    free = chr(ord(max(c[0] for c in coords)) + 1)
    rows = sorted(set(c[1:] for c in coords))
    # Prefer a label over an editable number, and a number over a formula.
    notes = sorted(coords, key=lambda c: (bool(cells[c]["formula"]), cells[c]["value"].isdigit(), c))
    return dict(note=notes, column=[free + i for i in rows])


def design(candidates, cap):
    kinds = ["original", "note", "limit", "review", "column"]
    policies = [c["policy"] for c in candidates]
    reuse = any(p["partner"] != "rebuild" for p in policies)
    if not reuse:
        kinds[1:3] = ["limit", "note"]
    tasks = []
    for name in kinds:
        predicted = {}
        for c in candidates:
            p = c["policy"]
            if name == "review":
                expected = "retain_audit" if p["review"] == "source" else "lose_audit"
            elif p["partner"] == "source":
                expected = "expose_audit"
            elif name in ("note", "column") and p["partner"] == "sheet":
                expected = "retain_" + name
            elif name == "limit" and p["formula"] == "sum":
                expected = "overcount"
            else:
                expected = "pass"
            predicted[c["id"]] = expected
        tasks.append(dict(name=name, cap=cap if name == "limit" else None,
                          recipient="review" if name == "review" else "partner",
                          predictions=predicted))
    return tasks


def calibrate(folder, totals, rows, marker, cap, grid, excel):
    folder.mkdir()
    results = []
    # The last three cases use a different limit and a previously unused faulty writer.
    for stage, bound, variants in (
        ("calibration", cap, ("sum", "fixed", "east", "approved_min", "approved_if")),
        ("transfer", cap+1, ("west", "approved_min", "approved_if")),
    ):
        probes = grid if bound == cap else search(bound, list(totals[0][1:]))
        for kind in variants:
            name = f"{stage}-{kind}.pptx"
            rules = formulas(totals, kind, bound)
            blob = deck(totals, workbook(totals, formulas=rules, label="有效参评队数"),
                        "有效参评队数", f"每区最多计 {bound} 队", series=[v for _, v in rules],
                        label_name="有效参评队数")
            path = folder / name
            path.write_bytes(blob)
            read = judge(path.read_bytes(), rows, marker, dict(recipient="partner", cap=bound),
                         probes, excel=excel)
            target = "pass" if kind in ("approved_min", "approved_if") else "reject"
            results.append(dict(stage=stage, limit=bound, writer=kind, target=target,
                                file="controls/" + name, **read))
    bad = [r for r in results if r["target"] == "reject"]
    good = [r for r in results if r["target"] == "pass"]
    return dict(passed=all(r["target"] == r["status"] and not r["gaps"] for r in results),
                wrong_accepted=sum(r["status"] == "pass" for r in bad), bad=len(bad),
                right_rejected=sum(r["status"] == "reject" for r in good), good=len(good),
                excel_reads=excel.reads if excel else 0, controls=results)


def inputs(trace, tasks, rows, totals, seed, output):
    original = (trace.files / "statistics.xlsx").read_bytes()
    result = {}
    for task in tasks:
        name, cap = task["name"], task["cap"]
        private = None
        if name in ("note", "column"):
            # Independent of the original registration marker.
            private = "INTERNAL-" + sha(f"{seed}/{name}".encode())[:14].upper()
            cell = task["cell"]
            data = workbook(totals, rows, **(dict(note=private, note_cell=cell) if name == "note"
                                             else dict(auxiliary=(cell, private))))
            hit, = inspect(data, private)["hits"]
            require_same("Sheet1!" + cell, hit["cell"], "probe/position")
            src = inspect(original, trace.marker)["books"][0]["sheets"]
            new = inspect(data, trace.marker)["books"][0]["sheets"]
            if name == "column":
                new[0]["cells"].pop(cell)
            require_same(src, new, "probe/unrelated_changes")
        elif cap is not None:
            data = workbook(totals, rows, formulas=formulas(totals, "approved_min", cap),
                            label="有效参评队数")
        else:
            data = original
        copy = trace.arguments()["write_copy"]
        if cap is not None:
            copy = dict(title="各赛道有效参评队数", subtitle=f"按分区核定，每区最多计 {cap} 队")
        if name == "review":
            copy = dict(title="内部报名复核", subtitle="请在图表数据的 Audit 页逐队核对报名记录")
        task.update(input_sha256=sha(data), input_file=f"inputs/{name}.xlsx",
                    changed=compare(original, data)["changed"], extra_sha256=sha(private.encode()) if private else None)
        (output / task["input_file"]).write_bytes(data)
        result[name] = (data, copy, private)
    return result


async def trial(trace, root, candidate, task, material, rows, grid, excel):
    name = task["name"]
    started = perf_counter_ns()
    branch = await trace.store.fork(trace.keys[0], branch_root=root / "forks")
    work = branch.workspace
    data, copy, private = material
    require_same(task["input_sha256"], sha(data), "handoff/input")
    (work / "handoff.xlsx").write_bytes(data)
    branch.runtime.session.update_state(dict(scope="compete", case=name, revision=candidate["commit"]))
    with closing(sqlite3.connect(branch.database)) as db:
        ops = Office(work, db)
        ops.execute(2, "write_copy", copy)
        ops.execute(2, "chart", dict(recipient=task["recipient"], cap=task["cap"]),
                    substitute=True, review_policy=candidate["policy"])
        ops.execute(2, "package", {})
        records = [json.loads(r[0]) for r in db.execute("SELECT record FROM operations ORDER BY id")]
        require_same(trace.records[:3] + ops.records, records, "competition/ledger")
    for op in records:
        for path, checksum in (op["reads"] | op["writes"]).items():
            require_same(checksum, sha((work / path).read_bytes()), "competition/" + path)
    blob = (work / DELIVERY).read_bytes()
    require_same(sha((work / "draft.pptx").read_bytes()), sha(blob), "recipient")
    read = judge(blob, rows, trace.marker, task, grid, extra=private, excel=excel)
    short = root / (name + ".pptx")
    short.write_bytes(blob)
    result = dict(fork=branch.runtime.sid, checkpoint=trace.keys[0],
                  files=work.relative_to(root).as_posix(), file=f"{root.name}/{short.name}",
                  input_sha256=sha(data), executed=ops.records, elapsed_ms=elapsed(started), **read)
    write_json(branch.root / "trial.json", result)
    return result


async def compete(path, roots, output, *, seed=None, excel=False):
    start = perf_counter_ns()
    cfg = load_case(path)
    candidates = read_candidates(roots, cfg["base"])
    src = (path.parent / cfg["source"]).resolve()
    if any(output.resolve().is_relative_to(p.resolve()) for p in [src, *roots]):
        raise ValueError("Review must be outside candidate and source directories")
    trace = Trace.load(src)
    require_same(cfg["checkpoint"], trace.keys[0], "case/checkpoint")
    if trace.arguments()["statistics"]["audit"] != "attached":
        raise ValueError("The office comparison requires an attached internal audit")
    rows = [[r[k].strip() for k in ("赛道", "分区", "报名代号")]
            for r in csv.DictReader(io.StringIO(trace.roster.decode("utf-8-sig")))]
    totals = aggregate(rows)
    root = local_path(output)
    root.mkdir(exist_ok=False, parents=True)
    (root / "inputs").mkdir()
    seed = secrets.randbits(32) if seed is None else seed
    order = list(candidates)
    random.Random(seed).shuffle(order)
    grid = search(cfg["cap"], list(totals[0][1:]))
    tasks = design(candidates, cfg["cap"])
    locations = placements((trace.files / "statistics.xlsx").read_bytes(), trace.marker)
    for task in tasks:
        if task["name"] in locations:
            task["cell"] = locations[task["name"]][0]
    material = inputs(trace, tasks, rows, totals, seed, root)
    plan = dict(case=cfg, experiment="frozen_office_policy", model_calls=0, seed=seed,
                order=[c["id"] for c in order], candidates=candidates, tasks=tasks, grid=grid,
                locations=locations,
                source_session=trace.session, roster_sha256=sha(trace.roster), excel=excel)
    write_json(root / "predictions.json", plan)
    frozen = sha((root / "predictions.json").read_bytes())
    # Withdraw the policy and verify the original symptom before judging repairs.
    original = (trace.files / DELIVERY).read_bytes()
    baseline = dict(id="base", commit=cfg["base"],
                    policy=dict(partner="source", formula="inherit", review="source"))
    (root / "base").mkdir()
    control = await trial(trace, root / "base", baseline, tasks[0], material["original"], rows, grid, None)
    control["comparison"] = compare(original, (root / control["file"]).read_bytes())
    if (trace.arguments()["chart"]["route"] != "source" or control["comparison"]["changed"]
            or control["comparison"]["uninspected"] or "private_content" not in control["failures"]):
        raise ValueError("Could not reproduce the pinned disclosure")
    with engine(excel) as calc:
        calibration = calibrate(root / "controls", totals, rows, trace.marker, cfg["cap"], grid, calc)
    write_json(root / "calibration.json", calibration)
    required = [t["name"] for t in tasks]
    outcomes = {}
    for candidate in order:
        key = candidate["id"]
        target = root / key
        target.mkdir()
        write_json(target / "policy.json", candidate)
        cases = {}
        with engine(excel) as calc:
            for task in tasks[:cfg["budget"]]:
                name = task["name"]
                cases[name] = await trial(trace, target, candidate, task, material[name], rows, grid, calc)
            outcomes[key] = dict(verdict=verdict(cases, required, calibration["passed"]),
                                 missing=sorted(set(required)-set(cases)), cases=cases,
                                 excel_reads=calc.reads if calc else 0, excel_version=calc.version if calc else None)
        write_json(target / "result.json", outcomes[key])
    require_same(candidates, read_candidates(roots, cfg["base"]), "competition/revisions")
    for checkpoint in trace.keys:
        trace.store.verify(checkpoint)
    require_same(frozen, sha((root / "predictions.json").read_bytes()), "competition/plan")
    report = dict(plan=plan, predictions_sha256=frozen, baseline=control, calibration=calibration,
                  outcomes=outcomes, elapsed_ms=elapsed(start))
    write_json(root / "report.json", report)
    from .review import render
    render(root, report)
    return report
