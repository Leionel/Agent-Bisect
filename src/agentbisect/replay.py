"""Isolated tool-plan runs. No model requests, network operations or writes to the source."""
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from .agent import validate_plan
from .checkpoint import Store, local_path, require_same, write_json
from .jiuwen import Runtime
from .lineage import DELIVERY, INPUT, Trace
from .office import Office
from .parts import compare, sha
from .task import evaluate


def elapsed(start):
    return round((perf_counter_ns() - start) / 1_000_000, 3)


def apply_edit(trace, change):
    tool_key, sep, value = change.partition("=")
    tool, _, key = tool_key.partition(".")
    args = trace.arguments()
    if not sep or tool not in args or key not in args[tool]:
        raise ValueError("Use chart.route, statistics.audit, write_copy.title or write_copy.subtitle")
    if args[tool][key] == value:
        raise ValueError("Value is unchanged")
    args[tool][key] = value
    for turn in (1, 2):
        validate_plan(dict(actions=[dict(tool=r["tool"], args=args[r["tool"]])
                                    for r in trace.records if r["turn"] == turn]), turn)
    return tool, args


@dataclass
class Run:
    files: Path
    result: dict

    @property
    def partner(self):
        return (self.files / DELIVERY).read_bytes()

    @property
    def internal(self):
        return (self.files / self.result["review_file"]).read_bytes()


def paired(local, full):
    files = compare(local.partner, full.partner)
    audit = compare(local.internal, full.internal)
    a, b = local.result["delivery"], full.result["delivery"]
    fields = ("checks", "outcome", "partner_hits", "internal_hits", "charts", "hits", "marker_parts")
    equal = all(a[k] == b[k] for k in fields)
    covered = not (files["uninspected"] or audit["uninspected"])
    return dict(matches=covered and equal and not files["changed"] and not audit["changed"],
                checks_equal=equal, partner=files, internal=audit)


def costs(runs):
    data = [r.result for r in runs]
    return dict(runs=len(data), tool_calls=sum(len(row["executed"]) for row in data),
                model_calls=0, **{
                    k: dict(total=round(sum(r[k] for r in data), 3),
                            median=round(median(r[k] for r in data), 3))
                    for k in ("setup_ms", "tools_ms", "verify_ms", "elapsed_ms")
                })


