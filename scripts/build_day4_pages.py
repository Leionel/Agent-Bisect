"""Build the v0.9.0 offline lab & sync the gh-pages index locally. Never publish."""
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
ABS_PATH_RE = re.compile(r"(?<![a-zA-Z])[a-zA-Z]:[\\/]|/Users/|/home/|/tmp/")

V09_EVIDENCE = {
    "version": "0.9.0",
    "core": {
        "python": "3.12 stdlib (dependencies=[])",
        "third_party_code_ratio": "0.0%",
        "cli_subcommands": 54,
        "mcp_universal_tools": 12,
        "pytest_unique": "644/644",
        "pytest_runs": [642, 37], "overlap": 35,
        "node_tests": "22/22",
        "incident_dna_matches": 0,
        "swarmskill_validator": "0 warning, 0 error",
    },
    "swarm": {
        "mode": "offline_deterministic_stub",
        "paid_calls": 0,
        "span_alignment": "25/25",
        "ci_gate_sequence": "block (1) -> allow (0) -> block (1)",
        "strategies": [
            {"name": "原版", "lines": 0, "receipt": "900 元", "orders": "2/4", "note": "采集器复用过期第 6 版缓存"},
            {"name": "只修采集（治本）", "lines": 1, "receipt": "1,200 元", "orders": "4/4", "note": "最小 1 行修复，四张订单全通过"},
            {"name": "只修审核（止损）", "lines": 1, "receipt": "拦截，无交付", "orders": "2/4", "note": "拦下错单但未恢复正确交付"},
            {"name": "联合修复", "lines": 2, "receipt": "1,200 元", "orders": "4/4", "note": "采集修复 + 审核兜底"},
            {"name": "一律拒绝（偷懒对照）", "lines": 1, "receipt": "拦截，无交付", "orders": "0/4", "note": "被正常订单对照直接淘汰"},
            {"name": "撤销修复", "lines": 0, "receipt": "900 元", "orders": "2/4", "note": "反向撤销精准复现原故障"},
        ],
    },
    "ci_gate": {
        "l3_verify": "115 -> 100 -> 115 (3/6 trials, 0 LLM calls)",
        "commits": [],
    },
    "onboarding": {"mode": "offline_automated_wheel", "version": "0.9.0", "items": []},
    "minimizer": {
        "highlights": [
            {"label": "A1 多文件工作区（20 → 2 文件）", "value": "90.00% 压缩 · 1-minimal"},
            {"label": "A2 大上下文日志（32,511 → 361 字符）", "value": "98.89% 压缩 · 1-minimal"},
            {"label": "A3 多步执行轨迹（72 → 3 步）", "value": "95.83% 压缩（三模态均 94.91%）"},
            {"label": "Day 5.10 独立 ZIP 空目录复验", "value": "空白对照 3/3 · 逐项反删 7/7"},
            {"label": "多定位器分歧主动裁决（6 组流水线）", "value": "6/6 精准 · 单因试跑降 84.21%"},
            {"label": "缺失依赖自动补桩（默认关闭、显式开启）", "value": "导入跨过 0/3 → 3/3 · 1/1 零误打桩"},
        ],
    },
    "live_eval": {"mode": "live_paid_deepseek_flash", "denominator": 3, "rows": []},
    "firewall": {
        "fixture_note": "同一批 39 条夹具在 Python 与 Node.js 两套运行时分别复验，非 78 个独立样本",
        "runtimes": [
            {"runtime": "Python stdio（mini-mcptox-v2）", "blocked": "31/31", "fp": "0/8", "latency": "0.015 / 0.104 ms"},
            {"runtime": "Node.js stdio（mini-mcptox-v2）", "blocked": "31/31", "fp": "0/8", "latency": "0.110 / 0.235 ms"},
        ],
    },
    "ecosystem": {
        "summary": "8 项资产通过审核，包括 1 个连接器、1 个插件、5 个普通 Skill 和 1 个 Swarm Skill。上游两项 PR 和一项 RFC 仍为 open。",
        "rows": [
            {
                "item": "Hub 连接器 · AgentBisect 调试与验证工具集（agentbisect）",
                "status": "0.9.0 已通过审核",
                "note": "12 工具通用 MCP 连接器",
                "url": "https://agentichub.openjiuwen.com/assets/2d34497d24ea4367b63f72e1e7c9ffab?version=0.9.0",
            },
            {
                "item": "Hub Agent 插件 · Agent 运行记录与护栏插件（flight-recorder）",
                "status": "0.1.0 Published",
                "note": "原有公开资产，版本未变",
                "url": "https://agentichub.openjiuwen.com/assets/f14faa53f6764e45becc8ed534707dad?version=0.1.0",
            },
            {
                "item": "Hub Swarm Skill · 疑难 Bug 排查与复核小队（counterfactual-bug-hunt）",
                "status": "0.8.0 已通过审核",
                "note": "按需启用三角色",
                "url": "https://agentichub.openjiuwen.com/profile/plugins/67c972a8aa284f70b2854d9136f69e78",
            },
            {
                "item": "Hub Skill · Python MCP 服务隐藏问题检查（mcp-server-audit）",
                "status": "0.8.0 Published",
                "note": "原有公开资产，版本未变",
                "url": "https://agentichub.openjiuwen.com/profile/plugins/2aeeccd4b29942ab8d4a3c8dd8841145",
            },
            {
                "item": "Hub Skill · 代码补丁验收与回归检查（patch-verify-and-guard）",
                "status": "0.8.0 Published",
                "note": "原有公开资产，版本未变",
                "url": "https://agentichub.openjiuwen.com/profile/plugins/6e29a379d5f54889881e1f0bc31fc902",
            },
            {
                "item": "Hub Skill · Agent 运行记录与故障排查指南（flight-recorder）",
                "status": "0.1.0 Published",
                "note": "原有公开资产，版本未变",
                "url": "https://agentichub.openjiuwen.com/profile/plugins/f613bdae63894686a3cc0ebeb1906a22",
            },
            {
                "item": "Hub Skill · 睡眠记忆防投毒与遗忘验证（dreaming-memory-guard）",
                "status": "0.9.0 已通过审核",
                "note": "安全检查技能",
                "url": "https://agentichub.openjiuwen.com/profile/plugins/8edd7f6adda648a39c841b5a74cbd970",
            },
            {
                "item": "Hub Skill · MCP 工具链防投毒与 Rug-Pull 防火墙（mcp-supply-chain-guard）",
                "status": "0.9.0 已通过审核",
                "note": "安全检查技能",
                "url": "https://agentichub.openjiuwen.com/profile/plugins/030d7197d2584c43bfc6a235f6c83274",
            },
            {
                "item": "openJiuwen-ai/agent-plugin#26",
                "status": "open（未合并）",
                "note": "flight-recorder 插件 PR",
                "url": "https://github.com/openJiuwen-ai/agent-plugin/pull/26",
            },
            {
                "item": "openJiuwen-ai/agent-core#4210",
                "status": "open（未合并）",
                "note": "修复 #3282；已在本地只读核实 step_delta 1 行修复",
                "url": "https://github.com/openJiuwen-ai/agent-core/pull/4210",
            },
            {
                "item": "openJiuwen-ai/agent-core#4211（GitCode #2880）",
                "status": "open（未合并）",
                "note": "extra_rails RFC",
                "url": "https://github.com/openJiuwen-ai/agent-core/issues/4211",
            },
        ],
    },
}


