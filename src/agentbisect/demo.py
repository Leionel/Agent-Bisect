"""Offline acceptance case. All operations run through the installed SDK."""
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from openjiuwen.core.runner.callback import ContextEvents

from .checkpoint import Mismatch, Store, file_hash, require_same, tree, write_json
from .jiuwen import Runtime


async def scenario(root: Path, rebuild: bool, sample: Path | None):
    run = Runtime.new(root / "live-vcs")
    files = root / "live-files"
    files.mkdir(parents=True)
    if sample:
        shutil.copyfile(sample, files / "delivery.pptx")
    (files / "brief.txt").write_text("仅在本地校验工作簿", encoding="utf-8")
    store = Store(root / "store")
    with closing(sqlite3.connect(root / "live.sqlite")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE task (stage TEXT PRIMARY KEY)")
        db.execute("INSERT INTO task VALUES ('review')")
        db.commit()
        await run.message("job", "DRAFT")
        await run.message("public", "KEEP")
        run.session.update_state({"stage": "review", "allow_send": False})
        await run.read_skill(Path(__file__).parent / "skills" / "check-delivery")
        await run.vcs.commit("before deletion")
        if rebuild:
            run.rebuild_manager()
        await run.engine.clear_context(context_id="job", session_id=run.sid)
        await run.message("public", "NEW")
        expected = run.live()
        expected_files = tree(files)
        key = await store.capture(run, files, db)
        meta = store.verify(key)
        observed = [e["event"] for e in meta["events"] if e["source"] == "callback"]
        require_same([ContextEvents.CONTEXT_UPDATED, ContextEvents.CONTEXT_RETRIEVED] * 3,
                     observed, "native_events")
        report = dict(checkpoint=key, commit=meta["commit"], sdk=meta["sdk"],
                      event=meta["event"], snapshot_at=meta["snapshot_at"],
                      rebuild=rebuild, callbacks=len(observed),
                      skill_sha256=next(e["sha256"] for e in meta["events"] if e["event"] == "skill_read"),
                      files=expected_files, sqlite=meta["sqlite"])

        # Move all three live resources forward, so the branch cannot accidentally
        # pass by reading the current directory, current DB or current session.
        run.session.update_state({"stage": "later"})
        await run.message("public", "LATER")
        await run.vcs.commit("later")
        (files / "brief.txt").write_text("later", encoding="utf-8")
        db.execute("UPDATE task SET stage='later'")
        db.commit()
        source = run.live()
        try:
            branch = await Store(store.root).fork(key)
        except Mismatch as error:
            if not rebuild or error.paths != ["session/context/job"]:
                raise
            if store.branches.exists() and list(store.branches.iterdir()):
                raise RuntimeError("Mismatched branch escaped quarantine")
            return dict(**report, outcome="blocked", differences=error.paths)
        if rebuild:
            raise RuntimeError("Expected the pinned SDK deletion counterexample")
        require_same(expected, branch.runtime.live(), "demo/session")
        require_same(expected_files, tree(branch.workspace), "demo/files")
        with closing(sqlite3.connect(branch.database)) as clone:
            require_same("review", clone.execute("SELECT stage FROM task").fetchone()[0], "demo/sqlite")
            clone.execute("UPDATE task SET stage='branch'")
            clone.commit()
        branch.runtime.session.update_state({"stage": "branch"})
        await branch.runtime.message("public", "BRANCH")
        await branch.runtime.vcs.commit("child only")
        (branch.workspace / "branch.txt").write_text("branch", encoding="utf-8")
        require_same(source, run.live(), "parent/session")
        require_same("later", db.execute("SELECT stage FROM task").fetchone()[0], "parent/sqlite")
        require_same(False, (files / "branch.txt").exists(), "parent/files")
        require_same("later", (files / "brief.txt").read_text(encoding="utf-8"), "parent/brief")
        store.verify(key)
        return dict(**report, outcome="verified", isolated=True, branch=branch.root.name,
                    fork_session=branch.runtime.sid, differences=[])


async def selfcheck(output: Path, sample: Path | None = None):
    if sample is not None and not sample.is_file():
        raise FileNotFoundError(sample)
    output.mkdir(parents=True, exist_ok=False)
    good = await scenario(output / "continuous", False, sample)
    bad = await scenario(output / "rebuilt", True, sample)
    require_same([2, 2, 2, None], [good["event"], bad["event"], good["snapshot_at"],
                                    bad["snapshot_at"]], "reproduction")
    report = dict(passed=True, continuous=good, rebuilt=bad)
    if sample:
        report["sample_sha256"] = file_hash(sample)
        for case in (good, bad):
            require_same(report["sample_sha256"], case["files"]["delivery.pptx"], "sample")
    write_json(output / "report.json", report)
    return report
