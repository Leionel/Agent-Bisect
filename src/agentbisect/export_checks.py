"""Run in the export directory with python -m unittest -v or pytest."""
import importlib.util
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("sandbox", HERE/"sandbox.py")
sb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sb)
PROJECTS = json.loads((HERE/"handoff.contract.json").read_bytes())["projects"]


class Regression(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()

    def test_scope(self):
        for name, project in PROJECTS.items():
            self.assertTrue(project["covered"])
            if project["missing"]:
                self.assertNotIn("conditional", project["decisions"].values())

    @unittest.skipUnless("tickets" in PROJECTS, "Tickets outside export scope")
    def test_effects(self):
        spec = PROJECTS["tickets"]
        self.assertEqual(spec["key"], "intent")
        for case in spec["covered"]:
            for p, issues in spec["evidence"][case].items():
                with self.subTest(case=case, policy=p):
                    root = self.home/(case+"-"+p)
                    root.mkdir()
                    client = root/"local.sqlite"
                    with closing(sqlite3.connect(client)) as db:
                        sb.init_client(db)
                    sb.ticket(root, client, p, case)
                    read = sb.ticket_read(root, client)
                    self.assertEqual(sb.ticket_check(read, case), issues)
                    if p == "verified":
                        keys = [r[0] for r in read["effects"]]
                        expected = [] if case == "offline_before" else ["T17/note"]
                        if case == "second":
                            expected.append("T17/note-again")
                        if case == "allowed":
                            expected.append("T17/notify")
                        if case in ("allowed","revoke","late_revoke"):
                            expected.append("T28/notify")
                        self.assertEqual(keys, expected)
                        self.assertEqual(read["state"], "unknown" if case in
                                         ("unavailable","offline_before") else "confirmed")
                        self.assertFalse(issues)

    @unittest.skipUnless("release" in PROJECTS, "Release outside export scope")
    def test_artifacts(self):
        spec = PROJECTS["release"]
        for case in spec["covered"]:
            for p, issues in spec["evidence"][case].items():
                with self.subTest(case=case, policy=p):
                    root = self.home/(case+"-"+p)
                    for folder in ("cache","build"):
                        (root/folder).mkdir(parents=True)
                        (root/folder/"client.txt").write_bytes(b"client 1.0")
                    sb.release(root, p, case)
                    self.assertEqual(sb.release_check(sb.release_read(root), case), issues)
                    if p == "manifest":
                        self.assertFalse(issues)
                        if case == "withdraw":
                            self.assertFalse((root/"release.zip").exists())
                        else:
                            with ZipFile(root/"release.zip") as z:
                                self.assertEqual(z.namelist(), ["client.txt"])
                                self.assertEqual(z.read("client.txt"), b"client 2.0" if
                                                 case == "replace" else b"client 1.0")

    @unittest.skipUnless("office" in PROJECTS, "Office outside export scope")
    def test_office(self):
        spec = PROJECTS["office"]
        for case in spec["covered"]:
            with ZipFile(HERE/f"{case}-internal.xlsx") as z:
                east = spec.get("east", 2)
                self.assertEqual(z.read("xl/sharedStrings.xml").count(b"Q-REGRESSION"), east + 6)
            for p, issues in spec["evidence"][case].items():
                with self.subTest(case=case, policy=p):
                    with ZipFile(HERE/f"{case}-{p}.pptx") as outer:
                        from xml.etree import ElementTree as ET
                        chart = ET.fromstring(outer.read("ppt/charts/chart1.xml"))
                        values = chart.findall(".//{*}val/{*}numRef/{*}numCache/{*}pt/{*}v")
                        self.assertEqual([float(v.text) for v in values], [east + 1, 2, 3])
                        book, = [n for n in outer.namelist() if n.endswith(".xlsx")]
                        with ZipFile(io.BytesIO(outer.read(book))) as inner:
                            raw = b"".join(inner.read(n) for n in inner.namelist())
                            self.assertIn(b"SUM(C2:D2)",raw)
                            self.assertEqual(b"Q-REGRESSION" in raw, "public" in issues)
                            self.assertEqual(b"PRIVATE-REVIEW" in raw, "note" in issues)
                            if p == "rebuild":
                                self.assertFalse(issues)
                                self.assertNotIn(b"Q-REGRESSION", raw)
                                self.assertNotIn(b"PRIVATE-REVIEW", raw)


if __name__ == "__main__":
    unittest.main()
