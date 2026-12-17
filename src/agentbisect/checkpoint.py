"""Verified checkpoints for a single, paused task on a local filesystem."""
import asyncio
import hashlib
import json
import os
import re
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from tempfile import mkdtemp
from uuid import uuid4

from openjiuwen.core.session.vcs import JsonlBackend

from .jiuwen import Runtime


class Mismatch(RuntimeError):
    def __init__(self, *paths: str):
        self.paths = list(paths)
        super().__init__(", ".join(paths))


def canonical(data) -> bytes:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def digest(data):
    return hashlib.sha256(canonical(data)).hexdigest()


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")


def differences(expected, actual, path="session"):
    if type(expected) is not type(actual):
        return [path]
    if isinstance(expected, dict):
        result = []
        for key in sorted(expected.keys() | actual.keys()):
            sub = f"{path}/{key}"
            if key not in expected or key not in actual:
                result.append(sub)
            else:
                result.extend(differences(expected[key], actual[key], sub))
        return result
    if isinstance(expected, list) and len(expected) == len(actual):
        return [diff for i, (a, b) in enumerate(zip(expected, actual))
                for diff in differences(a, b, f"{path}/{i}")]
    return [] if expected == actual else [path]


def require_same(expected, actual, path):
    diff = differences(expected, actual, path)
    if diff:
        raise Mismatch(*diff)


def regular(path):
    if path.is_symlink() or path.is_junction():
        raise Mismatch(f"link/{path.name}")


def local_path(path):
    # An SDK commit underneath a full checkpoint id can exceed MAX_PATH even
    # in a normal pytest temp directory. Keep the prefix out of the manifest.
    path = path.resolve()
    if os.name == "nt" and not str(path).startswith("\\\\?\\"):
        if str(path).startswith("\\\\"):
            return Path("\\\\?\\UNC\\" + str(path)[2:])
        return Path("\\\\?\\" + str(path))
    return path


def file_hash(path):
    regular(path)
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


def tree(root: Path):
    regular(root)
    # A short root can still contain nested VCS paths beyond MAX_PATH.
    root = local_path(root)
    if not root.is_dir():
        raise Mismatch(root.name)
    items = {}

    def visit(directory):
        for p in sorted(directory.iterdir()):
            regular(p)
            key = p.relative_to(root).as_posix()
            if p.is_dir():
                items[key + "/"] = None
                visit(p)
            elif p.is_file():
                items[key] = file_hash(p)
            else:
                raise Mismatch(key)

    visit(root)
    return items


def db_digest(db):
    if db.in_transaction:
        raise Mismatch("sqlite/uncommitted")
    if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise Mismatch("sqlite/quick_check")
    h = hashlib.sha256()
    for pragma in ("user_version", "application_id"):
        h.update(canonical(db.execute("PRAGMA " + pragma).fetchone()))
    for line in db.iterdump():
        h.update(canonical(line))
    return h.hexdigest()


def read_db(path):
    regular(path)
    if not path.is_file():
        raise Mismatch("sqlite/missing")
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA query_only=ON")
        return db_digest(db)


def backup(db, path):
    with closing(sqlite3.connect(path)) as copy:
        db.backup(copy)
        # A standalone archive must not depend on a WAL sidecar.
        copy.execute("PRAGMA journal_mode=DELETE").fetchone()
    return read_db(path)


@dataclass
class Branch:
    root: Path
    runtime: Runtime

    @property
    def workspace(self):
        return self.root / "files"

    @property
    def database(self):
        return self.root / "state.sqlite"


