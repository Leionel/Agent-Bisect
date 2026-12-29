"""Inventory distributed source files and compare them with installed package RECORD hashes.

Run with Python 3.12 at the source root. No network or model is used. File matches
and attribution markers are leads for review, not a plagiarism or license verdict.
"""
import argparse
import base64
import csv
import hashlib
import json
from pathlib import Path
import re
from collections import Counter

ROOT = Path(__file__).resolve().parents[1]
AREAS = ("src", "plugins", "tests", "tools", "scripts", "examples", "hub")
EXT = {".py", ".js", ".mjs", ".css", ".html"}
SKIP = {"__pycache__", ".git", ".pytest_cache", ".venv", "node_modules", "build", "dist", "runs"}
ATTR = re.compile(r"copyright\s+(?:\D{0,4}\d{4}|\(c\))|SPDX-License-Identifier:|"
                  r"licensed under|copied from|forked from|ported from|adapted from|移植自|摘自|改写自", re.I)


def count_lines(text, ext):
    """Drop blank and comment-only lines. Keep docstrings and mixed code/comment lines."""
    close = None
    for line in text.splitlines():
        s = line.strip()
        if ext == ".py":
            if s and not s.startswith("#"):
                yield s
            continue
        while s:
            if close:
                _, end, s = s.partition(close)
                if not end:
                    break
                close = None
                s = s.lstrip()
            elif s.startswith(("/*", "<!--")):
                close = "*/" if s.startswith("/*") else "-->"
            elif s.startswith("//"):
                break
            else:
                yield s
                break


def inventory():
    rows = []
    for area in AREAS:
        for path in sorted((ROOT / area).rglob("*"), key=lambda p: p.as_posix()):
            if path.suffix.lower() not in EXT or SKIP.intersection(path.relative_to(ROOT).parts):
                continue
            if not path.is_file() or path.is_symlink():
                continue
            raw = path.read_bytes().replace(b"\r\n", b"\n")
            text = raw.decode("utf-8-sig")
            rows.append(dict(path=path.relative_to(ROOT).as_posix(),
                             sha256_lf=hashlib.sha256(raw).hexdigest(),
                             lines=len(text.splitlines()),
                             effective=sum(1 for _ in count_lines(text, path.suffix)),
                             markers=[n for n, line in enumerate(text.splitlines(), 1) if ATTR.search(line)]))
    groups = {}
    for area in AREAS:
        files = [r for r in rows if r["path"].startswith(area + "/")]
        groups[area] = dict(files=len(files), lines=sum(r["lines"] for r in files),
                            effective=sum(r["effective"] for r in files))
    return dict(files=len(rows), lines=sum(x["lines"] for x in rows),
                effective=sum(x["effective"] for x in rows), groups=groups, sources=rows)


def compare_records(rows, site):
    files = {}
    for row in rows:
        raw = (ROOT / row["path"]).read_bytes()
        for sha in (row["sha256_lf"], hashlib.sha256(raw).hexdigest()):
            files.setdefault(sha, set()).add(row["path"])
    hits, sizes = [], Counter()
    empty_matches = Counter()
    empty = hashlib.sha256(b"").hexdigest()
    for manifest in sorted(site.glob("*.dist-info/RECORD")):
        if manifest.parent.name.lower().startswith("agentbisect-"):
            continue
        with manifest.open(encoding="utf8", newline="") as f:
            for path, digest, _ in csv.reader(f):
                if Path(path).suffix not in EXT or not digest.startswith("sha256="):
                    continue
                sizes[manifest.parent.name] += 1
                key = base64.urlsafe_b64decode(digest[7:] + "==").hex()
                if key == empty:
                    empty_matches.update(files.get(key, ()))
                    continue
                for source in sorted(files.get(key, ())):
                    hits.append(dict(source=source, distribution=manifest.parent.name, entry=path))
    return dict(packages=len(sizes), compared_entries=sum(sizes.values()),
                empty_match_counts=dict(sorted(empty_matches.items())), nonempty_matches=hits)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--site-packages", type=Path, help="also compare locally installed distribution manifests")
    cli.add_argument("--out", type=Path)
    args = cli.parse_args()
    result = inventory()
    if args.site_packages:
        if not args.site_packages.is_dir():
            cli.error("site-packages directory not found")
        result["records"] = compare_records(result["sources"], args.site_packages)
    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8", newline="\n")
    print(json.dumps({k: v for k, v in result.items() if k != "sources"}, ensure_ascii=False))
