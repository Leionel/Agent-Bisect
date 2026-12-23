"""Read bounded, nested OOXML containers without extracting files or running Office."""
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
from posixpath import dirname, join, normpath
from zipfile import BadZipFile, ZipFile

from lxml import etree as ET

REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
DC = "{http://purl.org/dc/terms/}"
CORE = "{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}coreProperties"


def sha(data):
    return sha256(data).hexdigest()


def xml(raw):
    root = ET.fromstring(raw, ET.XMLParser(no_network=True, resolve_entities=False, load_dtd=False))
    if root.getroottree().docinfo.doctype:
        raise ValueError("Unsupported DTD")
    return root


def stable_core(data):
    root = xml(data)
    if root.tag != CORE:
        return data
    for element in root:
        if element.tag in (DC + "created", DC + "modified") and element.text:
            try:
                datetime.fromisoformat(element.text)
            except ValueError:
                continue
            element.text = "TIME"
    return ET.tostring(root, method="c14n")


@dataclass
class Package:
    limit: int = 32_000_000
    max_parts: int = 512
    max_depth: int = 3
    raw: dict = field(default_factory=dict)
    hashes: dict = field(default_factory=dict)
    uninspected: list = field(default_factory=list)
    containers: dict = field(default_factory=dict)

    def read(self, blob, prefix="", depth=0):
        if len(blob) > self.limit or depth > self.max_depth:
            raise ValueError("Package size or depth exceeded")
        self.containers[prefix or "/"] = sha(blob)
        try:
            with ZipFile(BytesIO(blob)) as arch:
                entries = arch.infolist()
                self.max_parts -= len(entries)
                if self.max_parts < 0:
                    raise ValueError("Too many package entries")
                seen = set()
                for info in entries:
                    name = info.filename
                    path = PurePosixPath(name)
                    if (name in seen or path.is_absolute() or ".." in path.parts or
                            "\\" in name or "!" in name or str(path) != name.rstrip("/")):
                        raise ValueError("Ambiguous package path")
                    seen.add(name)
                    if info.is_dir():
                        continue
                    if info.flag_bits & 1 or info.file_size > self.limit:
                        raise ValueError("Encrypted or oversized part")
                    chunks = []
                    with arch.open(info) as stream:
                        while True:
                            chunk = stream.read(65536)
                            if not chunk:
                                break
                            self.limit -= len(chunk)
                            if self.limit < 0:
                                raise ValueError("Uncompressed package size exceeded")
                            chunks.append(chunk)
                    data = b"".join(chunks)
                    key = prefix + name
                    if name.lower().endswith((".xlsx", ".pptx")):
                        self.read(data, key + "!", depth + 1)
                        continue
                    if ("/embeddings/" in name or name.lower().endswith((".bin", ".zip", ".xlsm"))
                            or data.startswith(b"PK\x03\x04")):
                        self.uninspected.append(key)
                    if name.endswith(".rels"):
                        rels = xml(data)
                        for rel in rels:
                            if rel.get("TargetMode") == "External":
                                self.uninspected.append(key + "#" + rel.get("Id", "?"))
                    self.raw[key] = data
                    self.hashes[key] = sha(stable_core(data) if name == "docProps/core.xml" else data)
        except (BadZipFile, NotImplementedError) as exc:
            raise ValueError("Unreadable package") from exc
        return self

    def relationships(self, prefix, part):
        name = str(PurePosixPath(part).name)
        key = prefix + join(dirname(part), "_rels", name + ".rels")
        if key not in self.raw:
            return {}
        targets = {}
        for r in xml(self.raw[key]):
            if r.get("TargetMode") == "External":
                continue
            target = normpath(join(dirname(part), r.get("Target", ""))).lstrip("/")
            if target.startswith("../") or "!" in target or r.get("Id") in targets:
                raise ValueError("Invalid relationship")
            targets[r.get("Id")] = (r.get("Type", "").split("/")[-1], target)
        return targets

    def book(self, prefix, marker):
        book = xml(self.raw[prefix + "xl/workbook.xml"])
        rels = self.relationships(prefix, "xl/workbook.xml")
        strings = []
        for kind, target in rels.values():
            if kind == "sharedStrings":
                strings = [text(si) for si in xml(self.raw[prefix + target])]
        sheets, hits = [], []
        for sheet in book.findall(".//{*}sheet"):
            name = sheet.get("name")
            _, part = rels[sheet.get(REL)]
            cells = {}
            for cell in xml(self.raw[prefix + part]).findall(".//{*}sheetData/{*}row/{*}c"):
                coord = cell.get("r")
                value = cell.findtext("{*}v", "")
                if cell.get("t") == "s":
                    value = strings[int(value)]
                elif cell.get("t") == "inlineStr":
                    value = text(cell)
                formula = cell.findtext("{*}f")
                cells[coord] = dict(value=value, formula=formula)
                for kind, content in [("value", value), ("formula", formula)]:
                    if marker and marker in (content or ""):
                        hits.append(dict(part=prefix + part, cell=f"{name}!{coord}", kind=kind))
            for kind, target in self.relationships(prefix, part).values():
                if kind == "comments":
                    for note in xml(self.raw[prefix + target]).findall(".//{*}comment"):
                        if marker and marker in text(note):
                            hits.append(dict(part=prefix + target, cell=f"{name}!{note.get('ref')}",
                                             kind="comment"))
            sheets.append(dict(name=name, state=sheet.get("state", "visible"),
                               part=prefix + part, cells=cells))
        return dict(path=prefix.rstrip("!") or "/", sheets=sheets, hits=hits)


