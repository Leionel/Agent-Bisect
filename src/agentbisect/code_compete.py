"""Review explicitly trusted Git revisions in fresh local workspaces."""
import json
import os
import platform
import sqlite3
import subprocess
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from . import offline
from .runs import Revision


def git(repo, *args, data=None):
    # No hooks, network remotes, or worktree checkout. Objects are read directly.
    env = {k: os.environ[k] for k in ("SystemRoot","WINDIR","PATH","TEMP","TMP") if k in os.environ}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               GIT_AUTHOR_NAME="Local lab", GIT_AUTHOR_EMAIL="lab@example.invalid",
               GIT_COMMITTER_NAME="Local lab", GIT_COMMITTER_EMAIL="lab@example.invalid",
               GIT_AUTHOR_DATE="2026-12-18T00:00:00Z", GIT_COMMITTER_DATE="2026-12-18T00:00:00Z")
    return subprocess.run(["git", "-C", str(repo), "-c", "core.hooksPath="+os.devnull,
        "-c","protocol.allow=never", "-c","protocol.file.allow=always", *args],
        input=data, env=env, capture_output=True, check=True, timeout=20).stdout


def revisions(folder, source, baseline, filename, variants):
    repo = folder/"commits.git"
    git(folder, "clone", "-q", "--bare", "--no-local", str(source.resolve()), str(repo))
    if git(repo,"rev-parse","HEAD").decode().strip() != baseline:
        raise ValueError("靶场版本已变化，请重新评审")
    if git(repo,"ls-tree","--name-only",baseline).decode().splitlines() != [filename]:
        raise ValueError("当前评审器只接受已登记的单文件靶场")
    refs = {"base": baseline}
    for name, data in variants.items():
        blob = git(repo,"hash-object","-w","--stdin",data=data).decode().strip()
        tree = git(repo,"mktree",data=f"100644 blob {blob}\t{filename}\n".encode()).decode().strip()
        head = git(repo,"commit-tree",tree,"-p",baseline,"-m","Local trial "+name).decode().strip()
        git(repo,"update-ref","refs/heads/"+name,head)
        refs[name] = head
    result = {}
    for name, head in refs.items():
        code = git(repo,"show",f"{head}:{filename}")
        diff = git(repo,"diff","--no-ext-diff",baseline,head,"--",filename).decode("utf8")
        result[name] = (head, code, diff)
    return result


TEST = '''"""Select an included commit with AGENTBISECT_CANDIDATE, e.g. version, scope or both."""
import json
import os
from pathlib import Path
import pytest
from offline import execute, digest
import contract

ROOT = Path(__file__).resolve().parent
SPEC = json.loads((ROOT/"suite.json").read_bytes())
NAME = os.environ.get("AGENTBISECT_CANDIDATE", "both")


@pytest.mark.parametrize("case", SPEC["order"])
def test_delivery(tmp_path, case):
    spec = SPEC["commits"][NAME]
    code = (ROOT/"candidates"/(NAME+".py")).read_bytes()
    assert digest(code) == spec["sha256"]
    for file, checksum in SPEC["judge"].items():
        assert digest((ROOT/file).read_bytes()) == checksum
    row = contract.evaluate(tmp_path, SPEC["artifact"], case,
        lambda root, args: execute(root,code,SPEC["entry"],args), SPEC["additional"])
    assert row["intact"]
    assert (row["decision"], row["receipts"]) == (row["expected"], row["expected_rows"]), row
'''


def compete(folder, store, project, artifact, contract, candidates, order, entry, labels, additional=None):
    """Use exactly the same inputs and rule module for all candidates, including the base."""
    judge = {"offline.py":Path(offline.__file__).read_bytes(), "contract.py":Path(contract.__file__).read_bytes(),
             "test_review.py":TEST.encode()}
    hashes = {path:offline.digest(data) for path,data in judge.items()}
    commits = {k:dict(head=head,sha256=offline.digest(code)) for k,(head,code,_) in candidates.items()}
    if set(order) != set(contract.CASES) or len(order) != len(set(order)):
        raise ValueError("评审用例集不完整")
    additional = additional or {}
    if set(additional) & set(order):
        raise ValueError("补充用例与原条件重名")
    order = order + list(additional)
    suite = dict(artifact=artifact,entry=entry,judge=hashes,commits=commits,order=order,additional=additional)
    cases = {k:contract.CASES[k][:2] for k in contract.CASES}
    cases.update({k:[v["label"],"memory"] for k,v in additional.items()})
    result = {k:dict(**commits[k], label=labels[k], diff=diff, cells={})
              for k,(_,_,diff) in candidates.items()}
    report = dict(artifact=artifact, project=project, head=candidates["base"][0], candidates=result,
                  order=order, cases=cases, judge=hashes,
                  runtime=platform.python_version(), platform=platform.system())
    for key in order:
        for name,(head,code,_) in candidates.items():
            root = folder/"trials"/name/key
            root.mkdir(parents=True)
            def invoke(work, args):
                return offline.execute(work, code, entry, args)
            uid = store.start_run(project=project, agent_id="code-review", origin="replay",
                    thread_id=folder.name, revisions={"code":Revision("code_git","candidate",head),
                                                      "judge":hashes, "case":key})
            try:
                row = contract.evaluate(root, artifact, key, invoke, additional)
                store.append_event(uid,kind="tool",name=entry,payload=dict(args=row["request"],result=row["decision"]))
                store.append_event(uid,kind="artifact",name="readback",payload=row)
                store.finish_run(uid,output=row,workspace=root)
            except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
                row = dict(passed=None, error=str(exc), receipts=None)
                store.finish_run(uid,status="failed",error_count=1,output=row)
            result[name]["cells"][key] = dict(row,run_id=uid)
    for candidate in result.values():
        values = [cell["passed"] for cell in candidate["cells"].values()]
        candidate["verdict"] = "fail" if False in values else "unknown" if None in values else "pass"
        candidate["passed"] = values.count(True)
    with ZipFile(folder/"tests.zip", "x", compression=ZIP_DEFLATED) as z:
        for path,data in judge.items():
            z.writestr(path,data)
        for key,(_,code,_) in candidates.items():
            z.writestr(f"candidates/{key}.py",code)
        z.writestr("suite.json",json.dumps(suite,indent=2))
    report["export_sha256"] = offline.digest((folder/"tests.zip").read_bytes())
    return report
