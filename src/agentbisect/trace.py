"""Isolated zero-code-edit runner for openJiuwen scripts (pure stdlib parent)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence
from uuid import uuid4

from .runs import RunStore, diff_sqlite, diff_trees, snapshot_sqlite, snapshot_tree
from .shadow_replay import build_trace_command

_SKIP_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "build",
})
_SECRET_NAME_RE = re.compile(
    r"(^\.env($|\.))|(\.(pem|key|p12|pfx|crt)$)|(^id_rsa)|(^id_ed25519)|secret|credential",
    re.IGNORECASE,
)
_SECRET_ENV_RE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)", re.IGNORECASE)
_SQLITE_SUFFIXES = frozenset({".db", ".sqlite", ".sqlite3"})


def _is_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    if hasattr(path, "is_junction"):
        try:
            return bool(path.is_junction())
        except OSError:
            return False
    return False


def _is_secret_name(name: str) -> bool:
    if name.lower() in {".env.example", ".env.sample", ".env.template"}:
        return False
    return bool(_SECRET_NAME_RE.search(name))


def _copy_isolated(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=False)
    for dirpath, dirnames, filenames in os.walk(src):
        cur = Path(dirpath)
        rel_dir = cur.relative_to(src)
        dirnames[:] = [
            d for d in sorted(dirnames)
            if d not in _SKIP_DIRS and not _is_link(cur / d) and cur / d != dst
        ]
        out_dir = dst / rel_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        for fname in sorted(filenames):
            fp = cur / fname
            if _is_link(fp) or _is_secret_name(fname):
                continue
            shutil.copy2(fp, out_dir / fname)


def _snapshot_all_sqlite(ws: Path) -> dict[str, dict[str, Any]]:
    snaps: dict[str, dict[str, Any]] = {}
    for dirpath, dirnames, filenames in os.walk(ws):
        cur = Path(dirpath)
        dirnames[:] = [d for d in sorted(dirnames) if d not in _SKIP_DIRS and not _is_link(cur / d)]
        for fname in sorted(filenames):
            fp = cur / fname
            if _is_link(fp) or fp.suffix.lower() not in _SQLITE_SUFFIXES:
                continue
            rel = fp.relative_to(ws).as_posix()
            try:
                snaps[rel] = snapshot_sqlite(fp)
            except (OSError, ValueError):
                continue
    return snaps


def trace_script(
    repo_path: Path | str,
    script_rel: str | None = None,
    *,
    module_name: str | None = None,
    output_dir: Path | str,
    script_args: Sequence[str] = (),
    project: str | None = None,
    interventions: dict[str, Any] | None = None,
    attach_rail: bool = True,
    investigation_id: str | None = None,
    timeout: int = 120,
    offline: bool = False,
    replay_from: str | None = None,
    diverge_at: int | None = None,
    auto_stub_missing: bool = False,
) -> dict[str, Any]:
    """Copy a trusted local repository, inject AgentBisectRail via PYTHONPATH, and run a script or -m module."""
    repo = Path(repo_path).resolve()
    if not repo.exists() or not repo.is_dir():
        raise ValueError(f"Repository directory does not exist: {repo_path}")

    has_script = bool(script_rel and str(script_rel).strip())
    has_module = bool(module_name and str(module_name).strip())
    if has_script == has_module:
        raise ValueError("Specify exactly one of script_rel or module_name")

    rel_posix: str | None = None
    clean_module: str | None = None
    if has_script:
        script_candidate = repo / str(script_rel)
        if _is_link(script_candidate):
            raise ValueError("Refusing symlink script")
        script_resolved = script_candidate.resolve()
        if not script_resolved.is_relative_to(repo) or not script_resolved.is_file():
            raise ValueError(f"Script must be a regular file inside repository: {script_rel}")
        rel_posix = script_resolved.relative_to(repo).as_posix()
    else:
        clean_module = str(module_name).strip()
        # Validate module name before copying repository
        build_trace_command(sys.executable, repo, module_name=clean_module, script_args=list(script_args))

    out_root = Path(output_dir).resolve()
    store_dir = out_root / "runs_store"
    trial_id = uuid4().hex[:12]
    ws = out_root / "workspaces" / trial_id
    ws.parent.mkdir(parents=True, exist_ok=True)
    _copy_isolated(repo, ws)

    before_files = snapshot_tree(ws)
    before_dbs = _snapshot_all_sqlite(ws)

    store = RunStore(store_dir)
    prior_ids = {r["run_id"] for r in store.list_runs()}

    inject_dir = Path(__file__).resolve().parent / "inject"
    pkg_parent = Path(__file__).resolve().parents[1]
    existing_pp = os.environ.get("PYTHONPATH", "")
    pp_parts = [str(inject_dir), str(pkg_parent), str(ws)]
    if (ws / "src").is_dir():
        pp_parts.append(str(ws / "src"))
    if existing_pp:
        pp_parts.append(existing_pp)

    env = os.environ.copy()
    if offline:
        for k in list(env.keys()):
            if _SECRET_ENV_RE.search(k):
                env.pop(k, None)
        env["AGENTBISECT_OFFLINE"] = "1"
    env["PYTHONPATH"] = os.pathsep.join(pp_parts)
    if attach_rail or interventions is not None:
        env["AGENTBISECT_TRACE_DIR"] = str(store_dir)
    else:
        env.pop("AGENTBISECT_TRACE_DIR", None)
    env["AGENTBISECT_WORKSPACE"] = str(ws)
    env["AGENTBISECT_PROJECT"] = project or repo.name
    env["AGENTBISECT_SHIM_TAG"] = trial_id
    env["AGENTBISECT_INVESTIGATION_ID"] = investigation_id or ""
    if interventions is not None:
        env["AGENTBISECT_INTERVENTIONS_JSON"] = json.dumps(interventions, ensure_ascii=False)
    else:
        env.pop("AGENTBISECT_INTERVENTIONS_JSON", None)
    if replay_from:
        env["AGENTBISECT_REPLAY_FROM"] = str(replay_from)
    else:
        env.pop("AGENTBISECT_REPLAY_FROM", None)
    if diverge_at is not None:
        env["AGENTBISECT_DIVERGE_AT"] = str(int(diverge_at))
    else:
        env.pop("AGENTBISECT_DIVERGE_AT", None)

    stub_tmp_dir: tempfile.TemporaryDirectory[str] | None = None
    stub_log_path: Path | None = None
    stubbed_imports: list[dict[str, Any]] = []
    if auto_stub_missing:
        stub_tmp_dir = tempfile.TemporaryDirectory(prefix="agentbisect_autostub_")
        stub_log_path = Path(stub_tmp_dir.name) / f"stub_log_{trial_id}.json"
        env["AGENTBISECT_AUTO_STUB"] = "1"
        env["AGENTBISECT_AUTO_STUB_LOG"] = str(stub_log_path)
    else:
        env.pop("AGENTBISECT_AUTO_STUB", None)
        env.pop("AGENTBISECT_AUTO_STUB_LOG", None)

    cmd = build_trace_command(
        sys.executable,
        ws,
        script_rel=rel_posix,
        module_name=clean_module,
        script_args=list(script_args),
    )
    try:
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(ws),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
            rc = proc.returncode
            stdout = proc.stdout
            stderr = proc.stderr
        except subprocess.TimeoutExpired as exc:
            rc = -1
            stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = f"trace timed out after {timeout}s"

        if stub_log_path is not None and stub_log_path.is_file():
            try:
                raw_stubs = json.loads(stub_log_path.read_text(encoding="utf-8"))
                if isinstance(raw_stubs, list):
                    stubbed_imports = [item for item in raw_stubs if isinstance(item, dict)]
            except (OSError, ValueError):
                stubbed_imports = []
    finally:
        if stub_tmp_dir is not None:
            stub_tmp_dir.cleanup()

    dependency_hint = None
    if rc:
        last = stderr.rstrip().splitlines()[-1] if stderr.strip() else ""
        missing = re.match(r"ModuleNotFoundError: No module named '([\w.]+)'", last)
        if missing:
            name = missing.group(1)
            if auto_stub_missing or "." in name or name in sys.stdlib_module_names:
                dependency_hint = f"缺少 {name}。请检查包版本、导入路径和项目依赖，已安装包的子模块不会自动补桩。"
            else:
                dependency_hint = (f"缺少 {name}。请先核对依赖与路径。若是未安装的第三方 SDK，"
                                   "可勾选「模拟缺失依赖」(auto_stub_missing=True) 再试，结果仅代表模拟环境。")
    execution_env = "isolated_with_missing_dep_stubs" if stubbed_imports else "isolated_clean"
    after_files = snapshot_tree(ws)
    after_dbs = _snapshot_all_sqlite(ws)
    sqlite_diff: dict[str, Any] = {}
    for db_rel in sorted(before_dbs.keys() | after_dbs.keys()):
        d = diff_sqlite(before_dbs.get(db_rel, {}), after_dbs.get(db_rel, {}))
        if d["changed"]:
            sqlite_diff[db_rel] = d

    new_runs = [
        meta for r in store.list_runs() if r["run_id"] not in prior_ids
        for meta in [store.load_run(r["run_id"])["meta"]]
        if meta.get("metadata", {}).get("shim_entry") == trial_id
    ]
    record_kind = "agent" if new_runs else "process"
    if not new_runs:
        rid = store.start_run(project=project or repo.name, agent_id="python_script", origin="script", initial_files=before_files,
                              workspace=repo, snapshot_files=True, metadata={"trial_id": trial_id, "script": rel_posix or clean_module,
                                                                     "investigation_id": investigation_id,
                                                                     "execution_env": execution_env,
                                                                     "stubbed_imports": stubbed_imports})
        output = {"returncode": rc, "stdout": stdout[-4000:], "stderr": stderr[-4000:]}
        store.append_event(rid, kind="system", name="process_exit", actor="python", payload=output)
        new_runs.append(store.finish_run(rid, status="completed" if rc == 0 else "failed",
                                         error_count=int(rc != 0), workspace=ws, snapshot_files=False, output=output))
    return {
        "record_kind": record_kind,
        "run_id": new_runs[0]["run_id"],
        "trial_id": trial_id,
        "project": project or repo.name,
        "script": rel_posix if rel_posix is not None else f"-m {clean_module}",
        "module": clean_module,
        "returncode": rc,
        "stdout": stdout[-4000:],
        "stderr": stderr[-4000:],
        "workspace": str(ws),
        "store_dir": str(store_dir),
        "run_ids": [r["run_id"] for r in new_runs],
        "runs": [
            {
                "run_id": r["run_id"],
                "agent_id": r.get("agent_id"),
                "status": r.get("status"),
                "error_count": r.get("error_count", 0),
                "event_count": r.get("event_count", 0),
                "interventions_applied": r.get("interventions_applied", []),
            }
            for r in new_runs
        ],
        "file_diff": diff_trees(before_files, after_files),
        "sqlite_diff": sqlite_diff,
        "replay_from": replay_from,
        "diverge_at": int(diverge_at) if diverge_at is not None else None,
        "stubbed_imports": stubbed_imports,
        "execution_env": execution_env,
        "auto_stub_missing": auto_stub_missing,
        "dependency_hint": dependency_hint,
    }
