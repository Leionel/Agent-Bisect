"""Pure stdlib bounded inspection and diffing for nested OOXML/ZIP containers.

Supports .pptx, .xlsx, .docx, and .zip without lxml or Office dependencies.
"""
from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Any

MAX_BYTES = 32_000_000
MAX_PARTS = 512
MAX_DEPTH = 3
MAX_PATTERNS = 16
MAX_PATTERN_LEN = 128
MAX_HITS = 50
MAX_COMMENTS = 20

_CONTAINER_SUFFIXES = (".xlsx", ".pptx", ".docx", ".zip")
_TEXT_SUFFIXES = (".xml", ".vml", ".rels", ".txt", ".csv", ".json", ".md", ".yaml", ".yml")
_DC_CREATED = "{http://purl.org/dc/terms/}created"
_DC_MODIFIED = "{http://purl.org/dc/terms/}modified"
_CORE_TAG = "{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}coreProperties"
_DTD_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_bytes(source: Path | str | bytes) -> bytes:
    if isinstance(source, (bytes, bytearray)):
        data = bytes(source)
        if len(data) > MAX_BYTES:
            raise ValueError("Container exceeds maximum inspection size")
        return data
    path = Path(source)
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise ValueError("Refusing symlink container")
    resolved = path.resolve()
    if not resolved.is_file():
        raise ValueError(f"Container file does not exist: {source}")
    if resolved.stat().st_size > MAX_BYTES:
        raise ValueError("Container exceeds maximum inspection size")
    return resolved.read_bytes()


def _safe_parse_xml(raw: bytes) -> ET.Element:
    if _DTD_RE.search(raw):
        raise ValueError("Unsupported DTD or entity declaration")
    return ET.fromstring(raw)


def _normalize_core_xml(data: bytes) -> tuple[bytes, bool]:
    """Replace ISO created/modified timestamps in docProps/core.xml."""
    try:
        root = _safe_parse_xml(data)
    except (ET.ParseError, ValueError):
        return data, False
    if root.tag != _CORE_TAG:
        return data, True
    changed = False
    for elem in root:
        if elem.tag in (_DC_CREATED, _DC_MODIFIED) and elem.text:
            try:
                datetime.fromisoformat(elem.text.strip())
            except ValueError:
                continue
            elem.text = "TIME"
            changed = True
    if not changed:
        return data, True
    return ET.tostring(root, encoding="utf-8", method="xml"), True


def _extract_xml_text(raw: bytes) -> str:
    try:
        root = _safe_parse_xml(raw)
    except (ET.ParseError, ValueError):
        return ""
    return "".join(root.itertext()).strip()


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