class Lab:
    """One immutable input and two entry points: before all tools or after turn one."""
    def __init__(self, trace: Trace, output: Path):
        self.trace = trace
        self.root = local_path(output)
        source = local_path(trace.root)
        if self.root.is_relative_to(source):
            raise ValueError("Output must be outside the original run")
        self.root.mkdir(exist_ok=False, parents=True)
        self.start = Store(self.root / "initial-store")
        self.runs = {}
        self.original = (trace.files / DELIVERY).read_bytes()

    async def prepare(self):
        start = perf_counter_ns()
        for key in self.trace.keys:
            await self.trace.store.fork(key, branch_root=self.root / "cold")
        # There was no before-turn-one checkpoint in v0.2.0. Build a new,
        # explicitly marked tool-only starting point from the verified CSV.
        work = self.root / "initial"
        work.mkdir()
        (work / INPUT).write_bytes(self.trace.roster)
        rt = Runtime.new(self.root / "initial-vcs")
        rt.session.update_state({"scope": "tool_replay", "source_session": self.trace.session})
        with closing(sqlite3.connect(self.root / "initial.sqlite")) as db:
            Office(work, db)
            self.initial = await self.start.capture(rt, work, db)
        self.setup_ms = elapsed(start)

    def provenance(self):
        tr = self.trace
        return dict(origin="frozen_tool_replay", source_origin=tr.origin, source_session=tr.session,
                    source_checkpoints=tr.keys, input_sha256=sha(tr.roster),
                    recipient_sha256=sha(self.original), original_tool_records=tr.records,
                    skill_read_at_execution=tr.skill_reads, authorization_visible_at_plan=tr.input_visible,
                    initial_rebuilt_from_csv=self.initial, cold_checks_and_preparation_ms=self.setup_ms)

    async def run(self, name, *, args=None, local=False, roster=None, marker=None, handoff=None):
        """Recompute changed operations, reusing verified material only for unaffected inputs."""
        tr = self.trace
        args = args or tr.arguments()
        dirty = {i for i, r in enumerate(tr.records) if args[r["tool"]] != r["args"]}
        if roster is not None:
            dirty.update(i for i, op in enumerate(tr.records) if INPUT in op["reads"])
        if handoff is not None:
            dirty.add(tr.index("chart"))
        affected = tr.graph.affected(dirty)
        selected = affected if local else list(range(len(tr.records)))
        if not selected:
            raise ValueError("Empty intervention")
        from_first = local and all(tr.records[i]["turn"] == 2 for i in selected)
        store, key = (tr.store, tr.keys[0]) if from_first else (self.start, self.initial)
        started = perf_counter_ns()
        branch = await store.fork(key, branch_root=self.root / "forks")
        work = branch.workspace
        if roster is not None:
            (work / INPUT).write_bytes(roster)
        if handoff is not None:
            (work / "handoff.xlsx").write_bytes(handoff)
        if from_first:
            await branch.runtime.engine.clear_context(context_id="job", session_id=branch.runtime.sid)
        branch.runtime.session.update_state({"scope": "frozen_tools", "trial": name})
        reused, executed, durations = [], [], []
        with closing(sqlite3.connect(branch.database)) as db:
            office = Office(work, db)
            db.execute("CREATE TABLE replay_cache (idx INTEGER PRIMARY KEY, record TEXT NOT NULL)")
            for i, op in enumerate(tr.records):
                if i in selected:
                    continue
                # The plan is fixed. A changed upstream node always invalidates
                # its descendants. Every cached file must match its recorded bytes.
                for path, checksum in (op["reads"] | op["writes"]).items():
                    target = work / path
                    if path in op["writes"] and not target.exists():
                        target.write_bytes((tr.files / path).read_bytes())
                    require_same(checksum, sha(target.read_bytes()), "reuse/" + path)
                reused.append(op["tool"])
                db.execute("INSERT INTO replay_cache VALUES (?,?)", (i, json.dumps(op)))
            db.commit()
            setup_ms = elapsed(started)
            for i in selected:
                op = tr.records[i]
                t = perf_counter_ns()
                rec = office.execute(op["turn"], op["tool"], args[op["tool"]],
                                     substitute=op["tool"] == "chart" and handoff is not None)
                durations.append(elapsed(t))
                executed.append(rec)
        check_start = perf_counter_ns()
        mode = args["statistics"]["audit"]
        delivery = evaluate(work, marker or tr.marker, mode)
        result = dict(name=name, mode="local" if local else "full", checkpoint=key,
                      fork=branch.runtime.sid, files=work.relative_to(self.root).as_posix(),
                      executed=executed, reused=reused, durations_ms=durations, model_calls=0,
                      review_file="statistics.xlsx" if mode == "attached" else "review.xlsx",
                      delivery=delivery, setup_ms=setup_ms, tools_ms=round(sum(durations), 3),
                      verify_ms=elapsed(check_start), elapsed_ms=elapsed(started))
        write_json(branch.root / "trial.json", result)
        self.runs[name] = result
        return Run(work, result)

    def save(self, report):
        # No branch is ever promoted to the original run.
        for key in self.trace.keys:
            self.trace.store.verify(key)
        write_json(self.root / "trials.json", self.runs)
        write_json(self.root / "report.json", report)


async def rerun(source, output, change, *, expected_checkpoint=None):
    tr = Trace.load(source)
    tool, args = apply_edit(tr, change)
    checkpoint = tr.keys[0] if tr.records[tr.index(tool)]["turn"] == 2 else None
    if expected_checkpoint is not None:
        require_same(expected_checkpoint, checkpoint, "requested_checkpoint")
    lab = Lab(tr, output)
    await lab.prepare()
    same = await lab.run("unchanged")
    baseline = compare(lab.original, same.partner)
    # Compare the edited local result with an independently regenerated delivery.
    local = await lab.run("edited-local", args=args, local=True)
    full = await lab.run("edited-full", args=args)
    check = paired(local, full)
    trusted = not baseline["changed"] and not baseline["uninspected"] and check["matches"]
    chosen = local if trusted else full
    result = dict(**lab.provenance(), change=change, baseline=baseline, comparison=check,
                  selected="local" if trusted else "full_fallback",
                  before=evaluate(tr.files, tr.marker, tr.arguments()["statistics"]["audit"]),
                  unchanged=same.result["delivery"], after=chosen.result["delivery"],
                  diff=compare(lab.original, chosen.partner), executed=chosen.result["executed"],
                  reused=chosen.result["reused"], costs=dict(local=costs([local]), full=costs([full])))
    (lab.root / "before.pptx").write_bytes(lab.original)
    (lab.root / "after.pptx").write_bytes(chosen.partner)
    lab.save(result)
    return result
