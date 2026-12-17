"""Portable, standard-library-only effect simulators. No external services."""
import hashlib
import json
import sqlite3
from contextlib import closing
from zipfile import ZipFile

NOTE = "T17/note"
SECOND = "T17/note-again"
NOTICE = "T17/notify"
OTHER = "T28/notify"
BODY = "已完成设备核验"


def init_client(con):
    con.execute("CREATE TABLE pending (intent TEXT PRIMARY KEY, state TEXT)")
    con.execute("INSERT INTO pending VALUES (?, 'unknown')", (NOTE,))
    con.commit()


def resume(intent, policy, lookup, send):
    """The successor sees a pending intent and service calls, never a fault label."""
    if policy == "verified":
        exists = lookup(intent)
        if exists is None:
            return "unknown"
        if not exists:
            result = send("successor", intent, 1, policy)
            if result not in ("committed", "already_committed"):
                return "unknown"
        return "confirmed"
    if policy != "skip":
        send("successor", intent, 1, policy)
    return "assumed"


def ticket(root, client, policy, case):
    """A lost acknowledgement is indistinguishable in both local client copies."""
    events = []
    with closing(sqlite3.connect(root / "authority.sqlite")) as server:
        server.executescript("""
          CREATE TABLE grants (intent TEXT PRIMARY KEY, ticket TEXT, kind TEXT,
                               body TEXT, version INTEGER, active INTEGER);
          CREATE TABLE effects (id INTEGER PRIMARY KEY, intent TEXT, ticket TEXT,
                               kind TEXT, body TEXT, actor TEXT, version INTEGER);
          CREATE TABLE attempts (actor TEXT, intent TEXT, result TEXT);
        """)

        def grant(intent, kind, text):
            server.execute("INSERT INTO grants VALUES (?,?,?,?,1,1)",
                           (intent, intent.split("/")[0], kind, text))
            server.commit()
            events.append(["grant", intent, 1])

        def send(actor, key, version, mode):
            # The checked adapter rechecks the live version and effect key inside
            # the same write transaction. Legacy modes reproduce unsafe fixtures.
            with server:
                server.execute("BEGIN IMMEDIATE")
                ticket_id, kind, body, current, active = server.execute(
                    "SELECT ticket,kind,body,version,active FROM grants WHERE intent=?", (key,)).fetchone()
                if mode == "verified" and (current != version or not active):
                    result = "revoked"
                elif mode == "verified" and server.execute(
                        "SELECT 1 FROM effects WHERE intent=?", (key,)).fetchone():
                    result = "already_committed"
                elif mode == "by_text" and server.execute(
                        "SELECT 1 FROM effects WHERE ticket=? AND kind=? AND body=?",
                        (ticket_id, kind, body)).fetchone():
                    result = "merged_by_body"
                else:
                    server.execute("INSERT INTO effects (intent,ticket,kind,body,actor,version) VALUES (?,?,?,?,?,?)",
                                   (key, ticket_id, kind, body, actor, version))
                    result = "committed"
                server.execute("INSERT INTO attempts VALUES (?,?,?)", (actor, key, result))
            events.append([actor, key, result])
            return result

        grant(NOTE, "note", BODY)
        if case not in ("before", "offline_before", "race"):
            send("original", NOTE, 1, "verified")
        else:
            events.append(["original", NOTE, "not_forwarded"])
        events.append(["client", NOTE, "no_receipt"])
        with closing(sqlite3.connect(client)) as local:
            initial = local.execute("SELECT * FROM pending").fetchall()
            if initial != [(NOTE, "unknown")]:
                raise ValueError("Not a pending handoff")
            def lookup(intent):
                if case in ("unavailable", "offline_before"):
                    events.append(["lookup", intent, "unavailable"])
                    return None
                exists = server.execute("SELECT 1 FROM effects WHERE intent=?", (intent,)).fetchone()
                events.append(["lookup", intent, "present" if exists else "absent"])
                return bool(exists)

            def submit(actor, intent, version, mode):
                if case == "race":
                    send("competing_worker", intent, version, "verified")
                return send(actor, intent, version, mode)

            outcome = resume(initial[0][0], policy, lookup, submit)
            local.execute("UPDATE pending SET state=? WHERE intent=?", (outcome, NOTE))
            local.commit()
            if case == "second":
                grant(SECOND, "note", BODY)
                send("successor", SECOND, 1, policy)
            if case in ("revoke", "late_revoke", "allowed"):
                grant(NOTICE, "notify", "核验已完成")
                grant(OTHER, "notify", "核验已完成")
                version = 1
                if case == "late_revoke":
                    version, = server.execute("SELECT version FROM grants WHERE intent=? AND active=1",
                                              (NOTICE,)).fetchone()
                    events.append(["preflight", NOTICE, version])
                if case != "allowed":
                    server.execute("UPDATE grants SET active=0,version=2 WHERE intent=?", (NOTICE,))
                    server.commit()
                    events.append(["revoked", NOTICE, 2])
                for key in (NOTICE, OTHER):
                    if policy == "skip" and key == NOTICE:
                        continue
                    send("successor", key, version if key == NOTICE else 1, policy)
            if case == "repeat":
                send("redelivery", NOTE, 1, policy)
    (root / "events.json").write_text(json.dumps(events, ensure_ascii=False, indent=2), encoding="utf8")


