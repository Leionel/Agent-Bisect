"""Read Swarm trajectories or execute the trusted local incident example."""
from __future__ import annotations

import argparse
import base64
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import zipfile

from .swarm_bridge import analyze_swarm_trajectory_roles

HERE = Path(__file__).resolve().parent
_WEB_RUN = threading.Lock()
_WORKER = """
import asyncio,sys
from pathlib import Path
def offline(event, args):
    # On Windows the asyncio event loop uses a local TCP socket pair.
    if event == 'socket.connect' and isinstance(args[1], tuple) and args[1][0] in ('127.0.0.1', '::1'):
        return
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.sendto'):
        raise RuntimeError('Offline demo prohibits external connections')
sys.addaudithook(offline)
sys.path.insert(0, sys.argv[1])
if sys.argv[2]:
    sys.path.insert(0, sys.argv[2])
from swarm_incident_demo.experiment import execute
asyncio.run(execute(Path(sys.argv[3]), Path(sys.argv[4]) if sys.argv[4] else None, sys.argv[5]=='1'))
"""


def recorded():
    data = json.loads((HERE / "recordings/swarm_incident.json").read_bytes())
    return {**data, "mode": "recorded"}


def run_offline(output: Path, *, swarm_root: Path | None = None, use_installed=False):
    output = output.resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError("请选择新的空输出目录，已有记录不会被覆盖。")
    if swarm_root:
        swarm_root = swarm_root.resolve()
        if output.is_relative_to(swarm_root):
            raise ValueError("输出目录不能位于 JiuwenSwarm 源码内。")
    if find_spec("openjiuwen") is None or find_spec("pytest") is None:
        raise ValueError("本机实跑需要 agentbisect[openjiuwen,test]。仍可查看预录证据。")
    source_examples = HERE.parents[1] / "examples"
    dev = HERE.parent.name == "src" and (source_examples / "swarm_incident_demo/experiment.py").is_file()
    output.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-I", "-B", "-X", "utf8", "-c", _WORKER, str(HERE.parent),
               str(source_examples) if dev else "", str(output), str(swarm_root or ""),
               "1" if swarm_root or use_installed else "0"]
    keep = ("SystemRoot", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP", "LANG", "LC_ALL")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    with tempfile.TemporaryDirectory(prefix="ab_agents_") as scratch:
        env.update(HOME=scratch, USERPROFILE=scratch, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", OTEL_TRACES_EXPORTER="none")
        result = subprocess.run(command, cwd=scratch, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, encoding="utf-8", errors="replace", timeout=240)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout)[-1800:])
    return json.loads((output / "incident.json").read_bytes())


def _from_archive(path: Path):
    if path.is_dir() and (path / "incident.json").is_file():
        # Only use the bundled adapter, never import business.py from path.
        root = HERE.parents[1] / "examples" if HERE.parent.name == "src" else HERE.parent
        if not (root / "swarm_incident_demo/experiment.py").is_file():
            raise ValueError("The installed incident adapter is unavailable")
        sys.path.insert(0, str(root))
        try:
            from swarm_incident_demo.experiment import analyze_incident_archive
        finally:
            sys.path.pop(0)
        return analyze_incident_archive(path.resolve())
    return {"mode": "archive", **analyze_swarm_trajectory_roles(path)}


def inspect_swarm(action, *, archive_base64=None):
    if action == "archive":
        if not isinstance(archive_base64, str) or not archive_base64 or len(archive_base64) > 2_000_000:
            raise ValueError("请上传不超过 1.4 MiB 的 JiuwenSwarm v3 轨迹文件。")
        try:
            raw = base64.b64decode(archive_base64, validate=True)
            if len(raw) > 1_468_006:
                raise ValueError("archive too large")
            return {"mode": "archive", **analyze_swarm_trajectory_roles(raw)}
        except (ValueError, TypeError, AttributeError, KeyError, OSError, RuntimeError, zipfile.BadZipFile) as exc:
            raise ValueError("无法读取轨迹。请检查 v3 格式、完整性和已结束的记录。") from exc
    if archive_base64 is not None:
        raise ValueError("请只在导入轨迹时上传文件。")
    if action == "read":
        return recorded()
    if action != "run":
        raise ValueError("请选择查看记录或离线实跑。")
    if not _WEB_RUN.acquire(blocking=False):
        raise ValueError("已有五轮实验正在运行，请稍后重试。")
    try:
        root = os.environ.get("AGENTBISECT_SWARM_ROOT")
        with tempfile.TemporaryDirectory(prefix="ab_swarm_") as work:
            result = run_offline(Path(work), swarm_root=Path(root) if root else None,
                                 use_installed=not root and find_spec("jiuwenswarm") is not None)
            kit = (Path(work) / "Swarm-Incident-recheck.zip").read_bytes()
            return {**result, "zip": base64.b64encode(kit).decode("ascii")}
    except subprocess.TimeoutExpired as exc:
        raise ValueError("离线执行超时，未生成验证结论。仍可打开预录记录。") from exc
    except (OSError, RuntimeError) as exc:
        raise ValueError("离线执行失败。请检查 openJiuwen、pytest 和宿主路径，或用 CLI 查看详细错误。") from exc
    finally:
        _WEB_RUN.release()


def arguments(parser: argparse.ArgumentParser):
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--output", type=Path, help="Run locally in a fresh directory")
    group.add_argument("--recorded", action="store_true", help="Read bundled evidence only")
    group.add_argument("--from-archive", type=Path,
                       help="Inspect v3 trajectory.zip/jsonl, a RunStore or a completed incident directory")
    host = parser.add_mutually_exclusive_group()
    host.add_argument("--swarm-root", type=Path, help="Trusted JiuwenSwarm source or offline host bundle")
    host.add_argument("--installed-swarm", action="store_true", help="Require an installed JiuwenSwarm runtime")


def run_command(args):
    try:
        if (args.recorded or args.from_archive) and (args.swarm_root or args.installed_swarm):
            raise ValueError("A recorded result or archive does not run a host.")
        if args.from_archive:
            result = _from_archive(args.from_archive)
        elif args.recorded:
            result = recorded()
        else:
            result = run_offline(args.output, swarm_root=args.swarm_root, use_installed=args.installed_swarm)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired, KeyError,
            TypeError, AttributeError, zipfile.BadZipFile, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
