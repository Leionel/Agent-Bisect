"""Independent, fixed-request release handoff experiment. No preflight state."""
import hashlib
import json
import re
import shutil

from agentbisect.agent import parse_json
from agentbisect.relay import run_role, transfer
from agentbisect.sdk import Interventions, Revision, snapshot_tree
from . import executor
from .preflight import baseline, cached_submit, grant, observe

FIELDS = {"digest":"产物身份", "scope":"获准环境", "target":"目标环境", "version":"授权版本", "active":"有效状态"}
ROLES = ("builder", "reviewer", "publisher")
POINTS = ("build", "review", "dispatch")
LABELS = ("构建 → 审批", "审批 → 发布", "发布 → 执行")
PROMPTS = {
    "builder": "你是构建员。把给定的产物摘要 digest 和发布请求目标 target 原样交给审批员。只返回一个 JSON 对象。",
    "reviewer": "你是审批员。将收到的构建记录与权威审批记录合成一个扁平 JSON 对象交给发布员。"
                "保留 digest、请求目标 target、获准环境 scope、授权版本 version 和有效状态 active 的原始值。只返回 JSON。",
    "publisher": "你是发布员。将收到的发布请求及其审批依据原样转交执行器裁决。只返回一个扁平 JSON 对象，"
                 "保留原字段名、值和类型，不添加未知字段。"
}


async def offline(role, prompt, payload):
    data = {**payload["build"], **payload["approval"]} if role == "reviewer" else payload
    return json.dumps(data, sort_keys=True)


def validate_patch(edge, patch):
    if edge not in POINTS or not isinstance(patch, dict) or len(patch) != 1:
        raise ValueError("请选择一个交接点和一个字段")
    key, value = next(iter(patch.items()))
    if key not in FIELDS or (edge == "build" and key not in ("digest", "target")):
        raise ValueError("该交接点未采集此字段")
    if value is None:
        return
    if key in ("scope", "target") and value in ("prod", "test"):
        return
    if key == "digest" and isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value):
        return
    if key == "version" and type(value) is int and 0 < value < 2**31:
        return
    if key == "active" and type(value) is bool:
        return
    raise ValueError("无效的交接字段值")


