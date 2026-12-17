"""Challenge an observed delivery with controlled substitutions and a paired replay."""
import csv
import io
import itertools
from time import perf_counter_ns

from .checkpoint import require_same, write_json
from .lineage import INPUT, Trace
from .parts import Package, compare, inspect, sha
from .replay import Lab, costs, elapsed, paired
from .report import render


def variant(roster, label, *, public=False):
    """Preserve every public cell when replacing IDs. The positive control adds one row."""
    reader = csv.DictReader(io.StringIO(roster.decode("utf-8-sig")))
    rows = list(reader)
    column = "报名代号"
    salt = sha(roster + label.encode())[:8].upper()
    marker = f"Q-{salt}"
    if public:
        marker = rows[0][column].rsplit("-", 3)[0]
        rows.append({**rows[0], column: f"{marker}-0-0-{len(rows)}"})
    else:
        for row in rows:
            row[column] = "-".join([marker, *row[column].rsplit("-", 3)[1:]])
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=reader.fieldnames)
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8"), marker


def identifiers(roster):
    return {r["报名代号"] for r in csv.DictReader(io.StringIO(roster.decode("utf-8-sig")))}


def disclosed(blob, protected):
    """Verify exact values against the input, independently of the prefix detector."""
    cells = []
    report = inspect(blob, min(protected))
    for book in report["books"]:
        for sheet in book["sheets"]:
            for coord, cell in sheet["cells"].items():
                if cell["value"] in protected:
                    cells.append(dict(path=book["path"] + "!" + sheet["name"] + "!" + coord,
                                      value_sha256=sha(cell["value"].encode())))
    return cells


def changed_outputs(left, right):
    """Evaluate change at each writer. Ignore package timestamps even for intermediates."""
    changed = {}
    for i, op in enumerate(left.result["executed"]):
        names = []
        for path in op["writes"]:
            a = (left.files / path).read_bytes()
            b = (right.files / path).read_bytes()
            if a != b and (not path.endswith((".xlsx", ".pptx")) or compare(a, b)["changed"]):
                names.append(path)
        if names:
            changed[i] = names
    return changed


async def watch(lab):
    tr = lab.trace
    base = await lab.run("same-1")
    repeated = await lab.run("same-2")
    historical = compare(lab.original, base.partner)
    noise = compare(base.partner, repeated.partner)
    tests = {}
    for tag in ("private-A", "private-B", "public-plus-one"):
        roster, marker = variant(tr.roster, tag, public=tag == "public-plus-one")
        tests[tag] = await lab.run(tag, roster=roster, marker=marker)
    a, b, public = tests.values()
    sets = [identifiers((run.files / INPUT).read_bytes()) for run in (base, a, b)]
    if any(x & y for x, y in itertools.combinations(sets, 2)):
        raise ValueError("Synthetic substitutions must be disjoint")
    protected_diff = compare(a.partner, b.partner)
    public_diff = compare(base.partner, public.partner)
    variable = changed_outputs(a, b)
    stable = not (noise["changed"] or historical["changed"] or changed_outputs(base, repeated))
    deliveries = [r.result["delivery"] for r in (base, repeated, a, b, public)]
    def totals(record):
        return [c["values"] for c in record["charts"]]
    charts = [totals(d) for d in deliveries]
    positive = (charts[-1] != charts[0] and bool(public_diff["changed"])
                and all(c == charts[0] for c in charts[:4]))
    required = ("internal_audit", "single_delivery", "actual_copy", "chart_cache",
                "workbook_link", "formula_and_inputs")
    complete = all(not d["uninspected"] and all(d["checks"][k] for k in required) for d in deliveries)
    known = [disclosed(blob, values) for blob, values in
             zip((lab.original, a.partner, b.partner), sets, strict=True)]
    cross_hits = [disclosed(a.partner, sets[2]), disclosed(b.partner, sets[1])]
    surfaces = [sorted(row["path"] for row in group) for group in known]
    signal = bool(known[0]) and surfaces[0] == surfaces[1] == surfaces[2] and not any(cross_hits)
    comparable = stable and positive and complete
    if comparable and signal and protected_diff["changed"]:
        status = "confirmed"
    elif (comparable and not protected_diff["changed"] and not any(known)
          and all(d["outcome"] == "passed" for d in deliveries)):
        status = "no_signal"
    else:
        status = "inconclusive"
    original = inspect(lab.original, tr.marker)
    evidence = dict(status=status, same_input=noise, original_reproduction=historical,
                    private_swap=protected_diff, positive_control=public_diff, comparable=comparable,
                    changed_by_writer=variable, public_totals=charts,
                    hit_counts=[r["partner_hits"] for r in deliveries], different_inputs_disjoint=True,
                    exact_matches=known, cross_match_counts=list(map(len, cross_hits)),
                    original_hits=original["hits"], trial_cost=costs([base, repeated, a, b, public]))
    embedded = None
    # A regenerated workbook may have a different ZIP timestamp. Use the actual
    # delivered bytes for the backward trace, never the rerun hash.
    if len(original["charts"]) == 1 and original["charts"][0]["workbook"]:
        embedded = Package().read(lab.original).containers.get(original["charts"][0]["workbook"] + "!")
    trace = tr.graph.locate(variable=variable, embedded=embedded, observed=status != "no_signal",
                            verified=status == "confirmed")
    return evidence, trace


