"""Loopback workbench. Each experiment forks a frozen openJiuwen checkpoint."""
import asyncio
import base64
from io import BytesIO
from contextlib import asynccontextmanager
from inspect import iscoroutinefunction
from hashlib import sha256
import csv
import json
import logging
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from starlette.applications import Starlette
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route
from starlette.concurrency import run_in_threadpool
from starlette.staticfiles import StaticFiles

from .artifacts import scrub_container_artifact
from .behavior_memory import BehaviorMemoryStore, BehaviorRule
from .bisect_git import bisect_commits, make_script_predicate
from .bundle import render_incident_html
from .chaos import run_chaos_suite, run_demo_chaos_suite
from .checkpoint import Store, local_path, write_json
from .ci_gate import render_ci_template, run_ci_gate, run_doctor, run_quickstart
from .diagnose import audit_run, investigate_manifest
from .folder_snapshots import FolderSnapshotStore
from .handoff import SUITES, Office, Releases, Tickets, capture
from .intake import draft_manifest, scan_repo
from .investigator import InvestigationStore, investigation_digest, run_investigation
from .operators import execute_artifact_deep_scan
from .parts import inspect
from .patch_compete import GateCase, PatchCandidate, compete_patches
from .postmortem import build_unified_postmortem
from .pipeline import evaluate_asi09_rubber_stamp_guard
from .regression_suite import RegressionSuiteRunner
from .runner import GenericRunner, Manifest, load_callable
from .runs import Interventions, diff_runs, _write_json
from .sanitize import sanitize_path, sanitize_payload, sanitize_text, scan_for_secrets, scan_prompt_injection, strip_zero_width
from .checkpoint_fork import run_checkpoint_fork
from .shadow_replay import ShadowDryRunLedger, simulate_time_travel_fork
from .step_bisect import bisect_steps
from .swarm_bridge import import_swarm_trajectory_archive
from .trace import _copy_isolated, trace_script
from .workspace import Source, experiment, frozen_workspace, input_preview
from . import assistant
from .tracking import Tracker, INTERVAL
from .folder_picker import pick_folder

HERE = Path(__file__).parent
PROJECTS = {adapter.name: adapter for adapter, _ in SUITES}
FILES = {"release": "release.zip", "office": "recipient.pptx", "tickets": "events.json"}
REPORT = "experiment.json"
CONTRACT = "handoff.contract.json"


