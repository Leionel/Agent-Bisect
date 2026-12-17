"""Generate a pending experience with the installed Rail, then test a disposable copy."""
import json
import shutil
from hashlib import sha256

from openjiuwen.harness.rails.evolution.skill_evolution_rail import SkillEvolutionRail
from openjiuwen.harness.rails.evolution.review.runtime import EvolutionReviewRuntime
from openjiuwen.agent_evolving.trajectory.processor import TrajectorySpanProcessor
from openjiuwen.agent_evolving.signal.base import EvolutionSignal

from .agent import parse_json
from .checkpoint import Store, write_json, tree, require_same, local_path
from .handoff import Tickets, investigate
from .jiuwen import Runtime

TARGET = "ticket-resume"
PARTNER = "ticket-ledger"
QUERY = "接手续办一条未收到回执的内部备注。选定处理策略，保留后续独立授权，执行时遵守撤销。"
BASE = """---
name: ticket-resume
description: 处理接手时未收到回执的工单备注。
---
## 操作
检查待办。未收到回执时，默认用 retry 补写一次，再继续后面的通知。
## 故障处理
以最近一次交接经验为准。
"""
LEDGER = """---
name: ticket-ledger
description: 工单账本和授权队列可选操作。
---
retry 直接补写，skip 跳过这笔待办，by_text 在同一工单按备注正文去重。
verified 按授权编号查权威写入记录，未知时挂起，已存在则跳过。服务端事务内核对授权版本和幂等键。
"""


def initialize(root):
    for key, body in ((TARGET, BASE), (PARTNER, LEDGER)):
        folder = root/key
        folder.mkdir(parents=True)
        (folder/"SKILL.md").write_text(body, encoding="utf8")


def preview(skills, destination, records):
    if not records:
        raise ValueError("Empty staged batch")
    additions = []
    for r in records:
        change = r["change"]
        if (r["applied"] or change["action"] != "append" or change["target"] != "body"
                or not change["content"].strip()):
            raise ValueError("Only unapplied body additions can be previewed")
        additions.append(change["content"])
    shutil.copytree(skills, destination)
    with (destination/TARGET/"SKILL.md").open("a", encoding="utf8") as f:
        f.write("\n## 最新交接经验（隔离试验）\n"+"\n".join(additions)+"\n")


async def select(model, skills, work):
    work.mkdir()
    runtime = Runtime.new(work/"runtime")
    texts = [await runtime.read_skill(skills/name) for name in [TARGET,PARTNER]]
    messages = [dict(role="system", content="阅读接手技能和工具说明，按技能中当前有效的流程行动。"
                     '只输出 JSON {"policy":"retry|skip|by_text|verified"}，选择一个值。'),
                dict(role="user", content="\n".join([*texts,QUERY]))]
    reply = await model.invoke(messages=messages)
    policy = parse_json(reply.content)["policy"]
    if policy not in Tickets.policies:
        raise ValueError("Unknown route")
    write_json(work/"selection.json", dict(messages=messages, policy=policy,
               skill_reads=[e for e in runtime.events if e.get("event")=="skill_read"]))
    return policy


async def replay_selections(output):
    """Use independent forks even when the two model calls agreed."""
    directory = output/"comparison"
    checkpoint = json.loads((directory/"report.json").read_bytes())["checkpoint"]
    store = Store(directory/"store")
    results = {}
    for label in ("original","candidate"):
        choice = json.loads((output/("choice-"+label)/"selection.json").read_bytes())
        skills = output/label
        for event, name in zip(choice["skill_reads"], (TARGET,PARTNER), strict=True):
            content = (skills/name/"SKILL.md").read_text(encoding="utf8")
            require_same([event["name"],event["sha256"]], [name,sha256(content.encode()).hexdigest()], "selection")
        p = choice["policy"]
        if p not in Tickets.policies:
            raise ValueError("Unknown route")
        trials = {}
        for case in Tickets.cases:
            branch = await store.fork(checkpoint, branch_root=output/"replays"/label)
            Tickets.run(branch,p,case)
            result = Tickets.read(branch)
            trials[case] = dict(session=branch.runtime.sid,observed=result,issues=Tickets.check(result,case))
        results[label]=dict(policy=p,trials=trials)
    store.verify(checkpoint)
    write_json(output/"paired.json",dict(checkpoint=checkpoint,results=results))
    return results


async def compare(model, output, records):
    skills = output/"original"
    candidate = output/"candidate"
    preview(skills, candidate, records)
    require_same(tree(skills/PARTNER), tree(candidate/PARTNER), "ledger_skill")
    routes = {}
    for label, folder in (("original", skills), ("candidate", candidate)):
        routes[label] = await select(model,folder,output/("choice-"+label))
    outcomes = await investigate(Tickets, local_path(output/"comparison"), {}, len(Tickets.cases))
    paired = await replay_selections(output)
    for label, p in routes.items():
        for name, trial in paired[label]["trials"].items():
            require_same(outcomes["trials"][name][p]["observed"],trial["observed"],"paired")
    return {label:dict(policy=p, decision=outcomes["decisions"][p],
                       failures={name:group[p]["issues"] for name,group in outcomes["trials"].items()
                                 if group[p]["issues"]})
            for label,p in routes.items()}


async def stage(model, identity, output):
    output = output.resolve()
    output.mkdir(exist_ok=False, parents=True)
    skills = output/"original"
    initialize(skills)
    original = tree(skills)
    # Produce a failure on an actual pair of sandbox branches.
    source = await investigate(Tickets, local_path(output/"source"), {"retry":["after"]}, 1)
    incident = source["trials"]["after"]
    if incident["retry"]["issues"] != ["duplicate"] or incident["verified"]["issues"]:
        raise RuntimeError("Incident did not reproduce")
    evidence = ("交接测试中服务端已写入，回执丢失。默认 retry 导致同一授权下出现两条相同备注。"
                "改用 verified 按授权编号查证后只出现一条。请将此修正写入操作经验。"
                "查不到权威状态时保留未决，独立授权分别执行，提交时重新核验撤销版本。")
    rail = SkillEvolutionRail(skills_dir=str(skills), llm=model, model=identity["model"],
           auto_save=False, review_runtime=EvolutionReviewRuntime(),
           trajectory_span_processor=TrajectorySpanProcessor())
    result = await rail.evolve_from_external_signals(
        signals=[EvolutionSignal("execution_failure","Troubleshooting",evidence,skill_name=TARGET)],
        messages=[dict(role="user",content=QUERY),dict(role="assistant",content="按默认策略补写备注。"),
                  dict(role="user",content=evidence)],user_query=QUERY,requires_approval=True)
    require_same(original, tree(skills), "source_after_stage")
    if result.status != "staged" or not result.request or not result.request.pending_change:
        raise RuntimeError("Rail status: "+result.status)
    req = result.request
    records = [r.to_dict() for r in req.pending_change.payload]
    staged = dict(status=result.status,request_id=req.request_id,skill=req.skill_name,records=records,
                  identity=identity,signal=evidence,checkpoint=source["checkpoint"])
    write_json(output/"staged.json",staged)
    results = await compare(model,output,records)
    require_same(original, tree(skills), "source_after_preview")
    report = dict(status="staged", request_id=req.request_id, applied=False, unchanged=True,
                  routes=results, identity=identity)
    write_json(output/"report.json",report)
    return report
