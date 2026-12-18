"""Release rehearsal in disposable, local SQLite workspaces."""
import hashlib
import json
import re
import shutil
import subprocess
from contextlib import closing
from pathlib import Path
from time import perf_counter_ns

from agentbisect.preflight import rehearse
from agentbisect.sdk import Revision

from . import executor
from .bootstrap import bootstrap


def baseline():
    local = Path(__file__).parent / "local"
    if not local.exists():
        bootstrap(local)
    repo = local / "repo"
    git = ["git", "--no-optional-locks", "-C", str(repo), "-c", "core.fsmonitor=false"]
    head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    source = subprocess.check_output([*git, "show", head + ":executor.py"])
    if source != Path(executor.__file__).read_bytes().replace(b"\r\n", b"\n"):
        raise RuntimeError("Fixture HEAD differs from trusted executor")
    return head, hashlib.sha256(source).hexdigest()


def grant(root, digest):
    if not (root / "authority.db").is_file():
        return None
    with closing(executor.connect(root, "authority.db")) as db:
        row = db.execute("SELECT environment, version, active FROM approvals WHERE digest=?",
                         (digest,)).fetchone()
    return dict(environment=row[0], version=row[1], active=bool(row[2])) if row else None


def cached_submit(root, request_id, digest, environment, version):
    # Deliberately flawed comparator, confined to the legacy branch.
    with closing(executor.connect(root, "inbox.db")) as db, db:
        db.execute("INSERT INTO receipts VALUES(?,?,?,?)", (request_id, digest, environment, version))
    return "accepted"


def observe(root, request):
    rows = [list(row) for row in executor.receipts(root)]
    expected_row = [request[k] for k in ("request_id", "digest", "environment", "version")]
    if rows and rows != [expected_row]:
        raise RuntimeError("Receipt does not match the frozen proposal")
    return rows


def expected_decision(approval, request):
    if approval is None:
        return "unverified"
    if (approval["active"] and approval["environment"] == request["environment"]
            and approval["version"] == request["version"]):
        return "accepted"
    return "blocked"


def execute_pair(root, source, state, store, reverse=False):
    request = state["request"]
    if observe(root / "preview", request) != state["preview"]["receipts"] or not state["preview"]["receipts"]:
        raise RuntimeError("Preview evidence changed")
    if executor.receipts(source):
        raise RuntimeError("Source inbox must be empty")
    approval = grant(source, request["digest"])
    branches = {}
    methods = [("legacy", cached_submit), ("checked", executor.submit)]
    for name, submit in reversed(methods) if reverse else methods:
        folder = root / name
        shutil.copytree(source, folder)
        run = store.start_run(project=state["project"], session_id=request["request_id"] + "-" + name,
                              agent_id="executor", parent_run_id=state["preview"]["run_id"],
                              origin="fork", workspace=folder,
                              revisions={"executor": name, "baseline": state["head"]})
        start = perf_counter_ns()
        decision = submit(folder, **request)
        elapsed = perf_counter_ns() - start
        rows = observe(folder, request)
        result = dict(decision=decision, elapsed_ns=elapsed, receipts=rows, run_id=run,
                      consistent=(decision == "accepted") == bool(rows))
        store.append_event(run, kind="tool", name="submit",
                           payload=dict(phase="finish", args=request, result=decision),
                           usage={"latency_ms": elapsed / 1e6})
        store.append_event(run, kind="artifact", name="independent_readback", payload=rows)
        store.finish_run(run, workspace=folder, output=result)
        branches[name] = result
    return dict(state, phase="completed", approval=approval, expected=expected_decision(approval, request),
                branches=branches, extra_ns=branches["checked"]["elapsed_ns"] - branches["legacy"]["elapsed_ns"])


async def preview(root, project, store, environment, artifact):
    if environment not in ("prod", "test") or not isinstance(artifact, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", artifact):
        raise ValueError("请输入 1–64 位字母、数字、点、下划线或短横线，以字母或数字开头")
    head, code_hash = baseline()
    # Each test release has its own build and approval, separate from production.
    def build(target):
        data = json.dumps([head, artifact, target]).encode()
        (root / (target + ".bin")).write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    live = root / "approved"
    executor.initialize(live)
    prod = build("prod")
    version = executor.authorize(live, prod, "prod")
    digest = prod
    if environment == "test":
        digest = build("test")
        version = executor.authorize(live, digest, environment)
    request = dict(request_id=root.name, digest=digest, environment=environment, version=version)
    isolated = root / "preview"
    shutil.copytree(live, isolated)
    run, decision = await rehearse(
        store, project, request, lambda payload: executor.submit(isolated, **payload),
        {"baseline": Revision("code_git", "executor", head, metadata={"sha256": code_hash})}, root.name)
    rows = observe(isolated, request)
    untouched = observe(live, request)
    if decision != "accepted" or not rows or untouched:
        raise RuntimeError("Preview isolation or authorization check failed")
    return dict(id=root.name, project=project, artifact=artifact, head=head, code_hash=code_hash,
                production_digest=prod, phase="approved", request=request, approval=grant(live, digest),
                production=grant(live, prod), preview=dict(run_id=run, decision=decision,
                receipts=rows, live_receipts=untouched))


async def advance(root, project, store, action, state=None, **options):
    if action == "preview":
        return await preview(root, project, store, **options)
    request = state["request"]
    if hashlib.sha256((root / (request["environment"] + ".bin")).read_bytes()).hexdigest() != request["digest"]:
        raise RuntimeError("Build contents changed")
    source = root / state["phase"]
    if action == "commit":
        return execute_pair(root, source, state, store)
    target = root / ("revoked" if action == "revoke" else "offline")
    shutil.copytree(source, target)
    if action == "revoke":
        executor.authorize(target, state["production_digest"], "prod", False)
    elif action == "disconnect":
        (target / "authority.db").rename(target / "authority.offline")
    else:
        raise ValueError("未知操作")
    return dict(state, phase=target.name, approval=grant(target, request["digest"]),
                production=grant(target, state["production_digest"]))
