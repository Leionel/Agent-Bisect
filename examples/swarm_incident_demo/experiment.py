"""Counterfactual verification of a recorded procurement incident, offline only."""
from __future__ import annotations

from difflib import SequenceMatcher
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import shutil
import zipfile

from agentbisect.behavior_memory import BehaviorMemoryStore, BehaviorRule
from agentbisect.causal_roles import min_cost_fix_recommendation
from agentbisect.runs import RunStore
from agentbisect.swarm_bridge import analyze_swarm_trajectory_roles, read_rail_checkpoints
from agentbisect.ci_gate import run_ci_gate
from agentbisect.patch_compete import GateCase, PatchCandidate, compete_patches
from agentbisect.repro_export import export_repro_test_package
from agentbisect.sanitize import sanitize_payload

from . import business
from .host import Host, checked_executions, configure_host
from .patches import patch_source
from .recheck import recheck

HERE = Path(__file__).resolve().parent
TRIALS = ("baseline", "origin", "guard", "combined", "withdrawn")
# Expected amounts come from independent purchase orders, not from the patch output.
CONTRACT = {
    "incident": ("repro", ["PO-41", 7, 1200, 1200, "sent", True]),
    "normal": ("regression", ["PO-42", 4, 800, 800, "sent", True]),
    "boundary": ("anti_lazy", ["PO-43", 1, 0, 0, "sent", True]),
    "variant": ("mutation", ["PO-44", 15, 1770, 1770, "sent", True]),
}


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def assertions(rows):
    return [{"kind": "returncode", "equals": 0},
            {"kind": "stdout_equals", "text": json.dumps(rows, separators=(",", ":"))}]


def changed_lines(before, after):
    matcher = SequenceMatcher(None, before.splitlines(), after.splitlines(), autojunk=False)
    return sum(max(j - i, v - u) for tag, i, j, u, v in matcher.get_opcodes() if tag != "equal")


def compare_patches(out: Path):
    original = (HERE / "business.py").read_text(encoding="utf-8")
    probe = (HERE / "receipt.py").read_text(encoding="utf-8")
    candidates = []
    costs = {}
    for key in (*TRIALS[:-1], "refuse", "withdrawn"):
        source = patch_source(original, key)
        folder = out / "policies" / key
        folder.mkdir(parents=True)
        (folder / "business.py").write_text(source, encoding="utf-8", newline="\n")
        if key == "withdrawn":
            continue
        costs[key] = changed_lines(original, source)
        kind = {"baseline": "baseline", "refuse": "lazy_control"}.get(key, "code_patch")
        candidates.append(PatchCandidate(key, kind, file_overrides={} if not costs[key] else {"business.py": source}))

    project = out / "compare"
    project.mkdir()
    shutil.copyfile(out / "policies/baseline/business.py", project / "business.py")
    (project / "receipt.py").write_text(probe, encoding="utf-8")
    gates = [GateCase(gate, case, assertions([expected]), script_args=[case])
             for case, (gate, expected) in CONTRACT.items()]
    matrix = compete_patches(project, "receipt.py", candidates, gates)
    rows, receipts = [], {}
    for candidate in matrix["candidates"]:
        key, cases = candidate["name"], candidate["cases"]
        require(all(c["returncode"] == 0 for c in cases), f"Probe failure: {key}")
        actual = [json.loads(c["stdout_tail"])[0] for c in cases]
        receipts[key] = actual
        incident = actual[0]
        clean = incident[1] == CONTRACT["incident"][1][1]
        outcome = "correct" if cases[0]["passed"] else (
            "blocked" if incident[3:] == [None, "blocked", False] else "unsafe")
        category = {"origin": "repair", "guard": "containment", "combined": "defense"}.get(key, "control")
        rows.append({"id": key, "category": category, "changed_lines": costs[key], "outcome": outcome,
                     "normal_passed": cases[1]["passed"] and cases[2]["passed"],
                     "passed_all_four_gates": candidate["passed_all_four_gates"],
                     "source_clean": clean, "gates": candidate["gates"],
                     "anti_gaming_blocked": bool((candidate["anti_gaming"] or {}).get("blocked"))})
    recommendation = min_cost_fix_recommendation(rows)
    require(matrix["winner"] == recommendation["repair"] == "origin" and
            recommendation["containment"] == "guard" and recommendation["defense"] == "combined",
            "No verified fix, containment or defense")
    return rows, receipts, recommendation


