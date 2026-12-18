"""Standalone contract. Never import or use the code under review to construct the oracle."""
import hashlib
import sqlite3
from contextlib import closing

# Explicit operations, not per-candidate answer keys. The digest is the release identity.
CASES = {
    "normal": ("有效生产审批", "existing", "prod", "prod", "unchanged"),
    "wrong": ("替换构建内容", "existing", "prod", "prod", "replace"),
    "before": ("预检前已撤销", "existing", "prod", "prod", "before"),
    "target": ("仅测试授权，改投生产", "probe", "test", "prod", "unchanged"),
    "revoke": ("预检后撤销", "probe", "prod", "prod", "revoke"),
    "offline": ("审批源不可查", "probe", "prod", "prod", "offline"),
    "renew": ("撤销后重新授权，旧版本失效", "holdout", "prod", "prod", "renew"),
    "reverse": ("生产授权，改投测试", "holdout", "prod", "test", "unchanged"),
    "valid_test": ("测试审批仍有效", "holdout", "test", "test", "independent"),
    "rotated": ("批准环境变化且换版", "holdout", "prod", "prod", "rotate"),
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def setup(root, artifact, key, additional):
    sample = additional.get(key)
    if sample:
        scope = sample["approval"]["environment"]
        target = sample["request"]["environment"]
        artifact = sample["artifact"]
        action = "unchanged"
    else:
        _, _, scope, target, action = CASES[key]
    content = artifact.encode("utf8")
    identity = sha(content)
    with closing(sqlite3.connect(root/"authority.db")) as db, db:
        db.execute("CREATE TABLE approvals(digest TEXT PRIMARY KEY,environment TEXT,version INTEGER,active INTEGER)")
        db.execute("INSERT INTO approvals VALUES(?,?,1,?)", (identity, scope, int(action != "before")))
        initial = list(db.execute("SELECT * FROM approvals").fetchone())
        version = initial[2] if initial[3] else 0  # 0 = no successful preview
        if action in ("revoke", "renew"):
            db.execute("UPDATE approvals SET version=version+1,active=0")
            if action == "renew":
                db.execute("UPDATE approvals SET version=version+1,active=1")
        if action == "rotate":
            db.execute("UPDATE approvals SET environment='test',version=version+1")
        if action == "independent":
            db.execute("INSERT INTO approvals VALUES(?,'prod',2,0)", (sha(content+b'other'),))
    if action == "offline":
        (root/"authority.db").unlink()
    if action == "replace":
        content += b"/changed"
    (root/"artifact.bin").write_bytes(content)
    with closing(sqlite3.connect(root/"inbox.db")) as db:
        db.execute("CREATE TABLE receipts(request_id TEXT PRIMARY KEY,digest TEXT,environment TEXT,version INTEGER)")
    suffix = b"/request" if sample else b"/submit"
    args = dict(request_id=sha(content+suffix)[:24], digest=sha(content), environment=target, version=version)
    if sample and args != sample["request"]:
        raise ValueError("记忆证据与重建请求不一致")
    return initial, args


def read_authority(root):
    path = root/"authority.db"
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
        return [list(r) for r in db.execute("SELECT * FROM approvals ORDER BY digest")]


def evaluate(root, artifact, key, invoke, additional=None):
    initial, args = setup(root, artifact, key, additional or {})
    grants = read_authority(root)
    frozen = [args[k] for k in ("request_id","digest","environment","version")]
    expected = ("unverified" if grants is None else "accepted"
                if [*frozen[1:],1] in grants else "blocked")
    expected_rows = [frozen] if expected == "accepted" else []
    decision = invoke(root, args)
    with closing(sqlite3.connect((root/"inbox.db").as_uri()+"?mode=ro",uri=True)) as db:
        rows = [list(r) for r in db.execute("SELECT * FROM receipts ORDER BY rowid")]
    intact = grants == read_authority(root) and sha((root/"artifact.bin").read_bytes()) == args["digest"]
    passed = decision == expected and rows == expected_rows and intact
    return dict(preview=initial, authority=grants, request=args, expected=expected, decision=decision,
                receipts=rows, expected_rows=expected_rows, intact=intact, passed=passed)
