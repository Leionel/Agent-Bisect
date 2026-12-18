"""Persist individual check outcomes and project-scoped Watch histories."""
import hashlib
import json
from pathlib import Path

from .runs import _write_json


def evidence(*, fact=True, rule=True, capability=True, passed=True):
    if not capability:
        return "missing_tool_capability"
    if not fact:
        return "abstained_missing_fact"
    if not rule:
        return "needs_rule_decision"
    return "pass" if passed else "fail"


def update_watch(store, project, spec, checks, diag_id, revisions):
    identity = [project, spec["id"]]
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    path = store.root / "watches" / (key + ".json")
    path.parent.mkdir(exist_ok=True)
    history = json.loads(path.read_text("utf8"))["history"] if path.exists() else []
    previous = history[-1] if history else {}
    targets = spec.get("target_checks", [])
    outcomes = {k: checks.get(k, "missing_tool_capability") for k in targets}
    verdict = next((v for v in ("error", "fail", "missing_tool_capability",
                                "abstained_missing_fact", "needs_rule_decision") if v in outcomes.values()),
                   "pass" if targets else "needs_rule_decision")
    if (spec.get("trigger") == "on_revision_change" and previous.get("revisions") == revisions
            and previous.get("spec") == spec):
        return dict(watch_id=spec["id"], last_verdict=previous["verdict"], count=len(history),
                    alert=False, skipped=True)
    alert = (verdict != previous.get("verdict") and (bool(previous) or verdict != "pass")
             or verdict == "needs_rule_decision")
    history.append(dict(diag_id=diag_id, revisions=revisions, verdict=verdict, checks=outcomes, spec=spec))
    summary = dict(watch_id=spec["id"], last_verdict=verdict, count=len(history), alert=alert)
    _write_json(path, dict(**summary, project=project, history=history))
    return summary


def export_regression(folder: Path, report):
    """Pin discovered inputs and compare fresh outputs on the user's installed project."""
    mutation = report["trials"][0]["mutation"]
    fix = next((t["intervention"] for t in report["trials"] if t.get("matches_clean_control")), None)
    folder.mkdir(exist_ok=True)
    path = folder / ("test_" + report["diag_id"] + ".py")
    path.write_text(f'''"""Offline reproduction. Set AGENTBISECT_MANIFEST to relocate the trusted example."""
import asyncio
import os
from pathlib import Path
from agentbisect.runner import Manifest, GenericRunner
from agentbisect.runs import Interventions, RunStore

CHANGE = {mutation!r}
FIX = {fix!r}
FILES = {report["candidates"]["report_files"]!r}
MANIFEST = os.environ.get("AGENTBISECT_MANIFEST", {report["manifest"]!r})


def test_state_consistency(tmp_path):
    import csv

    def mutate(ws):
        file = ws / CHANGE["file"]
        rows = list(csv.reader(file.read_text("utf-8-sig").splitlines()))
        col = rows[0].index(CHANGE["column"])
        assert rows[CHANGE["row"]][col] == CHANGE["old"]
        rows[CHANGE["row"]][col] = CHANGE["new"]
        with file.open("w", encoding="utf8", newline="") as stream:
            csv.writer(stream).writerows(rows)

    async def run():
        runner = GenericRunner(Manifest.load(MANIFEST), RunStore(tmp_path))
        base = await runner.execute()
        clean = await runner.execute(mutator=mutate)
        iv = None
        if FIX and not os.getenv("AGENTBISECT_UNPATCHED") and not FIX.get("remove_state"):
            iv = Interventions(tool_arg_overrides={{FIX["tool"]: {{FIX["arg"]: FIX["to"]}}}})
        def prepare(ws):
            mutate(ws)
            if FIX and FIX.get("remove_state") and not os.getenv("AGENTBISECT_UNPATCHED"):
                target = (ws / FIX["remove_state"]).resolve()
                assert target.is_relative_to(ws.resolve())
                target.unlink()
        carried = await runner.execute(source_workspace=Path(base["workspace"]), mutator=prepare, interventions=iv)
        def read(result):
            assert result["meta"]["status"] == "completed" and not result["meta"]["error_count"]
            return [(Path(result["workspace"]) / name).read_bytes() for name in FILES]
        assert FILES and read(base) != read(clean)
        assert read(carried) == read(clean)

    asyncio.run(run())
''', encoding="utf8")
    return path.name
