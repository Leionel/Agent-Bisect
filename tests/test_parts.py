import io
import json
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest
from lxml import etree as ET

from agentbisect.parts import Package, compare, inspect, sha

FIXTURES = Path(__file__).parent / "fixtures"
KNOWN = json.loads((FIXTURES / "known.json").read_text(encoding="utf-8"))


def pack(entries, year=2026):
    result = io.BytesIO()
    with ZipFile(result, "w") as z:
        for path, value in entries.items():
            z.writestr(ZipInfo(path, (year, 12, 1, 0, 0, 0)), value)
    return result.getvalue()


@pytest.mark.parametrize("filename", KNOWN["cases"])
def test_frozen_incidents(filename):
    data = (FIXTURES / filename).read_bytes()
    expected = KNOWN["cases"][filename]
    assert sha(data) == expected["sha256"]
    report = inspect(data, KNOWN["marker"])
    assert len(report["hits"]) == expected["hits"]
    assert report["marker_found"] == bool(expected["hits"])
    assert report["charts"][0]["values"] == [3, 2, 3]
    if "note" not in filename:
        assert [hit["cell"] for hit in report["hits"]] == [f"Audit!C{i}" for i in range(2, 10)]
    if "hide" in filename:
        assert report["books"][0]["sheets"][1]["state"] == "hidden"
    if "drop_note" in filename:
        assert report["hits"][0]["cell"] == "Sheet1!A2"
        assert report["hits"][0]["kind"] == "comment"


def test_follow_chart_relationship_after_workbook_rename():
    with ZipFile(FIXTURES / "X-11.pptx") as z:
        members = {n: z.read(n) for n in z.namelist()}
    old = next(n for n in members if n.endswith(".xlsx"))
    members["ppt/embeddings/renamed.xlsx"] = members.pop(old)
    rel = "ppt/charts/_rels/chart1.xml.rels"
    members[rel] = members[rel].replace(Path(old).name.encode(), b"renamed.xlsx")
    data = inspect(pack(members), KNOWN["marker"])
    assert data["charts"][0]["workbook"] == "ppt/embeddings/renamed.xlsx"
    assert data["hits"][0]["part"].startswith("ppt/embeddings/renamed.xlsx!")


def nested(stamp, content, author="editor"):
    core = f"""<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
       xmlns:dcterms="http://purl.org/dc/terms/" xmlns:dc="http://purl.org/dc/elements/1.1/">
       <dcterms:created>{stamp}</dcterms:created><dcterms:modified>{stamp}</dcterms:modified>
       <dc:creator>{author}</dc:creator></cp:coreProperties>"""
    year = int(stamp[:4])
    inner = pack({"docProps/core.xml": core, "xl/worksheets/sheet1.xml": content}, year)
    return pack({"docProps/core.xml": core, "ppt/embeddings/inner.xlsx": inner}, year)


def test_ignore_inner_and_outer_times_only():
    a = nested("2025-01-02T01:00:00Z", "stable")
    b = nested("2026-12-02T01:00:00Z", "stable")
    change = compare(a, b)
    assert change["status"] == "metadata_only"
    assert change["ignored_core"] == [
        "docProps/core.xml", "ppt/embeddings/inner.xlsx!docProps/core.xml"
    ]
    assert change["changed"] == []
    assert compare(a, a)["status"] == "identical"
    other = nested("2026-12-02T01:00:00Z", "2025-01-02T01:00:00Z")
    assert compare(a, other)["changed"] == ["ppt/embeddings/inner.xlsx!xl/worksheets/sheet1.xml"]
    assert len(compare(a, nested("2026-12-02T01:00:00Z", "stable", "B"))["changed"]) == 2


def test_zip_order_and_timestamps_do_not_mask_opaque_parts():
    a = pack({"data.bin": b"abc", "part": b"same"}, 2020)
    b = pack({"part": b"same", "data.bin": b"abc"})
    assert compare(a, b)["status"] == "metadata_only"
    assert compare(a, b)["uninspected"] == ["data.bin"]
    assert compare(a, pack({"part": b"same", "data.bin": b"x"}))["changed"] == ["data.bin"]


def test_reading_limits_and_ambiguous_parts():
    blob = pack({"inner.xlsx": pack({"part": "sample"})})
    for pkg in [Package(max_depth=0), Package(limit=10), Package(max_parts=1)]:
        with pytest.raises(ValueError):
            pkg.read(blob)
    for bad in (pack({"../escape.xml": "x"}), pack({"inner.xlsx": b"broken"}),
                pack({"docProps/core.xml": "<!DOCTYPE x><x/>"}), b"broken"):
        with pytest.raises((ValueError, ET.XMLSyntaxError)):
            Package().read(bad)


def test_unsupported_external_relationship_is_reported():
    blob = pack({"ppt/_rels/a.xml.rels": '<Relationships><Relationship Id="e" TargetMode="External" '
                 'Target="https://example.invalid"/></Relationships>'})
    assert Package().read(blob).uninspected == ["ppt/_rels/a.xml.rels#e"]