def final_metrics():
    evidence = ROOT / "docs/evidence/final090"
    results = json.loads((evidence / "acceptance.json").read_text(encoding="utf-8"))
    live = json.loads((evidence / "live.json").read_text(encoding="utf-8"))
    V09_EVIDENCE["ci_gate"]["commits"] = [
        dict(sha=c["tested_commit"][:7], output=str(c["amounts"]["100"]),
             passed=f"{c['pytest_codes'].count(0)}/2", verdict=c["release"], exit_code=c["exit"])
        for c in results["installed_gate"]]
    labels = {"A": "运费回调", "B": "MCP Time Server", "C": "多文件双 Agent 票价", "D": "MCP 连接器标准流"}
    V09_EVIDENCE["onboarding"]["items"] = [
        dict(name=labels[x["case"]], seconds=f"{x['first_investigation_seconds']:.3f}",
             checks=f"{sum(x['checks'].values())}/{len(x['checks'])}") for x in results["onboarding"]]
    metrics = [
        ("any_trial_exit_zero", "至少一次隔离试跑成功", 3, "成功退出不代表修复通过"),
        ("complete", "完成调查", 1, "首轮 finsight-agent 确认 IndexError"),
        ("three_state_verified", "通过三态验证", 0, "第二轮 SQLite 通过"),
        ("exported_guard_fix", "导出修复回归测试", 0, "第二轮 SQLite 导出"),
        ("ci_gate_1_to_0_verified", "完整 CI 从拦截到放行", 0, "两轮均无端到端通过"),
    ]
    V09_EVIDENCE["live_eval"]["rows"] = [
        dict(metric=label, before=f"{before}/3", after=f"{live['observed'][k]['hits']}/3", note=note)
        for k, label, before, note in metrics]


