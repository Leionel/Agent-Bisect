import asyncio
import csv
import io
import json

import pytest

from agentbisect.checkpoint import Mismatch, local_path, tree
from agentbisect.investigate import identifiers, investigate, matrix_decision, variant
from agentbisect.lineage import DELIVERY, Dependencies, Trace
from agentbisect.office import seed
from agentbisect.parts import inspect, sha
from agentbisect.replay import apply_edit, rerun
from agentbisect.task import live

from test_office import MARKER, RecordedDecisions


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


@pytest.fixture(scope="module")
def incident(tmp_path_factory):
    run = tmp_path_factory.mktemp("seed") / "original"
    asyncio.run(live(run, MARKER, RecordedDecisions("source"), {"model": "fixture"}))
    return run


def test_private_column_swap_and_allowed_control(tmp_path):
    seed(tmp_path / "w", MARKER)
    data = (tmp_path / "w/registration.csv").read_bytes()
    a, x = variant(data, "first")
    b, y = variant(data, "second")
    extra, same = variant(data, "extra", public=True)

    def public(raw):
        rows = list(csv.reader(io.StringIO(raw.decode("utf8"))))
        return [r[:2] for r in rows]

    assert len({MARKER, x, y}) == 3 and same == MARKER
    assert not (identifiers(data) & identifiers(a) or identifiers(a) & identifiers(b))
    assert public(data) == public(a) == public(b) == public(extra)[:-1]
    assert len(identifiers(extra)) == 9


def test_inventory_of_deeply_nested_session(tmp_path):
    leaf = local_path(tmp_path) / ("s" * 120) / ("c" * 120 + ".json")
    leaf.parent.mkdir()
    try:
        leaf.write_bytes(b"{}")
        assert tree(tmp_path) == tree(local_path(tmp_path))
    finally:
        leaf.unlink(missing_ok=True)
        leaf.parent.rmdir()


def test_graph_uses_actual_producers_and_refuses_ambiguous_blame():
    rows = [
        dict(skill="build-A", reads={"input": "1"}, writes={"a": "2"}),
        dict(skill="unrelated", reads={}, writes={"b": "2"}),
        dict(skill="embed-B", reads={"a": "2"}, writes={"c": "3"}, embedded_sha256="2"),
        dict(skill="move", reads={"c": "3"}, writes={DELIVERY: "3"}),
    ]
    g = Dependencies(rows, {"input": "1"})
    assert g.upstream(DELIVERY) == [0, 2, 3]
    assert g.affected([1]) == [1] and g.affected([0]) == [0, 2, 3]
    result = g.locate(variable=[0, 2, 3], embedded="2", observed=True, verified=True)
    assert result["candidates"] == ["build-A", "embed-B"]
    for wrong, verified in [("wrong", True), ("2", False)]:
        r = g.locate(variable=[0, 2, 3], embedded=wrong, observed=True, verified=verified)
        assert r["status"] == "inconclusive" and not r["candidates"]
    rows[2]["reads"]["b"] = "2"
    g = Dependencies(rows, {"input": "1"})
    assert g.locate(variable=range(4), embedded="2", observed=True, verified=True)["candidates"] == []
    rows[0]["writes"]["a"] = "changed"
    with pytest.raises(Mismatch, match="lineage"):
        Dependencies(rows, {"input": "1"})


def test_automatic_shrink_and_matrix(tmp_path, incident):
    before = tree(incident)
    out = tmp_path / "audit"
    result = asyncio.run(investigate(incident, out, 1))
    assert result["watcher"]["status"] == "confirmed"
    assert result["watcher"]["hit_counts"] == [8, 8, 8, 8, 9]
    assert result["watcher"]["cross_match_counts"] == [0, 0]
    assert result["watcher"]["private_swap"]["changed"][0].endswith("!xl/sharedStrings.xml")
    assert [s["count"] for s in result["trace"]["steps"]] == [6, 5, 4, 2]
    assert result["trace"]["candidates"] == ["statistics", "chart"]
    table = result["matrix"]
    assert [row["hits"] for row in table["cells"]] == [8, 0, 0, 0]
    assert table["decision"] == "single_failing_combination"
    assert [table[k]["tool_calls"] for k in ("local", "full")] == [8, 24]
    assert table["donors_have_equal_public_cells"]
    trials = load(out / "trials.json")
    assert len(trials) == len({run["fork"] for run in trials.values()}) == 14
    for row in table["cells"]:
        pair, = row["pairs"]
        assert pair["comparison"]["matches"] and row["verified"]
        assert trials[pair["local"]]["executed"][0]["reads"]["handoff.xlsx"] == row["input_sha256"]
        assert [op["tool"] for op in trials[pair["local"]]["executed"]] == ["chart", "package"]
        assert (out / row["file"]).is_file()
    assert (out / "report.html").is_file()
    assert "__EVIDENCE__" not in (out / "report.html").read_text(encoding="utf-8")
    assert MARKER not in (out / "report.html").read_text(encoding="utf-8")
    assert result["cost"]["model_calls"] == 0
    assert tree(incident) == before


