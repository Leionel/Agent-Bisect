"""Persist individual check outcomes, RuleRef metadata, and three-axis Verdict."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .runs import _write_json

RULE_STATUSES = frozenset({"active", "missing", "conflict", "superseded"})


@dataclass
class RuleRef:
    """Structured provenance for a single business rule or requirement."""

    rule_id: str
    text: str
    source: str
    version: str = ""
    scope: str = ""
    verifier: str = ""
    status: str = "active"

    def __post_init__(self) -> None:
        if self.status not in RULE_STATUSES:
            raise ValueError(f"Unsupported RuleRef status: {self.status!r}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify_rule(
    rule_ref: RuleRef | None,
    *,
    conflicting_sources: list[dict[str, Any]] | None = None,
) -> str:
    """Classify a candidate requirement into explicit, missing, or conflict."""
    if conflicting_sources:
        return "conflict"
    if rule_ref is None or rule_ref.status == "missing" or not str(rule_ref.text).strip():
        return "missing"
    if rule_ref.status == "conflict":
        return "conflict"
    return "explicit"


def build_verdict(
    *,
    checks: dict[str, str],
    findings: list[dict[str, Any]],
    counterfactuals: list[dict[str, Any]],
    rule_refs: list[dict[str, Any]] | None = None,
    has_reverse_check: bool = False,
) -> dict[str, Any]:
    """Build a three-axis verdict separating delivery, explanation, and release."""
    values = list(checks.values())
    reasons: list[str] = []

    if not values:
        delivery = "inconclusive"
        reasons.append("no checks recorded")
    elif any(v in ("fail", "error") for v in values):
        delivery = "fail"
        failed = [k for k, v in checks.items() if v in ("fail", "error")]
        reasons.append(f"failed checks: {', '.join(failed)}")
    elif any(v == "needs_rule_decision" for v in values):
        delivery = "needs_rule"
        pending = [k for k, v in checks.items() if v == "needs_rule_decision"]
        reasons.append(f"rule decision required: {', '.join(pending)}")
    elif any(v in ("abstained_missing_fact", "missing_tool_capability") for v in values):
        delivery = "inconclusive"
        missing = [k for k, v in checks.items() if v in ("abstained_missing_fact", "missing_tool_capability")]
        reasons.append(f"missing evidence or capability: {', '.join(missing)}")
    elif all(v == "pass" for v in values):
        delivery = "pass"
        reasons.append("all recorded checks passed")
    else:
        delivery = "inconclusive"
        reasons.append("unrecognized check states present")

    matched_cf = any(bool(cf.get("matches_clean_control")) for cf in counterfactuals)
    if matched_cf:
        explanation = "confirmed_minimal" if has_reverse_check else "verified_trigger"
        reasons.append(
            "counterfactual matched clean control with reverse check"
            if has_reverse_check
            else "counterfactual matched clean control (reverse check not yet recorded)"
        )
    elif delivery == "fail":
        explanation = "observed_unexplained"
        if findings:
            reasons.append(f"recorded {len(findings)} finding(s) without verified mitigation")
    elif delivery == "pass":
        explanation = "none"
    else:
        explanation = "pending_evidence"

    if delivery == "fail":
        release = "block"
    elif delivery in ("needs_rule", "inconclusive"):
        release = "hold"
    else:
        release = "allow"

    return {
        "delivery": delivery,
        "explanation": explanation,
        "release": release,
        "reasons": reasons,
        "rule_refs": list(rule_refs or []),
    }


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
