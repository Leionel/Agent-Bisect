"""Build the offline lab next to the existing gh-pages index. Never publish."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
from html.parser import HTMLParser
import re

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from agentbisect.workbench_forensics import run_inspection

WEB = ROOT / "src/agentbisect/web"
LAB = Path(__file__).with_name("offline_lab")
FONTS = ["space.woff2", "NotoSansSC.woff2", "plex.woff2", "OFL-Space.txt", "OFL-Plex.txt", "OFL-Noto.txt"]


def collect_samples():
    data = {op: run_inspection(op, {}) for op in ("firewall", "memory", "forget", "workshop")}
    for scenario in ("joint", "single"):
        data["export/" + scenario] = run_inspection("export", {"scenario": scenario})
        for step in range(1, 5):
            for value in (True, False):
                key = f"debug/{scenario}/{step}/{str(value).lower()}"
                result = run_inspection("debug", {"scenario": scenario, "step": step, "value": value})
                # Drop low-level repeated trials and their timing from the static payload.
                diag = result["who"]["diagnosis"]
                result["who"]["diagnosis"] = {k: diag[k] for k in (
                    "culprit_step", "binary_search_forks", "ddmin_trials") if k in diag}
                data[key] = result
    for scenario in ("safe", "flaky", "fail"):
        data["radar/" + scenario] = run_inspection("radar", {"scenario": scenario})
    return data


class Resources(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = []

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key in ("src", "poster") or key == "href" and tag == "link":
                self.paths.append(value)


def check_site(directory):
    for name in ("index.html", "lab.html", "lab.js", "forensics.css"):
        text = (directory / name).read_text(encoding="utf-8")
        if re.search(r"127\.0\.0\.1|localhost|\[::1\]|\b(fetch|XMLHttpRequest|WebSocket|EventSource)\s*\(|@import\s", text, re.I):
            raise ValueError(f"Unexpected network dependency in {name}")
        resources = Resources()
        if name.endswith(".html"):
            resources.feed(text)
        if name.endswith((".css", ".html")):
            resources.paths.extend(re.findall(r"""url\(['"]?([^'")]+)""", text))
        for path in resources.paths:
            if path.startswith(("data:", "#")):
                continue
            if ":" in path or path.startswith(("/", "\\")) or ".." in Path(path).parts or not (directory / path).is_file():
                raise ValueError(f"Expected local relative asset in {name}: {path}")


def build(dest):
    index = dest / "index.html"
    html = index.read_text(encoding="utf-8")
    if 'href="./lab.html"' not in html:
        marker = '<button class="hbtn primary" id="jumpEcoBtn">'
        if marker not in html:
            raise ValueError("Expected the existing AgentBisect Pages homepage")
        html = html.replace(marker, '<a class="hbtn primary" href="./lab.html">体验新版工作台 · 12 工具与因果调试 →</a>\n'
                                   '          <button class="hbtn" id="jumpEcoBtn">历史演示 · ', 1)
        html = html.replace("VERIFIED RELEASE TELEMETRY", "历史快照 · VERIFIED RELEASE TELEMETRY", 1)
        html = html.replace("在线只读交互体验站 · 零安装 · 零密钥 · 零外发", "历史演示 · 旧版数据与资产清单仅供回看", 1)
        html = html.replace("<style>", "<style>\n@font-face{font-family:BisectSans;src:url(./fonts/NotoSansSC.woff2);font-display:swap}\n", 1)
        html = html.replace("</style>", "body{font-family:'Microsoft YaHei UI',BisectSans,sans-serif}\n</style>", 1)
    if 'href="./favicon.svg"' not in html:
        html = html.replace("</head>", '<link rel="icon" type="image/svg+xml" href="./favicon.svg">\n</head>', 1)
    data = collect_samples()
    # A classic local script also runs from file:// without a server or module fetch.
    renderer = (WEB / "forensics.js").read_text(encoding="utf-8").replace("export function ", "function ")
    js = ("'use strict';\nconst samples=" + json.dumps(data, ensure_ascii=False, separators=(",", ":")) +
          ";\n" + renderer + "\n" + (LAB / "offline.js").read_text(encoding="utf-8"))
    if re.search(r"(?<![a-zA-Z])[a-zA-Z]:[\\/]|/Users/|/home/|/tmp/", js):
        raise ValueError("Unexpected absolute path in generated JavaScript")
    (dest / "fonts").mkdir(exist_ok=True)
    for name in FONTS:
        shutil.copyfile(WEB / "fonts" / name, dest / "fonts" / name)
    shutil.copyfile(WEB / "favicon.svg", dest / "favicon.svg")
    shutil.copyfile(WEB / "forensics.css", dest / "forensics.css")
    shutil.copyfile(LAB / "lab.html", dest / "lab.html")
    (dest / "lab.js").write_text(js, encoding="utf-8", newline="\n")
    index.write_text(html, encoding="utf-8", newline="\n")
    check_site(dest)
    print(f"Verified {len(data)} offline samples and local resources. SwarmSkill: {data['workshop']['validator']['status']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True, help="existing gh-pages worktree")
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    (check_site if args.check_only else build)(args.output.resolve())