@dataclass
class _ContainerTree:
    budget_bytes: int = MAX_BYTES
    budget_parts: int = MAX_PARTS
    raw: dict[str, bytes] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)
    containers: dict[str, str] = field(default_factory=dict)
    embedded_parts: list[str] = field(default_factory=list)
    uninspected: list[str] = field(default_factory=list)

    def read(self, blob: bytes, prefix: str = "", depth: int = 0) -> None:
        if len(blob) > self.budget_bytes or depth > MAX_DEPTH:
            raise ValueError("Container size or nesting depth exceeded")
        self.containers[prefix or "/"] = _sha256(blob)
        try:
            with zipfile.ZipFile(BytesIO(blob)) as arch:
                entries = arch.infolist()
                self.budget_parts -= len(entries)
                if self.budget_parts < 0:
                    raise ValueError("Too many container entries")
                seen: set[str] = set()
                for info in entries:
                    name = info.filename
                    pp = PurePosixPath(name)
                    if (
                        name in seen
                        or pp.is_absolute()
                        or ".." in pp.parts
                        or "\\" in name
                        or "!" in name
                        or str(pp) != name.rstrip("/")
                    ):
                        raise ValueError("Ambiguous container member path")
                    seen.add(name)
                    if info.is_dir():
                        continue
                    if (info.flag_bits & 1) or info.file_size > self.budget_bytes:
                        raise ValueError("Encrypted or oversized container member")
                    chunks: list[bytes] = []
                    with arch.open(info) as stream:
                        while True:
                            chunk = stream.read(65536)
                            if not chunk:
                                break
                            self.budget_bytes -= len(chunk)
                            if self.budget_bytes < 0:
                                raise ValueError("Uncompressed container size exceeded")
                            chunks.append(chunk)
                    data = b"".join(chunks)
                    key = prefix + name
                    lower = name.lower()
                    if "/embeddings/" in lower:
                        self.embedded_parts.append(key)
                    if lower.endswith(_CONTAINER_SUFFIXES) or data.startswith(b"PK\x03\x04"):
                        if key not in self.embedded_parts and depth >= 0 and prefix:
                            self.embedded_parts.append(key)
                        elif lower.endswith(_CONTAINER_SUFFIXES) and depth == 0:
                            self.embedded_parts.append(key)
                        if depth + 1 <= MAX_DEPTH:
                            try:
                                self.read(data, key + "!", depth + 1)
                                continue
                            except ValueError as exc:
                                self.uninspected.append(f"{key}#{exc}")
                        else:
                            self.uninspected.append(key)
                    if name.endswith(".rels"):
                        try:
                            rels = _safe_parse_xml(data)
                            for rel in rels:
                                if rel.get("TargetMode") == "External":
                                    self.uninspected.append(f"{key}#{rel.get('Id', '?')}")
                        except (ET.ParseError, ValueError):
                            self.uninspected.append(key)
                    if name.endswith((".xml", ".vml")) and _DTD_RE.search(data):
                        self.uninspected.append(f"{key}#dtd_blocked")
                    self.raw[key] = data
                    if name == "docProps/core.xml":
                        norm, _ok = _normalize_core_xml(data)
                        self.hashes[key] = _sha256(norm)
                    else:
                        self.hashes[key] = _sha256(data)
        except (zipfile.BadZipFile, NotImplementedError) as exc:
            raise ValueError("Unreadable container archive") from exc


def inspect_container(
    source: Path | str | bytes,
    *,
    forbidden_patterns: list[str] | None = None,
) -> dict[str, Any]:
    """Recursively inspect an OOXML/ZIP container for embeddings, comments, hidden sheets, and patterns."""
    blob = _read_bytes(source)
    tree = _ContainerTree()
    tree.read(blob)

    patterns: list[str] = []
    if forbidden_patterns:
        if len(forbidden_patterns) > MAX_PATTERNS:
            raise ValueError(f"At most {MAX_PATTERNS} forbidden_patterns allowed")
        for pat in forbidden_patterns:
            s = str(pat)
            if not s or len(s) > MAX_PATTERN_LEN:
                raise ValueError(f"Each forbidden pattern must be 1-{MAX_PATTERN_LEN} characters")
            patterns.append(s)

    compiled: list[tuple[str, re.Pattern[str]]] = []
    for pat in patterns:
        try:
            compiled.append((pat, re.compile(pat)))
        except re.error:
            compiled.append((pat, re.compile(re.escape(pat))))

    comment_parts: list[dict[str, str]] = []
    hidden_sheets: list[dict[str, str]] = []
    pattern_hits: list[dict[str, str]] = []

    for key in sorted(tree.raw.keys()):
        data = tree.raw[key]
        name = key[key.rfind("!") + 1 :]
        lower = name.lower()

        if "comments" in lower and lower.endswith(".xml"):
            if len(comment_parts) < MAX_COMMENTS:
                snippet = _extract_xml_text(data)[:240]
                comment_parts.append({"part": key, "text": snippet})

        if lower == "xl/workbook.xml":
            try:
                wb = _safe_parse_xml(data)
                for elem in wb.iter():
                    if _local_tag(elem.tag) == "sheet":
                        state = elem.get("state", "visible")
                        if state != "visible":
                            hidden_sheets.append({
                                "part": key,
                                "name": str(elem.get("name", "")),
                                "state": state,
                            })
            except (ET.ParseError, ValueError):
                tree.uninspected.append(f"{key}#parse_error")

        if compiled and len(pattern_hits) < MAX_HITS and lower.endswith(_TEXT_SUFFIXES):
            haystack = _extract_xml_text(data) if lower.endswith((".xml", ".vml", ".rels")) else data.decode("utf-8", errors="replace")
            if not haystack and lower.endswith((".xml", ".vml")):
                continue
            for raw_pat, regex in compiled:
                if len(pattern_hits) >= MAX_HITS:
                    break
                m = regex.search(haystack)
                if m:
                    start = max(0, m.start() - 24)
                    end = min(len(haystack), m.end() + 24)
                    pattern_hits.append({
                        "pattern": raw_pat,
                        "part": key,
                        "snippet": haystack[start:end],
                    })

    return {
        "sha256": _sha256(blob),
        "part_count": len(tree.raw),
        "containers": sorted(tree.containers.keys()),
        "embedded_parts": sorted(set(tree.embedded_parts)),
        "comment_parts": comment_parts,
        "hidden_sheets": hidden_sheets,
        "pattern_hits": pattern_hits,
        "uninspected": sorted(set(tree.uninspected)),
    }