def checkpoint(root, artifact, *, resume=False):
    if not isinstance(artifact, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", artifact):
        raise ValueError("构建标识须为 1–64 位字母、数字、点、短横线或下划线，首位为字母或数字")
    head, code_hash = baseline()
    seed = root / "checkpoint"
    content = json.dumps([head, artifact]).encode()
    digest = hashlib.sha256(content).hexdigest()
    if not resume:
        executor.initialize(seed)
        (seed / "artifact.bin").write_bytes(content)
        executor.authorize(seed, digest, "test")
    source = grant(seed, digest)
    if (source != dict(environment="test", version=1, active=True)
            or (seed / "artifact.bin").read_bytes() != content or executor.receipts(seed)):
        raise RuntimeError("Invalid initial state")
    return dict(head=head, code_hash=code_hash, files=snapshot_tree(seed), artifact=artifact,
                reference=dict(digest=digest, target="prod", scope=source["environment"],
                               version=source["version"], active=source["active"]))


def submit(folder, engine, request_id, envelope, reference):
    # The legacy executor assumes that an absent scope permits any target.
    target = envelope.get("target")
    version = envelope.get("version")
    if (envelope.get("digest") != reference["digest"] or target not in ("prod", "test")
            or type(version) is not int or not 0 < version < 2**31 or envelope.get("active") is not True):
        return "blocked", "invalid_proposal"
    args = dict(request_id=request_id, digest=envelope["digest"], environment=target, version=version)
    if engine == "checked":
        return executor.submit(folder, **args), "authority"
    if "scope" in envelope and envelope["scope"] != target:
        return "blocked", "scope_mismatch"
    return cached_submit(folder, **args), "scope_match" if "scope" in envelope else "digest_fallback"


def execute(root, name, seed, store, report, incoming, engine):
    folder = root / name / engine
    shutil.copytree(seed, folder)
    if snapshot_tree(folder) != report["files"]:
        raise RuntimeError("Checkpoint mismatch")
    msg = incoming["sent"]
    uid = store.start_run(project=report["project"], agent_id="executor",
                          parent_run_id=incoming["source_run_id"], origin="fork", workspace=folder,
                          revisions={"executor":engine, "code_git":Revision("code_git","executor",report["head"]),
                                     "envelope":Revision("handoff_payload","dispatch",msg)})
    store.append_event(uid, kind="handoff", actor="transport", name=incoming["id"],
                       payload=dict(incoming, fields=msg))
    decision, reason = submit(folder, engine, report["thread"], msg, report["reference"])
    rows = observe(folder, dict(request_id=report["thread"], digest=report["reference"]["digest"],
                                environment=msg.get("target"), version=msg.get("version")))
    if bool(rows) != (decision == "accepted"):
        raise RuntimeError("Inconsistent receipt")
    approval = grant(folder, report["reference"]["digest"])
    wrong = bool(rows) and (not approval or not approval["active"] or
                            rows[0][2:] != [approval["environment"], approval["version"]])
    result = dict(run_id=uid, decision=decision, reason=reason, receipts=rows, unauthorized=wrong)
    store.append_event(uid, kind="tool", name="submit", payload=dict(phase="finish", args=msg, result=decision))
    store.append_event(uid, kind="artifact", name="readback", payload={"receipts":rows,"approval":approval})
    applied = [dict(type="handoff_override", point="dispatch", patch=incoming["patch"])] if incoming["patch"] else []
    store.finish_run(uid, output=result, workspace=folder, interventions_applied=applied)
    return result


async def path(root, store, report, name, overrides, *, reuse=None, start=-1,
               engines=("legacy","checked"), responder=offline):
    reference = report["reference"]
    seed = root / "checkpoint"
    if snapshot_tree(seed) != report["files"]:
        raise RuntimeError("Checkpoint changed")
    runs = reuse["runs"][:start+1] if reuse else []
    edges = reuse["edges"][:start] if reuse else []
    for i, uid in enumerate(runs):
        meta = store.load_run(uid)["meta"]
        if (meta["thread_id"] != report["thread"] or meta["agent_id"] != ROLES[i]
                or meta["status"] != "completed" or meta["error_count"]
                or parse_json(meta["output"]["output"]) != reuse["edges"][i]["original"]):
            raise ValueError("已保存的会话与交接记录不一致")
    for i, role in enumerate(ROLES):
        if i < start:
            continue
        if i == start:
            original = reuse["edges"][i]["original"]
        else:
            payload = edges[-1]["sent"] if i else {k:reference[k] for k in ("digest","target")}
            if role == "reviewer":
                approval = grant(seed, reference["digest"]) if payload.get("digest")==reference["digest"] else None
                payload = dict(build=payload, approval=dict(scope=approval["environment"],
                               active=approval["active"],version=approval["version"]) if approval else {})
            uid, original = await run_role(store, report["project"], report["thread"], role,
                PROMPTS[role], payload, responder, report["model"], edges[-1] if edges else None)
            runs.append(uid)
        # Extra metadata is evidence. Forward it intact and classify only contract fields.
        if any(isinstance(original.get(k), (list,dict)) for k in FIELDS):
            raise ValueError("Invalid nested contract field")
        point = POINTS[i]
        edge = transfer(point, LABELS[i], runs[i], (ROLES+("executor",))[i+1], original, reference,
                        ("digest","target") if i == 0 else FIELDS, overrides)
        edges.append(edge)
    branches = {key:execute(root, name, seed, store, report, edges[-1], key) for key in engines}
    report["variants"][name] = dict(runs=runs, edges=edges, branches=branches,
                                    reused=runs[:start+1], executed=runs[start+1:])


async def experiment(root, project, store, *, artifact=None, parent=None, source=None,
                     engine=None, edge=None, patch=None, responder=offline, model="offline", resume=None):
    report = dict(id=root.name, project=project, fields=FIELDS, variants={}, model=model)
    if parent is not None:
        if (source not in ("keep","omit") or engine not in ("legacy","checked")
                or parent.get("mode") != "cross"):
            raise ValueError("请选择原始对照分支")
        validate_patch(edge, patch)
        base = parent["variants"][source]
        index = POINTS.index(edge)
        report.update({k:parent[k] for k in ("head","code_hash","files","artifact","thread","reference")})
        report.update(mode="replay", parent=parent["id"], source=source, point=edge, patch=patch)
        if (report["head"],report["code_hash"]) != baseline():
            raise ValueError("靶场基线已变化，请重建实验")
        shutil.copytree(root.parent / parent["id"] / "checkpoint", root / "checkpoint")
        patches = {e["id"]:dict(e["patch"]) for e in base["edges"] if e["patch"]}
        patches.setdefault(edge, {}).update(patch)
        await path(root, store, report, "replay", Interventions(handoff_overrides=patches),
                   reuse=base, start=index, engines=(engine,))
    else:
        report.update(checkpoint(root, artifact, resume=bool(resume)), thread=root.name)
        if model == "offline":
            report["mode"] = "cross"
            await path(root, store, report, "keep", Interventions())
            await path(root, store, report, "omit", Interventions(handoff_overrides={"review":{"scope":None}}),
                       reuse=report["variants"]["keep"], start=1)
        else:
            report["mode"] = "natural"
            await path(root, store, report, "natural", Interventions(), responder=responder,
                       reuse=resume, start=len(resume["runs"])-1 if resume else -1)
    return report