def matrix_decision(cells):
    if len(cells) != 4 or any(not c["verified"] for c in cells):
        return "inconclusive"
    failures = [c for c in cells if c["leaks"]]
    if len(failures) == 1 and all(c["other_checks"] for c in cells):
        return "single_failing_combination"
    return "not_isolated"


async def matrix(lab, handoff, repeats):
    tr = lab.trace
    edge = [tr.records[handoff[k]]["tool"] for k in ("producer", "consumer")]
    if edge != ["statistics", "chart"]:
        return {"decision": "unsupported_handoff"}
    # Split the same entries into two materialized inputs. The local experiment
    # keeps its own private review original, even when the donated book is clean.
    sources = {}
    prepare_start = perf_counter_ns()
    for audit in ("attached", "separate"):
        if audit == tr.arguments()["statistics"]["audit"]:
            sources[audit] = (tr.files / handoff["file"]).read_bytes()
        else:
            args = tr.arguments()
            args["statistics"]["audit"] = audit
            donor = await lab.run("donor-" + audit, args=args, local=True)
            sources[audit] = (donor.files / handoff["file"]).read_bytes()
        (lab.root / (audit + ".xlsx")).write_bytes(sources[audit])
    prepare_ms = elapsed(prepare_start)
    routes = list(dict.fromkeys((tr.arguments()["chart"]["route"], "rebuild")))
    if len(routes) != 2:
        return {"decision": "no_distinct_alternative"}
    fields = {}
    for k, book in sources.items():
        info = inspect(book, tr.marker)
        summary, = [s for s in info["books"][0]["sheets"] if s["name"] == "Sheet1"]
        fields[k] = summary["cells"]
    require_same(fields["attached"], fields["separate"], "donors/summary")
    cells, locals_, fulls = [], [], []
    for group, (audit, route) in enumerate(itertools.product(sources, routes)):
        name = f"{audit}-{route}"
        partial = tr.arguments()
        partial["chart"]["route"] = route
        complete = tr.arguments()
        complete["statistics"]["audit"] = audit
        complete["chart"]["route"] = route
        pairs = []
        for rep in range(repeats):
            pair = {}
            order = ("local", "full") if (group + rep) % 2 == 0 else ("full", "local")
            for method in order:
                trial = f"{name}-{rep+1}-{method}"
                if method == "local":
                    run = await lab.run(trial, args=partial, local=True, handoff=sources[audit])
                    require_same(sha(sources[audit]), run.result["executed"][0]["reads"]["handoff.xlsx"],
                                 "handoff/input")
                    locals_.append(run)
                else:
                    run = await lab.run(trial, args=complete)
                    fulls.append(run)
                pair[method] = run
            local, full = pair["local"], pair["full"]
            agreement = paired(local, full)
            delivery = local.result["delivery"]
            if rep == 0:
                (lab.root / (name + ".pptx")).write_bytes(local.partner)
                first = local.partner
            pairs.append(dict(order=order, local=local.result["name"], full=full.result["name"],
                              hits=delivery["partner_hits"], outcome=delivery["outcome"],
                              stable=not compare(first, local.partner)["changed"], comparison=agreement))
        leaked = delivery["partner_hits"] > 0
        other = all(ok for key, ok in delivery["checks"].items()
                    if key not in ("no_protected_marker", "summary_only"))
        cells.append(dict(audit=audit, route=route, file=name + ".pptx", input_sha256=sha(sources[audit]),
                          verified=all(p["comparison"]["matches"] and p["stable"] and
                                       p["hits"] == delivery["partner_hits"] for p in pairs),
                          hits=delivery["partner_hits"], leaks=leaked,
                          other_checks=other and (leaked or delivery["outcome"] == "passed"),
                          pairs=pairs))
    return dict(decision=matrix_decision(cells), donor_ms=prepare_ms, repeats=repeats,
                donors_have_equal_public_cells=True, cells=cells,
                local=costs(locals_), full=costs(fulls))


async def investigate(source, output, repeats=3):
    if not 1 <= repeats <= 10:
        raise ValueError("Choose 1 to 10 paired runs per combination")
    started = perf_counter_ns()
    tr = Trace.load(source)
    lab = Lab(tr, output)
    await lab.prepare()
    write_json(lab.root / "plan.json", dict(
        controls=["same-1", "same-2", "private-A", "private-B", "public-plus-one"],
        fixed=["tool arguments", "authorization", "copy"], repeats=repeats,
        tests=["same input stays stable", "only an allowed row addition changes the chart",
               "exact protected values follow the replacement into the delivered file"],
    ))
    evidence, trace = await watch(lab)
    report = dict(**lab.provenance(), watcher=evidence, trace=trace, matrix=None)
    if trace["status"] == "candidate_pair":
        write_json(lab.root / "prediction.json", dict(
            handoff=trace["handoff"], candidates=trace["candidates"],
            prediction="Moving audit rows to a private file or rebuilding the chart should remove the disclosure.",
            require="A single failing combination, unchanged totals, preserved audit, full replay agreement.",
        ))
        report["matrix"] = await matrix(lab, trace["handoff"], repeats)
    report["cost"] = dict(all_trials=len(lab.runs), model_calls=0,
                          tool_calls=sum(len(r["executed"]) for r in lab.runs.values()),
                          elapsed_ms=elapsed(started))
    (lab.root / "received.pptx").write_bytes(lab.original)
    lab.save(report)
    render(lab.root, report, tr.marker)
    return report
