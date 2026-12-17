"""Reconstruct file dependencies from independently checked office records."""
import csv
import io
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .agent import validate_plan
from .checkpoint import Mismatch, Store, file_hash, require_same
from .office import STAGES
from .parts import sha

INPUT = "registration.csv"
DELIVERY = "recipient/delivery.pptx"


class Dependencies:
    """Indices are operation instances. An edge needs both a path and its digest."""
    def __init__(self, records, inputs):
        self.records = records
        self.edges = []
        self.writer = {}
        self.parents = [set() for _ in records]
        current = dict(inputs)
        for i, op in enumerate(records):
            for path, checksum in op["reads"].items():
                if current.get(path) != checksum:
                    raise Mismatch(f"lineage/{i}/{path}")
                if path in self.writer:
                    src = self.writer[path]
                    self.edges.append(dict(producer=src, consumer=i, file=path, sha256=checksum))
                    self.parents[i].add(src)
            for path, checksum in op["writes"].items():
                self.writer[path] = i
                current[path] = checksum

    def affected(self, indices):
        affected = set(indices)
        for i, parents in enumerate(self.parents):
            if affected & parents:
                affected.add(i)
        return sorted(affected)

    def upstream(self, path):
        if path not in self.writer:
            raise Mismatch("lineage/missing_delivery")
        ids = {self.writer[path]}
        for i in reversed(range(len(self.records))):
            if i in ids:
                ids.update(self.parents[i])
        return sorted(ids)

    def locate(self, *, variable, embedded, observed, verified):
        """Find the handoff only when the implicated embedded bytes have a producer."""
        steps = []

        def keep(ids, reason):
            selected = sorted(ids)
            steps.append(dict(rule=reason, count=len(selected), indices=selected,
                              skills=[self.records[i]["skill"] for i in selected]))
            return selected

        current = keep(self.upstream(DELIVERY), "upstream_of_recipient")
        result = dict(steps=steps, edges=self.edges, candidates=[], handoff=None)
        if not observed or not verified:
            result["status"] = "no_signal" if not observed else "inconclusive"
            return result
        current = keep(set(current) & set(variable), "changed_with_protected_input")
        # A unary, byte-identical forwarding edge adds no data to the file.
        # Keep this operation in the graph for separate routing investigations.
        transforms = []
        for i in current:
            op = self.records[i]
            if not (len(op["reads"]) == len(op["writes"]) == 1
                    and list(op["reads"].values()) == list(op["writes"].values())):
                transforms.append(i)
        current = keep(transforms, "changes_file_contents")
        matches = [e for e in self.edges if e["producer"] in current and e["consumer"] in current
                   and e["sha256"] == embedded
                   and self.records[e["consumer"]].get("embedded_sha256") == embedded]
        if len(matches) != 1 or not embedded:
            result["status"] = "inconclusive"
            return result
        match, = matches
        keep({match["producer"], match["consumer"]}, "same_payload_in_delivered_chart")
        result.update(status="candidate_pair", handoff=match, candidates=steps[-1]["skills"])
        return result


@dataclass
class Trace:
    root: Path
    store: Store
    keys: tuple
    records: list
    graph: Dependencies
    marker: str
    roster: bytes
    origin: str
    session: str
    user: str
    skill_reads: list
    input_visible: bool | None

    @property
    def files(self):
        return self.store.archive / self.keys[-1] / "files"

    def index(self, tool):
        return next(i for i, op in enumerate(self.records) if op["tool"] == tool)

    def arguments(self):
        return {op["tool"]: op["args"].copy() for op in self.records}

    @classmethod
    def load(cls, root):
        root = root.resolve()
        report = json.loads((root / "report.json").read_text(encoding="utf-8"))
        if report["origin"] not in ("live_model", "offline_fixture") or len(report["turns"]) != 2:
            raise ValueError("Expected a completed two-turn office run")
        store = Store(root / "store")
        keys = tuple(t["checkpoint"] for t in report["turns"])
        history, skill_reads = [], []
        for turn, (key, step) in enumerate(zip(keys, report["turns"]), 1):
            meta = store.verify(key)
            require_same([report["session"], turn, step["commit"], step["event"]],
                         [meta["session_id"], step["turn"], meta["commit"], meta["event"]], "identity")
            root_cp = store.archive / key
            with closing(sqlite3.connect(root_cp / "state.sqlite")) as db:
                db.execute("PRAGMA query_only=ON")
                rows = db.execute("SELECT turn,record FROM operations ORDER BY id").fetchall()
            operations = [json.loads(row) for _, row in rows]
            require_same([n for n, _ in rows], [op["turn"] for op in operations], "ledger/turn")
            require_same(history + step["operations"], operations, "ledger/operations")
            events = [e for e in meta["events"] if e["event"] == "tool_finished"]
            require_same(len(operations), len(events), "ledger/events")
            for op, event in zip(operations, events, strict=True):
                require_same(op, {k: event.get(k) for k in op}, "ledger/event")
                skill, reads, primary = STAGES[op["tool"]]
                require_same(skill, op["skill"], "ledger/skill")
                require_same(sorted(reads), sorted(op["reads"]), "ledger/reads")
                writes = [primary]
                if op["tool"] == "statistics" and op["args"].get("audit") == "separate":
                    writes.append("review.xlsx")
                require_same(sorted(writes), sorted(op["writes"]), "ledger/writes")
                for path, value in (op["reads"] | op["writes"]).items():
                    require_same(value, meta["parts"].get("files/" + path), "ledger/" + path)
            validate_plan({"actions": [{"tool": r["tool"], "args": r["args"]}
                                       for r in step["operations"]]}, turn)
            history = operations
            skill_reads = [e["skill_read"] for e in events]
        files = root_cp / "files"
        roster = (files / INPUT).read_bytes()
        rows = list(csv.DictReader(io.StringIO(roster.decode("utf-8-sig"))))
        prefixes = {r["报名代号"].rsplit("-", 3)[0] for r in rows}
        if prefixes != {report["marker"]} or len(rows) != 8:
            raise Mismatch("source/roster")
        graph = Dependencies(history, {INPUT: sha(roster)})
        expected = history[graph.writer[DELIVERY]]["writes"][DELIVERY]
        require_same(expected, file_hash(files / DELIVERY), "source/delivery")
        require_same(expected, report["delivery"]["partner_sha256"], "source/report")
        first_files = store.archive / keys[0] / "files"
        require_same(sha(roster), file_hash(first_files / INPUT), "source/input")
        visible = None
        calls = root / "calls.json"
        if calls.is_file():
            call = json.loads(calls.read_text(encoding="utf-8"))[step["plan_call"] - 1]
            visible = any(m["role"] == "user" and step["user"] in m["content"] for m in call["messages"])
        return cls(root, store, keys, history, graph, report["marker"], roster, report["origin"],
                   report["session"], step["user"], skill_reads, visible)