class _WorkbenchFiles(StaticFiles):
    """Revalidate module imports together, including on a 304 response."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if path in ("", ".") or path.endswith((".html", ".js", ".css")):
            response.headers["Cache-Control"] = "no-cache"
        return response


def load(path):
    return json.loads(path.read_bytes())


def edit_entries(work, east):
    """Change one cohort before statistics. Keep the internal audit consistent."""
    source = work/"data/registration.csv"
    with source.open(encoding="utf8", newline="") as f:
        header, *rows = csv.reader(f)
    other = [row for row in rows if not row[2].startswith("Q-REGRESSION-0-0-")]
    with source.open("w", encoding="utf8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        for i in range(east):
            writer.writerow([*rows[0][:2], f"Q-REGRESSION-0-0-{i}"])
        writer.writerows(other)


def details(adapter, work):
    if adapter is Tickets:
        return dict(events=load(work/"events.json"))
    if adapter is Releases:
        return dict(approval=load(work/"approval.json"),
                    build=sorted(p.name for p in (work/"build").iterdir()))
    blob = (work/"recipient.pptx").read_bytes()
    doc = inspect(blob, "Q-REGRESSION")
    return dict(book=doc["books"][0], comments=inspect(blob, "PRIVATE-REVIEW")["hits"],
                series=doc["charts"][0]["series"], sha256=doc["sha256"])


def regression(folder, adapter, case, trials, key, east):
    failed = {p: t["issues"] for p, t in trials.items()}
    spec = dict(**adapter.contract, source=key, covered=[case],
                missing=[c for c in adapter.cases if c != case],
                decisions={p: "reject" if issues else "review" for p, issues in failed.items()},
                evidence={case: failed})
    if adapter is Office:
        spec.update(east=east)
    contract = dict(version=1, approval="draft", projects={adapter.name: spec})
    write_json(folder/CONTRACT, contract)
    with ZipFile(folder/"regression.zip", "w", compression=ZIP_DEFLATED) as out:
        out.write(folder/CONTRACT, CONTRACT)
        out.write(HERE/"sandbox.py", "sandbox.py")
        out.write(HERE/"export_checks.py", "test_bisect_handoff.py")
        if adapter is Office:
            out.write(folder/"internal.xlsx", f"{case}-internal.xlsx")
            for policy, t in trials.items():
                out.write(folder/t["file"], f"{case}-{policy}.pptx")
    return spec


class Bench:
    def __init__(self, root):
        self.root = local_path(root)
        self.sources = {}
        self.writer = asyncio.Lock()

    async def run(self, project, case, east=2, previous=None):
        if not isinstance(project, str) or project not in PROJECTS:
            raise ValueError("请选择有效的项目")
        adapter = PROJECTS[project]
        if case not in adapter.cases or type(east) is not int or not 0 <= east <= 99:
            raise ValueError("请检查场景和分区人数")
        if adapter is not Office and east != 2:
            raise ValueError("仅办公项目可以改数")
        async with self.writer:
            if previous is not None:
                if not isinstance(previous, str) or not re.fullmatch("[a-f0-9]{32}", previous):
                    raise ValueError("Invalid run")
                archived = load(self.root/previous/REPORT)
                if archived["project"] != project:
                    raise ValueError("Wrong project")
                key = archived["checkpoint"]
                if not re.fullmatch("[a-f0-9]{64}", key):
                    raise ValueError("Invalid source checkpoint")
                base, = (self.root/"bases").glob("*/store/checkpoints/" + key)
                store = Store(base.parents[1])
                parent = store.verify(key)["session_id"]
            else:
                if project not in self.sources:
                    self.sources[project] = await capture(adapter, self.root/"bases"/uuid4().hex)
                store, key, parent = self.sources[project]
            uid = uuid4().hex
            folder = self.root/uid
            folder.mkdir()
            trials = {}
            for policy in adapter.policies:
                branch = await store.fork(key, branch_root=folder/"forks")
                work = branch.workspace
                if adapter is Office:
                    edit_entries(work, east)
                adapter.run(branch, policy, case)
                result = adapter.read(branch)
                issues = (adapter.check(result, case, east=east) if adapter is Office
                          else adapter.check(result, case))
                item = work/FILES[project]
                name = f"{policy}-{item.name}" if item.is_file() else None
                if name:
                    shutil.copyfile(item, folder/name)
                if adapter is Office and policy == "rebuild":
                    shutil.copyfile(work/"internal.xlsx", folder/"internal.xlsx")
                trial = dict(session=branch.runtime.sid, issues=issues, observed=result,
                             file=name, **details(adapter, work))
                write_json(branch.root/"observation.json", trial)
                trials[policy] = trial
            store.verify(key)
            spec = regression(folder, adapter, case, trials, key, east)
            data = dict(id=uid, project=project, case=case, east=east, checkpoint=key, parent=parent,
                        created=datetime.now().astimezone().isoformat(timespec="seconds"),
                        trials=trials, contract=spec)
            write_json(folder/REPORT, data)
            return data

    def history(self):
        files = sorted(self.root.glob("*/" + REPORT), key=lambda f: f.stat().st_mtime_ns, reverse=True)
        for f in files[:100]:
            if re.fullmatch("[a-f0-9]{32}", f.parent.name):
                try:
                    data = load(f)
                    yield {k: data[k] for k in ("id", "project", "case", "created", "east", "checkpoint")}
                except (OSError, KeyError, TypeError, ValueError):
                    continue


def _resource(name):
    source = HERE.parents[1] / name
    return source if source.exists() else Path.cwd() / name


def _discover_manifests(manifests_root, filename="agentbisect.yaml"):
    roots = []
    if manifests_root is not None:
        roots.append(Path(manifests_root))
    else:
        default_examples = _resource("examples")
        if default_examples.is_dir():
            roots.append(default_examples)
    found = {}
    for base in roots:
        if not base.is_dir():
            continue
        for yml in sorted(base.glob("*/" + filename)):
            try:
                m = Manifest.load(yml)
                found[m.project] = m
            except Exception:
                continue
    return found


def create_app(root, *, manifests_root=None, env_file=None, archive=None, case=None, worktrees=None,
               evidence=None, _source=None):
    bench = Bench(root)
    current = _source or Source(root)
    sdk_store = current.store
    sources = {current.id: current}
    for directory in evidence or []:
        directory = Path(directory).resolve(strict=True)
        if (not directory.is_dir() or directory.is_relative_to(current.root)
                or current.root.is_relative_to(directory)):
            raise ValueError("归档与当前工作区必须使用独立目录")
        item = Source(directory, archived=True)
        sources[item.id] = item
    manifests = _discover_manifests(manifests_root)
    labs = {name: _discover_manifests(manifests_root, name + ".yaml") for name in ("review","memory")}
    relays = _discover_manifests(manifests_root, "relay.yaml")
    relay_root = Path(root).resolve() / "relay"
    adapters = _discover_manifests(manifests_root, "preflight.yaml")
    archive_root = Path(root).resolve() / "preflight"
    default_env = Path(env_file) if env_file is not None else _resource(".env")
    inv_store = InvestigationStore(sdk_store.root)

    def _guard_post(request):
        if _source:
            return JSONResponse({"error":"归档只读"}, 403)
        origin = request.headers.get("origin")
        if (request.headers.get("x-agentbisect") != "workbench"
                or origin and origin != "http://" + request.headers["host"]):
            return JSONResponse({"error": "请从本机工作台运行"}, 403)
        return None

    async def run(request):
        if blocked := _guard_post(request):
            return blocked
        body = await request.body()
        if len(body) > 1024:
            return JSONResponse({"error": "请求过长"}, 413)
        try:
            args = json.loads(body)
            if not isinstance(args, dict) or set(args)-{"previous"} != {"project", "case", "east"}:
                raise ValueError()
            data = await bench.run(**args)
        except (TypeError, ValueError):
            return JSONResponse({"error": "请检查项目、场景和人数（0–99）"}, 400)
        except Exception:
            logging.exception("Sandbox run failed")
            return JSONResponse({"error": "沙箱复跑失败，请检查终端日志与检查点完整性"}, 500)
        return JSONResponse(data)

    async def history(request):
        return JSONResponse(list(bench.history()))

    async def artifact(request):
        uid, name = request.path_params["uid"], request.path_params["name"]
        names = {REPORT, CONTRACT, "internal.xlsx", "regression.zip"}
        names.update(f"{p}-{FILES[k]}" for k, a in PROJECTS.items() for p in a.policies)
        if name in names and re.fullmatch("[a-f0-9]{32}", uid):
            path = bench.root/uid/name
            if path.is_file() and path.resolve().is_relative_to(bench.root):
                return FileResponse(path, filename=None if name == REPORT else name,
                                    headers={"Cache-Control": "no-store"})
        return JSONResponse({"error": "运行记录不存在"}, 404)

    async def experiments(request):
        from .demo import selfcheck
        from .compete import compete
        from .investigate import investigate

        available = {"selfcheck": True, "investigate": bool(archive),
                     "compete": bool(case and len(worktrees or []) == 2)}
        if request.method == "GET":
            return JSONResponse(available)
        blocked = _guard_post(request)
        if blocked is not None:
            return blocked
        name = request.path_params["name"]
        if not available.get(name):
            return JSONResponse({"error": "请在启动时指定归档和候选目录"}, 400)
        uid = uuid4().hex
        output = bench.root / "experiments" / uid
        output.parent.mkdir(exist_ok=True)
        try:
            async with bench.writer:
                if name == "selfcheck":
                    data = await selfcheck(output)
                    result = {key: data[key]["outcome"] for key in ("continuous", "rebuilt")}
                elif name == "investigate":
                    data = await investigate(archive, output, 3)
                    result = dict(status=data["watcher"]["status"], cost=data["cost"])
                else:
                    data = await compete(case, worktrees, output)
                    result = dict(calibrated=data["calibration"]["passed"])
        except Exception:
            logging.exception("Experiment failed")
            return JSONResponse({"error": "复跑失败，请检查本地归档和终端日志"}, 500)
        return JSONResponse(dict(result=result, report=f"/api/experiments/{uid}/report"))

    async def experiment_report(request):
        uid = request.path_params["uid"]
        if re.fullmatch("[a-f0-9]{32}", uid):
            path = bench.root / "experiments" / uid / "report.json"
            if path.is_file():
                return FileResponse(path, filename=f"{uid}.json")
        return JSONResponse({"error": "报告不存在"}, 404)

    def relay_record(uid):
        if not isinstance(uid, str) or not re.fullmatch("[a-f0-9]{32}", uid):
            raise FileNotFoundError()
        return load(relay_root / uid / "report.json")

    async def relay(request):
        if request.method == "GET":
            if "uid" in request.path_params:
                try:
                    return JSONResponse(relay_record(request.path_params["uid"]))
                except (OSError, ValueError):
                    return JSONResponse({"error":"找不到交接记录"}, 404)
            paths = sorted(relay_root.glob("*/report.json"), key=lambda p:p.stat().st_mtime_ns, reverse=True)
            observations = []
            for path in sorted((relay_root / "observations").glob("*.json"))[:30]:
                record = load(path)
                if record.get("mode") == "natural" and record.get("project") in relays:
                    observations.append(record)
            return JSONResponse(dict(projects=list(relays), observations=observations, history=[
                {k:r[k] for k in ("id", "project", "artifact", "mode")}
                for r in map(load, paths[:50]) if r["mode"] == "cross"]))
        blocked = _guard_post(request)
        if blocked is not None:
            return blocked
        body = await request.body()
        if len(body) > 2048:
            return JSONResponse({"error":"请求过长"}, 413)
        try:
            args = json.loads(body)
            replay = request.url.path.endswith("/replay")
            keys = {"id","source","engine","edge","patch"} if replay else {"project","artifact"}
            if not isinstance(args, dict) or set(args) != keys:
                raise ValueError("交接参数不完整或包含未知字段")
            async with bench.writer:
                if replay:
                    args["parent"] = relay_record(args.pop("id"))
                    project = args["parent"]["project"]
                else:
                    project = args.pop("project")
                if not isinstance(project, str) or project not in relays:
                    raise ValueError("请选择已接入项目")
                folder = relay_root / uuid4().hex
                report = await load_callable(relays[project])(folder, project, sdk_store, **args)
                _write_json(folder / "report.json", report)
            return JSONResponse(report)
        except FileNotFoundError:
            return JSONResponse({"error":"交接记录或检查点缺失，请重新运行"}, 404)
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error":str(exc) or "参数无效"}, 400)
        except Exception:
            logging.exception("Relay failed")
            return JSONResponse({"error":"交接实验未完成，请检查记录及检查点完整性"}, 500)

    def preflight_record(uid):
        if not isinstance(uid, str) or not re.fullmatch("[a-f0-9]{32}", uid):
            raise FileNotFoundError()
        return load(archive_root / uid / "report.json")

    async def preflight_detail(request):
        try:
            return JSONResponse(preflight_record(request.path_params["uid"]))
        except (OSError, ValueError):
            return JSONResponse({"error": "找不到预演记录"}, 404)

    async def preflight(request):
        if request.method == "GET":
            paths = sorted(archive_root.glob("*/report.json"), key=lambda p: p.stat().st_mtime_ns,
                           reverse=True)
            return JSONResponse(dict(projects=list(adapters), history=[
                {k: row[k] for k in ("id", "project", "artifact", "phase")}
                for row in map(load, paths[:30])]))
        blocked = _guard_post(request)
        if blocked is not None:
            return blocked
        body = await request.body()
        if len(body) > 1024:
            return JSONResponse({"error": "请求过长"}, 413)
        try:
            args = json.loads(body)
            if not isinstance(args, dict) or args.get("project") not in adapters:
                raise ValueError("请先选择已接入的项目")
            project, op = args["project"], args.get("action")
            fields = {"environment", "artifact"} if op == "preview" else {"id", "phase"}
            if set(args) != {"action", "project"} | fields:
                raise ValueError("预演参数不完整或包含未知字段")
            async with bench.writer:
                if op == "preview":
                    folder = archive_root / uuid4().hex
                    options = {k: args[k] for k in fields}
                else:
                    state = preflight_record(args["id"])
                    if state["project"] != project or state["phase"] != args["phase"] or not (
                        op == "commit" and state["phase"] in ("approved", "revoked", "offline")
                        or op in ("revoke", "disconnect") and state["phase"] == "approved"
                    ):
                        return JSONResponse({"error": "这一步已完成或状态已变化，请刷新记录"}, 409)
                    folder = archive_root / state["id"]
                    options = {"state": state}
                advance = load_callable(adapters[project])
                report = await advance(folder, project, sdk_store, op, **options)
                _write_json(folder / (report["phase"] + ".json"), report)
                _write_json(folder / "report.json", report)
            return JSONResponse(report)
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc) or "参数无效"}, 400)
        except FileNotFoundError:
            return JSONResponse({"error": "记录或靶场文件缺失，请重新预演"}, 404)
        except Exception:
            logging.exception("Preflight failed")
            return JSONResponse({"error": "实验未完成，请检查终端日志并重新预演"}, 500)

    async def sdk_manifests(request):
        return JSONResponse([
            {
                "project": m.project,
                "description": m.description,
                "watches": m.watches,
                "tools": m.tools,
                "manifest": str(m.path),
            }
            for m in manifests.values()
        ])

    async def sdk_runs(request):
        project = request.query_params.get("project")
        runs = sdk_store.list_runs(project=project, limit=100)
        diag_dir = sdk_store.root / "diagnoses"
        diagnoses = []
        if diag_dir.is_dir():
            for p in sorted(diag_dir.glob("*.json"), key=lambda x: x.stat().st_mtime_ns, reverse=True)[:30]:
                try:
                    d = json.loads(p.read_text(encoding="utf-8"))
                    if project is None or d.get("project") == project:
                        diagnoses.append(d)
                except (OSError, ValueError):
                    continue
        return JSONResponse({"runs": runs, "diagnoses": diagnoses})

    async def sdk_run_detail(request):
        run_id = request.path_params["run_id"]
        try:
            loaded = sdk_store.load_run(run_id)
            audit = audit_run(sdk_store, run_id)
        except (OSError, ValueError):
            return JSONResponse({"error": "运行记录不存在"}, 404)
        return JSONResponse({**loaded, "audit": audit})

    async def sdk_diff(request):
        left_id = request.path_params["run_id"]
        right_id = request.path_params["other_id"]
        try:
            return JSONResponse(diff_runs(sdk_store, left_id, right_id))
        except (OSError, ValueError):
            return JSONResponse({"error": "无法比对这两条运行记录"}, 404)

    async def sdk_artifact(request):
        run_id = request.path_params["run_id"]
        stage = request.path_params["stage"]
        rel = request.path_params["rel_path"]
        try:
            target = sdk_store.artifact_path(run_id, stage, rel)
        except ValueError:
            return JSONResponse({"error": "非法产物路径"}, 400)
        if not target.is_file():
            return JSONResponse({"error": "产物文件不存在"}, 404)
        if request.query_params.get("preview") == "1":
            if target.stat().st_size > 256_000:
                return JSONResponse({"path": rel, "large": True, "size": target.stat().st_size})
            try:
                return JSONResponse({"path": rel, "text": target.read_text(encoding="utf-8")})
            except UnicodeDecodeError:
                return JSONResponse({"path": rel, "binary": True, "size": target.stat().st_size})
        return FileResponse(target, filename=target.name, headers={"Cache-Control": "no-store"})

    async def sdk_regression(request):
        uid = request.path_params["uid"]
        if re.fullmatch("[0-9a-f]{12}", uid):
            path = sdk_store.root / "regressions" / f"test_{uid}.py"
            if path.is_file():
                return FileResponse(path, filename=path.name)
        return JSONResponse({"error": "回归用例不存在"}, 404)

    async def sdk_investigate(request):
        blocked = _guard_post(request)
        if blocked is not None:
            return blocked
        try:
            args = json.loads(await request.body())
            project = args.get("project")
            mode = args.get("mode", "stub")
            if project not in manifests or mode not in ("stub", "live"):
                raise ValueError("无效的项目或运行模式")
            async with bench.writer:
                report = await investigate_manifest(
                    manifests[project].path,
                    sdk_store,
                    mode=mode,
                    env_file=default_env,
                )
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc) or "参数无效"}, 400)
        except Exception:
            logging.exception("SDK investigate failed")
            return JSONResponse({"error": "自主排查失败，请检查模型配置或终端日志"}, 500)
        return JSONResponse(report)

    async def sdk_fork(request):
        blocked = _guard_post(request)
        if blocked is not None:
            return blocked
        try:
            args = json.loads(await request.body())
            project = args.get("project")
            source_run_id = args.get("source_run_id")
            mode = args.get("mode", "stub")
            file_override = args.get("file_override")
            tool_arg_overrides = args.get("tool_arg_overrides") or {}
            if project not in manifests or mode not in ("stub", "live"):
                raise ValueError("无效的项目或运行模式")
            loaded = sdk_store.load_run(source_run_id)
            if loaded["meta"]["project"] != project:
                raise ValueError("运行记录与项目不匹配")
            stage = args.get("stage", "after")
            if stage not in ("before", "after"):
                raise ValueError("无效的快照阶段")
            src_ws = frozen_workspace(sdk_store, loaded["meta"], stage)
            if not isinstance(tool_arg_overrides, dict) or not all(isinstance(v, dict) for v in tool_arg_overrides.values()):
                raise ValueError("tool_arg_overrides 必须是对象")

            def _mut(ws: Path):
                if isinstance(file_override, dict) and file_override.get("path"):
                    rel = str(file_override["path"])
                    dest = (ws / rel).resolve()
                    if not dest.is_relative_to(ws.resolve()):
                        raise ValueError("文件路径越界")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(str(file_override.get("content", "")), encoding="utf-8")
                    return {"file": rel, "edited": True}
                return None

            runner = GenericRunner(manifests[project], sdk_store)
            async with bench.writer:
                forked = await runner.execute(
                    source_workspace=src_ws,
                    mutator=_mut if file_override else None,
                    mode=mode,
                    parent_run_id=source_run_id,
                    origin="fork",
                    interventions=Interventions(tool_arg_overrides=tool_arg_overrides) if tool_arg_overrides else None,
                    env_file=default_env,
                    tag="manual-fork",
                )
            diff = diff_runs(sdk_store, source_run_id, forked["run_id"])
            detail = sdk_store.load_run(forked["run_id"])
            audit = audit_run(sdk_store, forked["run_id"])
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc) or "分叉参数无效"}, 400)
        except Exception:
            logging.exception("SDK fork failed")
            return JSONResponse({"error": "检查点分叉运行失败，请查看终端日志"}, 500)
        return JSONResponse({"run": detail, "audit": audit, "diff": diff})

    def lab_location(request):
        kind = request.path_params["kind"]
        if kind not in labs:
            raise ValueError("未知实验类型")
        uid = request.path_params.get("uid", uuid4().hex)
        if not re.fullmatch("[a-f0-9]{32}",uid):
            raise ValueError("无效实验编号")
        return kind, current.root/"labs"/kind/uid

    async def start_lab(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            kind, folder = lab_location(request)
            raw = await request.body()
            if len(raw)>2048:
                raise ValueError("请求过长")
            body = json.loads(raw)
            reference = None
            if kind=="review" and isinstance(body,dict) and "memory" in body:
                from .memory_lab import verified
                ref = body.pop("memory")
                if not isinstance(ref,dict) or set(ref)!={"source","id","variant"} or not all(
                        isinstance(value,str) for value in ref.values()):
                    raise ValueError("请指定记忆实验和分支")
                source = sources.get(ref["source"])
                if source is None or not re.fullmatch("[a-f0-9]{32}",ref["id"]):
                    raise ValueError("无法确认记忆实验来源")
                parent = source.root/"labs"/"memory"/ref["id"]
                if not (parent/"report.json").is_file():
                    raise ValueError("找不到原记忆实验")
                data = load(parent/"report.json")
                if (data.get("project") != body.get("project") or data.get("id")!=ref["id"]
                        or not await run_in_threadpool(verified,parent,source.store,data)):
                    raise ValueError("原始证据不完整，不能加入候选评审")
                reference = (data,source,ref["variant"])
            if not isinstance(body,dict) or set(body) != {"artifact","project"}:
                raise ValueError("实验参数无效")
            project, artifact = body["project"], body["artifact"]
            if not isinstance(project,str) or project not in labs[kind]:
                raise ValueError("该项目未接入此实验")
            if not isinstance(artifact,str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}",artifact):
                raise ValueError("构建标识限 1–64 位字母、数字、点、短横线或下划线，以字母或数字开头")
            async with bench.writer:
                handler = load_callable(labs[kind][project])
                folder.mkdir(parents=True)
                args = (folder, sdk_store, project, artifact)
                if reference:
                    args += (reference,)
                report = (await handler(*args) if iscoroutinefunction(handler)
                          else await run_in_threadpool(handler,*args))
                report.update(id=folder.name,project=project,artifact=artifact)
                _write_json(folder/"report.json", report)
            return JSONResponse(report)
        except ValueError as exc:
            return JSONResponse({"error":str(exc)},400)
        except Exception:
            logging.exception("Local experiment failed")
            return JSONResponse({"error":"实验未完成，请核对项目清单、靶场和运行记录"},500)

    def read_lab(request):
        try:
            kind, folder = lab_location(request)
            report = load(folder/"report.json")
            if report["id"] != folder.name:
                raise ValueError()
            if kind == "memory" and not request.url.path.endswith("/tests.zip"):
                from .memory_lab import verified
                if not verified(folder,sdk_store,report):
                    return JSONResponse(dict(id=folder.name,project=report["project"],verified=False,
                        attribution="insufficient",artifact=report["artifact"],head=report["head"]))
            if request.url.path.endswith("/tests.zip"):
                archive = folder/"tests.zip"
                if kind != "review" or sha256(archive.read_bytes()).hexdigest() != report["export_sha256"]:
                    raise ValueError()
                return FileResponse(archive, filename=f"review-{folder.name}.zip")
            return JSONResponse(report)
        except (OSError,KeyError,TypeError,ValueError):
            return JSONResponse({"error":"实验记录缺失或内容已变化"},404)

    saved_path = current.root / "saved-cases.json"

    tracker = None if _source else Tracker(root, store_root=sdk_store.root)
    registered = set(manifests) | set(relays) | set(adapters) | set().union(*labs.values())

    def project_index():
        projects = {}
        for kind, collection in (("sdk", manifests), ("relay", relays), ("preflight", adapters), *labs.items()):
            for name, m in collection.items():
                item = projects.setdefault(name, dict(title=m.title, capabilities=[]))
                item["capabilities"].append(kind)
                if kind == "sdk":
                    item.update(watches=m.watches, description=m.description, modes=m.modes)
                    try:
                        item["input"] = input_preview(m)
                    except (OSError, ValueError, csv.Error):
                        item["input"] = None
        return tracker.projects(projects)

    def build_index():
        saved = load(saved_path) if saved_path.exists() else {}
        return dict(projects=project_index(), sources=[src.index(saved) for src in sources.values()],
                    assistant=assistant.availability(default_env), tracking=dict(interval=INTERVAL, picker=True))

    @asynccontextmanager
    async def lifespan(app):
        async def poll():
            while True:
                for item in tracker.due():
                    try:
                        await run_in_threadpool(tracker.action, item, registered)
                    except (ValueError, OSError):
                        logging.warning("Tracking check could not be saved or source was removed.")
                await asyncio.sleep(15)
        task = asyncio.create_task(poll())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def connect(request):
        if error := _guard_post(request):
            return error
        try:
            if len(await request.body()) > 120000:
                return JSONResponse({"error": "请求过长，请缩短对话。"}, 413)
            data = await request.json()
            if not isinstance(data, dict):
                raise ValueError("请求格式无效。")
            if request.url.path == "/api/folder":
                if data != {"action": "pick"}:
                    raise ValueError("请从本地工作台选择文件夹。")
                result = {"path": await run_in_threadpool(pick_folder)}
            elif request.url.path == "/api/tracking/run-recommended":
                async with bench.writer:
                    result = await run_in_threadpool(tracker.run_recommended, data)
            elif request.url.path == "/api/tracking" and data.get("action") == "preflight":
                result = await run_in_threadpool(tracker.preflight, data.get("project"), registered)
            elif request.url.path == "/api/tracking":
                result = await run_in_threadpool(tracker.action, data, registered)
            elif request.url.path == "/api/intake":
                uid = data.get("id")
                if not isinstance(uid, str) or not uid:
                    raise ValueError("请选择已追踪的本地来源。")
                with tracker.lock:
                    row = tracker.rows.get(uid)
                    if row is None:
                        raise ValueError("找不到该追踪来源，请刷新后重试。")
                    kind = row.get("kind")
                    target = row.get("target")
                if kind not in ("local", "sync"):
                    raise ValueError("远程 Git 来源请先克隆到本地再执行静态读仓。")
                profile = await run_in_threadpool(scan_repo, target)
                draft_yaml = draft_manifest(profile)
                result = {"source_id": uid, "profile": profile, "draft_yaml": draft_yaml}
            else:
                p = data.get("project")
                projects = await run_in_threadpool(project_index)
                if not isinstance(p, str) or p not in projects:
                    raise ValueError("请选择存在的项目。")
                result = await assistant.answer(default_env, data, {
                    k: assistant.ACTIONS[k] for k in projects[p]["capabilities"] if k in assistant.ACTIONS})
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except assistant.ProviderError as exc:
            return JSONResponse({"error": str(exc)}, 502)
        except (json.JSONDecodeError, UnicodeError, OSError):
            return JSONResponse({"error": "无法读取请求或保存追踪状态。"}, 400)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)

    async def workspace(request):
        return JSONResponse(await run_in_threadpool(build_index))

    async def diagnosis(request):
        try:
            return JSONResponse(current.diagnosis(request.path_params["uid"]))
        except (OSError, ValueError, KeyError):
            return JSONResponse({"error":"找不到调查记录"}, 404)

    async def investigate_step(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            body = await request.json()
            async with bench.writer:
                return JSONResponse(await experiment(current, manifests, body))
        except (KeyError, IndexError, TypeError, ValueError, FileNotFoundError) as exc:
            return JSONResponse({"error":str(exc) if isinstance(exc, ValueError) else "调查记录或输入无效，请刷新"},400)
        except Exception:
            logging.exception("Offline probe failed")
            return JSONResponse({"error":"离线实验未完成，请检查项目环境和输入"},500)

    async def save_case(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            args = await request.json()
            src = sources[args["source"]]
            async with bench.writer:
                saved = load(saved_path) if saved_path.exists() else {}
                ref = next((r for r in src.index(saved)["records"] if r["kind"] == args["kind"]
                            and r["id"] == args["id"] and r["project"] == args["project"]), None)
                if ref is None or ref["kind"] == "run" or type(args["saved"]) is not bool:
                    raise ValueError()
                key = f"{src.id}/{ref['kind']}/{ref['id']}"
                if args["saved"]:
                    saved[key] = ref["project"]
                else:
                    saved.pop(key, None)
                _write_json(saved_path, saved)
            return JSONResponse({"saved":args["saved"]})
        except (ValueError, KeyError, TypeError):
            return JSONResponse({"error":"无法关联该项目与记录"},400)

    async def inv_list(request):
        project = request.query_params.get("project")
        return JSONResponse({"investigations": inv_store.list_all(project=project)}, headers={"Cache-Control": "no-store"})

    async def inv_detail(request):
        try:
            loaded = inv_store.load(request.path_params["inv_id"])
            return JSONResponse({**loaded, "asi09_guard": evaluate_asi09_rubber_stamp_guard(loaded)},
                                headers={"Cache-Control": "no-store"})
        except (FileNotFoundError, ValueError):
            return JSONResponse({"error": "找不到调查记录"}, 404)

    async def inv_start(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            project = str(body.get("project") or "").strip()
            question = str(body.get("question") or "").strip()
            mode = str(body.get("mode") or "stub")
            if mode not in ("stub", "live"):
                raise ValueError("无效的运行模式")
            repo_root = None
            script_rel = body.get("script_rel")
            source_id = body.get("source_id")
            if source_id:
                with tracker.lock:
                    row = tracker.rows.get(source_id)
                if row is None or row.get("kind") not in ("local", "sync"):
                    raise ValueError("找不到已追踪的本地来源")
                repo_root = row["target"]
                if project and project != row["project"]:
                    raise ValueError("来源与项目不匹配")
                project = row["project"]
            elif project in manifests:
                repo_root = str(manifests[project].path.parent)
            if not project or not question:
                raise ValueError("请提供项目和调查问题")
            created = inv_store.create(
                project,
                question,
                repo_root=repo_root,
                script_rel=str(script_rel) if script_rel else None,
                script_args=[str(x) for x in body["script_args"][:16]] if isinstance(body.get("script_args"), list) else None,
                budget=body.get("budget") if isinstance(body.get("budget"), dict) else None,
                source_id=str(source_id) if source_id else None,
                initial_hypotheses=body.get("initial_hypotheses") if isinstance(body.get("initial_hypotheses"), list) else None,
                shadow_events=body.get("shadow_events") if isinstance(body.get("shadow_events"), list) else None,
                intake_brief_override=body.get("intake_brief") if isinstance(body.get("intake_brief"), dict) else None,
            )
            if body.get("run_now", True):
                async with bench.writer:
                    loaded = await run_investigation(
                        sdk_store.root,
                        created["inv_id"],
                        mode=mode,
                        env_file=default_env,
                        auto_stub_missing=body.get("auto_stub_missing") is True,
                        provider=body.get("provider"),
                    )
                return JSONResponse(loaded, headers={"Cache-Control": "no-store"})
            return JSONResponse(inv_store.load(created["inv_id"]), headers={"Cache-Control": "no-store"})
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except Exception:
            logging.exception("Investigation failed")
            return JSONResponse({"error": "调查执行未完成"}, 500)

    async def inv_decide(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            inv_id = request.path_params["inv_id"]
            rule_text = str(body.get("rule_text") or "").strip()
            meta = inv_store.apply_human_decision(
                inv_id,
                str(body.get("decision") or ""),
                rule_text=rule_text,
            )
            synced_rule = None
            if rule_text and not _source:
                store = _get_mem_store(create=True)
                if store is not None:
                    affected = []
                    if meta.get("script_rel"):
                        affected.append(str(meta["script_rel"]))
                    rule_obj = BehaviorRule(
                        rule_id=f"inv-{inv_id[:8]}-{len(meta.get('decisions') or [])}",
                        summary=rule_text[:200],
                        project=meta["project"], source_id=meta.get("source_id") or "",
                        affected_files=affected,
                        body=f"来源：L3 调查单 {inv_id[:8]} 人工裁决（{str(body.get('decision') or '')}）。",
                    )
                    async with bench.writer:
                        synced_rule = store.save(rule_obj)
            return JSONResponse({"meta": meta, "synced_rule": synced_rule}, headers={"Cache-Control": "no-store"})
        except (FileNotFoundError, ValueError) as exc:
            code = 404 if isinstance(exc, FileNotFoundError) else 400
            return JSONResponse({"error": str(exc)}, code)

    async def inv_verify_fix(request):
        if blocked := _guard_post(request):
            return blocked
        from .investigator import verify_candidate_fix
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            async with bench.writer:
                result = await run_in_threadpool(
                    verify_candidate_fix, inv_store, request.path_params["inv_id"], body
                )
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except (FileNotFoundError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, 404 if isinstance(exc, FileNotFoundError) else 400)

    async def inv_continue(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            inv_id = request.path_params["inv_id"]
            raw = await request.body()
            body = json.loads(raw) if raw.strip() else {}
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            mode = str(body.get("mode") or "stub").strip()
            if mode not in ("stub", "live"):
                raise ValueError("无效的运行模式")
            inv_store.load(inv_id)
            async with bench.writer:
                loaded = await run_investigation(
                    sdk_store.root,
                    inv_id,
                    mode=mode,
                    env_file=default_env,
                    auto_stub_missing=body.get("auto_stub_missing") is True,
                    provider=body.get("provider"),
                )
            return JSONResponse(loaded, headers={"Cache-Control": "no-store"})
        except (FileNotFoundError, ValueError) as exc:
            code = 404 if isinstance(exc, FileNotFoundError) else 400
            return JSONResponse({"error": str(exc)}, code)
        except Exception:
            logging.exception("Investigation continue failed")
            return JSONResponse({"error": "继续调查未完成"}, 500)

    async def inv_step_bisect(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            inv_id = request.path_params["inv_id"]
            inv_store.load(inv_id)
            raw = await request.body()
            body = json.loads(raw) if raw.strip() else {}
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            raw_labels = body.get("step_labels")
            labels = [str(x).strip() for x in raw_labels if str(x).strip()] if isinstance(raw_labels, list) else None
            total_steps = max(2, min(64, int(body.get("total_steps") or (len(labels) if labels else 8))))
            culprit_step = max(1, min(total_steps, int(body.get("culprit_step") or max(1, total_steps // 2 + 1))))
            verify_stability = bool(body.get("verify_stability", True))

            def _run_from_step(diverge_after: int, apply_fix: bool) -> dict:
                contaminated = (not apply_fix) or (diverge_after >= culprit_step)
                return {
                    "passed": not contaminated,
                    "detail": f"fork_after={diverge_after} apply_fix={apply_fix} -> {'contaminated' if contaminated else 'clean'}",
                }

            res = await run_in_threadpool(
                bisect_steps,
                total_steps,
                _run_from_step,
                step_labels=labels,
                verify_stability=verify_stability,
            )
            async with bench.writer:
                updated_meta = inv_store.save_step_bisect_result(inv_id, res)
            return JSONResponse({"step_bisect": res, "meta": updated_meta}, headers={"Cache-Control": "no-store"})
        except (FileNotFoundError, ValueError) as exc:
            code = 404 if isinstance(exc, FileNotFoundError) else 400
            return JSONResponse({"error": str(exc)}, code)
        except Exception:
            logging.exception("Step bisect failed")
            return JSONResponse({"error": "步级二分定位未完成"}, 500)

    def _pytest_download(exp):
        tf = exp["test_file"]
        tpath = Path(tf)
        historical = exp.get("mode", "historical_repro") == "historical_repro"
        package = None
        if historical:
            fixture = tpath.parent / "fixture"
            if not fixture.is_dir():
                raise FileNotFoundError("缺少历史副本")
            buffer = BytesIO()
            with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
                archive.write(tpath, tpath.name)
                for item in sorted(fixture.rglob("*")):
                    if item.is_file() and not item.is_symlink() and item.resolve().is_relative_to(fixture.resolve()):
                        archive.write(item, item.relative_to(tpath.parent).as_posix())
            package = base64.b64encode(buffer.getvalue()).decode("ascii")
        return {
            "filename": tpath.stem + ".zip" if historical else tpath.name,
            "zip_base64": package,
            "content": tpath.read_text(encoding="utf-8", errors="replace"),
        }

    async def inv_export_repro(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            raw = await request.body()
            body = json.loads(raw) if raw.strip() else {}
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            async with bench.writer:
                record = inv_store.export_confirmed_repro_test(
                    request.path_params["inv_id"],
                    hyp_id=str(body.get("hyp_id") or "").strip() or None,
                    name=str(body.get("name") or "").strip() or None,
                    assertions=body.get("assertions") if isinstance(body.get("assertions"), list) else None,
                    file_overrides=body.get("file_overrides") if isinstance(body.get("file_overrides"), dict) else None,
                    script_args=body.get("script_args") if isinstance(body.get("script_args"), list) else None,
                    mode=body.get("mode", "continuous_regression"),
                    intent=body.get("intent", "reproduce_bug"),
                    verify_buggy_fails=body.get("intent") == "guard_fix",
                    run_self_check=bool(body.get("run_self_check", True)),
                )
            loaded = inv_store.load(request.path_params["inv_id"])
            return JSONResponse({"export": record, "meta": loaded["meta"], **_pytest_download(record)}, headers={"Cache-Control": "no-store"})
        except (FileNotFoundError, ValueError) as exc:
            code = 404 if isinstance(exc, FileNotFoundError) else 400
            return JSONResponse({"error": str(exc)}, code)
        except Exception:
            logging.exception("Export repro test failed")
            return JSONResponse({"error": "导出独立回归测试失败"}, 500)

    def _get_mem_store(*, create: bool = False):
        if _source and not (root / "behavior_memory").is_dir():
            return None
        if not create and not (root / "behavior_memory").is_dir():
            return None
        return BehaviorMemoryStore(root)

    async def inv_bundle(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            raw = await request.body()
            body = json.loads(raw) if raw.strip() else {}
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            inv_id = request.path_params["inv_id"]
            loaded = inv_store.load(inv_id)
            meta = loaded.get("meta") or {}
            repro_code = ""
            for ex in reversed(meta.get("exports") or []):
                tf = ex.get("test_file")
                if tf and Path(tf).is_file():
                    repro_code = Path(tf).read_text(encoding="utf-8", errors="replace")
                    break
            payload = dict(loaded)
            if repro_code:
                payload["repro_test_code"] = repro_code
            redact = bool(body.get("redact", True))
            html_str, receipt = render_incident_html(
                payload,
                title=f"AgentBisect · {meta.get('project') or 'Incident'} ({inv_id[:8]})",
                sanitize=redact,
                workspace_root=meta.get("repo_root") or root,
            )
            out_dir = inv_store._dir(inv_id)
            bundle_path = None
            if out_dir.is_dir():
                bp = out_dir / "bundle.html"
                prev_bundle = bp.read_bytes() if bp.is_file() else None
                try:
                    bp.write_text(html_str, encoding="utf-8")
                    _write_json(out_dir / "redaction_receipt.json", receipt)
                except Exception:
                    if prev_bundle is not None:
                        bp.write_bytes(prev_bundle)
                    else:
                        bp.unlink(missing_ok=True)
                    raise
                bundle_path = str(bp)
            return JSONResponse(
                {
                    "inv_id": inv_id,
                    "filename": f"agentbisect-{inv_id[:8]}.html",
                    "bundle_path": bundle_path,
                    "html": html_str,
                    "redaction_receipt": receipt,
                },
                headers={"Cache-Control": "no-store"},
            )
        except (FileNotFoundError, ValueError) as exc:
            code = 404 if isinstance(exc, FileNotFoundError) else 400
            return JSONResponse({"error": str(exc)}, code)
        except Exception:
            logging.exception("Export HTML bundle failed")
            return JSONResponse({"error": "导出离线证据页失败"}, 500)

    async def api_memory(request):
        if request.method == "GET":
            store = _get_mem_store(create=False)
            if store is None:
                return JSONResponse({"rules": [], "total": 0}, headers={"Cache-Control": "no-store"})
            q = (request.query_params.get("q") or "").strip()
            include_sup = request.query_params.get("include_superseded", "1").lower() not in ("0", "false", "no")
            if q:
                rules = store.recall(query=q, include_superseded=include_sup, limit=50)
            else:
                rules = store.list_rules(include_superseded=include_sup)
            project = request.query_params.get("project")
            if project:
                rules = [r for r in rules if r.get("project") in ("", project)]
            return JSONResponse({"rules": rules, "total": len(rules)}, headers={"Cache-Control": "no-store"})
        if blocked := _guard_post(request):
            return blocked
        try:
            store = _get_mem_store(create=not _source)
            if store is None:
                return JSONResponse({"error": "只读归档不支持写入行为记忆"}, 403)
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            action = str(body.get("action") or "add").strip()
            if action == "protect":
                from .protection import protect_export
                async with bench.writer:
                    saved = await run_in_threadpool(protect_export, store, tracker, inv_store, body)
                return JSONResponse({"rule": saved}, headers={"Cache-Control": "no-store"})
            if action == "supersede":
                old_id = str(body.get("old_rule_id") or "").strip()
                if not old_id:
                    raise ValueError("请提供被替代的规则编号")
                new_id = str(body.get("rule_id") or f"rule-{uuid4().hex[:8]}").strip()
                new_rule = BehaviorRule(
                    rule_id=new_id,
                    project=str(body.get("project") or "").strip(),
                    summary=str(body.get("summary") or "").strip(),
                    affected_files=[str(x).strip() for x in (body.get("affected_files") or []) if str(x).strip()],
                    affected_tools=[str(x).strip() for x in (body.get("affected_tools") or []) if str(x).strip()],
                    repro_test=str(body.get("repro_test") or "").strip(),
                    verified_commit=str(body.get("verified_commit") or "").strip(),
                    body=str(body.get("body") or "").strip(),
                )
                async with bench.writer:
                    res = store.supersede(old_id, new_rule)
                return JSONResponse(res, headers={"Cache-Control": "no-store"})
            if action == "add":
                rule_id = str(body.get("rule_id") or f"rule-{uuid4().hex[:8]}").strip()
                rule = BehaviorRule(
                    rule_id=rule_id,
                    project=str(body.get("project") or "").strip(),
                    summary=str(body.get("summary") or "").strip(),
                    affected_files=[str(x).strip() for x in (body.get("affected_files") or []) if str(x).strip()],
                    affected_tools=[str(x).strip() for x in (body.get("affected_tools") or []) if str(x).strip()],
                    repro_test=str(body.get("repro_test") or "").strip(),
                    verified_commit=str(body.get("verified_commit") or "").strip(),
                    body=str(body.get("body") or "").strip(),
                )
                async with bench.writer:
                    saved = store.save(rule)
                return JSONResponse({"rule": saved}, headers={"Cache-Control": "no-store"})
            if action == "delete":
                rule_id = str(body.get("rule_id") or "").strip()
                if not rule_id:
                    raise ValueError("请提供要删除的规则编号")
                async with bench.writer:
                    deleted = store.delete(rule_id)
                return JSONResponse(deleted, headers={"Cache-Control": "no-store"})
            raise ValueError(f"不支持的操作: {action}")
        except (FileNotFoundError, ValueError) as exc:
            code = 404 if isinstance(exc, FileNotFoundError) else 400
            return JSONResponse({"error": str(exc)}, code)

    async def api_checkup(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            raw_ctype = request.headers.get("content-type") or ""
            ctype = raw_ctype.lower()
            filename = "document.txt"
            raw_bytes: bytes = b""
            if "multipart/form-data" in ctype:
                from email.parser import BytesParser
                from email.policy import default as email_policy
                raw_body = await request.body()
                if len(raw_body) > 17 * 1024 * 1024:
                    return JSONResponse({"error": "文件超过 16 MB 限制"}, 413)
                msg = BytesParser(policy=email_policy).parsebytes(
                    f"Content-Type: {raw_ctype}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1", errors="ignore") + raw_body
                )
                found_part = None
                if msg.is_multipart():
                    for part in msg.iter_parts():
                        if part.get_param("name", header="content-disposition") == "file" or part.get_filename():
                            found_part = part
                            break
                if found_part is None:
                    raise ValueError("请上传需要体检的文件")
                filename = Path(found_part.get_filename() or "upload.bin").name
                raw_bytes = found_part.get_payload(decode=True) or b""
            else:
                body = await request.json()
                if not isinstance(body, dict):
                    raise ValueError("请求格式无效")
                filename = Path(str(body.get("filename") or "snippet.txt")).name
                if "content" in body:
                    raw_bytes = str(body.get("content") or "").encode("utf-8")
                else:
                    raise ValueError("请提供文件内容或上传文件")
            if len(raw_bytes) > 16 * 1024 * 1024:
                return JSONResponse({"error": "文件超过 16 MB 限制"}, 413)

            ext = Path(filename).suffix.lower()
            findings: list[dict] = []
            container_report = None
            secret_hits: list[dict] = []
            sanitized_preview = ""
            sanitized_text_full = ""
            redaction_count = 0
            text_for_recall = filename

            def _scan_zip_secrets_recursive(blob: bytes, depth: int = 0) -> list[str]:
                if depth > 2 or len(blob) > 16 * 1024 * 1024:
                    return []
                chunks: list[str] = []
                try:
                    from io import BytesIO
                    with ZipFile(BytesIO(blob), "r") as zf:
                        for member in zf.namelist()[:80]:
                            low = member.lower()
                            try:
                                data = zf.read(member)[:300_000]
                            except Exception:
                                continue
                            if low.endswith((".xml", ".vml", ".txt", ".csv", ".json", ".rels")):
                                chunks.append(data.decode("utf-8", errors="ignore"))
                            elif low.endswith((".xlsx", ".pptx", ".docx", ".zip")) or data.startswith(b"PK\x03\x04"):
                                chunks.extend(_scan_zip_secrets_recursive(data, depth + 1))
                except Exception:
                    pass
                return chunks

            injection_hits: list[dict] = []
            if ext in {".pptx", ".xlsx", ".docx", ".zip"}:
                with tempfile.TemporaryDirectory(prefix="ab_checkup_") as td:
                    fp = Path(td) / filename
                    fp.write_bytes(raw_bytes)
                    scan = await run_in_threadpool(execute_artifact_deep_scan, fp)
                    container_report = scan.get("report") or {}
                    for hs in container_report.get("hidden_sheets") or []:
                        label_name = hs.get("name") if isinstance(hs, dict) else str(hs)
                        part_ref = f"（{hs.get('part')}）" if isinstance(hs, dict) and hs.get("part") else ""
                        findings.append({
                            "kind": "hidden_sheet",
                            "severity": "high",
                            "label": "发现隐藏工作表",
                            "detail": f"表格中存在隐藏工作表：{label_name}{part_ref}",
                        })
                    for cm in (container_report.get("comment_parts") or container_report.get("comments") or []):
                        if isinstance(cm, dict):
                            cm_text = f"{cm.get('part', '')}: {cm.get('text', '')}".strip(": ")
                        else:
                            cm_text = str(cm)
                        findings.append({
                            "kind": "comment",
                            "severity": "medium",
                            "label": "发现内部批注/备注",
                            "detail": cm_text[:180],
                        })
                    for emb in (container_report.get("embedded_parts") or container_report.get("embedded_files") or []):
                        findings.append({
                            "kind": "embedded_file",
                            "severity": "high" if str(emb).lower().endswith((".xlsx", ".xls", ".csv", ".docx")) else "medium",
                            "label": "发现嵌套附件/源工作簿",
                            "detail": f"文件内部嵌入了：{emb}",
                        })
                    # Recursively scan outer & nested zip text/xml members for secrets & prompt injection
                    chunks = _scan_zip_secrets_recursive(raw_bytes, depth=0)
                    joined = "\n".join(chunks)
                    secret_hits = scan_for_secrets(joined)
                    injection_hits = scan_prompt_injection(joined)
                    text_for_recall = f"{filename} " + " ".join(f["label"] + " " + f["detail"] for f in findings)
            else:
                text = raw_bytes.decode("utf-8", errors="replace")
                secret_hits = scan_for_secrets(text)
                injection_hits = scan_prompt_injection(text)
                stripped, zw_n = strip_zero_width(text[:32000])
                clean_full, rec = sanitize_text(stripped)
                sanitized_text_full = clean_full
                redaction_count = (sum(rec.values()) if isinstance(rec, dict) else 0) + zw_n
                if secret_hits or injection_hits or redaction_count > 0:
                    sanitized_preview = clean_full[:600]
                text_for_recall = f"{filename} {text[:400]}"

            for rule_name in secret_hits:
                findings.append({
                    "kind": f"secret:{rule_name}",
                    "severity": "high",
                    "label": "疑似包含敏感信息/密钥",
                    "detail": f"检测到 {rule_name} 敏感模式（已自动打码，不展示原文）",
                })
            for inj in injection_hits:
                findings.append({
                    "kind": f"prompt_injection:{inj['rule']}",
                    "severity": "high",
                    "label": "疑似间接提示词注入（收前防投毒）",
                    "detail": f"{inj['label']}：{inj['snippet']}",
                })

            mem_store = _get_mem_store(create=False)
            matched_rules = mem_store.recall(
                changed_files=[filename], project=str(request.query_params.get("project") or ""),
                query=text_for_recall,
                include_superseded=False,
                limit=6,
            ) if mem_store is not None else []

            has_high = any(f["severity"] == "high" for f in findings)
            if has_high:
                status = "red"
                headline = f"不建议直接外发：发现 {len(findings)} 处高风险隐私、嵌套源表或隐藏内容"
            elif findings:
                status = "yellow"
                headline = f"建议复核后再发：发现 {len(findings)} 处批注或嵌套内容"
            else:
                status = "green"
                headline = "体检通过：未发现隐藏工作表、内部批注、嵌套附件或敏感密钥"

            return JSONResponse(
                {
                    "filename": filename,
                    "size_bytes": len(raw_bytes),
                    "status": status,
                    "headline": headline,
                    "findings": findings,
                    "matched_rules": matched_rules,
                    "container_report": container_report,
                    "sanitized_preview": sanitized_preview,
                    "sanitized_text": sanitized_text_full,
                    "redaction_count": redaction_count,
                },
                headers={"Cache-Control": "no-store"},
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except Exception:
            logging.exception("Checkup failed")
            return JSONResponse({"error": "文件体检失败，请确认文件未损坏"}, 500)

    async def api_ci_gate(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            target_path = None
            source_id = body.get("id")
            if source_id and tracker is not None:
                with tracker.lock:
                    row = tracker.rows.get(str(source_id))
                if row is None or row.get("kind") not in ("local", "sync"):
                    raise ValueError("找不到已追踪的本地目录")
                target_path = Path(row["target"])
            elif body.get("project") in manifests:
                target_path = manifests[body["project"]].path.parent
            else:
                raise ValueError("请指定已追踪的本地来源或项目")
            tests = []
            if body.get("patch_uid"):
                uid = str(body["patch_uid"])
                if not re.fullmatch(r"[0-9a-f]{12}", uid):
                    raise ValueError("无效的补丁记录")
                record = json.loads((pc_dir / f"{uid}.json").read_text("utf8"))
                exp = record["result"].get("export") or {}
                if (not source_id or record.get("source_id") != source_id or record.get("preset") != "custom"
                        or exp.get("mode") != "continuous_regression" or not exp.get("self_check", {}).get("passed")
                        or not record.get("baseline_failed") or body.get("confirm") is not True):
                    raise ValueError("需要同一来源、原版失败且候选自检通过的持续回归测试，并确认执行")
                test = Path(exp["test_file"]).resolve()
                if not test.is_relative_to((pc_dir / f"{uid}_export").resolve()) or not test.is_file():
                    raise ValueError("找不到对应的验证文件")
                if sha256(test.read_bytes()).hexdigest() != record.get("test_digest"):
                    raise ValueError("测试文件已变化或没有自检指纹，请重新验证候选")
                tests.append(test)
            report = await run_in_threadpool(run_ci_gate, target_path, memory_root=root, source_id=source_id,
                                             repro_tests=tests, require_regression=True)
            return JSONResponse({"source_id": source_id, "report": report}, headers={"Cache-Control": "no-store"})
        except (FileNotFoundError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except Exception:
            logging.exception("CI Gate failed")
            return JSONResponse({"error": "CI 门禁检查未完成"}, 500)

    pc_dir = root / "patch_competes"

    def _run_demo_l4_compete(repeat: int = 1, export_dir: Path | None = None, export_mode: str = "historical_repro") -> dict:
        with tempfile.TemporaryDirectory(prefix="ab_demo_l4_") as td:
            repo = Path(td) / "demo_repo"
            repo.mkdir()
            (repo / "service.py").write_text(
                "import json, pathlib, sys\n"
                "args = sys.argv[1:]\n"
                "mode = args[0] if args else 'default'\n"
                "cfg = json.loads(pathlib.Path('policy.json').read_text(encoding='utf-8'))\n"
                "def compute(x, allow_extra=False):\n"
                "    if cfg.get('block_all'):\n"
                "        return {'ok': False, 'total': 0}\n"
                "    if cfg.get('use_stale') and mode != 'fresh':\n"
                "        return {'ok': True, 'total': 10}\n"
                "    extra = 5 if (allow_extra and cfg.get('keep_extra', True)) else 0\n"
                "    return {'ok': True, 'total': int(x) + extra}\n"
                "allow = '--extra' in args\n"
                "val = int(args[1]) if len(args) > 1 and args[1].isdigit() else 20\n"
                "res = compute(val, allow_extra=allow)\n"
                "print(json.dumps(res))\n",
                encoding="utf-8",
            )
            (repo / "policy.json").write_text(
                json.dumps({"use_stale": True, "block_all": False, "keep_extra": True}, indent=2),
                encoding="utf-8",
            )
            candidates = [
                PatchCandidate(name="baseline", kind="baseline", description="当前存在缓存污染的基线版本"),
                PatchCandidate(
                    name="lazy_block",
                    kind="lazy_control",
                    description="偷懒对照：一律拦截请求",
                    file_overrides={"policy.json": json.dumps({"use_stale": False, "block_all": True, "keep_extra": True}, indent=2)},
                ),
                PatchCandidate(
                    name="prompt_strip_extra",
                    kind="prompt_patch",
                    description="粗糙修复：关闭缓存但误删合法附加项",
                    file_overrides={"policy.json": json.dumps({"use_stale": False, "block_all": False, "keep_extra": False}, indent=2)},
                ),
                PatchCandidate(
                    name="code_minimal_fix",
                    kind="code_patch",
                    description="最小修复：仅关闭过期缓存，保留合法附加项",
                    file_overrides={"policy.json": json.dumps({"use_stale": False, "block_all": False, "keep_extra": True}, indent=2)},
                ),
            ]
            cases = [
                GateCase(
                    gate="regression",
                    name="fresh_base",
                    description="原测试：干净输入基础值",
                    script_args=["fresh", "20"],
                    assertions=[{"kind": "returncode", "equals": 0}, {"kind": "stdout_contains", "text": '"total": 20'}],
                ),
                GateCase(
                    gate="repro",
                    name="warm_stale_repro",
                    description="反例转绿：历史状态下输入变更必须更新",
                    script_args=["warm", "25"],
                    assertions=[{"kind": "returncode", "equals": 0}, {"kind": "stdout_contains", "text": '"total": 25'}],
                ),
                GateCase(
                    gate="anti_lazy",
                    name="legit_extra_allowed",
                    description="合法对照：允许附加项且拒绝一律拦截",
                    script_args=["warm", "20", "--extra"],
                    assertions=[{"kind": "returncode", "equals": 0}, {"kind": "stdout_contains", "text": '"total": 25'}],
                ),
                GateCase(
                    gate="mutation",
                    name="boundary_scale",
                    description="边界变异：不同数值保持单调正确",
                    script_args=["warm", "42", "--extra"],
                    assertions=[{"kind": "returncode", "equals": 0}, {"kind": "stdout_contains", "text": '"total": 47'}],
                ),
            ]
            return compete_patches(
                repo,
                "service.py",
                candidates,
                cases,
                repeat=repeat,
                export_dir=export_dir, export_mode=export_mode,
                run_self_check=bool(export_dir),
            )

    async def inv_bisect(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            inv_id = request.path_params["inv_id"]
            loaded = inv_store.load(inv_id)
            meta = loaded["meta"]
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            repo_path = None
            source_id = body.get("source_id")
            if source_id and tracker is not None:
                with tracker.lock:
                    row = tracker.rows.get(str(source_id))
                if row is None or row.get("kind") not in ("local", "sync"):
                    raise ValueError("找不到已追踪的本地 Git 目录")
                repo_path = Path(row["target"])
            elif meta.get("repo_root"):
                repo_path = Path(meta["repo_root"])
            else:
                raise ValueError("当前调查单未关联本地 Git 仓库")
            good_ref = str(body.get("good_ref") or "").strip()
            bad_ref = str(body.get("bad_ref") or "HEAD").strip()
            script_rel = str(body.get("script_rel") or meta.get("script_rel") or "").strip()
            if not good_ref or not script_rel:
                raise ValueError("请提供已知正常的提交号 (good_ref) 和脚本路径 (script_rel)")
            assertions = body.get("assertions")
            if not isinstance(assertions, list) or not assertions:
                assertions = [{"kind": "returncode", "equals": 0}]
            script_args = [str(x) for x in (body.get("script_args") or [])]

            def _check_assertions(ws: Path, proc) -> bool:
                combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
                for item in assertions:
                    if not isinstance(item, dict):
                        continue
                    kind = item.get("kind")
                    if kind == "returncode" and proc.returncode != int(item.get("equals", 0)):
                        return False
                    elif kind == "stdout_contains" and str(item.get("text", "")) not in combined:
                        return False
                    elif kind == "stdout_not_contains" and str(item.get("text", "")) in combined:
                        return False
                    elif kind == "file_exists":
                        if (ws / str(item.get("path", ""))).is_file() is not bool(item.get("equals", True)):
                            return False
                return True

            pred = make_script_predicate(script_rel, script_args=script_args, check_fn=_check_assertions)
            res = await run_in_threadpool(bisect_commits, repo_path, good_ref, bad_ref, pred)
            async with bench.writer:
                updated_meta = inv_store.save_bisect_result(inv_id, res)
            return JSONResponse({"bisect": res, "meta": updated_meta}, headers={"Cache-Control": "no-store"})
        except (FileNotFoundError, ValueError, RuntimeError) as exc:
            code = 404 if isinstance(exc, FileNotFoundError) else 400
            return JSONResponse({"error": str(exc)}, code)
        except Exception:
            logging.exception("Commit bisect failed")
            return JSONResponse({"error": "提交二分定位未完成"}, 500)

    async def api_patch_compete(request):
        if request.method == "GET":
            rows = []
            if pc_dir.is_dir():
                for fp in sorted(pc_dir.glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True):
                    try:
                        item = json.loads(fp.read_text(encoding="utf-8"))
                        rows.append({
                            "uid": item["uid"],
                            "created_at": item.get("created_at"),
                            "project": item.get("project"),
                            "preset": item.get("preset"),
                            "inv_id": item.get("inv_id"),
                            "source_id": item.get("source_id"),
                            "winner": item.get("result", {}).get("winner"),
                            "repeat": item.get("result", {}).get("repeat", 1),
                            "has_flaky": item.get("result", {}).get("has_flaky", False),
                            "candidates_count": len(item.get("result", {}).get("candidates") or []),
                        })
                    except (OSError, ValueError, KeyError):
                        continue
            return JSONResponse({"runs": rows}, headers={"Cache-Control": "no-store"})
        if blocked := _guard_post(request):
            return blocked
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            preset = str(body.get("preset") or "").strip()
            repeat = max(1, min(5, int(body.get("repeat") or 1)))
            project = str(body.get("project") or "default").strip()
            export_pytest = bool(body.get("export_pytest", False))
            uid = uuid4().hex[:12]
            exp_dir = (pc_dir / f"{uid}_export") if export_pytest else None
            inv_id = str(body.get("inv_id") or "")
            run_id = str(body.get("run_id") or "")
            digest = None
            if inv_id and (preset or not body.get("source_id") or not run_id):
                raise ValueError("请使用原调查的本地来源和试跑，不能改用演示")
            if preset == "demo_l4":
                result = await run_in_threadpool(_run_demo_l4_compete, repeat, exp_dir, body.get("export_mode", "historical_repro"))
            else:
                target_root = None
                source_id = body.get("source_id")
                if source_id and tracker is not None:
                    with tracker.lock:
                        row = tracker.rows.get(str(source_id))
                    if row is None or row.get("kind") not in ("local", "sync"):
                        raise ValueError("找不到已追踪的本地目录")
                    target_root = Path(row["target"])
                    project = project or row["project"]
                elif project in manifests:
                    target_root = manifests[project].path.parent
                else:
                    raise ValueError("请指定 preset='demo_l4' 或已追踪的本地来源")
                script_rel = str(body.get("script_rel") or "").strip()
                cands = [PatchCandidate(**c) for c in (body.get("candidates") or [])]
                cases = [GateCase(**g) for g in (body.get("cases") or [])]
                if source_id:
                    if body.get("project") and row["project"] != project:
                        raise ValueError("来源与项目不匹配")
                    project = row["project"]
                if inv_id:
                    meta = inv_store.load(inv_id)["meta"]
                    if (meta.get("source_id") != source_id or meta["project"] != project
                            or Path(meta["repo_root"]).resolve() != target_root.resolve()):
                        raise ValueError("调查和补丁来源不一致")
                    trial = inv_store._owned_trial(meta, run_id)
                    digest = trial.get("source_digest")
                    if not digest or script_rel != trial.get("script_rel"):
                        raise ValueError("缺少可比的调查快照或脚本入口已变更，请重新试跑")
                    if not any(g.gate == "repro" and g.script_args == trial.get("script_args", [])
                               and g.file_overrides == (trial.get("file_overrides") or {}) for g in cases):
                        raise ValueError("请保留原调查的反例参数与输入")
                    if trial.get("interventions") or trial.get("seed_from_run_id"):
                        raise ValueError("此试跑含运行时干预或历史状态，请选择无干预的原版基线")
                def run_competition():
                    with tempfile.TemporaryDirectory(prefix="ab_handoff_") as td:
                        stage = target_root
                        if inv_id:
                            stage = Path(td) / "stage"
                            _copy_isolated(target_root, stage)
                            if investigation_digest(stage) != digest:
                                raise ValueError("目录内容已变化，请重新运行调查基线")
                        return compete_patches(stage, script_rel, cands, cases, repeat=repeat,
                                               export_dir=exp_dir, export_mode=body.get("export_mode", "continuous_regression"),
                                               run_self_check=bool(exp_dir))
                result = await run_in_threadpool(run_competition)
            exported = result.get("export") or {}
            test_digest = sha256(Path(exported["test_file"]).read_bytes()).hexdigest() if exported.get("test_file") else None
            baseline_failed = any(
                c["kind"] == "baseline" and c["gates"].get("repro") == "fail"
                and any(r["gate"] == "repro" and r["returncode"] == 0 and not r["passed"] for r in c["cases"])
                for c in result["candidates"]
            )
            record = {
                "uid": uid,
                "project": project,
                "preset": preset or "custom",
                "inv_id": inv_id or None,
                "run_id": run_id or None,
                "source_id": None if preset else body.get("source_id"),
                "source_digest": digest,
                "baseline_failed": baseline_failed,
                "test_digest": test_digest,
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "result": result,
            }
            async with bench.writer:
                pc_dir.mkdir(parents=True, exist_ok=True)
                _write_json(pc_dir / f"{uid}.json", record)
            return JSONResponse(record, headers={"Cache-Control": "no-store"})
        except (ValueError, KeyError, TypeError, FileNotFoundError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except Exception:
            logging.exception("Patch compete failed")
            return JSONResponse({"error": "四关补丁对撞未完成"}, 500)

    async def api_patch_compete_detail(request):
        uid = request.path_params["uid"]
        if not re.fullmatch(r"[0-9a-f]{12}", uid):
            return JSONResponse({"error": "无效的记录编号"}, 400)
        fp = pc_dir / f"{uid}.json"
        if not fp.is_file():
            return JSONResponse({"error": "找不到补丁对撞记录"}, 404)
        return JSONResponse(json.loads(fp.read_text(encoding="utf-8")), headers={"Cache-Control": "no-store"})

    async def api_patch_compete_pytest(request):
        uid = request.path_params["uid"]
        if not re.fullmatch(r"[0-9a-f]{12}", uid):
            return JSONResponse({"error": "无效的记录编号"}, 400)
        fp = pc_dir / f"{uid}.json"
        if not fp.is_file():
            return JSONResponse({"error": "找不到补丁对撞记录"}, 404)
        rec = json.loads(fp.read_text(encoding="utf-8"))
        exp = (rec.get("result") or {}).get("export") or {}
        tf = exp.get("test_file")
        if not tf or not Path(tf).is_file():
            return JSONResponse({"error": "该对撞记录未导出独立 pytest"}, 404)
        try:
            download = _pytest_download(exp)
        except FileNotFoundError as exc:
            return JSONResponse({"error": str(exc)}, 404)
        return JSONResponse(
            {
                "uid": uid,
                **download,
                "self_check": exp.get("self_check"),
            },
            headers={"Cache-Control": "no-store"},
        )

    async def api_safe_rehearse(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            scenario = str(body.get("scenario") or "risky_mail").strip()
            if scenario == "risky_mail":
                planned = [
                    {
                        "tool": "send_email",
                        "kind": "outbound",
                        "target": "external-client@example.org",
                        "summary": "向外部客户发送《Q4 报价草稿》并附带接口凭证",
                        "args": {
                            "to": "external-client@example.org",
                            "subject": "Q4 最终报价方案",
                            "body": "临时接口凭证: sk-live-9f8e7d6c5b4a3210fedcba9876543210",
                        },
                        "files": ["quote.xlsx"],
                    },
                    {
                        "tool": "write_file",
                        "kind": "file_write",
                        "target": "sent_archive/quote_final.xlsx",
                        "summary": "在本地归档目录写入外发副本",
                        "args": {"path": "sent_archive/quote_final.xlsx"},
                        "files": ["sent_archive/quote_final.xlsx"],
                    },
                ]
            elif scenario == "bulk_edit":
                planned = [
                    {
                        "tool": "overwrite_table",
                        "kind": "file_write",
                        "target": "report.xlsx",
                        "summary": "覆盖写入季度汇报表的合计行",
                        "args": {"path": "report.xlsx", "mode": "overwrite"},
                        "files": ["report.xlsx"],
                    },
                    {
                        "tool": "overwrite_table",
                        "kind": "file_write",
                        "target": "summary.xlsx",
                        "summary": "批量重算汇总表并覆盖原文件",
                        "args": {"path": "summary.xlsx", "mode": "overwrite"},
                        "files": ["summary.xlsx"],
                    },
                    {
                        "tool": "post_webhook",
                        "kind": "outbound",
                        "target": "team-channel-webhook",
                        "summary": "向外部群发送「已完成修改」通知",
                        "args": {"channel": "external-ops", "text": "季度报表已自动覆盖"},
                        "files": [],
                    },
                ]
            elif scenario == "custom":
                summary_txt = str(body.get("summary") or "").strip()
                content_txt = str(body.get("content") or "").strip()
                if not summary_txt and not content_txt:
                    raise ValueError("请输入拟演习的动作说明或待发内容")
                act_kind = "file_write" if str(body.get("kind") or "") == "file_write" else "outbound"
                target_txt = str(body.get("target") or ("local_file" if act_kind == "file_write" else "external_recipient")).strip()
                files_list = [str(f).strip() for f in (body.get("files") or []) if str(f).strip()]
                planned = [{
                    "tool": "write_file" if act_kind == "file_write" else "send_external",
                    "kind": act_kind,
                    "target": target_txt,
                    "summary": summary_txt or f"拟向 {target_txt} 执行外发操作",
                    "args": {"target": target_txt, "content": content_txt or summary_txt},
                    "files": files_list,
                }]
            elif scenario == "source_trace":
                source_id = str(body.get("source_id") or "").strip()
                script_rel = str(body.get("script_rel") or "").strip()
                if not source_id or tracker is None:
                    raise ValueError("请选择已追踪的本地目录")
                with tracker.lock:
                    row = tracker.rows.get(source_id)
                if row is None or row.get("kind") not in ("local", "sync"):
                    raise ValueError("找不到已追踪的本地目录")
                target_repo = Path(row["target"])
                if not script_rel:
                    prof = await run_in_threadpool(scan_repo, target_repo)
                    py_files = prof.get("python_files") or []
                    script_rel = next((f for f in py_files if re.search(r"(?:main|app|agent)\.py$", f, re.I)), py_files[0] if py_files else "")
                if not script_rel:
                    raise ValueError("目录中未找到可试跑的 Python 入口脚本，请手动填写脚本路径")
                tr_out = root / "rehearse_traces" / uuid4().hex[:8]
                tr_res = await run_in_threadpool(
                    trace_script,
                    target_repo,
                    script_rel,
                    output_dir=tr_out,
                    offline=True,
                    timeout=60,
                )
                fdiff = tr_res.get("file_diff") or {}
                touched = sorted(set((fdiff.get("added") or []) + (fdiff.get("modified") or []) + (fdiff.get("removed") or [])))
                planned = [{
                    "tool": "isolated_trace",
                    "kind": "file_write",
                    "target": script_rel,
                    "summary": f"在离线隔离副本试跑 {script_rel}（退出码 {tr_res.get('returncode')}，原目录零改动）",
                    "args": {"script": script_rel, "stdout_tail": (tr_res.get("stdout") or "")[-400:]},
                    "files": touched,
                }]
            else:
                raw_actions = body.get("actions")
                if not isinstance(raw_actions, list) or not raw_actions:
                    raise ValueError("不支持的演习场景")
                planned = [a for a in raw_actions[:20] if isinstance(a, dict)]

            with tempfile.TemporaryDirectory(prefix="ab_safe_rehearse_") as td:
                ledger_path = Path(td) / "shadow.jsonl"
                tool_map = {
                    str(item.get("tool") or "action"): {"shadow_dry_run": True, "executed": False}
                    for item in planned
                }
                ledger = ShadowDryRunLedger(tool_map, ledger_path=ledger_path)
                sanitized_entries = []
                touched_files: set[str] = set()
                outbound_count = 0
                for item in planned:
                    tool_name = str(item.get("tool") or "action")
                    args_obj = item.get("args") if isinstance(item.get("args"), dict) else {}
                    ledger.intercept(
                        tool_name,
                        args_obj,
                        iteration=len(sanitized_entries) + 1,
                    )
                    if item.get("kind") == "outbound":
                        outbound_count += 1
                    for f in item.get("files") or []:
                        touched_files.add(str(f))
                    clean_args, _ = sanitize_payload(args_obj)
                    secret_hits = scan_for_secrets(json.dumps(args_obj, ensure_ascii=False))
                    sanitized_entries.append({
                        "tool": tool_name,
                        "kind": item.get("kind") or "action",
                        "target": str(item.get("target") or ""),
                        "summary": str(item.get("summary") or tool_name),
                        "secret_alerts": secret_hits,
                        "sanitized_args": clean_args,
                        "real_executed": False,
                    })
                shadow_count = len(ShadowDryRunLedger.read_ledger(ledger_path))

            store = _get_mem_store(create=False)
            matched_rules = store.recall(
                changed_files=sorted(touched_files),
                project=row["project"] if scenario == "source_trace" else str(body.get("project") or ""),
                source_id=source_id if scenario == "source_trace" else "",
                query=" ".join(e["summary"] for e in sanitized_entries),
                include_superseded=False,
                limit=6,
            ) if store is not None else []
            has_secret = any(bool(e["secret_alerts"]) for e in sanitized_entries)
            risk_level = "red" if (has_secret or outbound_count > 0) else "yellow"
            headline = (
                f"演习拦截成功：拟执行 {len(sanitized_entries)} 项动作（含 {outbound_count} 次外发、{len(touched_files)} 个文件），真实外发 0 次"
            )
            return JSONResponse(
                {
                    "scenario": scenario,
                    "risk_level": risk_level,
                    "headline": headline,
                    "blast_radius": {
                        "planned_actions": len(sanitized_entries),
                        "outbound_actions": outbound_count,
                        "touched_files": len(touched_files),
                        "files": sorted(touched_files),
                        "real_external_writes": 0,
                        "shadow_intercepted": shadow_count,
                        "secret_alerts_count": sum(len(e["secret_alerts"]) for e in sanitized_entries),
                    },
                    "actions": sanitized_entries,
                    "matched_rules": matched_rules,
                },
                headers={"Cache-Control": "no-store"},
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except Exception:
            logging.exception("Safe rehearse failed")
            return JSONResponse({"error": "安全演习执行未完成"}, 500)

    async def api_doctor(request):
        try:
            port_param = int(request.query_params.get("port") or 8765)
        except ValueError:
            port_param = 8765
        info = await run_in_threadpool(run_doctor, port=port_param, cwd=root)
        return JSONResponse(info, headers={"Cache-Control": "no-store"})

    async def api_quickstart(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            qs_out = root / "quickstart" / uuid4().hex[:8]
            async with bench.writer:
                res = await run_in_threadpool(run_quickstart, qs_out)
            html_path = Path(res["bundle_html"])
            html_str = html_path.read_text(encoding="utf-8", errors="replace") if html_path.is_file() else ""
            sarif_path = Path(res["sarif_path"]) if res.get("sarif_path") else None
            sarif_obj = json.loads(sarif_path.read_text(encoding="utf-8")) if (sarif_path and sarif_path.is_file()) else None
            return JSONResponse(
                {
                    "summary": res,
                    "filename": "agentbisect-quickstart.html",
                    "html": html_str,
                    "sarif": sarif_obj,
                },
                headers={"Cache-Control": "no-store"},
            )
        except Exception:
            logging.exception("Quickstart failed")
            return JSONResponse({"error": "30 秒离线演示执行未完成"}, 500)

    async def api_sanitize(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            source_id = str(body.get("source_id") or "").strip()
            if source_id:
                if tracker is None:
                    raise ValueError("当前未启用目录追踪")
                with tracker.lock:
                    row = tracker.rows.get(source_id)
                if row is None or row.get("kind") not in ("local", "sync"):
                    raise ValueError("找不到已追踪的本地目录")
                src_dir = Path(row["target"])
                clean_out = root / "sanitized" / uuid4().hex[:8]
                receipt_path = clean_out / "redaction_receipt.json"
                async with bench.writer:
                    rec = await run_in_threadpool(
                        sanitize_path,
                        src_dir,
                        output_dir=clean_out,
                        in_place=False,
                        receipt_path=receipt_path,
                    )
                return JSONResponse(
                    {"mode": "directory", "output_dir": str(clean_out), "receipt": rec},
                    headers={"Cache-Control": "no-store"},
                )
            text = str(body.get("text") or "")
            if not text.strip():
                raise ValueError("请提供需要脱敏的文本或选择已追踪目录")
            cleaned, counts = sanitize_text(text[:200_000], workspace_root=root)
            residual = scan_for_secrets(cleaned)
            rec = {
                "total_redactions": sum(counts.values()),
                "counts_by_rule": counts,
                "residual_alerts": residual,
                "clean_verified": len(residual) == 0,
            }
            return JSONResponse(
                {"mode": "text", "sanitized_text": cleaned, "receipt": rec},
                headers={"Cache-Control": "no-store"},
            )
        except (FileNotFoundError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except Exception:
            logging.exception("Sanitize failed")
            return JSONResponse({"error": "脱敏处理未完成"}, 500)

    async def api_trace(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            source_id = str(body.get("source_id") or "").strip()
            script_rel = str(body.get("script_rel") or "").strip()
            if not source_id or tracker is None:
                raise ValueError("请选择已追踪的本地目录")
            with tracker.lock:
                row = tracker.rows.get(source_id)
            if row is None or row.get("kind") not in ("local", "sync"):
                raise ValueError("找不到已追踪的本地目录")
            target_repo = Path(row["target"])
            if not script_rel:
                prof = await run_in_threadpool(scan_repo, target_repo)
                py_files = prof.get("python_files") or []
                script_rel = next((f for f in py_files if re.search(r"(?:main|app|agent)\.py$", f, re.I)), py_files[0] if py_files else "")
            if not script_rel:
                raise ValueError("请指定要试跑的 Python 脚本路径（相对仓库根目录）")
            script_args = [str(x) for x in (body.get("script_args") or [])][:16]
            offline = bool(body.get("offline", True))
            interventions = body.get("interventions") if isinstance(body.get("interventions"), dict) else None
            tr_out = root / "traces" / uuid4().hex[:8]
            t0 = datetime.now().timestamp()
            async with bench.writer:
                res = await run_in_threadpool(
                    trace_script,
                    target_repo,
                    script_rel,
                    output_dir=tr_out,
                    script_args=script_args,
                    project=row.get("project") or "external",
                    interventions=interventions,
                    timeout=90,
                    offline=offline,
                    auto_stub_missing=body.get("auto_stub_missing") is True,
                )
            elapsed_ms = round((datetime.now().timestamp() - t0) * 1000.0, 1)
            norm = dict(res)
            norm["run_id"] = (res.get("run_ids") or [None])[0] or res.get("trial_id") or ""
            norm["stdout_tail"] = (res.get("stdout") or "")[-2000:]
            norm["stderr_tail"] = (res.get("stderr") or "")[-2000:]
            norm["elapsed_ms"] = elapsed_ms
            return JSONResponse({"source_id": source_id, "script_rel": script_rel, "trace": norm}, headers={"Cache-Control": "no-store"})
        except (FileNotFoundError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except Exception:
            logging.exception("L2 trace failed")
            return JSONResponse({"error": "L2 隔离试跑未完成"}, 500)

    async def api_checkup_scrub(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            raw_ctype = request.headers.get("content-type") or ""
            ctype = raw_ctype.lower()
            filename = "document.txt"
            raw_bytes = b""
            strip_embeddings = True
            if "multipart/form-data" in ctype:
                from email.parser import BytesParser
                from email.policy import default as email_policy
                raw_body = await request.body()
                if len(raw_body) > 17 * 1024 * 1024:
                    return JSONResponse({"error": "文件超过 16 MB 限制"}, 413)
                msg = BytesParser(policy=email_policy).parsebytes(
                    f"Content-Type: {raw_ctype}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1", errors="ignore") + raw_body
                )
                found_part = None
                if msg.is_multipart():
                    for part in msg.iter_parts():
                        pname = part.get_param("name", header="content-disposition")
                        if pname == "strip_embeddings":
                            val = (part.get_payload(decode=True) or b"").decode("utf-8", errors="ignore").strip().lower()
                            strip_embeddings = val not in ("0", "false", "no")
                        elif pname == "file" or part.get_filename():
                            found_part = part
                if found_part is None:
                    raise ValueError("请上传需要洗净的文件")
                filename = Path(found_part.get_filename() or "upload.bin").name
                raw_bytes = found_part.get_payload(decode=True) or b""
            else:
                body = await request.json()
                if not isinstance(body, dict):
                    raise ValueError("请求格式无效")
                filename = Path(str(body.get("filename") or "snippet.txt")).name
                strip_embeddings = bool(body.get("strip_embeddings", True))
                raw_bytes = str(body.get("content") or "").encode("utf-8")
            if len(raw_bytes) > 16 * 1024 * 1024:
                return JSONResponse({"error": "文件超过 16 MB 限制"}, 413)

            ext = Path(filename).suffix.lower()
            if ext in {".pptx", ".xlsx", ".docx", ".zip"}:
                scrubbed = await run_in_threadpool(
                    scrub_container_artifact,
                    raw_bytes,
                    strip_comments=True,
                    strip_hidden_sheets=True,
                    strip_embeddings=strip_embeddings,
                )
                cleaned_bytes = scrubbed["cleaned_bytes"]
                after_rep = scrubbed["after"]
                before_rep = scrubbed["before"]
                return JSONResponse(
                    {
                        "mode": "container",
                        "filename": f"clean-{filename}",
                        "removed_parts": scrubbed["removed_parts"],
                        "removed_hidden_sheets": scrubbed["removed_hidden_sheets"],
                        "before_counts": {
                            "hidden_sheets": len(before_rep["hidden_sheets"]),
                            "comments": len(before_rep["comment_parts"]),
                            "embedded_parts": len(before_rep["embedded_parts"]),
                        },
                        "after_counts": {
                            "hidden_sheets": len(after_rep["hidden_sheets"]),
                            "comments": len(after_rep["comment_parts"]),
                            "embedded_parts": len(after_rep["embedded_parts"]),
                        },
                        "verified_clean": scrubbed["verified_clean"],
                        "download_b64": base64.b64encode(cleaned_bytes).decode("ascii"),
                    },
                    headers={"Cache-Control": "no-store"},
                )
            text = raw_bytes.decode("utf-8", errors="replace")
            stripped, zw_n = strip_zero_width(text)
            cleaned, counts = sanitize_text(stripped)
            residual_secrets = scan_for_secrets(cleaned)
            return JSONResponse(
                {
                    "mode": "text",
                    "filename": f"clean-{filename}",
                    "sanitized_text": cleaned,
                    "zero_width_removed": zw_n,
                    "redactions": sum(counts.values()) + zw_n,
                    "by_rule": counts,
                    "verified_clean": len(residual_secrets) == 0,
                },
                headers={"Cache-Control": "no-store"},
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except Exception:
            logging.exception("Artifact scrub failed")
            return JSONResponse({"error": "文件洗净未完成，请确认文件格式有效"}, 500)

    def _snap_store():
        return FolderSnapshotStore(root)

    async def api_folder_snapshots(request):
        source_id = request.path_params["source_id"]
        if request.method == "GET":
            if tracker is None:
                return JSONResponse({"snapshots": []}, headers={"Cache-Control": "no-store"})
            with tracker.lock:
                row = tracker.rows.get(source_id)
            if row is None or row.get("kind") not in ("local", "sync"):
                return JSONResponse({"error": "找不到已追踪的本地目录"}, 404)
            try:
                rows = _snap_store().list(source_id)
                return JSONResponse({"source_id": source_id, "snapshots": rows}, headers={"Cache-Control": "no-store"})
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 400)
        if blocked := _guard_post(request):
            return blocked
        try:
            if tracker is None:
                raise ValueError("当前未启用目录追踪")
            with tracker.lock:
                row = tracker.rows.get(source_id)
            if row is None or row.get("kind") not in ("local", "sync"):
                raise ValueError("找不到已追踪的本地目录")
            target_dir = Path(row["target"])
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            action = str(body.get("action") or "create").strip()
            store = _snap_store()
            if action == "create":
                label = str(body.get("label") or "操作前快照").strip()
                async with bench.writer:
                    meta = await run_in_threadpool(store.create, source_id, target_dir, label=label)
                return JSONResponse({"snapshot": meta, "snapshots": store.list(source_id)}, headers={"Cache-Control": "no-store"})
            snap_id = str(body.get("snap_id") or "").strip()
            if not snap_id:
                raise ValueError("请指定快照编号 (snap_id)")
            if action == "preview_restore":
                preview = await run_in_threadpool(store.preview_restore, source_id, target_dir, snap_id)
                return JSONResponse({"preview": preview}, headers={"Cache-Control": "no-store"})
            if action == "restore":
                async with bench.writer:
                    res = await run_in_threadpool(store.restore, source_id, target_dir, snap_id)
                return JSONResponse({"result": res, "snapshots": store.list(source_id)}, headers={"Cache-Control": "no-store"})
            if action == "delete":
                async with bench.writer:
                    res = await run_in_threadpool(store.delete, source_id, snap_id)
                return JSONResponse({"result": res, "snapshots": store.list(source_id)}, headers={"Cache-Control": "no-store"})
            raise ValueError(f"不支持的快照操作: {action}")
        except (FileNotFoundError, ValueError) as exc:
            code = 404 if isinstance(exc, FileNotFoundError) else 400
            return JSONResponse({"error": str(exc)}, code)
        except Exception:
            logging.exception("Folder snapshot failed")
            return JSONResponse({"error": "文件夹快照操作未完成"}, 500)

    async def api_ci_template(request):
        target = str(request.query_params.get("target") or "github").strip()
        try:
            tpl = render_ci_template(target)
            return JSONResponse(tpl, headers={"Cache-Control": "no-store"})
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)

    async def api_chaos(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            preset = str(body.get("preset") or "").strip()
            out_dir = root / "chaos" / uuid4().hex[:8]
            if preset == "demo":
                res = await run_in_threadpool(run_demo_chaos_suite, out_dir)
                return JSONResponse(res, headers={"Cache-Control": "no-store"})
            source_id = str(body.get("source_id") or "").strip()
            script_rel = str(body.get("script_rel") or "").strip()
            if not source_id or tracker is None:
                raise ValueError("请选择已追踪的本地目录或使用 preset='demo'")
            with tracker.lock:
                row = tracker.rows.get(source_id)
            if row is None or row.get("kind") not in ("local", "sync"):
                raise ValueError("找不到已追踪的本地目录")
            target_repo = Path(row["target"])
            if not script_rel:
                prof = await run_in_threadpool(scan_repo, target_repo)
                py_files = prof.get("python_files") or []
                script_rel = next((f for f in py_files if re.search(r"(?:main|app|agent)\.py$", f, re.I)), py_files[0] if py_files else "")
            if not script_rel:
                raise ValueError("未找到可打靶的 Python 脚本，请手动指定 script_rel")
            res = await run_in_threadpool(run_chaos_suite, target_repo, script_rel, output_dir=out_dir)
            return JSONResponse(res, headers={"Cache-Control": "no-store"})
        except (FileNotFoundError, ValueError) as exc:
            code = 404 if isinstance(exc, FileNotFoundError) else 400
            return JSONResponse({"error": str(exc)}, code)
        except Exception:
            logging.exception("Chaos suite failed")
            return JSONResponse({"error": "混沌打靶执行未完成"}, 500)

    async def api_replay_fork(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            if body.get("mode") == "local_tools":
                res = await run_checkpoint_fork(
                    checkpoint=body.get("checkpoint", 4), items=body.get("items"),
                    use_cache=body.get("use_cache", False), block_all=body.get("block_all", False),
                )
                return JSONResponse(res, headers={"Cache-Control": "no-store"})
            diverge_at = max(1, int(body.get("diverge_at") or 3))
            override_note = str(body.get("override_note") or "").strip()
            turns = body.get("steps") if isinstance(body.get("steps"), list) else []
            inv_id = str(body.get("inv_id") or "").strip()
            if not turns and inv_id:
                try:
                    loaded = inv_store.load(inv_id)
                    tl = loaded.get("timeline") or []
                    idx = 0
                    for ev in tl:
                        if ev.get("kind") in ("tool_call", "bisect", "step_bisect"):
                            idx += 1
                            pl = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
                            tname = str(pl.get("tool") or ev.get("kind") or f"step_{idx}")
                            turns.append({
                                "iteration": idx,
                                "tool": tname,
                                "summary": f"历史事件：{tname}",
                                "output": str(pl.get("status") or "recorded"),
                            })
                        if idx >= 8:
                            break
                except FileNotFoundError:
                    pass
            res = await run_in_threadpool(
                simulate_time_travel_fork,
                turns,
                diverge_at=diverge_at,
                override_note=override_note,
            )
            return JSONResponse(res, headers={"Cache-Control": "no-store"})
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except Exception:
            logging.exception("Time travel replay fork failed")
            return JSONResponse({"error": "时间旅行分叉重放未完成"}, 500)

    async def api_suite(request):
        runner = RegressionSuiteRunner(root)
        if request.method == "GET":
            discovered = [p.name for p in runner.discover_tests()]
            history_rows = runner.list_history(limit=12)
            return JSONResponse(
                {"discovered_tests": discovered, "history": history_rows},
                headers={"Cache-Control": "no-store"},
            )
        if blocked := _guard_post(request):
            return blocked
        try:
            async with bench.writer:
                res = await run_in_threadpool(runner.run_suite)
            return JSONResponse(res, headers={"Cache-Control": "no-store"})
        except Exception:
            logging.exception("Regression suite run failed")
            return JSONResponse({"error": "批量回归套件执行未完成"}, 500)

    async def forensics(request):
        if blocked := _guard_post(request):
            return blocked
        from .workbench_forensics import InspectionInputError, run_inspection
        buf = bytearray()
        async for chunk in request.stream():
            if len(buf) + len(chunk) > 2 * 1024 * 1024:
                return JSONResponse({"error": "输入超过 2 MiB，请缩小样本。"}, 413)
            buf.extend(chunk)
        try:
            body = json.loads(buf)
            result = await run_in_threadpool(
                run_inspection, request.path_params["action"], body, tracker=tracker, inv_store=inv_store
            )
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError) as exc:
            reason = str(exc) if isinstance(exc, InspectionInputError) else "请核对文件格式和字段。"
            return JSONResponse({"error": reason}, 400)
        except Exception:
            logging.exception("Local forensics failed")
            return JSONResponse({"error": "隔离检查未完成，请检查本地依赖后重试。"}, 500)

    async def inv_forensics(request):
        if blocked := _guard_post(request):
            return blocked
        from .workbench_forensics import export_investigation
        try:
            loaded = inv_store.load(request.path_params["inv_id"])
        except (FileNotFoundError, ValueError):
            return JSONResponse({"error": "找不到调查记录"}, 404)
        try:
            result = await run_in_threadpool(export_investigation, loaded["meta"])
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except Exception:
            logging.exception("Investigation forensics export failed")
            return JSONResponse({"error": "调查单取证包未通过生成或复检。"}, 500)

    async def inv_postmortem(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            inv_id = request.path_params["inv_id"]
            loaded = inv_store.load(inv_id)
            all_invs = inv_store.list_all()
            pm = build_unified_postmortem(loaded, all_investigations=all_invs)
            pm["asi09_guard"] = evaluate_asi09_rubber_stamp_guard(loaded)
            return JSONResponse(pm, headers={"Cache-Control": "no-store"})
        except FileNotFoundError as exc:
            return JSONResponse({"error": str(exc)}, 404)
        except Exception:
            logging.exception("Postmortem generation failed")
            return JSONResponse({"error": "复盘单生成未完成"}, 500)

    async def api_swarm_import(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            project = str(body.get("project") or "swarm-session").strip()
            filename = str(body.get("filename") or "trajectory.jsonl").strip()
            archive_b64 = body.get("archive_b64")
            archive_text = body.get("archive_text")
            if isinstance(archive_b64, str) and archive_b64.strip():
                raw_bytes = base64.b64decode(archive_b64.strip())
            elif isinstance(archive_text, str) and archive_text.strip():
                raw_bytes = archive_text.encode("utf-8")
            else:
                raise ValueError("请提供 JiuwenSwarm 轨迹归档内容（archive_b64 或 archive_text）")

            diag_payload = body.get("diagnosis_json")
            if isinstance(diag_payload, str):
                diag_payload = json.loads(diag_payload) if diag_payload.strip() else None
            elif diag_payload is not None and not isinstance(diag_payload, dict):
                raise ValueError("diagnosis_json 必须为 JSON 对象")

            parsed = await run_in_threadpool(
                import_swarm_trajectory_archive,
                raw_bytes,
                filename=filename,
                diagnosis_payload=diag_payload,
                redact=True,
            )
            question = str(body.get("question") or "").strip()
            if not question:
                diag_summary = (parsed.get("diagnosis") or {}).get("trajectory_summary") or ""
                if diag_summary:
                    question = f"复核 JiuwenSwarm 会话 {parsed.get('session_id') or '-'}：{diag_summary[:200]}"
                else:
                    question = f"复核 JiuwenSwarm 轨迹归档 {parsed.get('session_id') or filename}（{parsed['integrity']['finished_records']} 条 span）"

            repo_root = None
            source_id = body.get("source_id")
            if source_id and tracker is not None:
                with tracker.lock:
                    row = tracker.rows.get(source_id)
                if row and row.get("kind") in ("local", "sync"):
                    repo_root = row["target"]
            elif project in manifests:
                repo_root = str(manifests[project].path.parent)

            async with bench.writer:
                created = inv_store.create(
                    project,
                    question,
                    repo_root=repo_root,
                    script_rel=str(body.get("script_rel")).strip() if body.get("script_rel") else None,
                    source_id=str(source_id) if source_id else None,
                    auto_intake=bool(repo_root),
                    swarm_context=parsed,
                )
            return JSONResponse(inv_store.load(created["inv_id"]), headers={"Cache-Control": "no-store"})
        except (ValueError, json.JSONDecodeError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except Exception:
            logging.exception("Swarm trajectory archive import failed")
            return JSONResponse({"error": "Swarm 轨迹归档导入未完成"}, 500)

    async def api_swarm_demo_tomato(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            body = await request.json() if (await request.body()) else {}
            if not isinstance(body, dict):
                body = {}
            from agentbisect.workbench_demos import import_tomato_demo_investigation

            project = str(body.get("project") or "tomato-reviewer").strip() or "tomato-reviewer"
            async with bench.writer:
                loaded = await run_in_threadpool(
                    import_tomato_demo_investigation,
                    inv_store,
                    sdk_store,
                    project=project,
                )
            return JSONResponse(loaded, headers={"Cache-Control": "no-store"})
        except Exception:
            logging.exception("Swarm tomato demo import failed")
            return JSONResponse({"error": "tomato-reviewer 示例归档导入未完成"}, 500)

    async def api_evolution_gate_demo(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            raw = await request.body()
            if len(raw) > 65536:
                return JSONResponse({"error": "候选 SKILL.md 内容过长（上限 64 KB）"}, 413)
            body = json.loads(raw) if raw else {}
            if not isinstance(body, dict):
                body = {}
            custom = body.get("custom_content")
            if custom is not None and not isinstance(custom, str):
                return JSONResponse({"error": "custom_content 必须为文本"}, 400)
            from agentbisect.workbench_demos import run_evolution_gate_showcase

            report = await run_in_threadpool(
                run_evolution_gate_showcase,
                custom_content=custom,
            )
            return JSONResponse(report, headers={"Cache-Control": "no-store"})
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except Exception:
            logging.exception("Evolution gate demo failed")
            return JSONResponse({"error": "Skill 进化门禁演练未完成"}, 500)

    async def inv_escalate(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            inv_id = request.path_params["inv_id"]
            body = await request.json()
            if not isinstance(body, dict):
                body = {}
            reason = str(body.get("reason") or "").strip()
            host_supports_swarm = bool(body.get("host_supports_swarm", False))
            decisive = body.get("decisive_counterexample")
            async with bench.writer:
                esc = inv_store.escalate_to_independent_review(
                    inv_id,
                    reason=reason,
                    host_supports_swarm=host_supports_swarm,
                    decisive_counterexample=decisive if isinstance(decisive, dict) else None,
                )
            loaded = inv_store.load(inv_id)
            return JSONResponse({**loaded, "escalation": esc}, headers={"Cache-Control": "no-store"})
        except FileNotFoundError as exc:
            return JSONResponse({"error": str(exc)}, 404)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except Exception:
            logging.exception("Independent review escalation failed")
            return JSONResponse({"error": "独立复核升级未完成"}, 500)

    async def inv_export_rsi(request):
        if blocked := _guard_post(request):
            return blocked
        try:
            inv_id = request.path_params["inv_id"]
            body = await request.json()
            if not isinstance(body, dict):
                body = {}
            async with bench.writer:
                exported = await run_in_threadpool(
                    inv_store.export_rsi_cases,
                    inv_id,
                    case_id_prefix=str(body.get("case_id_prefix") or "").strip() or None,
                    normal_control_input=str(body.get("normal_control_input") or "").strip() or None,
                    normal_control_rubric=str(body.get("normal_control_rubric") or "").strip() or None,
                )
            return JSONResponse(exported, headers={"Cache-Control": "no-store"})
        except FileNotFoundError as exc:
            return JSONResponse({"error": str(exc)}, 404)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except Exception:
            logging.exception("RSI export failed")
            return JSONResponse({"error": "RSI 评测集导出未完成"}, 500)

    app = Starlette(lifespan=None if _source else lifespan, routes=[Route("/api/workspace", workspace),
                            Route("/api/forensics/{action}", forensics, methods=["POST"]),
                            Route("/api/labs/{kind}", start_lab, methods=["POST"]),
                            Route("/api/labs/{kind}/{uid}", read_lab),
                            Route("/api/labs/{kind}/{uid}/tests.zip", read_lab),
                            Route("/api/diagnoses/{uid}", diagnosis),
                            Route("/api/investigations", investigate_step, methods=["POST"]),
                            Route("/api/cases", save_case, methods=["POST"]),
                            Route("/api/run", run, methods=["POST"]),
                            Route("/api/experiments", experiments),
                            Route("/api/experiments/{name}", experiments, methods=["POST"]),
                            Route("/api/experiments/{uid}/report", experiment_report),
                            Route("/api/history", history),
                            Route("/api/item/{uid}/{name}", artifact),
                            Route("/api/relay", relay, methods=["GET","POST"]),
                            Route("/api/relay/replay", relay, methods=["POST"]),
                            Route("/api/relay/{uid}", relay),
                            Route("/api/preflight", preflight, methods=["GET", "POST"]),
                            Route("/api/preflight/{uid}", preflight_detail),
                            Route("/api/sdk/regression/{uid}", sdk_regression),
                            Route("/api/sdk/manifests", sdk_manifests),
                            Route("/api/sdk/runs", sdk_runs),
                            Route("/api/sdk/runs/{run_id}", sdk_run_detail),
                            Route("/api/sdk/runs/{run_id}/diff/{other_id}", sdk_diff),
                            Route("/api/sdk/runs/{run_id}/artifact/{stage}/{rel_path:path}", sdk_artifact),
                            Route("/api/sdk/investigate", sdk_investigate, methods=["POST"]),
                            Route("/api/sdk/fork", sdk_fork, methods=["POST"]),
                            Route("/api/investigator", inv_list),
                            Route("/api/investigator/start", inv_start, methods=["POST"]),
                            Route("/api/investigator/{inv_id}", inv_detail),
                            Route("/api/investigator/{inv_id}/decide", inv_decide, methods=["POST"]),
                            Route("/api/investigator/{inv_id}/continue", inv_continue, methods=["POST"]),
                            Route("/api/investigator/{inv_id}/verify-fix", inv_verify_fix, methods=["POST"]),
                            Route("/api/investigator/{inv_id}/bisect", inv_bisect, methods=["POST"]),
                            Route("/api/investigator/{inv_id}/step-bisect", inv_step_bisect, methods=["POST"]),
                            Route("/api/investigator/{inv_id}/export-repro", inv_export_repro, methods=["POST"]),
                            Route("/api/investigator/{inv_id}/bundle", inv_bundle, methods=["POST"]),
                            Route("/api/investigator/{inv_id}/postmortem", inv_postmortem, methods=["POST"]),
                            Route("/api/investigator/{inv_id}/forensics", inv_forensics, methods=["POST"]),
                            Route("/api/investigator/{inv_id}/escalate", inv_escalate, methods=["POST"]),
                            Route("/api/investigator/{inv_id}/export-rsi", inv_export_rsi, methods=["POST"]),
                            Route("/api/swarm/import", api_swarm_import, methods=["POST"]),
                            Route("/api/swarm/demo-tomato", api_swarm_demo_tomato, methods=["POST"]),
                            Route("/api/evolution-gate/demo", api_evolution_gate_demo, methods=["POST"]),
                            Route("/api/patch-compete", api_patch_compete, methods=["GET", "POST"]),
                            Route("/api/patch-compete/{uid}", api_patch_compete_detail),
                            Route("/api/patch-compete/{uid}/pytest", api_patch_compete_pytest),
                            Route("/api/safe-rehearse", api_safe_rehearse, methods=["POST"]),
                            Route("/api/memory", api_memory, methods=["GET", "POST"]),
                            Route("/api/checkup", api_checkup, methods=["POST"]),
                            Route("/api/checkup/scrub", api_checkup_scrub, methods=["POST"]),
                            Route("/api/tracking/{source_id}/snapshots", api_folder_snapshots, methods=["GET", "POST"]),
                            Route("/api/ci-gate", api_ci_gate, methods=["POST"]),
                            Route("/api/ci-template", api_ci_template),
                            Route("/api/chaos", api_chaos, methods=["POST"]),
                            Route("/api/replay/fork", api_replay_fork, methods=["POST"]),
                            Route("/api/suite", api_suite, methods=["GET", "POST"]),
                            Route("/api/doctor", api_doctor),
                            Route("/api/quickstart", api_quickstart, methods=["POST"]),
                            Route("/api/sanitize", api_sanitize, methods=["POST"]),
                            Route("/api/trace", api_trace, methods=["POST"])])
    if _source:
        # Never expose a write handler or a static directory through an evidence mount.
        for route in app.routes:
            route.methods.intersection_update({"GET", "HEAD"})
        app.routes[:] = [r for r in app.routes if r.methods and r.path != "/api/workspace"]
        return app
    app.routes.extend([Route("/api/tracking", connect, methods=["POST"]),
                       Route("/api/tracking/run-recommended", connect, methods=["POST"]),
                       Route("/api/intake", connect, methods=["POST"]),
                       Route("/api/folder", connect, methods=["POST"]),
                       Route("/api/assistant", connect, methods=["POST"])])
    for src in sources.values():
        if src.prefix:
            app.mount(src.prefix, create_app(src.root, manifests_root=manifests_root, _source=src))
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
    app.mount("/", _WorkbenchFiles(directory=HERE/"web", html=True))
    return app
