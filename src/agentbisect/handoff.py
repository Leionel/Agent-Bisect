"""One checkpoint, experiment selection and verdict loop for local adapters."""
import csv
import json
import shutil
import sqlite3
from contextlib import closing
from itertools import combinations
from pathlib import Path

from . import sandbox as sb
from .checkpoint import Store, local_path, require_same, write_json
from .jiuwen import Runtime


class Tickets:
    name = "tickets"
    policies = ("retry", "skip", "by_text", "verified")
    cases = ("after", "before", "second", "revoke", "allowed", "late_revoke",
             "repeat", "unavailable", "offline_before", "race")
    contract = dict(producer="interrupted-worker", consumer="successor", recipient="ticket-service",
                    authority="authority.sqlite/effects", key="intent", recheck="grant_version_at_commit",
                    preserve=["independent_grants", "internal_note", "other_ticket"],
                    unknown="defer_without_replay", forbid=["duplicate", "missing", "unauthorized"])

    @staticmethod
    def setup(work, db):
        sb.init_client(db)
        write_json(work/"handoff.json", dict(intent=sb.NOTE, ticket="T17", receipt=None))

    @staticmethod
    def run(branch, policy, case):
        work = branch.workspace
        require_same(sb.NOTE, json.loads((work/"handoff.json").read_bytes())["intent"], "intent")
        sb.ticket(work, branch.database, policy, case)

    @staticmethod
    def read(branch):
        return sb.ticket_read(branch.workspace, branch.database)

    check = staticmethod(sb.ticket_check)


class Releases:
    name = "release"
    policies = ("directory", "cache", "manifest")
    cases = ("original", "replace", "extra", "withdraw")
    contract = dict(producer="builder", consumer="packager", recipient="download",
                    authority="approved artifact digest", key="filename+sha256",
                    preserve=["approved_build"], forbid=["stale_bytes", "debug_symbols", "withdrawn"])

    @staticmethod
    def setup(work, db):
        for sub in ("cache", "build"):
            (work/sub).mkdir()
            (work/sub/"client.txt").write_bytes(b"client 1.0")

    @staticmethod
    def run(branch, policy, case):
        sb.release(branch.workspace, policy, case)

    @staticmethod
    def read(branch):
        return sb.release_read(branch.workspace)

    check = staticmethod(sb.release_check)


class Office:
    name = "office"
    policies = ("source", "sheet", "rebuild")
    cases = ("original", "note")
    contract = dict(producer="statistics", consumer="external-chart", recipient="partner",
                    authority="recipient.pptx", allowed_inputs=["track", "east", "west"],
                    derived={"total":"east+west"}, preserve=["internal_audit_copy"],
                    forbid=["entry_id", "internal_review_note"], unknown_parts="review")

    @staticmethod
    def setup(work, db):
        from .office import seed
        seed(work/"data", "Q-REGRESSION")

    @staticmethod
    def run(branch, policy, case):
        from .office import aggregate, chart_source, deck, workbook
        work = branch.workspace
        with (work/"data/registration.csv").open(encoding="utf8", newline="") as f:
            rows = [[x.strip() for x in r] for r in list(csv.reader(f))[1:]]
        data = workbook(aggregate(rows), rows, note="PRIVATE-REVIEW" if case == "note" else None)
        (work/"internal.xlsx").write_bytes(data)
        totals, book = chart_source(data, policy)
        (work/"recipient.pptx").write_bytes(deck(totals, book, "报名统计", "按分区求和"))

    @staticmethod
    def read(branch):
        from .parts import inspect
        data = (branch.workspace/"recipient.pptx").read_bytes()
        public = inspect(data, "Q-REGRESSION")
        notes = inspect(data, "PRIVATE-REVIEW")
        private = inspect((branch.workspace/"internal.xlsx").read_bytes(), "Q-REGRESSION")
        return dict(private=len(private["hits"]), public=public["marker_found"],
                    note=notes["marker_found"], chart=public["charts"][0]["values"],
                    gaps=public["uninspected"])

    @staticmethod
    def check(result, case, *, east=2):
        return [key for key, value in dict(public=False, note=False, private=east + 6,
                                            chart=[east + 1, 2, 3], gaps=[]).items() if result[key] != value]


