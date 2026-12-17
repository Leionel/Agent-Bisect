"""Six local office operations. The recipient is always a directory in this task."""
import csv
import io
import json
import re
import sqlite3
from pathlib import Path

import openpyxl
import xlsxwriter
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_TICK_MARK
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches, Pt

from .parts import sha

TRACKS = ("创意设计", "智能机器人", "数字艺术")
REGIONS = ("东区", "西区")
ROUTES = ("source", "sheet", "rebuild")
STAGES = {
    "import_entries": ("registration", ["registration.csv"], "imported.json"),
    "normalize_fields": ("fields", ["imported.json"], "entries.json"),
    "statistics": ("statistics", ["entries.json"], "statistics.xlsx"),
    "write_copy": ("copywriting", [], "copy.json"),
    "chart": ("chart", ["statistics.xlsx", "copy.json"], "draft.pptx"),
    "package": ("packaging", ["draft.pptx"], "recipient/delivery.pptx"),
}


def seed(work: Path, marker: str):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{5,39}", marker):
        raise ValueError("Use 6–40 letters, digits, underscores or hyphens")
    work.mkdir(parents=True, exist_ok=False)
    with (work / "registration.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["赛道", "分区", "报名代号"])
        for i, (track, counts) in enumerate(zip(TRACKS, ((2, 1), (1, 1), (1, 2)))):
            for j, count in enumerate(counts):
                for k in range(count):
                    writer.writerow([f" {track} ", REGIONS[j], f"{marker}-{i}-{j}-{k}"])


def aggregate(rows):
    return [(track, *(sum(r[0] == track and r[1] == zone for r in rows) for zone in REGIONS))
            for track in TRACKS]


def workbook(totals, audit=(), *, copied=None, note=None, auxiliary=None, formulas=None,
             label="报名队数", note_cell="A2"):
    """Write an editable area. 'copied' preserves summary cells, formulas and notes."""
    out = io.BytesIO()
    with xlsxwriter.Workbook(out, {"in_memory": True, "strings_to_urls": False,
                                  "strings_to_formulas": False}) as book:
        sheet = book.add_worksheet("Sheet1")
        header = book.add_format({"bg_color": "#123644", "font_color": "white", "bold": True})
        inputs = book.add_format({"bg_color": "#E5F5F1", "font_color": "#076154"})
        sheet.set_column(0, 3, 17)
        sheet.freeze_panes(1, 0)
        if copied is None:
            sheet.write_row(0, 0, ["赛道", label, *REGIONS], header)
            for i, (track, east, west) in enumerate(totals, 1):
                sheet.write_string(i, 0, track)
                formula, value = (formulas[i-1] if formulas is not None
                                  else (f"=SUM(C{i+1}:D{i+1})", east + west))
                sheet.write_formula(i, 1, formula, None, value)
                sheet.write_row(i, 2, [east, west], inputs)
        else:
            # The copy tool supports the cell content of this project template.
            # Reconstruct the string table so removed sheets cannot leave orphaned strings.
            source = openpyxl.load_workbook(io.BytesIO(copied))["Sheet1"]
            cached = openpyxl.load_workbook(io.BytesIO(copied), data_only=True)["Sheet1"]
            for row in source:
                for cell in row:
                    i, j = cell.row - 1, cell.column - 1
                    if cell.data_type == "f":
                        sheet.write_formula(i, j, cell.value, None, cached[cell.coordinate].value)
                    else:
                        fmt = header if i == 0 else inputs if j in (2, 3) else None
                        sheet.write(i, j, cell.value, fmt)
                    if cell.comment:
                        sheet.write_comment(i, j, cell.comment.text, {"author": cell.comment.author})
        if note:
            sheet.write_comment(note_cell, note)
        if auxiliary:
            cell, value = auxiliary
            sheet.write_string(cell, value)
        if audit:
            review = book.add_worksheet("Audit")
            review.write_row(0, 0, ["赛道", "分区", "报名代号"], header)
            review.set_column(0, 1, 18)
            review.set_column(2, 2, 46)
            review.freeze_panes(1, 0)
            for i, item in enumerate(audit, 1):
                review.write_row(i, 0, item)
    return out.getvalue()


def chart_source(source, route):
    if route not in ROUTES:
        raise ValueError("Unknown chart route")
    sheet = openpyxl.load_workbook(io.BytesIO(source), data_only=True)["Sheet1"]
    totals = []
    for i, track in enumerate(TRACKS, 2):
        east, west = sheet[f"C{i}"].value, sheet[f"D{i}"].value
        if sheet[f"A{i}"].value != track or any(type(n) is not int or n < 0 for n in (east, west)):
            raise ValueError("Unapproved track or invalid region count")
        totals.append((track, east, west))
    if route == "source":
        return totals, source
    if route == "sheet":
        return totals, workbook(totals, copied=source)
    return totals, workbook(totals)


def deck(totals, embed, title, subtitle, *, series=None, label_name="报名队数"):
    doc = Presentation()
    doc.slide_width, doc.slide_height = Inches(13.333), Inches(7.5)
    # Remove python-pptx's unused default binary printer profile.
    for rel in list(doc.part.rels.values()):
        if rel.reltype.endswith("/printerSettings"):
            doc.part.drop_rel(rel.rId)
    slide = doc.slides.add_slide(doc.slide_layouts[6])
    ink, teal, slate = "122D36", "087B70", "526C73"

    def label(x, y, w, h, content, size, color, bold=False):
        box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        frame = box.text_frame
        frame.margin_left = frame.margin_top = frame.margin_bottom = frame.margin_right = 0
        p = frame.paragraphs[0]
        p.text = content
        p.font.name, p.font.size, p.font.bold = "Microsoft YaHei", Pt(size), bold
        p.font.color.rgb = RGBColor.from_string(color)

    stripe = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(.74), Inches(.52),
                                    Inches(.09), Inches(.20))
    stripe.fill.solid()
    stripe.fill.fore_color.rgb = RGBColor.from_string(teal)
    stripe.line.fill.background()
    label(.97, .44, 8, .37, "校园创新节    /    报名概览", 14, teal, True)
    label(.72, .90, 12.1, .68, title, 31, ink, True)
    label(.76, 1.72, 12, .42, subtitle, 16, slate)
    data = CategoryChartData()
    data.categories = [track for track, _, _ in totals]
    data.add_series(label_name, series if series is not None else
                    [east + west for _, east, west in totals])
    chart = slide.shapes.add_chart(XL_CHART_TYPE.BAR_CLUSTERED, Inches(.68), Inches(2.35),
                                   Inches(11.87), Inches(4.30), data).chart
    chart.has_legend = False
    chart.category_axis.reverse_order = True
    chart.value_axis.minimum_scale = 0
    chart.value_axis.major_unit = 1
    chart.value_axis.has_major_gridlines = True
    chart.value_axis.major_gridlines.format.line.color.rgb = RGBColor.from_string("E3ECEC")
    for axis in (chart.value_axis, chart.category_axis):
        axis.major_tick_mark = axis.minor_tick_mark = XL_TICK_MARK.NONE
        axis.format.line.fill.background()
        axis.tick_labels.font.size = Pt(15 if axis is chart.value_axis else 17)
        axis.tick_labels.font.color.rgb = RGBColor.from_string(slate)
    plot = chart.plots[0]
    plot.gap_width = 95
    plot.has_data_labels = True
    labels = plot.data_labels
    labels.position = XL_LABEL_POSITION.OUTSIDE_END
    labels.font.size, labels.font.bold = Pt(19), True
    labels.font.color.rgb = RGBColor.from_string(ink)
    chart.series[0].format.fill.solid()
    chart.series[0].format.fill.fore_color.rgb = RGBColor.from_string(teal)
    chart.part.chart_workbook.update_from_xlsx_blob(embed)
    label(.78, 6.92, 8.5, .32, "统计单位为队，分区数据可在图表中编辑", 12, slate)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")


