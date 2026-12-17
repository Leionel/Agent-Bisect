"""Offline report. Embed only presentation data and masked evidence positions."""
import json
from pathlib import Path

from .parts import inspect


def render(root, report, marker):
    matrix = report["matrix"] or {}
    cases = []
    for row in matrix.get("cells", []) or [{"file": "received.pptx"}]:
        doc = inspect((root / row["file"]).read_bytes(), marker)
        chart = doc["charts"][0] if len(doc["charts"]) == 1 else {}
        sheets = [s for book in doc["books"] if book["path"] == chart.get("workbook") for s in book["sheets"]]
        cells = next((s["cells"] for s in sheets if s["name"] == "Sheet1"), {})
        series = [dict(track=cells.get(f"A{i}", {}).get("value", ""), value=value,
                       east=cells.get(f"C{i}", {}).get("value"), west=cells.get(f"D{i}", {}).get("value"))
                  for i, value in enumerate(chart.get("values", []), 2)]
        cases.append(dict(file=row["file"], audit=row.get("audit"), route=row.get("route"),
                          series=series, sheets=[s["name"] for s in sheets],
                          positions=[hit["cell"] for hit in doc["hits"]],
                          sha256=doc["sha256"], verified=row.get("verified")))
    view = dict(session=report["source_session"], origin=report["source_origin"], cases=cases,
                trace=report["trace"], status=report["watcher"]["status"],
                visible=report["authorization_visible_at_plan"],
                original_hits=len(report["watcher"]["original_hits"]),
                costs={k: matrix[k] for k in ("local", "full") if k in matrix},
                decision=matrix.get("decision"), overall=report["cost"],
                totals=report["watcher"]["public_totals"], hits=report["watcher"]["hit_counts"],
                changed=report["watcher"]["private_swap"]["changed"])
    html = Path(__file__).with_name("report.html").read_text(encoding="utf-8")
    payload = json.dumps(view, ensure_ascii=False).replace("<", "\\u003c")
    (root / "report.html").write_text(html.replace("__EVIDENCE__", payload), encoding="utf-8")
