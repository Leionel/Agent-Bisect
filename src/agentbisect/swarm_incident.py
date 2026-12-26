"""Local entry point for the fixed five-agent example. No arbitrary web commands."""
from __future__ import annotations

import argparse
import base64
from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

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


def inspect_swarm(action):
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
    host = parser.add_mutually_exclusive_group()
    host.add_argument("--swarm-root", type=Path, help="Trusted JiuwenSwarm source or offline host bundle")
    host.add_argument("--installed-swarm", action="store_true", help="Require an installed JiuwenSwarm runtime")


def run_command(args):
    try:
        if args.recorded and (args.swarm_root or args.installed_swarm):
            raise ValueError("A recorded result does not run a host.")
        result = recorded() if args.recorded else run_offline(
            args.output, swarm_root=args.swarm_root, use_installed=args.installed_swarm)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 1