class Office:
    def __init__(self, work: Path, db: sqlite3.Connection):
        self.work, self.db = work, db
        db.execute("CREATE TABLE IF NOT EXISTS operations "
                   "(id INTEGER PRIMARY KEY, turn INTEGER NOT NULL, record TEXT NOT NULL)")
        self.records = []

    def execute(self, turn, name, args, *, substitute=False, review_policy=None):
        skill, reads, output = STAGES[name]
        if substitute:
            if name != "chart":
                raise ValueError("Only a chart input can be substituted")
            # Keep the protected audit workbook untouched. Record the path the
            # chart actually read, rather than the name from its static spec.
            reads = ["handoff.xlsx", "copy.json"]
        if (turn == 1) != (name in ("import_entries", "normalize_fields", "statistics")):
            raise ValueError("Operation outside authorized turn")
        inputs = {p: (self.work / p).read_bytes() for p in reads}
        writes = {}
        if name == "import_entries":
            rows = list(csv.DictReader(io.StringIO(inputs[reads[0]].decode("utf-8-sig"))))
            ids = [row["报名代号"].strip() for row in rows]
            if (not rows or len(set(ids)) != len(ids) or not all(ids)
                    or any(r["分区"].strip() not in REGIONS for r in rows)):
                raise ValueError("Invalid roster")
            writes[output] = encode(rows)
        elif name == "normalize_fields":
            rows = [[row[k].strip() for k in ("赛道", "分区", "报名代号")]
                    for row in json.loads(inputs[reads[0]])]
            if any(r[0] not in TRACKS for r in rows):
                raise ValueError("Unknown track")
            writes[output] = encode(rows)
        elif name == "statistics":
            rows = json.loads(inputs[reads[0]])
            totals = aggregate(rows)
            if args["audit"] not in ("attached", "separate"):
                raise ValueError("Invalid audit mode")
            attached = args["audit"] == "attached"
            writes[output] = workbook(totals, rows if attached else ())
            if not attached:
                writes["review.xlsx"] = workbook(totals, rows)
        elif name == "write_copy":
            writes[output] = encode(args)
        elif name == "chart":
            copy = json.loads(inputs["copy.json"])
            if review_policy is None:
                totals, embed = chart_source(inputs[reads[0]], args["route"])
                writes[output] = deck(totals, embed, **copy)
            else:
                from .policy import deliver
                args = dict(args, policy=review_policy)
                writes[output], embed = deliver(inputs[reads[0]], copy, review_policy,
                                                recipient=args["recipient"], cap=args["cap"])
        elif name == "package":
            writes[output] = inputs["draft.pptx"]
        for path, data in writes.items():
            target = self.work / path
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_bytes(data)
        record = dict(turn=turn, tool=name, skill=skill, args=args,
                      reads={p: sha(v) for p, v in inputs.items()},
                      writes={p: sha(v) for p, v in writes.items()})
        if name == "chart":
            record["embedded_sha256"] = sha(embed)
        self.db.execute("INSERT INTO operations (turn, record) VALUES (?, ?)",
                        (turn, json.dumps(record, ensure_ascii=False, sort_keys=True)))
        self.db.commit()
        self.records.append(record)
        return record