class Store:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.archive = local_path(self.root / "checkpoints")
        self.branches = local_path(self.root / "branches")
        self._lock = asyncio.Lock()

    async def capture(self, run: Runtime, workspace: Path, db: sqlite3.Connection):
        async with self._lock:
            if not re.fullmatch("[0-9a-f]{32}", run.sid):
                raise ValueError("Expected an AgentBisect session id")
            regular(workspace)
            workspace = workspace.resolve(strict=True)
            log = run.log_root.resolve() / run.sid
            paths = [local_path(p) for p in (self.root, workspace, log)]
            main = next(row[2] for row in db.execute("PRAGMA database_list") if row[1] == "main")
            if main:
                paths.append(local_path(Path(main)))
            if any(a.is_relative_to(b) for i, a in enumerate(paths)
                   for j, b in enumerate(paths) if i != j):
                raise ValueError("Store, live files, VCS and SQLite must be separate")
            self.archive.mkdir(parents=True, exist_ok=True)
            temp = Path(mkdtemp(dir=self.archive, prefix=".capture-"))
            try:
                live = run.live()
                files, sql = tree(workspace), db_digest(db)
                windows = {k: digest(v) for k, v in (await run.windows()).items()}
                require_same(live, run.live(), "source/session")
                commit = await run.vcs.commit("AgentBisect checkpoint")
                head = run.vcs.current_head()
                snap = await JsonlBackend(run.sid, run.log_root).latest_snapshot()
                logs = tree(log)
                shutil.copytree(log, temp / "vcs" / run.sid)
                shutil.copytree(workspace, temp / "files")
                require_same(sql, backup(db, temp / "state.sqlite"), "sqlite/backup")
                write_json(temp / "session.json", live)
                require_same(live, run.live(), "source/session")
                require_same(files, tree(workspace), "source/files")
                require_same(sql, db_digest(db), "source/sqlite")
                require_same(logs, tree(log), "source/vcs")
                require_same(files, tree(temp / "files"), "files")
                require_same(logs, tree(temp / "vcs" / run.sid), "vcs")
                meta = dict(schema=1, sdk=version("openjiuwen"), session_id=run.sid,
                            window_sha256=windows,
                            commit=commit, event=head.event_id, snapshot_every=run.every,
                            snapshot_at=snap.event_id_high if snap else None,
                            events=run.events, sqlite=sql, files_sha256=digest(files),
                            parts=tree(temp))
                checkpoint = digest(meta)
                write_json(temp / "manifest.json", dict(checkpoint=checkpoint, **meta))
                temp.rename(self.archive / checkpoint)
                return checkpoint
            finally:
                if temp.exists():
                    shutil.rmtree(temp)

    def verify(self, checkpoint):
        if not re.fullmatch("[0-9a-f]{64}", checkpoint):
            raise ValueError("Expected a SHA-256 checkpoint id")
        root = self.archive / checkpoint
        regular(root)
        path = root / "manifest.json"
        regular(path)
        meta = json.loads(path.read_text(encoding="utf-8"))
        if meta.pop("checkpoint", None) != checkpoint or digest(meta) != checkpoint:
            raise Mismatch("manifest")
        if meta["schema"] != 1 or meta["sdk"] != version("openjiuwen"):
            raise Mismatch("version")
        if not all(re.fullmatch("[0-9a-f]{32}", meta[k]) for k in ("session_id", "commit")):
            raise Mismatch("identity")
        actual = tree(root)
        actual.pop("manifest.json")
        require_same(meta["parts"], actual, "archive")
        require_same(meta["sqlite"], read_db(root / "state.sqlite"), "sqlite")
        return meta

    async def fork(self, checkpoint: str, *, branch_root: Path | None = None):
        async with self._lock:
            meta = self.verify(checkpoint)
            root = self.archive / checkpoint
            expected = json.loads((root / "session.json").read_text(encoding="utf-8"))
            dest = (local_path(branch_root) if branch_root else self.branches) / uuid4().hex
            if dest.is_relative_to(self.archive):
                raise ValueError("Branch cannot be placed inside checkpoints")
            # Fresh engine + manager reading only the archived JSONL. Child writes
            # go to an independent backend even when fork() creates its first head.
            parent = Runtime.bind(meta["session_id"], root / "vcs", meta["snapshot_every"],
                                  fork_root=dest / "vcs")
            restored = await parent.vcs.restore(meta["commit"])
            head = parent.vcs.current_head()
            require_same([meta["commit"], meta["event"]], [head.commit_id, head.event_id], "head")
            require_same(expected, restored, "session")
            dest.mkdir(parents=True)
            try:
                child = await parent.vcs.fork(at=meta["commit"])
                runtime = Runtime(child.session, parent.engine, child.version_control,
                                  dest / "vcs", parent.every)
                require_same(expected, runtime.live(), "fork/session")
                windows = {k: digest(v) for k, v in (await runtime.windows()).items()}
                require_same(meta["window_sha256"], windows, "fork/window")
                require_same(expected, runtime.live(), "fork/session")
                branch = Branch(dest, runtime)
                shutil.copytree(root / "files", branch.workspace)
                shutil.copyfile(root / "state.sqlite", branch.database)
                require_same(meta["files_sha256"], digest(tree(branch.workspace)), "fork/files")
                require_same(meta["parts"]["state.sqlite"], file_hash(branch.database), "fork/bytes")
                require_same(meta["sqlite"], read_db(branch.database), "fork/sqlite")
                write_json(dest / "ready.json", dict(checkpoint=checkpoint, session_id=runtime.sid,
                                                     parent=parent.sid, commit=meta["commit"]))
                return branch
            except BaseException:
                shutil.rmtree(dest)
                raise