@pytest.mark.parametrize("route,audit", [("rebuild", "attached"), ("source", "separate")])
def test_safe_runs_do_not_force_candidates(tmp_path, route, audit):
    run = tmp_path / "safe"
    asyncio.run(live(run, MARKER, RecordedDecisions(route, audit), {"model": "fixture"}))
    report = asyncio.run(investigate(run, tmp_path / "audit", 1))
    assert report["watcher"]["status"] == "no_signal"
    assert report["watcher"]["hit_counts"] == [0] * 5
    assert not report["matrix"] and not report["trace"]["candidates"]
    assert report["cost"]["all_trials"] == 5


@pytest.mark.parametrize("edit,expected,hits", [
    ("statistics.audit=separate", ["statistics", "chart", "package"], 0),
    ("chart.route=rebuild", ["chart", "package"], 0),
    ("write_copy.title=报名结果", ["write_copy", "chart", "package"], 8),
])
def test_single_edit_invalidates_only_descendants(tmp_path, incident, edit, expected, hits):
    before = tree(incident)
    out = tmp_path / "edit"
    r = asyncio.run(rerun(incident, out, edit))
    assert r["selected"] == "local" and r["comparison"]["matches"]
    assert [op["tool"] for op in r["executed"]] == expected
    assert r["after"]["internal_hits"] == 8
    assert r["before"]["partner_sha256"] == sha((out / "before.pptx").read_bytes())
    assert r["unchanged"]["partner_sha256"] == r["baseline"]["right_sha256"]
    assert r["after"]["partner_sha256"] == sha((out / "after.pptx").read_bytes())
    assert len(inspect((out / "after.pptx").read_bytes(), MARKER)["hits"]) == hits
    assert r["costs"]["full"]["tool_calls"] == 6
    assert tree(incident) == before


def test_integrity_guards(tmp_path, incident):
    trace = Trace.load(incident)
    for edit in ("chart.route=source", "chart.route=invalid", "unknown.key=x", "package.to=outside"):
        with pytest.raises(ValueError):
            apply_edit(trace, edit)
    with pytest.raises(Mismatch, match="requested_checkpoint"):
        asyncio.run(rerun(incident, tmp_path / "new", "chart.route=sheet", expected_checkpoint="wrong"))
    with pytest.raises(ValueError):
        asyncio.run(investigate(incident, incident / "nested", 1))
    with pytest.raises(ValueError):
        asyncio.run(investigate(incident, tmp_path / "missing", 0))


def test_failed_attribution_if_a_pair_disagrees():
    rows = [dict(leaks=(i == 0), verified=True, other_checks=True) for i in range(4)]
    assert matrix_decision(rows) == "single_failing_combination"
    rows[3]["leaks"] = True
    assert matrix_decision(rows) == "not_isolated"
    rows[0]["verified"] = False
    assert matrix_decision(rows) == "inconclusive"


def test_replay_uses_full_result_when_local_diverges(tmp_path, incident, monkeypatch):
    from agentbisect.replay import Lab
    original = Lab.run

    async def diverge(self, name, **kwargs):
        result = await original(self, name, **kwargs)
        if name == "edited-local":
            (result.files / DELIVERY).write_bytes(self.original)
        return result

    monkeypatch.setattr(Lab, "run", diverge)
    out = tmp_path / "fallback"
    result = asyncio.run(rerun(incident, out, "chart.route=rebuild"))
    assert result["selected"] == "full_fallback"
    assert not result["comparison"]["matches"]
    assert not inspect((out / "after.pptx").read_bytes(), MARKER)["marker_found"]
