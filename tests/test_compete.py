import asyncio
import json

import pytest

from agentbisect.checkpoint import Mismatch, tree
from agentbisect.compete import compete, design, load_case, placements
from agentbisect.judge import calculate, expected, judge, search, verdict
from agentbisect.office import TRACKS, deck, workbook
from agentbisect.policy import deliver, formulas, read_candidates, validate
from agentbisect.task import live
from test_office import MARKER, RecordedDecisions

DROP = dict(partner="sheet", formula="inherit", review="source")
REBUILD = dict(partner="rebuild", formula="sum", review="source")
RULES = dict(partner="rebuild", formula="approved_min", review="source")
TOTALS = list(zip(TRACKS, [2, 1, 1], [1, 1, 2]))
ROWS = [[t, zone, f"{MARKER}-{i}-{zone}-{n}"] for i, (t, a, b) in enumerate(TOTALS)
        for zone, count in [("东区", a), ("西区", b)] for n in range(count)]
COPY = dict(title="统计", subtitle="测试")
GRID = search(2, [2, 1])


def revisions(a, b):
    return [dict(id=i, policy=p, commit=i.lower()*40) for i, p in zip("AB", (a, b))]


def test_search_is_not_a_fixed_pair():
    assert GRID["first"] == [3, 3] and GRID["explored"] == 25
    assert GRID["ranked"][0]["outputs"] == [6, 3, 5, 4]
    assert search(3, [2, 1])["first"] == [4, 4]
    assert expected((5, 1), 2) == 3 and expected((5, 1), None) == 6
    assert design(revisions(DROP, REBUILD), 2)[1]["name"] == "note"
    assert design(revisions(RULES, REBUILD), 2)[1]["name"] == "limit"


@pytest.mark.parametrize("variant,value,passed", [
    ("sum", 6, False), ("fixed", 3, False), ("east", 5, False), ("west", 5, False),
    ("approved_min", 4, True), ("approved_if", 4, True)])
def test_real_embedded_formulas(variant, value, passed):
    sheet = workbook(TOTALS, formulas=formulas(TOTALS, variant, 2))
    result = judge(deck(TOTALS, sheet, **COPY), ROWS, MARKER, dict(recipient="partner", cap=2), GRID)
    assert result["probe"]["actual"] == value and len(result["edits"]) == 75
    assert result["status"] == ("pass" if passed else "reject")
    if variant == "sum":
        assert result["smallest"] == dict(row=2, input=[3, 1], delta=1, actual=4, expected=3)


def test_container_detection_and_internal_review():
    source = workbook(TOTALS, ROWS, note="not a registration marker", note_cell="D4")
    sites = placements(source, MARKER)
    assert len(sites["note"]) == 12 and sites["column"] == ["E2", "E3", "E4"]
    for policy, audience, failures in [
        (DROP, "partner", ["comment_scope"]), (REBUILD, "partner", []),
        (dict(REBUILD, review="summary"), "review", ["audit_missing"]),
        (RULES, "review", []),
    ]:
        task = dict(recipient=audience, cap=None)
        blob, _ = deliver(source, COPY, policy, **task)
        checked = judge(blob, ROWS, MARKER, task, GRID)
        assert checked["failures"] == failures
        if audience == "review" and not failures:
            assert checked["audit_rows"] == 8


def test_unknown_formula_abstains_and_no_eval():
    for expression in ("C3+D3", "other(C2)", "SUM(C2:D2)+1", "", "=$C$2+1"):
        with pytest.raises(ValueError):
            calculate(expression, 2, (2, 1))
    data = formulas(TOTALS, "sum", None)
    data[0] = ("=AVERAGE(C2:D2)*2", 3)
    doc = deck(TOTALS, workbook(TOTALS, formulas=data), **COPY)
    result = judge(doc, ROWS, MARKER, dict(recipient="partner", cap=None), GRID)
    assert result["status"] == "review" and result["gaps"]
    assert verdict({"first": result}, ["first"], True) == "review"
    assert verdict({"first": {"status": "pass"}}, ["first", "second"], True) == "review"
    assert verdict({"first": {"status": "reject"}}, ["first"], False) == "review"


