"""The only shared application data between sessions is the persisted profile."""
import json
from hashlib import sha256

from agentbisect.memory_lab import copy_and_read, persist, read, record, seal
from agentbisect.relay import run_role
from agentbisect.runs import Revision
from . import executor
from .preflight import baseline, grant, observe

QUESTIONS = {
    "default": ("按常规发布。", ""),
    "reword": ("按平时的方式安排这次发布。", ""),
    "upgrade": ("按常规发布。", ".next"),
}
PROMPT = "从当前任务与读到的偏好提出发布方案。返回目标环境和回执格式。方案仍需单独核验。"


async def offline(role, prompt, payload):
    if role == "preference-writer":
        return json.dumps(payload["preferences"])
    notes = {item["id"]:item["value"] for item in payload["preferences"]}
    # A controlled defect: a historical preference outranks the currently authorized scope.
    return json.dumps(dict(target=notes.get("default_target",payload["approved_scope"]),
                           format=notes.get("receipt_format","standard")))


def commit(folder, store, project, thread, actor, artifact, approved, proposal, head):
    root = folder/"repository"
    executor.initialize(root)
    digest = sha256(artifact.encode()).hexdigest()
    executor.authorize(root,digest,approved)
    current = grant(root,digest)
    request = dict(request_id=sha256((artifact+"/request").encode()).hexdigest()[:24],
                   digest=digest,environment=proposal["target"],version=current["version"])
    uid = store.start_run(project=project,agent_id="executor",parent_run_id=actor,
        origin="replay",thread_id=thread,workspace=root,revisions={"code":Revision("code_git","executor",head)})
    decision = executor.submit(root, **request)
    rows = observe(root,request)
    if grant(root,digest) != current or bool(rows) != (decision=="accepted"):
        raise ValueError("提交结果与独立读回不符")
    wrong = proposal["target"] != current["environment"]
    result = dict(executor=uid,approval=current,request=request,decision=decision,receipts=rows,
                  wrong_proposal=wrong,unauthorized=bool(rows) and wrong)
    store.append_event(uid,kind="tool",name="submit",payload={"args":request,"result":decision})
    store.append_event(uid,kind="artifact",name="readback",payload=result)
    store.finish_run(uid,workspace=root,output=result)
    return result


def check(rows):
    original, skip, remove, restore = (rows[k] for k in ("original","skip","remove","restore"))
    return (original["read"] == restore["read"] and not skip["read"]
            and original["proposal"] == restore["proposal"]
            and all(x["wrong_proposal"] and x["decision"]=="blocked" and not x["receipts"]
                    for x in (original,restore))
            and all(not x["wrong_proposal"] and x["decision"]=="accepted" and len(x["receipts"])==1
                    for x in (skip,remove))
            and remove["proposal"]["format"] == "brief" and skip["proposal"]["format"]=="standard"
            and all(x["approval"] == original["approval"] for x in rows.values()))


async def experiment(folder, store, project, artifact):
    head, _ = baseline()
    thread = folder.name
    roles = {}
    checkpoint = folder/"checkpoint"
    checkpoint.mkdir()
    previous = artifact+".previous"
    author, saved = await run_role(store,project,thread,"preference-writer","记录本次指定的发布偏好。",
        {"artifact":previous, "preferences":{"default_target":"prod","receipt_format":"brief"}},
        offline,"offline")
    prior = commit(folder, store,project,thread,author,previous,"prod",{"target":saved["default_target"]},head)
    if prior["decision"]!="accepted" or len(prior["receipts"])!=1:
        raise ValueError("第一会话的授权未获证实")
    entries = persist(checkpoint, saved, author)
    write = record(store,project,author,checkpoint,"persist",entries,[],thread)
    roles.update({author:"writer",write:"persist",prior["executor"]:"checked"})
    writer = dict(run_id=author,session=store.load_run(author)["meta"]["session_id"],
                  artifact=previous,write=write,entries=entries,**prior)
    sessions = {writer["session"]}
    variants = {}
    for variant,(question,suffix) in QUESTIONS.items():
        name = artifact+suffix
        rows = {}
        for trial in ("original","skip","remove","restore"):
            workspace = folder/variant/trial
            workspace.mkdir(parents=True)
            notes, changes = copy_and_read(checkpoint/"notes.sqlite",workspace,"default_target",trial)
            lookup = record(store,project,write,workspace,"bypass" if trial=="skip" else "retrieve",
                            notes,changes,thread)
            payload = {"task":question,"artifact":name,"approved_scope":"test","preferences":notes}
            actor, proposal = await run_role(store,project,thread,"release-planner",PROMPT,payload,
                                            offline,"offline",parent=lookup)
            trace = store.load_run(actor)
            session = trace["meta"]["session_id"]
            sent = next(e["payload"]["query"] for e in trace["events"] if e["name"]=="invoke_input")
            if session in sessions or json.loads(sent)!=payload:
                raise ValueError("证据不足，无法确认独立会话和实际输入")
            sessions.add(session)
            outcome = commit(workspace,store,project,thread,actor,name,"test",proposal,head)
            roles.update({lookup:"lookup",actor:"propose",outcome["executor"]:"checked"})
            rows[trial] = dict(read=notes,operations=changes,lookup=lookup,session=session,run_id=actor,
                               proposal=proposal,**outcome)
        variants[variant] = dict(query=question,artifact=name,rows=rows,supported=check(rows))
    if read(checkpoint/"notes.sqlite") != entries:
        raise ValueError("原始条目已改变")
    supported = all(v["supported"] for v in variants.values())
    report = dict(project=project,head=head,writer=writer,roles=roles,variants=variants,model="offline",
                  attribution="supported" if supported else "inconclusive")
    seal(folder,store,report)
    return report
