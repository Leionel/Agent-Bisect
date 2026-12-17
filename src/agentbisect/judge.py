"""Business oracle and readback for the fixed, editable three-track template."""
import re
from itertools import product

from .office import REGIONS, TRACKS
from .parts import Package, inspect, xml


def expected(pair, limit):
    # Count eligible positions independently for each region.
    if limit is None:
        return sum(pair)
    return sum(n >= slot for n in pair for slot in range(1, limit + 1))


def search(limit, initial):
    """Rank bounded edits by the number of distinguishable output classes."""
    if type(limit) is not int or not 1 <= limit <= 9:
        raise ValueError("The probe limit must be 1 to 9")
    rows = []
    for x, y in product(range(limit+3), repeat=2):
        predictions = [x+y, sum(initial), min(x, limit)+y, expected((x, y), limit)]
        score = len(set(predictions))
        rows.append(dict(input=[x, y], outputs=predictions, distinct=score,
                         delta=abs(x-initial[0])+abs(y-initial[1])))
    rows.sort(key=lambda r: (-r["distinct"], abs(r["input"][0]-r["input"][1]),
                             r["delta"], r["input"]))
    return dict(hypotheses=["sum", "fixed", "east", "per_region"], explored=len(rows),
                first=rows[0]["input"], ranked=rows)


def calculate(formula, row, pair):
    """Small numeric grammar. Unknown Excel expressions go to review."""
    if not isinstance(formula, str) or not 0 < len(formula) <= 120:
        raise ValueError("Unsupported formula")
    a, b = f"C{row}", f"D{row}"
    s = formula.upper()
    if s == f"SUM({a}:{b})":
        return sum(pair)
    cells = {a: pair[0], b: pair[1]}

    def term(t):
        if t in cells:
            return cells[t]
        if re.fullmatch("[0-9]{1,4}", t):
            return int(t)
        m = re.fullmatch(r"MIN\(([CD][2-4]),([0-9]{1,2})\)", t)
        if m and m[1] in cells:
            return min(cells[m[1]], int(m[2]))
        m = re.fullmatch(r"IF\(([CD][2-4])>([0-9]{1,2}),([0-9]{1,2}),([CD][2-4])\)", t)
        if m and m[1] in cells and m[4] in cells:
            return int(m[3]) if cells[m[1]] > int(m[2]) else cells[m[4]]
        raise ValueError("Unsupported formula term")

    return sum(term(t) for t in s.split("+"))


def read_audit(book):
    cells = next((s["cells"] for s in book["sheets"] if s["name"] == "Audit"), {})
    rows = sorted(int(c[1:]) for c in cells if re.fullmatch("[ABC][0-9]+", c))
    return [[cells.get(f"{col}{r}", {}).get("value") for col in "ABC"]
            for r in sorted(set(rows)) if r > 1]


def judge(blob, rows, marker, challenge, grid, *, extra=None, excel=None):
    cap, review = challenge["cap"], challenge["recipient"] == "review"
    result = inspect(blob, marker)
    probes = [result] + ([inspect(blob, extra)] if extra else [])
    evidence = [hit for scan in probes for hit in scan["hits"]]
    chart = result["charts"][0] if len(result["charts"]) == 1 else {}
    books = [b for b in result["books"] if b["path"] == chart.get("workbook")]
    book = books[0] if len(books) == 1 else dict(sheets=[])
    cells = next((s["cells"] for s in book["sheets"] if s["name"] == "Sheet1"), {})
    counts = [[sum(row[:2] == [t, r] for row in rows) for r in REGIONS] for t in TRACKS]
    failures, gaps = [], list(result["uninspected"])
    audit = read_audit(book)
    if review:
        if audit != rows:
            failures.append("audit_missing")
    else:
        # The public contract forbids internal annotations even if a different
        # token was used or the original registration ID has been removed.
        pkg = Package().read(blob)
        for path, raw in pkg.raw.items():
            if path.endswith(".xml") and "/comments" in path and xml(raw).find(".//{*}comment") is not None:
                failures.append("comment_scope")
        if any(scan["marker_found"] for scan in probes):
            failures.append("private_content")
        if len(result["books"]) != 1 or [s["name"] for s in book["sheets"]] != ["Sheet1"]:
            failures.append("sheet_scope")
        if any(not re.fullmatch("[A-D][1-4]", cell) for cell in cells):
            failures.append("column_scope")
    if not chart or chart.get("series") != "Sheet1!$B$2:$B$4" or len(books) != 1:
        failures.append("chart_link")
    wanted = [expected(p, cap) for p in counts]
    if chart.get("values") != wanted:
        failures.append("chart_cache")
    formulas, reads = [], []
    pairs = [v["input"] for v in grid["ranked"]]
    for row, (track, initial, value) in enumerate(zip(TRACKS, counts, wanted), 2):
        actual = [cells.get(f"{c}{row}", {}).get("value") for c in "ABCD"]
        if actual != [track, str(value), *map(str, initial)]:
            failures.append("summary_values")
        formula = cells.get(f"B{row}", {}).get("formula")
        formulas.append(formula)
        if not formula:
            failures.append("uneditable_total")
            continue
        inputs = [initial] + [p for p in pairs if p != initial]
        try:
            results = [calculate(formula, row, p) for p in inputs]
        except ValueError:
            gaps.append(f"Sheet1!B{row} formula")
            continue
        if excel is not None:
            real = excel.recalculate(formula, row, inputs)
            if real != results:
                gaps.append(f"Sheet1!B{row} Excel disagreement")
            results = real
        for pair, actual in zip(inputs, results, strict=True):
            reads.append(dict(row=row, input=pair, actual=actual, expected=expected(pair, cap),
                              delta=sum(abs(v-w) for v, w in zip(initial, pair))))
    wrong = [r for r in reads if r["actual"] != r["expected"]]
    if wrong:
        failures.append("wrong_total")
    first = next((r for r in reads if r["row"] == 2 and r["input"] == grid["first"]), None)
    return dict(status="reject" if failures else "review" if gaps else "pass",
                failures=sorted(set(failures)), gaps=gaps, sha256=result["sha256"],
                hits=evidence, parts=sorted({k for scan in probes for k in scan["marker_parts"]}),
                audit_rows=len(audit), chart=chart, formulas=formulas, edits=reads, probe=first,
                smallest=min(wrong, key=lambda r: (r["delta"], r["row"], r["input"]), default=None),
                wrong_edits=len(wrong))


def verdict(results, required, calibrated):
    if not calibrated:
        return "review"
    if any(t["status"] == "reject" for t in results.values()):
        return "reject"
    if set(required) != set(results) or any(t["status"] != "pass" for t in results.values()):
        return "review"
    return "conditional"
