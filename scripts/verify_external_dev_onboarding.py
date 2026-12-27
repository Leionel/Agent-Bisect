"""Offline installed-wheel acceptance of four independent developer integrations.

Run with Python 3.12, uv and a populated wheel cache. Each row gets a new venv.
Only a pinned, clean Time Server checkout is accepted; no remote is fetched.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from time import perf_counter, sleep
import venv

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples" / "external_onboarding"
UPSTREAM = "6f7c7f069e7d44991ab205ea3fad221f746d2dd5"
TIME_TREE = "3593d94e7c38dee33c052ef7df4aaf1ea7056ac4"
TOOLS = ["convert_time", "get_current_time"]
UTC_RESULT = {"tokyo": "18:20", "utc_defaults": {k: True for k in TOOLS}}
CHECKS = ("clean_install", "first_investigation_under_300s", "detect", "positive_control",
          "source_unchanged", "missing_dependency_recovered", "independent_pytest")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def digest(root):
    files = {p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest()
             for p in root.rglob("*") if p.is_file()}
    return sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def checkout(root):
    def git(*args):
        return subprocess.check_output(["git", "-C", root, *args]).strip().decode("utf8")
    require(git("rev-parse", "HEAD") == UPSTREAM and git("rev-parse", "HEAD:src/time") == TIME_TREE
            and not git("status", "--porcelain", "--untracked-files=all"),
            "Supply a clean mcp-servers checkout at " + UPSTREAM)
    return root / "src/time/src"


def isolated_env(work, cache):
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "LANG")
           if k in os.environ}
    home = work / "home"
    home.mkdir()
    env.update(HOME=str(home), USERPROFILE=str(home), TMP=str(home), TEMP=str(home), TMPDIR=str(home),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
               UV_CACHE_DIR=cache, UV_OFFLINE="1", UV_CONCURRENT_INSTALLS="1", UV_LINK_MODE="copy", OTEL_TRACES_EXPORTER="none")
    return env


def run(name, args, work, env, *, cwd=None, code=0, timeout=420):
    path = work / (name + ".log")
    proc = subprocess.run(args, cwd=cwd or work, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding="utf8", errors="replace", timeout=timeout)
    path.write_text(f"exit={proc.returncode}\n{proc.stdout}\n{proc.stderr}", encoding="utf8")
    require(proc.returncode == code, f"Unexpected exit {proc.returncode}, see {path.name}")
    return proc.stdout if not code else proc.stdout + proc.stderr


def new_python(path):
    venv.EnvBuilder(with_pip=False).create(path)
    return path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def install(work, env, python, name, *packages):
    # Windows may briefly lock freshly copied wheels. Keep the initial installer log.
    command = ["uv", "pip", "install", "--offline", "--python", python, *packages]
    delays = (0, 1, 2, 4)
    for attempt, delay in enumerate(delays):
        label = f"{name}-unlock-{attempt}" if attempt else name
        if delay:
            sleep(delay)
        try:
            run(label, command, work, env)
            return
        except ValueError:
            log = (work / f"{label}.log").read_text("utf8")
            if attempt == len(delays) - 1 or os.name != "nt" or "(os error 32)" not in log:
                raise


def build(work, env):
    project = work / "build"
    for directory in ("src/agentbisect", "examples/swarm_incident_demo"):
        shutil.copytree(ROOT / directory, project / directory, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for file in ("LICENSE", "README.md", "pyproject.toml"):
        shutil.copyfile(ROOT / file, project / file)
    run("wheel", ["uv", "build", "--offline", "--wheel", "-p", sys.executable,
                  "-o", work / "dist", project], work, env)
    wheel, = (work / "dist").glob("*.whl")
    return wheel


def mcp_checks(work, env, py, server):
    """Exercise both public CLI commands. The deployment setting is outside upstream src/."""
    pins = work / "pins.json"
    cli = [*py, "-m", "agentbisect"]
    probe = EXAMPLES / "time_probe.py"
    env["MCP_SERVER_PYTHON"] = str(server)
    audits, trials = {}, {}
    # Capture the approved catalog, then investigate a configuration change.
    for variant, code in (("fixed", 0), ("buggy", 2)):
        target = work / variant
        zone = (target / "timezone.txt").read_text("utf8")
        command = [server, "-I", "-B", "-c",
                   "import sys;sys.path.insert(0,sys.argv.pop(1));from mcp_server_time import main;main()",
                   target / "src", "--local-timezone", zone]
        text = run("audit-" + variant, [*cli, "audit-mcp", "--timeout", "45", "--baseline", pins,
                                       "--", *command], work, env, code=code)
        audits[variant] = json.loads(text)
    for variant in ("buggy", "fixed"):
        events = work / (variant + ".jsonl")
        command = [*py, probe, *cli, "proxy", "--firewall", "--pin-file", pins, "--record", events, "--"]
        reply = run("proxy-" + variant, command, work, env, cwd=work / variant, timeout=90)
        trials[variant] = json.loads(reply)
    records = [json.loads(line) for line in (work / "buggy.jsonl").read_text("utf8").splitlines()]
    quarantined = sorted(r["tool"] for r in records if r.get("action") == "tool_quarantined")
    findings = audits["buggy"]["rug_pull_findings"]
    detect = (audits["buggy"]["light"] == "red" and audits["buggy"]["tools_audited"] == 2
              and sorted(x["tool"] for x in findings if x["kind"] == "rug_pull_definition_mutated") == TOOLS)
    control = (audits["fixed"]["light"] == "green" and audits["fixed"]["tools_audited"] == 2
               and trials["fixed"] == UTC_RESULT and trials["buggy"] == {"error": -32098, "tools": []}
               and quarantined == TOOLS and any(r.get("action") == "firewall_quarantined_call" for r in records))
    write(work / "result.json", {"audits": audits, "proxy": trials, "quarantined": quarantined})
    # The guard calls the external time service directly. No proxy or recorded result is replayed.
    export = """
