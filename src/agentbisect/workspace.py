"""Index local evidence without running an agent. Workbench archives remain separate."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from pathlib import Path
from uuid import uuid4

from .checks import export_regression
from .diagnose import _perturb_csv_bytes, investigate_manifest
from .runner import GenericRunner
from .runs import Interventions, RunStore, _write_json, snapshot_tree


def load_report(path):
    report = json.loads(path.read_bytes())
    if not isinstance(report, dict):
        raise ValueError("记录内容无效")
    return report


class Source:
    def __init__(self, root, *, archived=False):
        self.root = Path(root).resolve()
        self.id = hashlib.sha256(str(self.root).encode()).hexdigest()[:16]
        self.prefix = "/evidence/" + self.id if archived else ""
        bare = archived and (self.root / "runs").is_dir() and not (self.root / "sdk_store").exists()
        self.store = RunStore(self.root if bare else self.root / "sdk_store", create=not archived)

    def diagnosis(self, uid):
        if not isinstance(uid, str) or not re.fullmatch("[a-f0-9]{12}", uid):
            raise ValueError("调查编号无效")
        result = load_report(self.store.root / "diagnoses" / (uid + ".json"))
        if result["diag_id"] != uid:
            raise ValueError("调查来源不一致")
        return result

    def index(self, saved):
        rows, skipped = [], 0
        for kind, paths, fields in [
            ("diag", (self.store.root / "diagnoses").glob("*.json"),
             ("status", "checks", "parent", "operation", "mode", "baseline_run_id", "watch_results")),
            ("memory", self.root.glob("labs/memory/*/report.json"), ("artifact","head","roles")),
            ("review", self.root.glob("labs/review/*/report.json"), ("artifact","head","verdict")),
            ("relay", self.root.glob("relay/*/report.json"),
             ("artifact", "mode", "parent", "source", "patch")),
            ("preflight", self.root.glob("preflight/*/report.json"), ("artifact", "phase", "expected")),
            ("legacy", self.root.glob("*/experiment.json"), ("case", "east", "created", "parent")),
            ("run", self.store.runs_dir.glob("*/run.json"),
             ("agent_id", "status", "origin", "parent_run_id", "created_at", "event_count", "error_count")),
        ]:
            for path in paths:
                try:
                    data = load_report(path)
                    uid = path.stem if kind == "diag" else path.parent.name
                    key = {"diag": "diag_id", "run": "run_id"}.get(kind, "id")
                    if (not re.fullmatch("[a-f0-9]{12}" if kind == "diag" else "[a-f0-9]{32}", uid)
                            or data[key] != uid or not isinstance(data["project"], str)):
                        raise ValueError("编号无效")
                    item = {k: data[k] for k in fields if k in data}
                    if kind == "diag":
                        item["roles"] = {t["run_id"]: t["role"] for t in data["trials"]}
                        item["intervened"] = any(t.get("matches_clean_control") for t in data["trials"])
                    if kind == "review":
                        item["roles"] = {cell["run_id"]: "code" for candidate in data["candidates"].values()
                                         for cell in candidate["cells"].values()}
                    if kind in ("relay", "preflight"):
                        # A replay can reuse sessions. Keep the many-to-many links within this source.
                        groups = data.get("variants", {}) if kind == "relay" else {"preflight": data}
                        roles = {}
                        if preview := data.get("preview"):
                            roles[preview["run_id"]] = "preview"
                        for variant in groups.values():
                            for role, run in zip(("build", "review", "dispatch"), variant.get("runs", [])):
                                roles[run] = role
                            for engine, branch in variant.get("branches", {}).items():
                                roles[branch["run_id"]] = engine
                        item["roles"] = roles
                    row_id = f"{self.id}/{kind}/{uid}"
                    rows.append(dict(id=uid, project=data["project"], kind=kind, saved=row_id in saved,
                                     time=int(path.stat().st_mtime * 1000), **item))
                except (ValueError, KeyError, TypeError, AttributeError, OSError):
                    skipped += 1
                    logging.warning("Skipping malformed evidence %s", path)
        rows.sort(key=lambda r: r["time"], reverse=True)
        label = f"{self.root.parent.name} / {self.root.name}" if self.prefix else "本地工作区"
        return dict(id=self.id, prefix=self.prefix, label=label, records=rows, skipped=skipped)


def input_preview(manifest, value=None):
    """Only inspect CSV text from a trusted project seed. No imports or model initialization."""
    for path in sorted(manifest.seed_workspace.rglob("*.csv")):
        if not path.resolve().is_relative_to(manifest.seed_workspace) or path.stat().st_size > 2_000_000:
            continue
        try:
            probe = _perturb_csv_bytes(path.read_bytes(), manifest.protected_columns, value=value)
        except UnicodeError:
            continue
        if probe:
            return {"file": path.relative_to(manifest.seed_workspace).as_posix(), **probe[1]}
    return None


def frozen_workspace(store, meta, stage):
    """Use immutable artifact snapshots and refuse to silently replace missing state."""
    path = store.artifact_path(meta["run_id"], stage, ".")
    if not path.is_dir() or snapshot_tree(path) != meta["files_" + stage]:
        raise ValueError("工作区快照缺失或内容已变化，无法从原状态重跑。请新建调查。")
    return path


def valid_run(store, uid, project):
    meta = store.load_run(uid)["meta"]
    if (meta["project"] != project or meta["run_id"] != uid
            or meta["status"] != "completed" or meta["error_count"]):
        raise ValueError("来源运行不完整或项目不匹配")
    return meta


async def intervene(manifest, store, parent, index):
    """Run only the proposed downstream experiment on the carried input."""
    candidates = parent["candidates"]
    options = candidates["bool_toggles"]
    if (type(index) is not int or not 0 <= index < len(options)
            or parent["checks"].get("state_consistency") != "fail"):
        raise ValueError("请选择本次调查发现的可用参数")
    choice = options[index]
    trials = {t["role"]: t["run_id"] for t in parent["trials"]}
    prior = valid_run(store, trials["carried_state_probe"], manifest.project)
    clean = valid_run(store, trials["clean_seed_control"], manifest.project)
    source = frozen_workspace(store, prior, "before")
    frozen_workspace(store, clean, "after")
    iv = Interventions(tool_arg_overrides={choice["tool"]: {choice["arg"]: choice["to"]}})
    branch = await GenericRunner(manifest, store).execute(
        source_workspace=source, parent_run_id=prior["run_id"], mode="stub",
        origin="fork", interventions=iv, tag="manual-probe")
    result = valid_run(store, branch["run_id"], manifest.project)
    frozen_workspace(store, result, "after")
    files = candidates["report_files"] + candidates["state_files"]
    matched = bool(candidates["report_files"] and result["interventions_applied"]
                   and result["files_before"] == prior["files_before"]
                   and clean["revision_set"] == {k: v for k, v in result["revision_set"].items()
                                                      if k != "tool_overrides"}
                   and all(clean["files_after"].get(f) and
                           clean["files_after"][f] == result["files_after"].get(f) for f in files))
    trial = dict(role="counterfactual", run_id=result["run_id"], intervention=choice,
                 matches_clean_control=matched, outcome="supported" if matched else "not_supported")
    # Every intervention is a new report. Do not rewrite the original verdict or Watch.
    uid = uuid4().hex[:12]
    report = dict(parent, diag_id=uid, parent=parent["diag_id"], operation="intervene",
                  status="confirmed_and_mitigated" if matched else "confirmed_unmitigated",
                  trials=[t for t in parent["trials"] if t["role"] != "counterfactual"] + [trial],
                  advices=[a for a in parent["advices"] if a["kind"] != "fix_proposal"])
    report["regression"] = export_regression(store.root / "regressions", report)
    _write_json(store.root / "diagnoses" / (uid + ".json"), report)
    return report


async def experiment(source, manifests, body):
    if not isinstance(body, dict) or body.get("project") not in manifests:
        raise ValueError("请选择已接入项目")
    store = source.store
    manifest = manifests[body["project"]]
    op = body.get("action")
    args = set(body) - {"project", "action"}
    if op == "probe" and args <= {"value"}:
        value = None
        mutation = None
        if "value" in body:
            try:
                value = float(body["value"])
            except (TypeError, ValueError, OverflowError):
                raise ValueError("请输入有效数值") from None
            if not math.isfinite(value) or isinstance(body["value"], bool):
                raise ValueError("请输入有效数值")
            mutation = input_preview(manifest, value)
            if not mutation:
                raise ValueError("当前项目没有可修改的数值列")
        return await investigate_manifest(manifest.path, store, probe_only=True, value=value,
                                          expected_mutation=mutation)
    if (op == "intervene" and args == {"id", "index"}) or (op == "recheck" and args == {"id"}):
        parent = source.diagnosis(body["id"])
        if parent["project"] != manifest.project or parent["mode"] != "stub":
            raise ValueError("只支持当前项目的离线调查")
        if op == "intervene":
            return await intervene(manifest, store, parent, body["index"])
        baseline = valid_run(store, parent["baseline_run_id"], manifest.project)
        mutation = next((t.get("mutation") for t in parent["trials"]
                         if t.get("role") == "carried_state_probe"), None)
        if (not mutation or snapshot_tree(manifest.seed_workspace) != baseline["files_before"]
                or list(manifest.protected_columns) != parent.get("protected_columns", list(manifest.protected_columns))
                or manifest.watches != parent["watches"]):
            raise ValueError("初始输入或检查规则已变化，请新建调查")
        return await investigate_manifest(manifest.path, store, probe_only=True,
                                          value=float(mutation["new"]), expected_mutation=mutation,
                                          parent=parent["diag_id"])
    raise ValueError("无效的实验条件")