def compare_containers(
    left: Path | str | bytes,
    right: Path | str | bytes,
) -> dict[str, Any]:
    """Compare two nested OOXML/ZIP containers while ignoring core.xml timestamps."""
    lb = _read_bytes(left)
    rb = _read_bytes(right)
    a = _ContainerTree()
    b = _ContainerTree()
    a.read(lb)
    b.read(rb)

    keys = a.hashes.keys() | b.hashes.keys()
    changed = sorted(k for k in keys if a.hashes.get(k) != b.hashes.get(k))
    ignored_core = sorted(k for k in (keys - set(changed)) if a.raw.get(k) != b.raw.get(k))
    containers = sorted(
        k for k in (a.containers.keys() | b.containers.keys()) if a.containers.get(k) != b.containers.get(k)
    )
    uninspected = sorted(set(a.uninspected + b.uninspected))
    status = "changed" if changed else "metadata_only" if lb != rb else "identical"
    return {
        "status": status,
        "changed": changed,
        "ignored_core": ignored_core,
        "containers": containers,
        "uninspected": uninspected,
        "left_sha256": _sha256(lb),
        "right_sha256": _sha256(rb),
    }


def _register_xml_ns(raw: bytes) -> str | None:
    """Register default XML namespace if present so ET.tostring avoids ns0: prefixes."""
    try:
        root = _safe_parse_xml(raw)
    except (ET.ParseError, ValueError):
        return None
    if root.tag.startswith("{") and "}" in root.tag:
        ns = root.tag[1 : root.tag.index("}")]
        ET.register_namespace("", ns)
        return ns
    return None