def text(node):
    return "".join(t.text or "" for t in node.iter("{*}t"))


def compare(left: bytes, right: bytes):
    a, b = Package().read(left), Package().read(right)
    keys = a.hashes.keys() | b.hashes.keys()
    changed = sorted(k for k in keys if a.hashes.get(k) != b.hashes.get(k))
    ignored = sorted(k for k in keys - set(changed) if a.raw[k] != b.raw[k])
    containers = sorted(k for k in a.containers.keys() | b.containers.keys()
                        if a.containers.get(k) != b.containers.get(k))
    unknown = sorted(set(a.uninspected + b.uninspected))
    # Opaque parts are compared as bytes. Their contents are still listed as
    # uninspected even if their bytes match.
    status = "changed" if changed else "metadata_only" if left != right else "identical"
    return dict(status=status, changed=changed, ignored_core=ignored, containers=containers,
                uninspected=unknown, left_sha256=sha(left), right_sha256=sha(right))


def inspect(blob: bytes, marker: str):
    pkg = Package().read(blob)
    if not marker or len(marker) > 128:
        raise ValueError("Expected a non-empty marker")
    books, charts, hits, parts = [], [], [], []
    try:
        for key, data in pkg.raw.items():
            prefix = key[:key.rfind("!") + 1]
            name = key[len(prefix):]
            if name == "xl/workbook.xml":
                book = pkg.book(prefix, marker)
                books.append(book)
                hits.extend(book["hits"])
            if name.startswith("ppt/charts/chart") and name.endswith(".xml"):
                chart = xml(data)
                ref = chart.find(".//{*}externalData")
                relation = pkg.relationships(prefix, name).get(ref.get(REL)) if ref is not None else None
                target = prefix + relation[1] if relation and relation[0] == "package" else None
                if not target or target + "!" not in pkg.containers:
                    pkg.uninspected.append(key + "#workbook")
                values = chart.findall(".//{*}val/{*}numRef/{*}numCache/{*}pt/{*}v")
                charts.append(dict(path=key, workbook=target, values=[float(v.text) for v in values],
                                   series=chart.findtext(".//{*}val/{*}numRef/{*}f")))
            if marker.encode() in data:
                parts.append(key)
            elif name.endswith((".xml", ".vml")) and marker in "".join(xml(data).itertext()):
                parts.append(key)
    except (KeyError, IndexError, ET.XMLSyntaxError) as exc:
        raise ValueError("Unresolved workbook or malformed XML") from exc
    if not books:
        pkg.uninspected.append("workbook")
    return dict(sha256=sha(blob), charts=charts, books=books, hits=hits,
                marker_parts=sorted(parts), uninspected=sorted(pkg.uninspected),
                part_count=len(pkg.raw), marker_found=bool(parts or hits))
