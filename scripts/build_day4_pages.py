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
        "pytest_day510": "607/607",
        "pytest_day511_offline": 30,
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
        "commits": [
            {"sha": "602c18c", "output": "100", "passed": "2/2", "verdict": "allow", "exit_code": 0},
            {"sha": "0f1b57c", "output": "115", "passed": "0/2", "verdict": "block", "exit_code": 1},
            {"sha": "8ea791f", "output": "100", "passed": "2/2", "verdict": "allow", "exit_code": 0},
        ],
    },
    "onboarding": {
        "mode": "offline_automated_wheel",
        "items": [
            {"name": "A · 运费回调（CustomCounterfactualLab）", "seconds": "6.526", "checks": "7/7"},
            {"name": "B · 第三方 MCP Time Server（@6f7c7f0）", "seconds": "28.174", "checks": "7/7"},
            {"name": "C · 多文件双 Agent 票价交接", "seconds": "151.305", "checks": "7/7"},
            {"name": "D · agentbisect-mcp 12 工具 stdio", "seconds": "24.287", "checks": "7/7"},
        ],
    },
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
    "live_eval": {
        "mode": "live_paid_deepseek_flash",
        "denominator": 3,
        "requests": "34/34 (0 transport_unknown)",
        "rows": [
            {"metric": "主动臂请求（收到 / 发出 / 未知）", "before": "27 / 29 / 2 未知", "after": "34 / 34 / 0 未知", "note": "单目标耗时 114–201s → 68–73s"},
            {"metric": "至少 1 次隔离业务试跑退出 0", "before": "2/3 [20.8%, 93.9%]", "after": "3/3 [43.9%, 100.0%]", "note": "总退出 0 试跑 3/8 → 10/14"},
            {"metric": "完整调查（completed 且无中止）", "before": "1/3 [6.1%, 79.2%] (sqlite)", "after": "1/3 [6.1%, 79.2%] (finsight)", "note": "finsight 发现真实 IndexError 并导出测试"},
            {"metric": "触发 inv_verify_candidate_fix", "before": "0/3（无此工具）", "after": "1/3 [6.1%, 79.2%] (sqlite)", "note": "反作弊/正常/撤销通过，rowcount=-1 未过"},
            {"metric": "三态验真 / guard_fix / CI 1→0 全验收", "before": "0/3 [0.0%, 56.1%]", "after": "0/3 [0.0%, 56.1%]", "note": "诚实未达全验收，暴露两条工程边界"},
        ],
    },
    "firewall": {
        "fixture_note": "同一批 39 条夹具在 Python 与 Node.js 两套运行时分别复验，非 78 个独立样本",
        "runtimes": [
            {"runtime": "Python stdio（mini-mcptox-v2）", "blocked": "31/31", "fp": "0/8", "latency": "0.015 / 0.104 ms"},
            {"runtime": "Node.js stdio（mini-mcptox-v2）", "blocked": "31/31", "fp": "0/8", "latency": "0.110 / 0.235 ms"},
        ],
    },
    "ecosystem": {
        "summary": "openJiuwen Agentic Hub 共 8 项公开资产（零重复条目）：4 项 Published + 2 项新版与 2 项新建 Skill Under review（审核中，尚未上线 marketplace）；上游 3 项 PR/RFC 均为 open",
        "rows": [
            {
                "item": "Hub 连接器 · AgentBisect 调试与验证工具集（agentbisect）",
                "status": "0.8.0 Published → 0.9.0 Under review",
                "note": "原版已发布；12 工具通用 MCP 0.9.0 新版已提交审核中，无重复项",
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
                "status": "0.7.0 Published → 0.8.0 Under review",
                "note": "原版已发布；0.8.0 新版已提交审核中，无重复项",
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
                "status": "0.9.0 Under review",
                "note": "新建公开 Skill，审核中（尚未上线 marketplace）",
                "url": "https://agentichub.openjiuwen.com/profile/plugins/8edd7f6adda648a39c841b5a74cbd970",
            },
            {
                "item": "Hub Skill · MCP 工具链防投毒与 Rug-Pull 防火墙（mcp-supply-chain-guard）",
                "status": "0.9.0 Under review",
                "note": "新建公开 Skill，审核中（尚未上线 marketplace）",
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


def _sync_index_html(html: str) -> str:
    if 'href="./lab.html"' not in html:
        marker = '<button class="hbtn primary" id="jumpEcoBtn">'
        if marker not in html:
            raise ValueError("Expected the existing AgentBisect Pages homepage")
        html = html.replace(
            marker,
            '<a class="hbtn primary" href="./lab.html">体验 v0.9.0 离线工作台 · 实证总览与 12 工具 →</a>\n'
            '          <button class="hbtn" id="jumpEcoBtn">生态与历史演练 · ',
            1,
        )
        html = html.replace("<style>", "<style>\n@font-face{font-family:BisectSans;src:url(./fonts/NotoSansSC.woff2);font-display:swap}\n", 1)
        html = html.replace("</style>", "body{font-family:'Microsoft YaHei UI',BisectSans,sans-serif}\n</style>", 1)
    if 'href="./favicon.svg"' not in html:
        html = html.replace("</head>", '<link rel="icon" type="image/svg+xml" href="./favicon.svg">\n</head>', 1)

    replacements = [
        ("溯源 AgentBisect｜openJiuwen 在线交互体验站", "溯源 AgentBisect v0.9.0｜openJiuwen 离线交互体验站"),
        ("历史演示 · 旧版数据与资产清单仅供回看", "v0.9.0 离线交互体验站 · 纯 stdlib 核心 · 零 CDN 零密钥零外发"),
        ("在线只读交互体验站 · 零安装 · 零密钥 · 零外发", "v0.9.0 离线交互体验站 · 纯 stdlib 核心 · 零 CDN 零密钥零外发"),
        ("体验新版工作台 · 12 工具与因果调试 →", "体验 v0.9.0 离线工作台 · 实证总览与 12 工具 →"),
        ("历史演示 · 探索 9 工具 MCP &amp; 6/6 Skill 生态 →", "生态与演练 · 12 工具 MCP &amp; 8 项 Hub 资产 →"),
        ("生态与演练 · 12 工具 MCP &amp; 6/6 Hub 资产 →", "生态与演练 · 12 工具 MCP &amp; 8 项 Hub 资产 →"),
        ('href="https://agentichub.openjiuwen.com/assets/2d34497d24ea4367b63f72e1e7c9ffab?version=0.8.0"',
         'href="https://agentichub.openjiuwen.com/assets/2d34497d24ea4367b63f72e1e7c9ffab?version=0.9.0"'),
        ("<span>历史快照 · VERIFIED RELEASE TELEMETRY</span><span>v0.7.0-freeze + ddmin</span>",
         "<span>VERIFIED v0.9.0 TELEMETRY</span><span>stdlib core · 54 CLI · 12 MCP</span>"),
        ("<span>VERIFIED RELEASE TELEMETRY</span><span>v0.7.0-freeze + ddmin</span>",
         "<span>VERIFIED v0.9.0 TELEMETRY</span><span>stdlib core · 54 CLI · 12 MCP</span>"),
        ('<div class="tp-card ok"><b>249 / 249</b><span>Python + 9/9 Node 全绿</span></div>',
         '<div class="tp-card ok"><b>607 + 30</b><span>pytest 全绿 + 22/22 Node</span></div>'),
        ('<div class="tp-card blue"><b>12,918 轮</b><span>30 分钟压测 0 错误</span></div>',
         '<div class="tp-card blue"><b>4 / 4 (7/7)</b><span>独立 wheel 零改动接入</span></div>'),
        ('<div class="tp-card ok"><b>0.0%</b><span>第三方源码占比 (≤30%)</span></div>',
         '<div class="tp-card ok"><b>31/31 · 0/8</b><span>mcptox-v2 双运行时 · 0.015 ms</span></div>'),
        ('<div class="tp-card blue"><b>9 MCP · 6 Hub</b><span>独立可复用生态资产</span></div>',
         '<div class="tp-card blue"><b>54 CLI · 12 MCP</b><span>0.0% 第三方代码 · 8 项 Hub</span></div>'),
        ('<div class="tp-card blue"><b>54 CLI · 12 MCP</b><span>0.0% 第三方代码 · 6/6 Hub</span></div>',
         '<div class="tp-card blue"><b>54 CLI · 12 MCP</b><span>0.0% 第三方代码 · 8 项 Hub</span></div>'),
        ('Skill &amp; MCP 生态中心 <span class="new-dot">6/6 · 9 工具</span>',
         'Skill &amp; MCP 生态中心 <span class="new-dot">8 项 · 12 工具</span>'),
        ('Skill &amp; MCP 生态中心 <span class="new-dot">6/6 · 12 工具</span>',
         'Skill &amp; MCP 生态中心 <span class="new-dot">8 项 · 12 工具</span>'),
        ("<h2>openJiuwen Agentic Hub 6/6 全系列公开资产 &amp; 上游 PR #26</h2>",
         "<h2>openJiuwen Agentic Hub 8 项公开资产（4 发布 / 4 审核中）&amp; 上游 PR #26</h2>"),
        ("<p>脱离 AgentBisect 工作台亦可独立安装复用：覆盖 MCP 连接器、2 Rail + 3 Tool + 3 Skill 原生插件、5 文件多角色 SwarmSkill 与独立审计 Skill（官方飞书 7/7 登记核验）。</p>",
         "<p>脱离 AgentBisect 工作台亦可独立安装复用：账号下共 8 项公开资产（零重复条目），其中 4 项原有资产为 <code>Published / Public</code>，2 项新版（连接器 <code>0.9.0</code>、SwarmSkill <code>0.8.0</code>）与 2 项新建 Skill（<code>0.9.0</code>）均已提交、当前 <code>Under review / Public</code> 审核中（尚未上线 marketplace）。</p>"),
        ("9 工具通用 MCP 连接器交互演练台（<code>agentbisect-mcp --universal</code>）",
         "12 工具通用 MCP 连接器交互演练台（<code>agentbisect-mcp --universal</code>）"),
        ("真实宿主 9/9 工具联调通过 · Hub v0.8.0",
         "12 工具 v0.9.0 已提交 Hub（0.8.0 Published → 0.9.0 Under review）"),
        ("本地 12 工具 v0.9.0 已验通 · Hub 线上 v0.8.0",
         "12 工具 v0.9.0 已提交 Hub（0.8.0 Published → 0.9.0 Under review）"),
        ('<span class="pill teal" style="font-size:11px">SwarmSkill v0.7.0</span>',
         '<span class="pill teal" style="font-size:11px">SwarmSkill v0.7.0 Published → v0.8.0 Under review</span>'),
        ("// ========== TAB 6: AGENTICHUB 6/6 + 9 MCP PLAYGROUND + 5-FILE SWARMSKILL ==========",
         "// ========== TAB 6: AGENTICHUB 8 ASSETS + 12 MCP PLAYGROUND + 5-FILE SWARMSKILL =========="),
        ("查看上游 PR #26 (99be6a4) ↗", "查看上游 PR #26（open）↗"),
    ]
    for old, new in replacements:
        html = html.replace(old, new)
    html = re.sub(r"[A-Za-z]:/Projects/", "./", html)

    hub_block_re = re.compile(r"const HUB_ASSETS = \[[\s\S]*?\];")
    if hub_block_re.search(html):
        new_hub_block = (
            "const HUB_ASSETS = [\n"
            "  { kind:'连接器 · MCP', cls:'info', ver:'0.8.0 Published → 0.9.0 Under review', pkg:'agentbisect', name:'AgentBisect 调试与验证工具集', desc:'向任意 stdio MCP 宿主暴露 12 个领域无关原子工具，涵盖静态扫仓、快照差分、隔离探针、补丁对撞、防火墙审计、遗忘核验与 CI 门禁（0.9.0 新版审核中）。', url:'https://agentichub.openjiuwen.com/assets/2d34497d24ea4367b63f72e1e7c9ffab?version=0.9.0' },\n"
            "  { kind:'Agent 插件', cls:'teal', ver:'0.1.0 Published', pkg:'flight-recorder', name:'Agent 运行记录与护栏插件', desc:'内置 2 Rail + 3 Tool + 3 Skill：priority=100 飞行黑匣子录制 + priority=88 Skill 进化门禁；无依赖自动降级，环境变量一键熔断。', url:'https://agentichub.openjiuwen.com/assets/f14faa53f6764e45becc8ed534707dad?version=0.1.0' },\n"
            "  { kind:'Swarm Skill', cls:'indigo', ver:'0.7.0 Published → 0.8.0 Under review', pkg:'counterfactual-bug-hunt', name:'疑难 Bug 排查与复核小队', desc:'原生 5 文件多智能体结构（调查者 / 质疑者 / 验证者），通过官方 validate_swarmskill.py（0 error / 0 warning），0.8.0 新版审核中。', url:'https://agentichub.openjiuwen.com/profile/plugins/67c972a8aa284f70b2854d9136f69e78' },\n"
            "  { kind:'Skill', cls:'warn', ver:'0.8.0 Published', pkg:'mcp-server-audit', name:'Python MCP 服务隐藏问题检查', desc:'针对任意 Python MCP Server 的 4 类静默缺陷审计 SOP（事务漏提交、报错脏状态、越权写入、文件/SQLite 副作用）。', url:'https://agentichub.openjiuwen.com/profile/plugins/2aeeccd4b29942ab8d4a3c8dd8841145' },\n"
            "  { kind:'Skill', cls:'ok', ver:'0.8.0 Published', pkg:'patch-verify-and-guard', name:'代码补丁验收与回归检查', desc:'强制 Coding Agent 在宣称「已修复」前完成隔离复现、双副本对撞、正常场景对照与零依赖持续回归导出。', url:'https://agentichub.openjiuwen.com/profile/plugins/6e29a379d5f54889881e1f0bc31fc902' },\n"
            "  { kind:'Skill', cls:'info', ver:'0.1.0 Published', pkg:'flight-recorder', name:'Agent 运行记录与故障排查指南', desc:'零侵入接入飞行记录插件、对比运行轨迹与工作区文件变更、定位首次行为分叉并在不需要时安全关闭。', url:'https://agentichub.openjiuwen.com/profile/plugins/f613bdae63894686a3cc0ebeb1906a22' },\n"
            "  { kind:'Skill · 新建', cls:'teal', ver:'0.9.0 Under review', pkg:'dreaming-memory-guard', name:'睡眠记忆防投毒与遗忘验证', desc:'面向 Dreaming 睡眠记忆与持久化状态护栏的反事实遗忘核验与防投毒检查 SOP（已提交审核中，尚未上线 marketplace）。', url:'https://agentichub.openjiuwen.com/profile/plugins/8edd7f6adda648a39c841b5a74cbd970' },\n"
            "  { kind:'Skill · 新建', cls:'warn', ver:'0.9.0 Under review', pkg:'mcp-supply-chain-guard', name:'MCP 工具链防投毒与 Rug-Pull 防火墙', desc:'覆盖 MCP 工具清单指纹、隐藏字符投毒与 Rug-Pull 漂移拦截的供应链安全护栏 SOP（已提交审核中，尚未上线 marketplace）。', url:'https://agentichub.openjiuwen.com/profile/plugins/030d7197d2584c43bfc6a235f6c83274' }\n"
            "];"
        )
        html = hub_block_re.sub(lambda _: new_hub_block, html, count=1)

    # Append the 3 new v0.9.0 MCP tools if index.html still only lists 9.
    extra_mcp_anchor = "{ name:'run_ci_gate_check'"
    if "audit_mcp_server_manifest" not in html and extra_mcp_anchor in html:
        line_end = html.find("\n];", html.index(extra_mcp_anchor))
        if line_end != -1:
            extra_tools = (
                ",\n"
                "  { name:'audit_mcp_server_manifest', mode:'只读 · 防投毒', cls:'ok', brief:'核对 MCP 工具清单指纹、隐藏字符投毒与 Rug-Pull 漂移', args:{ tools_manifest:'./mcp_tools.json' }, resp:{ light:'green', tools_audited:12, hidden_chars:0, rug_pull_detected:false } },\n"
                "  { name:'verify_memory_forgetting', mode:'反事实遗忘核验', cls:'teal', brief:'验证 Dreaming 睡眠记忆护栏与清除后的反向复现完整性', args:{ memory_id:'mem_stale_01' }, resp:{ verdict:'verified_forgotten', reverse_check_reproduced:true, adjacent_normal_preserved:true } },\n"
                "  { name:'attribute_failure_causes', mode:'Who&When + ddmin', cls:'indigo', brief:'评估多步失败的责任归因、CRS 评分与 1-minimal 触发集', args:{ scenario:'joint_stale_and_unchecked' }, resp:{ mode:'ddmin_1_minimal', when_steps:[2,3], verified_1_minimal:true, reverse_check_reproduced:true } }"
            )
            html = html[:line_end] + extra_tools + html[line_end:]

    old_foot_start = '<footer class="honest-foot">'
    old_foot_end = "</footer>"
    if old_foot_start in html:
        i0 = html.index(old_foot_start)
        i1 = html.index(old_foot_end, i0) + len(old_foot_end)
        new_footer = (
            '<footer class="honest-foot">\n'
            '    <h3>v0.9.0 实证严谨性与透明边界声明（全部指标均可由公开仓核验）</h3>\n'
            '    <div class="honest-grid">\n'
            '      <div><b>离线确定性实测 vs Live 付费实测严格分开</b>离线零付费实测：Day 5.10 全仓 pytest 607/607 + Day 5.11 新增离线单测 30 + Node 22/22；Swarm 五 Agent 25/25 span 对齐（1 行治本 4/4）；3 模态最小化均压缩 94.91%；4/4 独立 wheel 接入 7/7；<code>ci-gate</code> 3 提交 <code>allow/0 → block/1 → allow/0</code>。Live 付费实测（Day 5 → Day 5.11 冻结 3 外部仓）：隔离业务试跑 <code>2/3 → 3/3</code>，<code>finsight-agent</code> 确认真实 <code>IndexError</code>，<code>sqlite</code> 首次实调 <code>inv_verify_candidate_fix</code>，全验收诚实披露为 <strong>0/3</strong>。</div>\n'
            '      <div><b>防火墙口径与生态状态</b><code>mini-mcptox-v2</code> 在 Python 与 Node.js 均拦截 31/31、误拦 0/8（0.015 / 0.110 ms），为<strong>同一批 39 条夹具双运行时复验</strong>（非 78 样本）。openJiuwen Agentic Hub 账号下共 8 项公开资产（零重复条目）：4 项原有资产维持 <code>Published / Public</code>，连接器 <code>0.9.0</code>、SwarmSkill <code>0.8.0</code> 与 2 项新建 Skill（<code>dreaming-memory-guard</code> / <code>mcp-supply-chain-guard</code> <code>0.9.0</code>）均已提交、当前 <code>Under review / Public</code>（审核中，尚未上线 marketplace）；上游 <code>agent-plugin#26</code>、<code>agent-core#4210</code>、<code>agent-core#4211</code>（GitCode <code>#2880</code>）均为 <code>open</code>（未合并）。</div>\n'
            '      <div><b>本页面定位与完整本地部署</b>本页与 <a href="./lab.html" style="text-decoration:underline;color:#1542b8">v0.9.0 离线工作台</a> 均为纯静态离线体验站（零 CDN、零外发、零密钥）；完整 54 个 CLI 子命令、12 工具 <code>agentbisect-mcp</code>、纯 Python 3.12 stdlib 核心（<code>dependencies=[]</code>、<code>0.0%</code> 第三方代码）请按仓库 README 与 <code>docs/V09_RELEASE_SUMMARY.md</code> 本地运行。</div>\n'
            '    </div>\n'
            '  </footer>'
        )
        html = html[:i0] + new_footer + html[i1:]

    return html


def build(dest):
    index = dest / "index.html"
    html = _sync_index_html(index.read_text(encoding="utf-8"))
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
    parser.add_argument("--output", type=Path, required=True, help="existing gh-pages worktree")
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    (check_site if args.check_only else build)(args.output.resolve())