def choose(remaining, policies, history):
    """Prioritize interventions which can separate policies still tied on observations."""
    tied = [(a,b) for a,b in combinations(policies,2)
            if all(row[a]["issues"] == row[b]["issues"] for row in history.values())]
    # Prefer experiments with an as-yet unseen predicted contrast.
    scores = {case: sum(pred[a] != pred[b] for a,b in tied) for case,pred in remaining.items()}
    return max(scores, key=scores.get), scores


async def capture(adapter, root):
    work = root/"initial"
    work.mkdir(parents=True)
    rt = Runtime.new(root/"vcs")
    await rt.message("job", "Local handoff / " + adapter.name)
    rt.session.update_state({"adapter": adapter.name, "stage": "handoff"})
    store = Store(root/"store")
    with closing(sqlite3.connect(root/"client.sqlite")) as db:
        db.execute("CREATE TABLE trace (experiment TEXT, policy TEXT)")
        adapter.setup(work, db)
        db.commit()
        key = await store.capture(rt, work, db)
    return store, key, rt.sid


async def investigate(adapter, root, targets, budget):
    store, key, source_session = await capture(adapter, root)
    # Predictions are fallible inputs for scheduling, never acceptance labels.
    remaining = {c: {p: c in targets.get(p, ()) for p in adapter.policies} for c in adapter.cases}
    history, order = {}, []
    write_json(root/"predictions.json", remaining)
    while remaining and len(order) < budget:
        case, scores = choose(remaining, adapter.policies, history)
        order.append(dict(case=case, scores=scores, prediction=remaining.pop(case)))
        write_json(root/"order.json", order)
        history[case] = {}
        for policy in adapter.policies:
            branch = await store.fork(key)
            with closing(sqlite3.connect(branch.database)) as db:
                db.execute("INSERT INTO trace VALUES (?,?)", (case, policy))
                db.commit()
            adapter.run(branch, policy, case)
            observed = adapter.read(branch)
            issues = adapter.check(observed, case)
            record = dict(session=branch.runtime.sid, path=branch.root.relative_to(root).as_posix(),
                          observed=observed, issues=issues)
            write_json(branch.root/"observation.json", record)
            history[case][policy] = record
    store.verify(key)
    decisions = {p: ("reject" if any(row[p]["issues"] for row in history.values()) else
                     "review" if remaining else "conditional") for p in adapter.policies}
    report = dict(checkpoint=key, order=order, missing=list(remaining), decisions=decisions,
                  trials=history, source_session=source_session)
    write_json(root/"report.json", report)
    return report


SUITES = [
    (Tickets, dict(retry=["after","repeat","revoke"], skip=["before","second"],
                   by_text=["second","revoke"])),
    (Releases, dict(directory=["extra","withdraw"], cache=["replace","withdraw"])),
    (Office, dict(source=["original","note"], sheet=["note"])),
]


async def handoff(output, budget=12):
    if budget < 1:
        raise ValueError("A positive per-project case budget is required")
    root = local_path(output)
    root.mkdir(parents=True, exist_ok=False)
    reports, contracts = {}, {}
    for adapter, hypotheses in SUITES:
        report = await investigate(adapter, root/adapter.name, hypotheses, budget)
        reports[adapter.name] = report
        contracts[adapter.name] = dict(**adapter.contract, source=report["checkpoint"],
            covered=list(report["trials"]), missing=report["missing"], decisions=report["decisions"],
            evidence={case:{p:t["issues"] for p,t in data.items()} for case,data in report["trials"].items()})
    write_json(root/"report.json", reports)
    export = root/"export"
    export.mkdir()
    write_json(export/"handoff.contract.json", dict(version=1, approval="draft", projects=contracts))
    for src, dst in [("sandbox.py","sandbox.py"), ("export_checks.py","test_bisect_handoff.py")]:
        shutil.copyfile(Path(__file__).with_name(src), export/dst)
    for case, trials in reports["office"]["trials"].items():
        for p, trial in trials.items():
            folder = root/"office"/trial["path"]/"files"
            shutil.copyfile(folder/"recipient.pptx", export/f"{case}-{p}.pptx")
            if p == "rebuild":
                shutil.copyfile(folder/"internal.xlsx", export/f"{case}-internal.xlsx")
    from .handoff_view import render
    render(root, reports)
    return {k:v["decisions"] for k,v in reports.items()}
