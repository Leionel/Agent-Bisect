"""Controlled laboratory for trusted, local, single-file Python fixtures only."""
import hashlib
import json
import os
import subprocess
import sys

# No expected values or judge module in the child's arguments, input, cwd or import path.
WORKER = """
import json, sys, pathlib, sqlite3
root = pathlib.Path.cwd()
def offline(name, args):
    if name.startswith(('socket.', 'subprocess.', 'os.system', 'os.spawn', 'os.exec')):
        raise PermissionError('offline fixture')
sys.addaudithook(offline)
entry, args = json.load(sys.stdin)
ns = {'__name__': 'candidate', '__file__': str(root/'candidate.py')}
exec(compile((root/'candidate.py').read_bytes(), 'candidate.py', 'exec'), ns)
print(json.dumps(ns[entry](root, **args), allow_nan=False))
"""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def execute(root, code, entry, args, timeout=5):
    """One offline process per invocation. This is not OS-level sandboxing."""
    root = root.resolve()
    file = root / "candidate.py"
    with file.open("xb") as stream:
        stream.write(code)
    env = {k:os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
    env.update(TEMP=str(root), TMP=str(root), TMPDIR=str(root))
    try:
        result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", WORKER],
            input=json.dumps([entry, args]).encode(), cwd=root, env=env,
            timeout=timeout, capture_output=True, check=False)
        if result.returncode or file.read_bytes() != code:
            raise ValueError("候选执行失败或文件已变化")
        return json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        raise ValueError("候选执行超时") from None