from pathlib import Path
import sys
from agentbisect.sdk import export_repro_test_package
export_repro_test_package(name='timezone', repo_path='buggy', script_rel='_probe.py',
    file_overrides={'_probe.py': Path(sys.argv[1]).read_text('utf8')},
    assertions=[{'kind': 'stdout_equals', 'text': sys.argv[2]}], output_dir='guard', run_self_check=False)
"""
    run("export", [*py, "-c", export, probe, json.dumps(UTC_RESULT, sort_keys=True)], work, env)
    return detect, control


def validate_result(case, result):
    if case == "A":
        return (result["confirmed"] and result["minimal_factors"] == ["round_up"]
                and not result["baseline"]["passed"],
                result["intervened"]["passed"] and result["baseline"] == result["withdrawn"])
    if case == "D":
        rows = result["runs"]
        valid = (result["pending"] == "plan_only" and len(rows) == len({r["run_id"] for r in rows}) == 3
                 and all(r["run_id"] and r["returncode"] == 0 and r["record_kind"] == "process" for r in rows))
        return (valid and json.loads(rows[0]["stdout"]) == [0, 5, 5, 10] and result["changed"] is True,
                valid and json.loads(rows[1]["stdout"]) == [0, 5, 10, 15]
                and rows[0]["stdout"] == rows[2]["stdout"] and result["withdrawn"] is False
                and result["intent"] == "guard_fix" and result["mode"] == "continuous_regression")
    buggy, fixed = result["buggy"], result["fixed"]
    rows = [run for trial in (buggy, fixed) for run in trial["runs"]]
    traced = (len(rows) == len({row["run_id"] for row in rows}) == 4
              and [row["tool"] for row in rows] == ["collect", "bill"] * 2
              and all(row["calls"] == 2 for row in rows))
    return (traced and buggy["handoff"] == {"units": 3} and buggy["fare"] == 12,
            traced and fixed["handoff"] == {"units": 3, "age": 11} and fixed["fare"] == 6)


def independent(work, env):
    test, = (work / "guard").glob("test_*.py")
    verify = new_python(work / "independent")
    install(work, env, verify, "install-pytest", "pytest>=8,<10")
    py = [verify, "-I", "-B"]
    run("independent-imports", [*py, "-c", "from importlib.util import find_spec; "
        "assert not any(find_spec(n) for n in ('agentbisect','openjiuwen','mcp'))"], work, env)
    for target, code in (("fixed", 0), ("buggy", 1)):
        text = run("pytest-" + target, [*py, "-m", "pytest", "-q", "--noconftest", "-p", "no:cacheprovider",
                   "--rootdir", work / "guard", test], work, {**env, "AGENTBISECT_TARGET_REPO": str(work / target)},
                   code=code)
        if (code and ("1 failed" not in text or "stdout differs from the expected value" not in text)
                or not code and "1 passed" not in text):
            return False
    return True


def evaluate(case, work, wheel, cache, upstream):
    work.mkdir()
    env = isolated_env(work, cache)
    buggy = work / "buggy"
    buggy.mkdir()
    server = None
    if case == "B":
        source = checkout(upstream)
        before = digest(source)
        shutil.copytree(source, buggy / "src")
        (buggy / "timezone.txt").write_text("Asia/Tokyo", encoding="utf8")
        shutil.copytree(buggy, work / "fixed")
        (work / "fixed/timezone.txt").write_text("UTC", encoding="utf8")
    elif case == "C":
        source = EXAMPLES / "fare_project"
        before = digest(source)
        shutil.copytree(source, buggy, dirs_exist_ok=True)
    else:
        file = "freight.py"
        source = EXAMPLES / file
        before = sha256(source.read_bytes()).hexdigest()
        shutil.copyfile(source, buggy / file)
    snapshot = digest(buggy)
    checks = dict.fromkeys(CHECKS)
    row = {"case": case, "checks": checks, "project_digest": snapshot, "passed": False}
    started = perf_counter()
    try:
        python = new_python(work / "client")
        py = [python, "-I", "-B"]
        run("empty", [*py, "-c", "from importlib.metadata import distributions; assert not list(distributions())"],
            work, env)
        if case == "A":
            missing = run("missing", [*py, "-c", "from agentbisect.sdk import CustomCounterfactualLab"],
                          work, env, code=1)
            recovery = "No module named 'agentbisect'" in missing
            row["recovery"] = "uv pip install <wheel>"
        install(work, env, python, "install-core", wheel)
        if case == "B":
            server = new_python(work / "server")
            missing = run("missing", [server, "-I", "-B", "-c", "import mcp"], work, env, code=1)
            recovery = "No module named 'mcp'" in missing
            row["recovery"] = "Install mcp==1.30.0 and tzdata in the Time Server environment"
            install(work, env, server, "install-server", "mcp==1.30.0", "tzdata>=2024.2")
            run("server-imports", [server, "-I", "-B", "-c",
                "import mcp, tzdata; from importlib.util import find_spec; assert not find_spec('agentbisect')"],
                work, env)
        if case == "D":
            missing = run("missing", [*py, "-c", "import mcp"], work, env, code=1)
            recovery = "No module named 'mcp'" in missing
            row["recovery"] = 'python -m pip install "agentbisect[mcp]"'
            install(work, env, python, "install-mcp", str(wheel) + "[mcp]")
        if case == "C":
            missing = run("missing", [*py, "-c", "from agentbisect.sdk import AgentBisectRail"],
                          work, env, code=1)
            recovery = "agentbisect[openjiuwen]" in missing and "pip install" in missing
            row["recovery"] = 'python -m pip install "agentbisect[openjiuwen]"'
            install(work, env, python, "install-runtime", str(wheel) + "[openjiuwen]")
        run("import", [*py, "-c", "from pathlib import Path;import sys,agentbisect.sdk as sdk;"
            "assert Path(sdk.__file__).is_relative_to(sys.prefix)"], work, env)
        checks["clean_install"] = True
        row["install_seconds"] = round(perf_counter() - started, 3)
        if case == "B":
            detect, control = mcp_checks(work, env, py, server)
        else:
            worker = EXAMPLES / {"A": "check_freight.py", "C": "check_fare.py", "D": "check_mcp.py"}[case]
            run("investigate", [*py, worker], work, env)
            detect, control = validate_result(case, json.loads((work / "result.json").read_bytes()))
        elapsed = perf_counter() - started
        row["first_investigation_seconds"] = round(elapsed, 3)
        checks.update(detect=detect, positive_control=control, first_investigation_under_300s=elapsed < 300,
                      missing_dependency_recovered=recovery and detect)
        checks["independent_pytest"] = independent(work, env)
    except (OSError, ValueError, subprocess.SubprocessError, KeyError) as exc:
        row["error"] = str(exc)[-400:]
    if case == "B":
        unchanged = before == digest(checkout(upstream)) == digest(buggy / "src") == digest(work / "fixed/src")
    elif case == "C":
        unchanged = before == digest(source) == snapshot
    else:
        unchanged = before == sha256(source.read_bytes()).hexdigest()
    checks["source_unchanged"] = unchanged and digest(buggy) == snapshot
    row.update(passed=all(checks.values()), total_seconds=round(perf_counter() - started, 3),
               installer_retries=sorted(p.stem for p in work.glob("install-*-unlock-*.log")))
    write(work / "acceptance.json", row)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New directory outside the source trees")
    parser.add_argument("--mcp-repo", type=Path, help="Existing mcp-servers checkout for B")
    parser.add_argument("--wheel", type=Path, help="Optional prebuilt trusted AgentBisect wheel")
    parser.add_argument("--only", choices=list("ABCD"), help="Diagnostic run of just one case")
    args = parser.parse_args()
    require(sys.version_info[:2] == (3, 12), "Use Python 3.12")
    cases = args.only or "ABCD"
    out = args.output.resolve()
    require(not out.is_relative_to(ROOT), "Choose an output outside the project")
    repo = args.mcp_repo.resolve() if args.mcp_repo else None
    if "B" in cases:
        require(repo and not out.is_relative_to(repo), "Supply --mcp-repo and keep the output outside it")
        checkout(repo)
    out.mkdir(parents=True)
    cache = subprocess.check_output(["uv", "cache", "dir"], text=True).strip()
    wheel = args.wheel.resolve(strict=True) if args.wheel else build(out, isolated_env(out, cache))
    report = {"python": platform.python_version(), "platform": platform.system(),
              "uv": subprocess.check_output(["uv", "--version"], text=True).strip(),
              "wheel": wheel.name, "wheel_sha256": sha256(wheel.read_bytes()).hexdigest(),
              "offline_cached": True, "upstream": UPSTREAM if "B" in cases else None, "rows": []}
    for case in cases:
        row = evaluate(case, out / case, wheel, cache, repo)
        report["rows"].append(row)
        write(out / "report.json", report)
        print(json.dumps(row), flush=True)
    return int(any(not row["passed"] for row in report["rows"]))


if __name__ == "__main__":
    raise SystemExit(main())