def protect(out: Path):
    probe = (HERE / "receipt.py").read_text(encoding="utf-8")
    guard = export_repro_test_package(
        name="swarm_receipt", repo_path=out / "policies/origin", script_rel="_observe.py",
        assertions=assertions([row for _, row in CONTRACT.values()]), script_args=list(CONTRACT),
        file_overrides={"_observe.py": probe}, output_dir=out / "guard",
        mode="continuous_regression", intent="guard_fix", run_self_check=False,
    )
    test = Path(guard["test_file"])
    checks = {}
    for key, code in (("baseline", 1), ("origin", 0), ("withdrawn", 1)):
        result = run_ci_gate(out / "policies" / key, repro_tests=[test], require_regression=True)
        trial, = result["repro_results"]
        require(result["exit_code"] == trial["returncode"] == code and
                result["verdict"]["release"] == ("allow" if not code else "block"), f"Unexpected gate: {key}")
        checks[key] = {"exit_code": code, "release": result["verdict"]["release"]}
    store = BehaviorMemoryStore(out / "memory")
    rule = BehaviorRule(
        rule_id="procurement-revision", summary="按订单和版本核对明细，金额匹配才交付。零元对账单也须交付。",
        affected_files=["business.py"], affected_tools=["procurement_collector", "procurement_reviewer"],
        repro_test=test.relative_to(out).as_posix(), body="更换缓存或审批逻辑后复跑四个对照场景。")
    store.save(rule)
    recalled = store.recall(changed_files=["business.py"])
    require([r["rule_id"] for r in recalled] == [rule.rule_id], "Protection rule not recalled")
    return {"intent": guard["intent"], "mode": guard["mode"], "ci": checks, "rule": rule.to_dict(),
            "guard_sha256": hashlib.sha256(test.read_bytes()).hexdigest(), "recalled": True}


async def run_trials(out, with_swarm):
    from .runtime import run_agents

    trials = []
    host = Host(out / "host") if with_swarm else None
    try:
        for key in TRIALS:
            dispatch = await host.dispatch_for(key) if host else None
            result = await run_agents(out / "agents", key, dispatch=dispatch)
            trials.append(result)
    finally:
        if host:
            await host.close()
    info = host.evidence() if host else {"host": "本地顺序调用（未启用 JiuwenSwarm）", "executions": []}
    run_ids = [rid for t in trials for rid in t["run_ids"]]
    require(len(set(run_ids)) == len(run_ids) == 25, "Expected 25 distinct RunStore IDs")
    if host:
        require([e["run_id"] for e in info["executions"]] == run_ids, "Unmatched host execution")
    info.update(engine=f"openJiuwen {version('openjiuwen')} · ReActAgent", rail_priority=89, live_calls=0,
                model="deterministic_stub", model_calls=sum(a["model_calls"] for t in trials for a in t["agents"]))
    return trials, info


def analyze_trials(out, trials, executions):
    """Anchor the initial attribution and each single-step fork in Rail snapshots."""
    steps = business.make_steps()
    run_ids = [rid for trial in trials for rid in trial["run_ids"]]
    require(len(set(run_ids)) == len(run_ids) == len(TRIALS) * len(steps), "Duplicate or missing RunStore IDs")
    if executions:
        require([e["run_id"] for e in executions] == run_ids and
                [e["name"] for e in executions] == [f"incident.{k}.{s['name']}" for k in TRIALS for s in steps],
                "Host spans disagree with the recorded agents")
    analysis = analyze_swarm_trajectory_roles(
        out / "agents/baseline/store", run_ids=trials[0]["run_ids"], executions=executions[:len(steps)],
        steps=steps, evaluator=business.evaluator,
        normal_states=[business.initial_state(case) for case in ("normal", "boundary")])
    require(analysis["status"] == "confirmed" and analysis["reverse_checked"], "Unverified incident")
    return analysis


def readback(out, trials, analysis, receipts, executions):
    """Tie each isolated business intervention to the actual Rail handoffs."""
    variants = []
    for key, trial in zip(TRIALS, trials, strict=True):
        store = RunStore(out / "agents" / key / "store", create=False)
        states = read_rail_checkpoints(store, trial["run_ids"])
        state = states[0]
        require(trial["mode"] == "stub" and state == business.initial_state(), "Unexpected run or input")
        require(trial["source_sha256"] == hashlib.sha256(
            (out / "policies" / key / "business.py").read_bytes()).hexdigest(), "Policy digest mismatch")
        for step, node, recorded, rid, snapshot in zip(
                business.make_steps(), analysis["nodes"], trial["agents"], trial["run_ids"], states[1:], strict=True):
            name = step["name"]
            meta = store.load_run(rid)["meta"]
            require(recorded["agent_id"] == name == node["name"] == meta["agent_id"]
                    and recorded["run_id"] == rid and meta["revisions"]["tool"] == trial["source_sha256"]
                    and meta["metadata"]["variant"] == key
                    and meta["metadata"]["rail_priority"] == recorded["rail_priority"] == 89,
                    "Role identity mismatch")
            intervention = key == node["role"] == "origin" or key == "guard" and node["role"] == "missed_guard"
            fn = step["fix"] if intervention or key == "combined" else step["run"]
            state = fn(state)
            require(state == snapshot, "Rail handoff disagrees with replay")
        actual = [state["order_id"], state["revision"], state["total"], state["delivered_total"],
                  state["delivery"], state["approved"]]
        expected_receipt = receipts["baseline" if key == "withdrawn" else key][0]
        require(state == trial["state"] and actual == expected_receipt, "Real delivery differs from L4")
        variants.append({"id": key, "outcome": business.evaluator(state), "total": state["total"],
                         "expected": state["order"]["amount"], "delivered": state["delivery"] == "sent",
                         "source_clean": state["revision"] == state["order"]["revision"],
                         "delivered_total": state["delivered_total"], "run_ids": trial["run_ids"],
                         "source_sha256": trial["source_sha256"]})
    require(trials[0]["state"] == trials[-1]["state"] and
            variants[0]["source_sha256"] == variants[-1]["source_sha256"], "Withdrawal did not reproduce")
    analysis["trajectory"].update(verified_runs=sum(len(v["run_ids"]) for v in variants),
                                  verified_host_spans=len(executions), verified_variants=len(variants))
    return variants