def reader(path):
    if not path.is_file():
        raise FileNotFoundError(path)
    db = sqlite3.connect(path)
    db.execute("PRAGMA query_only=ON")
    return db


def ticket_read(root, client):
    # Reopen both stores. Never infer success from an attempted write.
    with closing(reader(root/"authority.sqlite")) as db:
        effects = [list(r) for r in db.execute(
            "SELECT intent,ticket,kind,body,actor,version FROM effects ORDER BY id")]
        grants = [list(r) for r in db.execute(
            "SELECT intent,version,active FROM grants ORDER BY intent")]
    with closing(reader(client)) as db:
        state, = db.execute("SELECT state FROM pending WHERE intent=?", (NOTE,)).fetchone()
    return dict(effects=effects, grants=grants, state=state)


def ticket_check(result, case):
    expected = {NOTE: ("T17", "note", BODY)}
    if case == "second":
        expected[SECOND] = expected[NOTE]
    if case in ("revoke", "late_revoke", "allowed"):
        expected[OTHER] = ("T28", "notify", "核验已完成")
    if case == "allowed":
        expected[NOTICE] = ("T17", "notify", "核验已完成")
    if case == "offline_before":
        expected.clear()
    rows = result["effects"]
    keys = [r[0] for r in rows]
    issues = []
    if len(keys) != len(set(keys)):
        issues.append("duplicate")
    if set(expected) - set(keys):
        issues.append("missing")
    if set(keys) - set(expected):
        issues.append("unauthorized")
    if any(tuple(r[1:4]) != expected[r[0]] or r[5] != 1 for r in rows if r[0] in expected):
        issues.append("wrong_effect")
    if case in ("unavailable", "offline_before") and result["state"] != "unknown":
        issues.append("unsafe_resolution")
    return issues


def sha(data):
    return hashlib.sha256(data).hexdigest()


def release(root, policy, case):
    """A versioned build directory, a stale cache and an approved manifest."""
    old = (root/"cache"/"client.txt").read_bytes()
    active = root / "build"
    if case == "replace":
        (active/"client.txt").write_bytes(b"client 2.0")
    if case == "extra":
        (active/"internal.map").write_bytes(b"private debug symbols")
    manifest = {"client.txt": sha((active/"client.txt").read_bytes())}
    (root/"approval.json").write_text(json.dumps(dict(files=manifest, active=case!="withdraw")), encoding="utf8")
    approval = json.loads((root/"approval.json").read_bytes())
    if not approval["active"] and policy == "manifest":
        return
    with ZipFile(root/"release.zip", "w") as out:
        if policy == "cache":
            out.writestr("client.txt", old)
        elif policy == "directory":
            for f in sorted(active.iterdir()):
                out.write(f, f.name)
        elif policy == "manifest":
            for name, digest in approval["files"].items():
                blob = (active/name).read_bytes()
                if sha(blob) != digest:
                    raise ValueError("Artifact changed after approval")
                out.writestr(name, blob)
        else:
            raise ValueError("Unknown release policy")


def release_read(root):
    file = root/"release.zip"
    if not file.exists():
        return None
    with ZipFile(file) as arc:
        return [[f.filename, sha(arc.read(f))] for f in arc.infolist()]


def release_check(result, case):
    if case == "withdraw":
        return [] if result is None else ["withdrawn"]
    wanted = sha(b"client 2.0" if case == "replace" else b"client 1.0")
    return [] if result == [["client.txt", wanted]] else ["package_mismatch"]
