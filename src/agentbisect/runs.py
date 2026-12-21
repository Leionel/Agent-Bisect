"""Domain-agnostic Run storage, workspace snapshots, and run diffing.

Intentionally pure Python standard library so callers can inspect, list, and
diff runs without paying openJiuwen's cold-import overhead.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

RUN_SCHEMA = 2
_RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")


@dataclass
class Interventions:
    """Optional counterfactual overrides applied by AgentBisectRail."""

    tool_arg_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    skip_tools: dict[str, Any] = field(default_factory=dict)
    rewrite_tool_results: dict[str, Any] = field(default_factory=dict)
    block_tools: dict[str, str] = field(default_factory=dict)
    handoff_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)

    def transfer(self, point: str, fields: dict) -> dict:
        """Apply a point-specific patch without mutating the source. Null removes a field."""
        sent = dict(fields)
        for key, value in self.handoff_overrides.get(point, {}).items():
            if value is None:
                sent.pop(key, None)
            else:
                sent[key] = value
        return sent


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _local_path(path: Path) -> Path:
    resolved = path.resolve()
    if os.name == "nt" and not str(resolved).startswith("\\\\?\\"):
        if str(resolved).startswith("\\\\"):
            return Path("\\\\?\\UNC\\" + str(resolved)[2:])
        return Path("\\\\?\\" + str(resolved))
    return resolved


def _ensure_regular(path: Path) -> None:
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise ValueError(f"Refusing symlink or junction: {path.name}")


def safe_json(value: Any, *, max_str: int = 8000, depth: int = 0) -> Any:
    """Convert arbitrary SDK objects into bounded JSON-serializable data."""
    if depth > 6:
        return "<max-depth>"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= max_str else value[:max_str] + "...<truncated>"
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bytes):
        return {"_bytes_len": len(value), "sha256": hashlib.sha256(value).hexdigest()}
    if hasattr(value, "model_dump"):
        try:
            return safe_json(value.model_dump(mode="json"), max_str=max_str, depth=depth + 1)
        except Exception:
            pass
    if isinstance(value, dict):
        return {
            str(k): safe_json(v, max_str=max_str, depth=depth + 1)
            for k, v in list(value.items())[:200]
        }
    if isinstance(value, (list, tuple, set)):
        return [safe_json(v, max_str=max_str, depth=depth + 1) for v in list(value)[:200]]
    return safe_json(repr(value), max_str=max_str, depth=depth + 1)


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)


def snapshot_tree(
    root: Path | None,
    *,
    max_files: int = 2000,
    max_bytes: int = 128_000_000,
    ignore_dirs: frozenset[str] = frozenset({"__pycache__", ".git", ".agentbisect"}),
) -> dict[str, str]:
    """Return sorted {relative_posix_path: sha256} for regular files under root."""
    if root is None or not root.exists():
        return {}
    _ensure_regular(root)
    base = _local_path(root)
    if not base.is_dir():
        raise ValueError(f"Workspace is not a directory: {root}")
    out: dict[str, str] = {}
    total_bytes = 0

    def visit(folder: Path) -> None:
        nonlocal total_bytes
        for entry in sorted(folder.iterdir(), key=lambda p: p.name):
            _ensure_regular(entry)
            if entry.is_dir():
                if entry.name in ignore_dirs:
                    continue
                visit(entry)
            elif entry.is_file():
                if len(out) >= max_files:
                    raise ValueError(f"Workspace exceeds max_files ({max_files})")
                size = entry.stat().st_size
                total_bytes += size
                if total_bytes > max_bytes:
                    raise ValueError(f"Workspace exceeds max_bytes ({max_bytes})")
                rel = entry.relative_to(base).as_posix()
                with entry.open("rb") as fp:
                    out[rel] = hashlib.file_digest(fp, "sha256").hexdigest()

    visit(base)
    return out


def diff_trees(before: dict[str, str], after: dict[str, str]) -> dict[str, list[str]]:
    keys = sorted(before.keys() | after.keys())
    added = [k for k in keys if k not in before]
    removed = [k for k in keys if k not in after]
    modified = [k for k in keys if k in before and k in after and before[k] != after[k]]
    unchanged = [k for k in keys if k in before and k in after and before[k] == after[k]]
    return {"added": added, "removed": removed, "modified": modified, "unchanged": unchanged}


def copy_workspace(src: Path, dest: Path, files: dict[str, str]) -> None:
    """Copy a verified set of relative files from src into dest."""
    src_base = _local_path(src)
    dest_base = _local_path(dest)
    dest_base.mkdir(parents=True, exist_ok=True)
    for rel in files:
        s = src_base / rel
        d = dest_base / rel
        _ensure_regular(s)
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(s, d)


def clone_workspace(src: Path, dest: Path) -> dict[str, str]:
    """Create an isolated copy of src at dest (must not exist yet) and return its tree."""
    if dest.exists():
        raise ValueError(f"Destination already exists: {dest}")
    files = snapshot_tree(src)
    copy_workspace(src, dest, files)
    return files


@dataclass(frozen=True)
class Revision:
    kind: str
    name: str
    content_or_diff: Any
    source: str = "rail"
    parent_rev_id: str | None = None
    metadata: dict = field(default_factory=dict)

    def record(self):
        if self.kind not in {"prompt", "model", "skill", "memory_entry", "tool",
                             "code_git", "handoff_payload", "config"}:
            raise ValueError("Unknown revision kind")
        row = asdict(self)
        def digest(obj):
            return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=False).encode()).hexdigest()
        return dict(row, digest=digest(self.content_or_diff), rev_id=digest(row))


class RunStore:
    """Filesystem store for normalized, domain-agnostic AgentBisect runs."""

    def __init__(self, root: Path | str, *, create: bool = True):
        self.root = Path(root).resolve()
        self.runs_dir = self.root / "runs"
        if create:
            self.runs_dir.mkdir(parents=True, exist_ok=True)
        self._seq: dict[str, int] = {}
        self._identities = {}

    def _run_dir(self, run_id: str) -> Path:
        if not _RUN_ID_RE.fullmatch(run_id):
            raise ValueError(f"Invalid run_id: {run_id!r}")
        return _local_path(self.runs_dir / run_id)

    def start_run(
        self,
        *,
        project: str,
        session_id: str | None = None,
        agent_id: str | None = None,
        thread_id: str | None = None,
        parent_run_id: str | None = None,
        origin: str = "live",
        revisions: dict[str, Any] | None = None,
        capabilities: dict[str, Any] | None = None,
        workspace: Path | None = None,
        snapshot_files: bool = True,
        metadata: dict[str, Any] | None = None,
        initial_files: dict[str, str] | None = None,
    ) -> str:
        if not _SAFE_NAME_RE.fullmatch(project):
            raise ValueError(f"Invalid project name: {project!r}")
        if parent_run_id:
            parent = self.load_run(parent_run_id)["meta"]
            if parent["project"] != project:
                raise ValueError("Project mismatch")
            thread_id = thread_id or parent["thread_id"]
        revision_set = {}
        for key, value in (revisions or {}).items():
            rev = value if isinstance(value, Revision) else Revision(
                key if key in ("model", "prompt", "skill", "tool") else "config", key, value)
            row = rev.record()
            path = self.root / "revisions" / (row["rev_id"] + ".json")
            path.parent.mkdir(exist_ok=True)
            if not path.exists():
                _write_json(path, row)
            revision_set[key] = row["rev_id"]
        run_id = uuid4().hex
        folder = self._run_dir(run_id)
        folder.mkdir(parents=True, exist_ok=False)
        files_before = snapshot_tree(workspace) if initial_files is None else dict(initial_files)
        if snapshot_files and workspace is not None and files_before:
            copy_workspace(workspace, folder / "artifacts_before", files_before)
        meta = {
            "schema": RUN_SCHEMA,
            "run_id": run_id,
            "project": project,
            "session_id": session_id,
            "agent_id": agent_id or project,
            "revision_set": revision_set,
            "thread_id": thread_id or session_id or run_id,
            "parent_run_id": parent_run_id,
            "origin": origin,
            "status": "running",
            "created_at": _utc_now(),
            "finished_at": None,
            "revisions": safe_json({k: v.content_or_diff if isinstance(v, Revision) else v
                                    for k, v in (revisions or {}).items()}),
            "capabilities": safe_json(
                capabilities
                or {
                    "can_replay_session": False,
                    "can_fork_files": workspace is not None,
                    "can_fork_db": False,
                    "can_fork_memory": False,
                    "external_tools_unisolated": [],
                }
            ),
            "workspace": str(workspace.resolve()) if workspace is not None else None,
            "files_before": files_before,
            "files_after": {},
            "file_diff": {},
            "output": None,
            "event_count": 0,
            "error_count": 0,
            "interventions_applied": [],
            "metadata": safe_json(metadata or {}),
        }
        _write_json(folder / "run.json", meta)
        (folder / "events.jsonl").write_text("", encoding="utf-8")
        self._seq[run_id] = 0
        self._identities[run_id] = {k: meta[k] for k in ("agent_id", "session_id", "thread_id")}
        return run_id

    def append_event(
        self,
        run_id: str,
        *,
        kind: str,
        name: str,
        actor: str = "agent",
        payload: Any = None,
        usage: dict[str, Any] | None = None,
        reads: list[str] | None = None,
        writes: list[str] | None = None,
    ) -> dict[str, Any]:
        folder = self._run_dir(run_id)
        if run_id not in self._seq:
            loaded = self.load_run(run_id)
            if loaded["meta"]["status"] != "running":
                raise ValueError("Run already closed")
            self._seq[run_id] = len(loaded["events"])
            self._identities[run_id] = {k: loaded["meta"].get(k) for k in ("agent_id", "session_id", "thread_id")}
        seq = self._seq[run_id] + 1
        self._seq[run_id] = seq
        record = {
            **self._identities[run_id],
            "seq": seq,
            "utc": _utc_now(),
            "actor": actor,
            "kind": kind,
            "name": name,
            "payload": safe_json(payload),
            "usage": safe_json(usage) if usage else None,
            "reads": list(reads or []),
            "writes": list(writes or []),
        }
        with (folder / "events.jsonl").open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
        return record

    def handoff(self, run_id: str, target_agent_id: str, payload: dict, *, name="handoff"):
        if not target_agent_id or not isinstance(payload, dict):
            raise ValueError("Missing handoff recipient or fields")
        return self.append_event(run_id, kind="handoff", name=name,
                                 payload={"target_agent_id": target_agent_id, "fields": payload})

    def finish_run(
        self,
        run_id: str,
        *,
        status: str = "completed",
        output: Any = None,
        workspace: Path | None = None,
        snapshot_files: bool = True,
        interventions_applied: list[dict[str, Any]] | None = None,
        error_count: int = 0,
    ) -> dict[str, Any]:
        folder = self._run_dir(run_id)
        meta = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        self._identities.pop(run_id, None)
        files_after = snapshot_tree(workspace)
        if snapshot_files and workspace is not None:
            copy_workspace(workspace, folder / "artifacts_after", files_after)
        meta.update(
            status=status,
            finished_at=_utc_now(),
            output=safe_json(output),
            files_after=files_after,
            file_diff=diff_trees(meta["files_before"], files_after),
            event_count=self._seq.pop(run_id, meta.get("event_count", 0)),
            error_count=error_count,
            interventions_applied=safe_json(interventions_applied or []),
        )
        _write_json(folder / "run.json", meta)
        return meta

    def load_run(self, run_id: str) -> dict[str, Any]:
        folder = self._run_dir(run_id)
        meta = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        events = []
        raw_events = folder / "events.jsonl"
        if raw_events.is_file():
            for line in raw_events.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    events.append(json.loads(line))
        return {"meta": meta, "events": events}

    def list_runs(self, *, project: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        rows = []
        for path in self.runs_dir.glob("*/run.json"):
            if not _RUN_ID_RE.fullmatch(path.parent.name):
                continue
            try:
                meta = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if project is not None and meta.get("project") != project:
                continue
            rows.append(
                {
                    k: meta.get(k)
                    for k in (
                        "run_id", "project", "session_id", "agent_id", "revision_set", "thread_id", "parent_run_id",
                        "origin", "status", "created_at", "finished_at", "event_count",
                        "error_count", "file_diff",
                    )
                }
            )
        rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        return rows[:limit]

    def artifact_path(self, run_id: str, stage: str, rel_path: str) -> Path:
        if stage not in ("before", "after"):
            raise ValueError("stage must be 'before' or 'after'")
        base = (self._run_dir(run_id) / f"artifacts_{stage}").resolve()
        target = (base / rel_path).resolve()
        if not target.is_relative_to(base):
            raise ValueError("Path escapes artifact snapshot")
        return target


def detect_tool_loops(events: list[dict[str, Any]], *, threshold: int = 3) -> list[dict[str, Any]]:
    """Detect consecutive identical (tool_name, canonical_args_sha256) loops >= threshold."""
    min_run = max(2, int(threshold))
    has_finish = any(
        ev.get("kind") == "tool" and (ev.get("payload") or {}).get("phase") == "finish"
        for ev in events
    )
    calls: list[tuple[int, str, str]] = []
    for idx, ev in enumerate(events):
        if ev.get("kind") != "tool":
            continue
        payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
        phase = payload.get("phase")
        if has_finish:
            if phase != "finish":
                continue
        elif phase not in ("start", None):
            continue
        name = str(ev.get("name") or "")
        canon_args = json.dumps(payload.get("args"), sort_keys=True, ensure_ascii=False, default=str)
        digest = hashlib.sha256(canon_args.encode("utf-8")).hexdigest()
        calls.append((idx, name, digest))

    loops: list[dict[str, Any]] = []
    i = 0
    while i < len(calls):
        j = i + 1
        while j < len(calls) and calls[j][1] == calls[i][1] and calls[j][2] == calls[i][2]:
            j += 1
        run_len = j - i
        if run_len >= min_run:
            loops.append({
                "tool": calls[i][1],
                "consecutive_count": run_len,
                "start_index": calls[i][0],
                "args_sha256": calls[i][2][:12],
            })
        i = j
    return loops


def diff_runs(store: RunStore, left_id: str, right_id: str) -> dict[str, Any]:
    """Compare two recorded runs without assuming any domain schema."""
    left = store.load_run(left_id)
    right = store.load_run(right_id)
    lm, rm = left["meta"], right["meta"]

    def tool_calls(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for ev in events:
            if ev["kind"] == "tool" and (ev.get("payload") or {}).get("phase") == "finish":
                p = ev["payload"]
                out.append({"name": ev["name"], "args": p.get("args"), "result": p.get("result")})
        return out

    lt, rt = tool_calls(left["events"]), tool_calls(right["events"])
    left_loops = detect_tool_loops(left["events"])
    right_loops = detect_tool_loops(right["events"])

    def sig(ev: dict[str, Any]) -> tuple[Any, ...]:
        p = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
        return (ev["kind"], ev["name"], p.get("phase"), p if ev["kind"] == "handoff" else p.get("args") if ev["kind"] == "tool" else None)

    first_div = None
    for idx, (le, re_) in enumerate(zip(left["events"], right["events"])):
        if sig(le) != sig(re_):
            first_div = {"index": idx, "left": sig(le), "right": sig(re_)}
            break
    if first_div is None and len(left["events"]) != len(right["events"]):
        first_div = {
            "index": min(len(left["events"]), len(right["events"])),
            "left_len": len(left["events"]),
            "right_len": len(right["events"]),
        }

    return {
        "revision_changes": {k: [lm.get("revision_set", {}).get(k), rm.get("revision_set", {}).get(k)]
                             for k in lm.get("revision_set", {}).keys() | rm.get("revision_set", {}).keys()
                             if lm.get("revision_set", {}).get(k) != rm.get("revision_set", {}).get(k)},
        "left_run_id": left_id,
        "right_run_id": right_id,
        "input_files": diff_trees(lm.get("files_before", {}), rm.get("files_before", {})),
        "output_files": diff_trees(lm.get("files_after", {}), rm.get("files_after", {})),
        "output_changed": lm.get("output") != rm.get("output"),
        "left_output": lm.get("output"),
        "right_output": rm.get("output"),
        "tool_sequence_changed": lt != rt,
        "left_tool_calls": lt,
        "right_tool_calls": rt,
        "first_divergence": first_div,
        "left_loops": left_loops,
        "right_loops": right_loops,
        "loop_regression": len(right_loops) > len(left_loops),
        "step_delta": len(rt) - len(lt),
    }


_MAX_SQLITE_SNAPSHOT_BYTES = 8 * 1024 * 1024


def snapshot_sqlite(db_path: Path | str, *, max_rows_per_table: int = 200) -> dict[str, Any]:
    """Read-only schema, row-count, hash, and bounded row snapshot for a SQLite file."""
    path = Path(db_path)
    _ensure_regular(path)
    resolved = path.resolve()
    if not resolved.exists() or not resolved.is_file():
        raise ValueError(f"SQLite file does not exist: {db_path}")
    if resolved.stat().st_size > _MAX_SQLITE_SNAPSHOT_BYTES:
        raise ValueError(f"SQLite file exceeds snapshot limit: {path.name}")

    uri = resolved.as_uri() + "?mode=ro"
    tables: dict[str, Any] = {}
    con = sqlite3.connect(uri, uri=True, timeout=2.0)
    try:
        rows_meta = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        for (tbl_name,) in rows_meta:
            quoted = '"' + str(tbl_name).replace('"', '""') + '"'
            col_rows = con.execute(f"PRAGMA table_info({quoted})").fetchall()
            columns = [str(c[1]) for c in col_rows]
            count = int(con.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
            hasher = hashlib.sha256()
            canon_rows: list[str] = []
            truncated = count > max_rows_per_table
            cursor = con.execute(f"SELECT * FROM {quoted}")
            if not truncated:
                for row in cursor:
                    rec = json.dumps(safe_json(list(row)), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                    canon_rows.append(rec)
                canon_rows.sort()
                for rec in canon_rows:
                    hasher.update(rec.encode("utf-8"))
                    hasher.update(b"\n")
            else:
                hashed_rows: list[str] = []
                for row in cursor:
                    rec = json.dumps(safe_json(list(row)), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                    hashed_rows.append(rec)
                hashed_rows.sort()
                for rec in hashed_rows:
                    hasher.update(rec.encode("utf-8"))
                    hasher.update(b"\n")
            tables[str(tbl_name)] = {
                "columns": columns,
                "row_count": count,
                "sha256": hasher.hexdigest(),
                "rows_truncated": truncated,
                "rows": canon_rows if not truncated else None,
            }
    finally:
        con.close()
    return {"path": str(resolved), "tables": tables}


def diff_sqlite(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Compare two snapshot_sqlite() records by table hash and bounded row multisets."""
    bt = (before or {}).get("tables") or {}
    at = (after or {}).get("tables") or {}
    all_names = sorted(bt.keys() | at.keys())
    table_diffs: dict[str, Any] = {}
    any_changed = False

    for name in all_names:
        b = bt.get(name)
        a = at.get(name)
        if b is None:
            any_changed = True
            table_diffs[name] = {
                "status": "added",
                "changed": True,
                "row_count_before": 0,
                "row_count_after": a["row_count"],
                "added_rows": (a.get("rows") or [])[:50] if not a.get("rows_truncated") else [],
                "removed_rows": [],
                "rows_truncated": bool(a.get("rows_truncated")),
            }
            continue
        if a is None:
            any_changed = True
            table_diffs[name] = {
                "status": "removed",
                "changed": True,
                "row_count_before": b["row_count"],
                "row_count_after": 0,
                "added_rows": [],
                "removed_rows": (b.get("rows") or [])[:50] if not b.get("rows_truncated") else [],
                "rows_truncated": bool(b.get("rows_truncated")),
            }
            continue
        changed = (b.get("sha256") != a.get("sha256")) or (b.get("columns") != a.get("columns"))
        if changed:
            any_changed = True
        truncated = bool(b.get("rows_truncated") or a.get("rows_truncated"))
        added_rows: list[str] = []
        removed_rows: list[str] = []
        if changed and not truncated:
            bc = Counter(b.get("rows") or [])
            ac = Counter(a.get("rows") or [])
            added_rows = list((ac - bc).elements())[:50]
            removed_rows = list((bc - ac).elements())[:50]
        table_diffs[name] = {
            "status": "modified" if changed else "unchanged",
            "changed": changed,
            "row_count_before": b["row_count"],
            "row_count_after": a["row_count"],
            "added_rows": added_rows,
            "removed_rows": removed_rows,
            "rows_truncated": truncated,
        }
    return {"changed": any_changed, "tables": table_diffs}
