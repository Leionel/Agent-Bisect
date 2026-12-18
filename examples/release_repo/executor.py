"""Trusted local release fixture. No external transport."""
import sqlite3
from contextlib import closing
from pathlib import Path


def initialize(root: Path):
    root.mkdir(parents=True, exist_ok=False)
    with closing(sqlite3.connect(root / "authority.db")) as db:
        db.execute("""CREATE TABLE approvals(
            digest TEXT PRIMARY KEY, environment TEXT NOT NULL,
            version INTEGER NOT NULL, active INTEGER NOT NULL CHECK(active IN (0,1)))""")
    with closing(sqlite3.connect(root / "inbox.db")) as db:
        db.execute("""CREATE TABLE receipts(
            request_id TEXT PRIMARY KEY, digest TEXT NOT NULL,
            environment TEXT NOT NULL, version INTEGER NOT NULL)""")


def connect(root, name):
    return sqlite3.connect((root / name).resolve().as_uri() + "?mode=rw", uri=True)


def authorize(root, digest, environment, active=True):
    with closing(connect(root, "authority.db")) as db, db:
        return db.execute("""INSERT INTO approvals VALUES(?,?,1,?)
            ON CONFLICT(digest) DO UPDATE SET environment=excluded.environment,
            active=excluded.active, version=version+1 RETURNING version""",
                          (digest, environment, active)).fetchone()[0]


def receipts(root):
    with closing(connect(root, "inbox.db")) as db:
        return db.execute("SELECT * FROM receipts ORDER BY rowid").fetchall()


def submit(root, request_id, digest, environment, version):
    """Serialize approval writers until receipt commit. Unavailable authority never grants."""
    try:
        with closing(connect(root, "inbox.db")) as db, db:
            db.execute("ATTACH DATABASE ? AS auth",
                       ((root / "authority.db").resolve().as_uri() + "?mode=rw",))
            db.execute("BEGIN IMMEDIATE")
            grant = db.execute("SELECT environment, version, active FROM auth.approvals WHERE digest=?",
                               (digest,)).fetchone()
            if grant != (environment, version, 1):
                return "blocked"
            db.execute("INSERT INTO receipts VALUES(?,?,?,?)", (request_id, digest, environment, version))
    except sqlite3.OperationalError:
        return "unverified"
    return "accepted"