def collect_samples():
    data = {op: run_inspection(op, {}) for op in ("firewall", "memory", "forget", "workshop", "ablation")}
    data["swarm"] = run_inspection("swarm", {"action": "read"})
    data["minimize/steps"] = run_inspection("minimize", {"mode": "demo", "kind": "steps", "export_bundle": False})
    data["minimize/text"] = run_inspection("minimize", {"mode": "demo", "kind": "text", "export_bundle": False})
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
    required = ("index.html", "lab.html", "lab.js", "forensics.css", "favicon.svg", "v09-evidence.json")
    for name in required:
        if not (directory / name).is_file():
            raise ValueError(f"Missing generated file: {name}")
    json.loads((directory / "v09-evidence.json").read_text(encoding="utf-8"))
    for name in ("index.html", "lab.html", "lab.js", "forensics.css", "v09-evidence.json"):
        text = (directory / name).read_text(encoding="utf-8")
        if re.search(r"127\.0\.0\.1|localhost|\[::1\]|\b(fetch|XMLHttpRequest|WebSocket|EventSource)\s*\(|@import\s", text, re.I):
            raise ValueError(f"Unexpected network dependency in {name}")
        if ABS_PATH_RE.search(text):
            raise ValueError(f"Unexpected local absolute path in {name}")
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
    dest.mkdir(parents=True, exist_ok=True)
    index = dest / "index.html"
    skill = ROOT / "src/agentbisect/skills/counterfactual-bug-hunt"
    resources = ("SKILL.md", "workflow.md", "bind.md", "dependencies.yaml",
                 "roles/investigator.md", "roles/skeptic.md", "roles/verifier.md")
    files = {k: (skill / k).read_text(encoding="utf-8") for k in resources}
    embedded = json.dumps(files, ensure_ascii=False).replace("<", r"\u003c")
    html = (LAB / "index.html").read_text(encoding="utf-8").replace("/* INJECT_SKILL */ {}", embedded)
    final_metrics()
    data = collect_samples()
    # A classic local script also runs from file:// without a server or module fetch.
    renderer = (WEB / "forensics.js").read_text(encoding="utf-8").replace("export function ", "function ")
    js = (
        "'use strict';\nconst V09_EVIDENCE="
        + json.dumps(V09_EVIDENCE, ensure_ascii=False, separators=(",", ":"))
        + ";\nconst samples="
        + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        + ";\n"
        + renderer
        + "\n"
        + (LAB / "offline.js").read_text(encoding="utf-8")
    )
    if ABS_PATH_RE.search(js):
        raise ValueError("Unexpected absolute path in generated JavaScript")
    (dest / "fonts").mkdir(exist_ok=True)
    for name in FONTS:
        shutil.copyfile(WEB / "fonts" / name, dest / "fonts" / name)
    shutil.copyfile(WEB / "favicon.svg", dest / "favicon.svg")
    shutil.copyfile(WEB / "forensics.css", dest / "forensics.css")
    shutil.copyfile(LAB / "lab.html", dest / "lab.html")
    (dest / "lab.js").write_text(js, encoding="utf-8", newline="\n")
    (dest / "v09-evidence.json").write_text(
        json.dumps(V09_EVIDENCE, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    index.write_text(html, encoding="utf-8", newline="\n")
    check_site(dest)
    print(
        f"Verified {len(data)} offline samples, v09-evidence.json, and local resources. "
        f"SwarmSkill: {data['workshop']['validator']['status']}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True, help="static output directory")
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    (check_site if args.check_only else build)(args.output.resolve())