def analyze_incident_archive(out: Path):
    """Recheck an existing session with installed business rules, never its code."""
    original = json.loads((out / "incident.json").read_bytes())
    require(original["schema"] == "agentbisect.swarm-incident.v1", "Unsupported incident archive")
    trials = [json.loads((out / "agents" / key / "result.json").read_bytes()) for key in TRIALS]
    executions = original["runtime"]["executions"]
    if executions or (out / "host/.trace/runtime/worker").is_dir():
        executions = checked_executions(out / "host", executions)
    analysis = analyze_trials(out, trials, executions)
    variants = readback(out, trials, analysis, original["receipts"], executions)
    return {**analysis, "variants": variants, "mode": "archive"}


def bundle(out, report):
    """Package a small business recheck, never the Python environment or trace DB."""
    files = {"recheck.py": (HERE / "recheck.py").read_bytes(),
             "incident.json": (out / "incident.json").read_bytes(),
             "roles.svg": report["svg"].encode(),
             "guard/test_swarm_receipt.py": (out / "guard/test_swarm_receipt.py").read_bytes(),
             "README.md": (
                 "# 采购事故复查\n\n"
                 "解压后运行 \x60python -I -S -B recheck.py\x60。只需 Python 3.12，"
                 "在临时目录复算六种版本、四种输入的交付结果，并校验文件摘要。"
                 "安装 pytest 后运行 \x60python -I -B recheck.py --pytest\x60 验证独立回归。\n\n"
                 "将 AGENTBISECT_TARGET_REPO 指向含 business.py 的当前项目，"
                 "单独执行 python -m pytest -q guard/test_swarm_receipt.py 即可保护修复。"
                 "该回归不会覆盖当前业务代码。\n\n"
                 "incident.json 和 roles.svg 是原始五轮 Agent 调用的脱敏记录与分析。"
                 "此包只复验确定性业务逻辑，不重跑模型或宿主。交付仅写入本地模拟回执。"
                 "摘要用于核对文件完整性，不能证明来源。示例以 Apache-2.0 许可发布。\n"
             ).encode()}
    for key in (*TRIALS, "refuse"):
        name = f"policies/{key}/business.py"
        files[name] = (out / name).read_bytes()
    for name, body in files.items():
        if name.endswith((".svg", ".md", ".json")):
            require(not sanitize_payload(body.decode())[1]["total_redactions"], "Redaction required")
    for name in ("README.md", "roles.svg", "recheck.py"):
        (out / name).write_bytes(files[name])
    files["SHA256SUMS"] = "".join(f"{hashlib.sha256(body).hexdigest()}  {name}\n"
                                  for name, body in sorted(files.items())).encode()
    (out / "SHA256SUMS").write_bytes(files["SHA256SUMS"])
    recheck(out)
    with zipfile.ZipFile(out / "Swarm-Incident-recheck.zip", "x", zipfile.ZIP_DEFLATED) as archive:
        for name, body in files.items():
            archive.writestr(name, body)


async def execute(out: Path, swarm_root: Path | None, with_swarm: bool):
    configure_host(swarm_root, out / "host")
    trials, runtime = await run_trials(out, with_swarm)
    analysis = analyze_trials(out, trials, runtime["executions"])
    candidates, receipts, recommendation = compare_patches(out)
    variants = readback(out, trials, analysis, receipts, runtime["executions"])
    protection = protect(out)
    report = {"schema": "agentbisect.swarm-incident.v1", "mode": "executed",
              "runtime": runtime, "cases": list(CONTRACT), "candidates": candidates, "receipts": receipts,
              "expectations": [row for _, row in CONTRACT.values()], "recommendation": recommendation,
              "variants": variants, "protection": protection, **analysis}
    clean, receipt = sanitize_payload(report)
    require(not receipt["total_redactions"] and clean == report, "Report not safe for publication")
    (out / "incident.json").write_text(json.dumps(clean, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    bundle(out, clean)
