"""Loopback workbench. Each experiment forks a frozen openJiuwen checkpoint."""
import asyncio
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

from .behavior_memory import BehaviorMemoryStore, BehaviorRule
from .bundle import render_incident_html
from .checkpoint import Store, local_path, write_json
from .ci_gate import run_ci_gate
from .diagnose import audit_run, investigate_manifest
from .handoff import SUITES, Office, Releases, Tickets, capture
from .intake import draft_manifest, scan_repo
from .investigator import InvestigationStore, run_investigation
from .operators import execute_artifact_deep_scan
from .parts import inspect
from .runner import GenericRunner, Manifest, load_callable
from .runs import Interventions, diff_runs, _write_json
from .sanitize import sanitize_text, scan_for_secrets
from .workspace import Source, experiment, frozen_workspace, input_preview
from . import assistant
from .tracking import Tracker, INTERVAL
from .folder_picker import pick_folder

HERE = Path(__file__).parent
PROJECTS = {adapter.name: adapter for adapter, _ in SUITES}
FILES = {"release": "release.zip", "office": "recipient.pptx", "tickets": "events.json"}
REPORT = "experiment.json"
CONTRACT = "handoff.contract.json"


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

    tracker = None if _source else Tracker(root)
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
            return JSONResponse(inv_store.load(request.path_params["inv_id"]), headers={"Cache-Control": "no-store"})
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
                project = project or row["project"]
            elif project in manifests:
                repo_root = str(manifests[project].path.parent)
            if not project or not question:
                raise ValueError("请提供项目和调查问题")
            created = inv_store.create(
                project,
                question,
                repo_root=repo_root,
                script_rel=str(script_rel) if script_rel else None,
                budget=body.get("budget") if isinstance(body.get("budget"), dict) else None,
                source_id=str(source_id) if source_id else None,
            )
            if body.get("run_now", True):
                async with bench.writer:
                    loaded = await run_investigation(
                        sdk_store.root,
                        created["inv_id"],
                        mode=mode,
                        env_file=default_env,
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
            meta = inv_store.apply_human_decision(
                request.path_params["inv_id"],
                str(body.get("decision") or ""),
                rule_text=str(body.get("rule_text") or ""),
            )
            return JSONResponse({"meta": meta}, headers={"Cache-Control": "no-store"})
        except (FileNotFoundError, ValueError) as exc:
            code = 404 if isinstance(exc, FileNotFoundError) else 400
            return JSONResponse({"error": str(exc)}, code)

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
                    run_self_check=bool(body.get("run_self_check", True)),
                )
            loaded = inv_store.load(request.path_params["inv_id"])
            return JSONResponse({"export": record, "meta": loaded["meta"]}, headers={"Cache-Control": "no-store"})
        except (FileNotFoundError, ValueError) as exc:
            code = 404 if isinstance(exc, FileNotFoundError) else 400
            return JSONResponse({"error": str(exc)}, code)
        except Exception:
            logging.exception("Export repro test failed")
            return JSONResponse({"error": "导出独立回归测试失败"}, 500)

    mem_store = BehaviorMemoryStore(root)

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
                bp.write_text(html_str, encoding="utf-8")
                _write_json(out_dir / "redaction_receipt.json", receipt)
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
            q = (request.query_params.get("q") or "").strip()
            include_sup = request.query_params.get("include_superseded", "1").lower() not in ("0", "false", "no")
            if q:
                rules = mem_store.recall(query=q, include_superseded=include_sup, limit=50)
            else:
                rules = mem_store.list_rules(include_superseded=include_sup)
            return JSONResponse({"rules": rules, "total": len(rules)}, headers={"Cache-Control": "no-store"})
        if blocked := _guard_post(request):
            return blocked
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求格式无效")
            action = str(body.get("action") or "add").strip()
            if action == "supersede":
                old_id = str(body.get("old_rule_id") or "").strip()
                if not old_id:
                    raise ValueError("请提供被替代的规则编号")
                new_id = str(body.get("rule_id") or f"rule-{uuid4().hex[:8]}").strip()
                new_rule = BehaviorRule(
                    rule_id=new_id,
                    summary=str(body.get("summary") or "").strip(),
                    affected_files=[str(x).strip() for x in (body.get("affected_files") or []) if str(x).strip()],
                    affected_tools=[str(x).strip() for x in (body.get("affected_tools") or []) if str(x).strip()],
                    repro_test=str(body.get("repro_test") or "").strip(),
                    verified_commit=str(body.get("verified_commit") or "").strip(),
                    body=str(body.get("body") or "").strip(),
                )
                async with bench.writer:
                    res = mem_store.supersede(old_id, new_rule)
                return JSONResponse(res, headers={"Cache-Control": "no-store"})
            if action == "add":
                rule_id = str(body.get("rule_id") or f"rule-{uuid4().hex[:8]}").strip()
                rule = BehaviorRule(
                    rule_id=rule_id,
                    summary=str(body.get("summary") or "").strip(),
                    affected_files=[str(x).strip() for x in (body.get("affected_files") or []) if str(x).strip()],
                    affected_tools=[str(x).strip() for x in (body.get("affected_tools") or []) if str(x).strip()],
                    repro_test=str(body.get("repro_test") or "").strip(),
                    verified_commit=str(body.get("verified_commit") or "").strip(),
                    body=str(body.get("body") or "").strip(),
                )
                async with bench.writer:
                    saved = mem_store.save(rule)
                return JSONResponse({"rule": saved}, headers={"Cache-Control": "no-store"})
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

            if ext in {".pptx", ".xlsx", ".docx", ".zip"}:
                with tempfile.TemporaryDirectory(prefix="ab_checkup_") as td:
                    fp = Path(td) / filename
                    fp.write_bytes(raw_bytes)
                    scan = await run_in_threadpool(execute_artifact_deep_scan, fp)
                    container_report = scan.get("report") or {}
                    for hs in container_report.get("hidden_sheets") or []:
                        findings.append({
                            "kind": "hidden_sheet",
                            "severity": "high",
                            "label": "发现隐藏工作表",
                            "detail": f"表格中存在隐藏工作表：{hs}",
                        })
                    for cm in container_report.get("comments") or []:
                        findings.append({
                            "kind": "comment",
                            "severity": "medium",
                            "label": "发现内部批注/备注",
                            "detail": str(cm)[:160],
                        })
                    for emb in container_report.get("embedded_files") or []:
                        findings.append({
                            "kind": "embedded_file",
                            "severity": "medium",
                            "label": "发现嵌套附件",
                            "detail": f"文件内部嵌入了：{emb}",
                        })
                    # Also scan zip text/xml members for secrets
                    try:
                        with ZipFile(fp, "r") as zf:
                            text_chunks = []
                            for member in zf.namelist()[:60]:
                                if member.lower().endswith((".xml", ".txt", ".csv", ".json", ".rels")):
                                    data = zf.read(member)[:200_000]
                                    text_chunks.append(data.decode("utf-8", errors="ignore"))
                            joined = "\n".join(text_chunks)
                            secret_hits = scan_for_secrets(joined)
                    except Exception:
                        pass
            else:
                text = raw_bytes.decode("utf-8", errors="replace")
                secret_hits = scan_for_secrets(text)
                if secret_hits:
                    clean_txt, _ = sanitize_text(text[:2000])
                    sanitized_preview = clean_txt[:600]

            for rule_name in secret_hits:
                findings.append({
                    "kind": f"secret:{rule_name}",
                    "severity": "high",
                    "label": "疑似包含敏感信息/密钥",
                    "detail": f"检测到 {rule_name} 敏感模式（已自动打码，不展示原文）",
                })

            has_high = any(f["severity"] == "high" for f in findings)
            if has_high:
                status = "red"
                headline = f"不建议直接外发：发现 {len(findings)} 处高风险隐私或隐藏内容"
            elif findings:
                status = "yellow"
                headline = f"建议复核后再发：发现 {len(findings)} 处批注或嵌套内容"
            else:
                status = "green"
                headline = "体检通过：未发现隐藏工作表、内部批注或敏感密钥"

            return JSONResponse(
                {
                    "filename": filename,
                    "size_bytes": len(raw_bytes),
                    "status": status,
                    "headline": headline,
                    "findings": findings,
                    "container_report": container_report,
                    "sanitized_preview": sanitized_preview,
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
            report = await run_in_threadpool(run_ci_gate, target_path, memory_root=root)
            return JSONResponse({"source_id": source_id, "report": report}, headers={"Cache-Control": "no-store"})
        except (FileNotFoundError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except Exception:
            logging.exception("CI Gate failed")
            return JSONResponse({"error": "CI 门禁检查未完成"}, 500)

    app = Starlette(lifespan=None if _source else lifespan, routes=[Route("/api/workspace", workspace),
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
                            Route("/api/investigator/{inv_id}/export-repro", inv_export_repro, methods=["POST"]),
                            Route("/api/investigator/{inv_id}/bundle", inv_bundle, methods=["POST"]),
                            Route("/api/memory", api_memory, methods=["GET", "POST"]),
                            Route("/api/checkup", api_checkup, methods=["POST"]),
                            Route("/api/ci-gate", api_ci_gate, methods=["POST"])])
    if _source:
        # Never expose a write handler or a static directory through an evidence mount.
        for route in app.routes:
            route.methods.intersection_update({"GET", "HEAD"})
        app.routes[:] = [r for r in app.routes if r.methods and r.path != "/api/workspace"]
        return app
    app.routes.extend([Route("/api/tracking", connect, methods=["POST"]),
                       Route("/api/intake", connect, methods=["POST"]),
                       Route("/api/folder", connect, methods=["POST"]),
                       Route("/api/assistant", connect, methods=["POST"])])
    for src in sources.values():
        if src.prefix:
            app.mount(src.prefix, create_app(src.root, manifests_root=manifests_root, _source=src))
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
    app.mount("/", StaticFiles(directory=HERE/"web", html=True))
    return app