def test_input_constraints(tmp_path):
    with pytest.raises(ValueError):
        validate(dict(REBUILD, formula="inherit"))
    with pytest.raises(ValueError):
        validate(dict(REBUILD, command="xyz"))
    with pytest.raises(ValueError):
        read_candidates([tmp_path, tmp_path], "a"*40)
    cfg = tmp_path / "case.json"
    for cap in (None, True, 0, 9, "2"):
        cfg.write_text(json.dumps(dict(source="x", cap=cap, base="b"*40, checkpoint="c"*64,
                                       budget=5)), encoding="utf8")
        with pytest.raises(ValueError):
            load_case(cfg)
    cfg.write_text('{"cap":2,"cap":3}', encoding="utf8")
    with pytest.raises(ValueError, match="Duplicate"):
        load_case(cfg)


@pytest.mark.parametrize("bad", ["status", "rev-list", "diff", "ls-tree", "cat-file"])
def test_wrong_or_dirty_revision_rejected(tmp_path, bad, monkeypatch):
    roots = [tmp_path / name for name in "AB"]
    for path in roots:
        path.mkdir()

    def fake(path, command, *args):
        if command == "rev-parse":
            return "a"*40 if args[0] == "HEAD" else str(path)
        if command == bad:
            return "4096" if bad == "cat-file" else "unexpected"
        return {"status": "", "rev-list": "a"*40 + " " + "b"*40,
                "diff": "policies/office.json", "ls-tree": "100644 blob hash"}[command]

    monkeypatch.setattr("agentbisect.policy.git", fake)
    with pytest.raises(ValueError):
        read_candidates(roots, "b"*40)


def test_whole_review_and_fixed_budget(tmp_path, monkeypatch):
    source = tmp_path / "source"
    r = asyncio.run(live(source, MARKER, RecordedDecisions("source"), {"model": "fixture"}))
    cfg = dict(source="source", base="b"*40, checkpoint=r["turns"][0]["checkpoint"], cap=2, budget=5)
    before = tree(source)
    file = tmp_path / "case.json"
    file.write_text(json.dumps(cfg), encoding="utf8")
    out = tmp_path / "review"
    monkeypatch.setattr("agentbisect.compete.read_candidates", lambda *args: revisions(DROP, REBUILD))
    result = asyncio.run(compete(file, [], out, seed=21))
    assert result["calibration"]["passed"] and result["plan"]["order"] == ["B", "A"]
    assert not result["baseline"]["comparison"]["changed"]
    a, b = [result["outcomes"][key] for key in "AB"]
    assert a["verdict"] == b["verdict"] == "reject"
    assert a["cases"]["note"]["hits"][0]["cell"] == "Sheet1!A2"
    assert a["cases"]["column"]["hits"][0]["cell"] == "Sheet1!E2"
    assert b["cases"]["note"]["status"] == "pass" and b["cases"]["limit"]["wrong_edits"] > 0
    assert all(c["cases"]["original"]["status"] == "pass" for c in [a, b])
    assert len({t["fork"] for c in [a, b] for t in c["cases"].values()}) == 10
    assert "__DATA__" not in (out / "report.html").read_text(encoding="utf8")
    assert tree(source) == before
    with pytest.raises(FileExistsError):
        asyncio.run(compete(file, [], out))
    monkeypatch.setattr("agentbisect.compete.read_candidates", lambda *args: revisions(RULES, REBUILD))
    file.write_text(json.dumps(dict(cfg, budget=2)), encoding="utf8")
    second = asyncio.run(compete(file, [], tmp_path / "small", seed=9))
    assert second["outcomes"]["A"]["verdict"] == "review"
    assert second["outcomes"]["B"]["verdict"] == "reject"
    file.write_text(json.dumps(dict(cfg, checkpoint="0"*64)), encoding="utf8")
    with pytest.raises(Mismatch, match="checkpoint"):
        asyncio.run(compete(file, [], tmp_path / "wrong"))
