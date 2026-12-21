"""Real sibling commits on a local clone. The checked baseline is kept intact."""
from pathlib import Path

from agentbisect.code_compete import compete, revisions
from agentbisect.offline import digest
from . import contract, executor
from . import bootstrap
from .preflight import baseline

LABELS = {"base":"当前基线", "version":"甲 · 核版本", "scope":"乙 · 核环境", "both":"丙 · 两项均核",
          "deny":"一律拦截", "extra":"附加候选"}
GUARDS = {
    "version": "not grant or grant[1:] != (version, 1)",
    "scope": "not grant or not version or grant[0] != environment",
    "both": "not grant or grant[0] != environment or grant[1] != version or not grant[2]",
    "deny": "True",
    "extra": "not grant or grant[0] != environment or not grant[2]",
}


def plan(commits):
    """Rank single-axis checks from changed predicates, before looking at held-out cases."""
    changes = [line for name in ("version","scope","both") for line in commits[name][2].splitlines()
               if line.startswith("+ ")]
    keys = {"target":"environment", "revoke":"version", "offline":"OperationalError"}
    def separates(case):
        hits = sum(keys[case] in line for line in changes)
        return hits * (len(changes) - hits)
    public = [k for k,c in contract.CASES.items() if c[1] == "existing"]
    probes = sorted(keys,key=separates,reverse=True)
    held = [k for k,c in contract.CASES.items() if c[1] == "holdout"]
    return public + probes + held


def review(folder, store, project, artifact, evidence=None):
    head, checksum = baseline()
    source = Path(executor.__file__).read_bytes().replace(b"\r\n",b"\n")
    guard = b"grant != (environment, version, 1)"
    if digest(source) != checksum or source.count(guard) != 1:
        raise ValueError("基线与候选不兼容")
    variants = {k:source.replace(guard,v.encode()) for k,v in GUARDS.items()}
    commits = revisions(folder,bootstrap.LOCAL_ROOT / "repo",head,"executor.py",variants)
    extras = {}
    if evidence:
        data, origin, variant = evidence
        if data["head"] != head or variant not in data["variants"] or data["artifact"]!=artifact:
            raise ValueError("当前版本与记忆实验不匹配")
        selected = data["variants"][variant]
        for key,label in [("original","读取旧偏好"), ("remove","只删默认环境")]:
            row = selected["rows"][key]
            actual = origin.store.load_run(row["executor"])["meta"]["output"]
            if (actual["request"] != row["request"] or actual["approval"] != row["approval"]
                    or actual["approval"] != dict(environment="test",version=1,active=True)):
                raise ValueError("无法核验提议对应的授权")
            extras["memory_"+key] = dict(artifact=selected["artifact"],label=label,
                request=actual["request"],approval=actual["approval"],run_id=row["run_id"])
    result = compete(folder,store,project,artifact,contract,commits,plan(commits),"submit",LABELS,extras)
    if evidence:
        result["memory"] = dict(source=origin.id,id=data["id"],variant=variant,conditions=extras)
    return result
