import asyncio
import json
import os
import sqlite3
from contextlib import closing

import pytest

from agentbisect import checkpoint
from agentbisect.checkpoint import Mismatch, Store
from agentbisect.demo import selfcheck
from agentbisect.jiuwen import Runtime


@pytest.fixture
def task(tmp_path):
    files = tmp_path / "files"
    files.mkdir()
    (files / "empty").mkdir()
    (files / "图表.bin").write_bytes(b"\x00\x01")
    run = Runtime.new(tmp_path / "sessions")
    run.session.update_state({"allowed": False})
    store = Store(tmp_path / "store")
    with closing(sqlite3.connect(tmp_path / "task.sqlite")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE receipts (id INTEGER PRIMARY KEY, status TEXT)")
        db.execute("INSERT INTO receipts VALUES (7, 'pending')")
        db.commit()
        yield store, run, files, db


def test_native_controls(tmp_path):
    out = tmp_path / "result"
    report = asyncio.run(selfcheck(out))
    assert report == json.loads((out / "report.json").read_text(encoding="utf-8"))
    good, bad = report["continuous"], report["rebuilt"]
    assert good["outcome"] == "verified" and good["isolated"]
    assert bad["outcome"] == "blocked" and bad["differences"] == ["session/context/job"]
    assert good["callbacks"] == bad["callbacks"] == 6
    assert good["skill_sha256"] == bad["skill_sha256"]
    assert good["checkpoint"] != bad["checkpoint"]
    assert good["event"] == bad["event"] == 2
    assert good["snapshot_at"] == 2 and bad["snapshot_at"] is None
    assert not (out / "rebuilt" / "store" / "branches").exists()
    with pytest.raises(FileExistsError):
        asyncio.run(selfcheck(out))


def test_repeat_fork_without_originals(task):
    store, run, files, db = task

    async def check():
        await run.message("brief", "review")
        original = run.live()
        key = await store.capture(run, files, db)
        db.close()
        files.rename(files.with_name("gone"))
        run.log_root.rename(run.log_root.with_name("offline"))
        first = await Store(store.root).fork(key)
        first.runtime.session.update_state({"allowed": True})
        (first.workspace / "图表.bin").write_bytes(b"changed")
        with closing(sqlite3.connect(first.database)) as branch_db:
            branch_db.execute("DELETE FROM receipts")
            branch_db.commit()
        second = await Store(store.root).fork(key)
        assert len({first.runtime.sid, second.runtime.sid, run.sid}) == 3
        assert second.runtime.live() == original
        assert (second.workspace / "图表.bin").read_bytes() == b"\x00\x01"
        assert (second.workspace / "empty").is_dir()
        with closing(sqlite3.connect(second.database)) as branch_db:
            assert branch_db.execute("SELECT * FROM receipts").fetchall() == [(7, "pending")]

    asyncio.run(check())


@pytest.mark.parametrize("part", ["files/图表.bin", "session.json", "state.sqlite", "vcs", "extra"])
def test_modified_archive_blocks_fork(task, part):
    store, run, files, db = task
    key = asyncio.run(store.capture(run, files, db))
    root = store.archive / key
    if part == "vcs":
        part = next((root / "vcs").rglob("*.json")).relative_to(root).as_posix()
    target = root / part
    if target.exists():
        stat = target.stat()
        data = target.read_bytes()
        target.write_bytes(bytes([data[0] ^ 1]) + data[1:])
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    else:
        target.write_text("extra")
    with pytest.raises(Mismatch) as failure:
        asyncio.run(store.fork(key))
    assert failure.value.paths == ["archive/" + part]
    assert not store.branches.exists()


def test_manifest_pinned_to_external_id(task):
    store, run, files, db = task
    key = asyncio.run(store.capture(run, files, db))
    path = store.archive / key / "manifest.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    meta["event"] += 1
    checkpoint.write_json(path, meta)
    with pytest.raises(Mismatch, match="manifest"):
        asyncio.run(store.fork(key))
    with pytest.raises(ValueError):
        asyncio.run(store.fork("../checkpoints/" + key))


def test_reject_pending_sqlite_write(task):
    store, run, files, db = task
    db.execute("DELETE FROM receipts")
    with pytest.raises(Mismatch, match="uncommitted"):
        asyncio.run(store.capture(run, files, db))
    assert db.in_transaction
    assert list(store.archive.iterdir()) == []


@pytest.mark.parametrize("changed", ["files", "session", "sqlite"])
def test_source_changed_during_capture(task, monkeypatch, changed):
    store, run, files, db = task
    original = checkpoint.backup

    def backup_then_change(*args):
        result = original(*args)
        if changed == "files":
            (files / "late").write_text("late")
        elif changed == "session":
            run.session.update_state({"allowed": True})
        else:
            db.execute("DELETE FROM receipts")
            db.commit()
        return result

    monkeypatch.setattr(checkpoint, "backup", backup_then_change)
    with pytest.raises(Mismatch, match=f"source/{changed}"):
        asyncio.run(store.capture(run, files, db))
    assert list(store.archive.iterdir()) == []


def test_paths_cannot_overlap(task):
    _, run, files, db = task
    with pytest.raises(ValueError):
        asyncio.run(Store(files / "recursive").capture(run, files, db))


def test_next_input_must_match_even_when_storage_matches(task, monkeypatch):
    store, run, files, db = task
    asyncio.run(run.message("public", "KEEP"))
    key = asyncio.run(store.capture(run, files, db))
    original = Runtime.windows

    async def different_view(self):
        data = await original(self)
        data["public"]["messages"] = []
        return data

    monkeypatch.setattr(Runtime, "windows", different_view)
    with pytest.raises(Mismatch, match="fork/window/public"):
        asyncio.run(store.fork(key))
    assert not list(store.branches.iterdir())


def test_branch_can_be_checkpointed_again(task):
    store, run, files, db = task

    async def check():
        await run.message("public", "KEEP")
        key = await store.capture(run, files, db)
        branch = await store.fork(key)
        await branch.runtime.message("public", "CHILD")
        nested = Store(branch.root / "child-store")
        with closing(sqlite3.connect(branch.database)) as clone:
            second = await nested.capture(branch.runtime, branch.workspace, clone)
        recovered = await nested.fork(second)
        assert recovered.runtime.live() == branch.runtime.live()
        assert recovered.runtime.live() != run.live()

    asyncio.run(check())


def test_delete_only_is_detected_even_without_new_event(task):
    store, run, files, db = task

    async def check():
        await run.message("job", "DRAFT")
        await run.message("public", "KEEP")
        await run.vcs.commit("before")
        await run.engine.clear_context(context_id="job", session_id=run.sid)
        key = await store.capture(run, files, db)
        assert store.verify(key)["event"] == 1
        with pytest.raises(Mismatch, match="session/context/job"):
            await store.fork(key)

    asyncio.run(check())
