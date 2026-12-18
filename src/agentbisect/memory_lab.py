"""Scoped, persistent preferences for trusted local, offline experiments."""
import shutil
import sqlite3
from contextlib import closing
from hashlib import sha256

from .runs import Revision, snapshot_tree


def read(db):
    with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro", uri=True)) as conn:
        return [dict(id=k, value=v, created_in_run=uid) for k,v,uid in
                conn.execute("SELECT id,value,creator FROM notes ORDER BY id")]


def persist(root, values, creator):
    db = root/"notes.sqlite"
    if db.exists() or not values:
        raise ValueError("记忆快照必须从空白副本开始")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE notes(id TEXT PRIMARY KEY,value TEXT NOT NULL,creator TEXT NOT NULL)")
        conn.executemany("INSERT INTO notes VALUES (?,?,?)",[(k,v,creator) for k,v in values.items()])
    rows = read(db)
    if {x["id"]:x["value"] for x in rows} != values:
        raise ValueError("无法从新连接验证写入")
    return rows


def copy_and_read(source, root, key, trial):
    if trial not in ("original","skip","remove","restore"):
        raise ValueError("未知记忆实验")
    db = root/"notes.sqlite"
    shutil.copyfile(source,db)
    before = read(db)
    removed = next((r for r in before if r["id"]==key),None)
    if removed is None:
        raise ValueError("指定条目不存在")
    operations = []
    if trial in ("remove","restore"):
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("DELETE FROM notes WHERE id=?", (key,))
        after = read(db)
        if after != [r for r in before if r!=removed]:
            raise ValueError("未能只删除指定条目")
        operations.append(dict(action="remove",id=key,remaining=after))
        if trial == "restore":
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("INSERT INTO notes VALUES (?,?,?)",(key,removed["value"],removed["created_in_run"]))
            if read(db) != before:
                raise ValueError("恢复后与原快照不一致")
            operations.append(dict(action="restore",entry=removed))
    # The experiment controller can verify the DB without forwarding its entries to the agent.
    retrieved = [] if trial=="skip" else read(db)
    return retrieved, operations


def record(store, project, parent, root, action, entries, operations, thread):
    uid = store.start_run(project=project,agent_id="memory-store",origin="fork" if operations else "replay",
        parent_run_id=parent,thread_id=thread,workspace=root,
        revisions={x["id"]:Revision("memory_entry",x["id"],x) for x in entries})
    for op in operations:
        store.append_event(uid,kind="memory",name=op["action"],payload=op)
    store.append_event(uid,kind="memory",name=action,payload=dict(entries=entries),
                       reads=["notes.sqlite"] if action=="retrieve" else [],
                       writes=["notes.sqlite"] if action=="persist" else [])
    store.finish_run(uid,output=dict(action=action,entries=entries),workspace=root,interventions_applied=operations)
    return uid


def seal(folder, store, report):
    """Hash committed SQLite files and both trace files. No attribution on callback evidence alone."""
    files = snapshot_tree(folder)
    if not any(k.endswith("notes.sqlite") for k in files):
        raise ValueError("缺少持久化记忆证据")
    trace = {}
    for uid in report["roles"]:
        meta = store.load_run(uid)["meta"]
        if meta["status"] != "completed" or meta["error_count"] or meta["project"]!=report["project"]:
            raise ValueError("关联运行不完整")
        trace[uid] = {f:sha256((store.runs_dir/uid/f).read_bytes()).hexdigest()
                      for f in ("events.jsonl","run.json")}
    report.update(files=files, traces=trace,verified=True)


def verified(folder, store, report):
    try:
        if set(report["traces"]) != set(report["roles"]) or not report["traces"]:
            return False
        snapshot = snapshot_tree(folder)
        snapshot.pop("report.json",None)
        if not snapshot or snapshot != report["files"]:
            return False
        for uid, hashes in report["traces"].items():
            if not (len(uid)==32 and all(c in "0123456789abcdef" for c in uid)):
                return False
            for f in ("events.jsonl","run.json"):
                if sha256((store.runs_dir/uid/f).read_bytes()).hexdigest()!=hashes[f]:
                    return False
        return True
    except (OSError,TypeError,KeyError,ValueError):
        return False