def _drop_rels_targets(raw: bytes, dropped_parts: set[str], member_name: str) -> bytes:
    """Remove <Relationship> entries in a .rels XML whose Target points to a dropped part."""
    if not dropped_parts:
        return raw
    try:
        root = _safe_parse_xml(raw)
    except (ET.ParseError, ValueError):
        return raw
    _register_xml_ns(raw)
    rels_dir = PurePosixPath(member_name).parent
    if rels_dir.name == "_rels":
        base_dir = rels_dir.parent
    else:
        base_dir = rels_dir

    dropped_lower = {p.lower().lstrip("/") for p in dropped_parts}
    changed = False
    for child in list(root):
        if _local_tag(child.tag) != "Relationship":
            continue
        target = (child.get("Target") or "").replace("\\", "/")
        if not target or child.get("TargetMode") == "External":
            continue
        # Resolve relative target path against base_dir
        if target.startswith("/"):
            resolved = target.lstrip("/")
        else:
            parts: list[str] = list(base_dir.parts) if str(base_dir) not in ("", ".") else []
            for seg in target.split("/"):
                if seg in ("", "."):
                    continue
                if seg == "..":
                    if parts:
                        parts.pop()
                else:
                    parts.append(seg)
            resolved = "/".join(parts)
        res_low = resolved.lower()
        t_base = PurePosixPath(target).name.lower()
        if res_low in dropped_lower or any(dp.endswith("/" + t_base) or dp == t_base for dp in dropped_lower if t_base and "comments" in t_base):
            root.remove(child)
            changed = True
    if not changed:
        return raw
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _drop_content_types(raw: bytes, dropped_parts: set[str]) -> bytes:
    """Remove <Override> entries in [Content_Types].xml pointing to dropped parts."""
    if not dropped_parts:
        return raw
    try:
        root = _safe_parse_xml(raw)
    except (ET.ParseError, ValueError):
        return raw
    _register_xml_ns(raw)
    dropped_lower = {"/" + p.lower().lstrip("/") for p in dropped_parts}
    changed = False
    for child in list(root):
        if _local_tag(child.tag) != "Override":
            continue
        pn = (child.get("PartName") or "").replace("\\", "/").lower()
        if pn in dropped_lower:
            root.remove(child)
            changed = True
    if not changed:
        return raw
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _strip_hidden_sheets_xml(raw: bytes) -> tuple[bytes, list[str]]:
    """Remove hidden/veryHidden <sheet> entries from xl/workbook.xml."""
    try:
        root = _safe_parse_xml(raw)
    except (ET.ParseError, ValueError):
        return raw, []
    _register_xml_ns(raw)
    # Also preserve common Office relationship namespace prefix if present
    ET.register_namespace("r", "http://schemas.openxmlformats.org/officeDocument/2006/relationships")
    removed_names: list[str] = []
    for parent in root.iter():
        if _local_tag(parent.tag) != "sheets":
            continue
        for child in list(parent):
            if _local_tag(child.tag) == "sheet":
                state = child.get("state", "visible")
                if state != "visible":
                    removed_names.append(str(child.get("name", "")))
                    parent.remove(child)
    if not removed_names:
        return raw, []
    return ET.tostring(root, encoding="utf-8", xml_declaration=True), removed_names


def scrub_container_artifact(
    source: Path | str | bytes,
    *,
    strip_comments: bool = True,
    strip_hidden_sheets: bool = True,
    strip_embeddings: bool = True,
) -> dict[str, Any]:
    """Create a scrubbed copy of an OOXML/ZIP container in memory without mutating the source."""
    blob = _read_bytes(source)
    before_report = inspect_container(blob)

    dropped_parts: set[str] = set()
    removed_hidden_sheets: list[str] = []
    out_buf = BytesIO()

    with zipfile.ZipFile(BytesIO(blob), "r") as zin:
        entries = zin.infolist()
        for info in entries:
            if info.is_dir():
                continue
            name = info.filename
            lower = name.lower()
            base = PurePosixPath(name).name.lower()
            if strip_comments and "comments" in base and base.endswith(".xml"):
                dropped_parts.add(name)
            elif strip_embeddings and (
                "/embeddings/" in lower
                or lower.endswith(_CONTAINER_SUFFIXES)
            ):
                dropped_parts.add(name)

        with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for info in entries:
                if info.is_dir():
                    continue
                name = info.filename
                if name in dropped_parts:
                    continue
                data = zin.read(info)
                lower = name.lower()
                if strip_hidden_sheets and lower == "xl/workbook.xml":
                    data, rsheets = _strip_hidden_sheets_xml(data)
                    removed_hidden_sheets.extend(rsheets)
                elif lower.endswith(".rels"):
                    data = _drop_rels_targets(data, dropped_parts, name)
                elif lower == "[content_types].xml":
                    data = _drop_content_types(data, dropped_parts)
                # Copy entry metadata safely without changing original archive
                new_info = zipfile.ZipInfo(filename=name, date_time=info.date_time)
                new_info.compress_type = zipfile.ZIP_DEFLATED
                zout.writestr(new_info, data)

    cleaned_bytes = out_buf.getvalue()
    after_report = inspect_container(cleaned_bytes)
    verified_clean = (
        len(after_report["hidden_sheets"]) == 0
        and len(after_report["comment_parts"]) == 0
        and (not strip_embeddings or len(after_report["embedded_parts"]) == 0)
    )
    return {
        "cleaned_bytes": cleaned_bytes,
        "before": before_report,
        "after": after_report,
        "removed_parts": sorted(dropped_parts),
        "removed_hidden_sheets": removed_hidden_sheets,
        "verified_clean": verified_clean,
    }
