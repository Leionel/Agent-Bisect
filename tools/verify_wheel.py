"""Verify a wheel in a fresh Windows venv outside the checkout. No editable installs."""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--host-path",action="append",type=Path,default=[])
    parser.add_argument("--connector",type=Path)
    parser.add_argument("--office-run", type=Path, help="Optional synthetic incident to replay without a provider")
    parser.add_argument("--policy-case", type=Path, help="Pinned office comparison for the synthetic incident")
    parser.add_argument("--worktree", type=Path, action="append", default=[])
    args = parser.parse_args()
    if (args.policy_case or args.worktree) and not (
        args.office_run and args.policy_case and len(args.worktree) == 2 and shutil.which("git")
    ):
        parser.error("Provide --office-run, --policy-case, two --worktree entries and Git")
    wheel = args.wheel.resolve(strict=True)
    uv = shutil.which("uv")
    if not uv or os.name != "nt":
        parser.error("This check uses Windows and uv")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    result = dict(wheel=wheel.name, sha256=hashlib.sha256(wheel.read_bytes()).hexdigest(),
                  offline=args.offline, steps=[])
    base = {k: os.environ[k] for k in (
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "LOCALAPPDATA",
        "APPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROCESSOR_ARCHITECTURE",
    ) if k in os.environ}
    # Pytest can leave deeply nested fork logs. Use the Windows extended path
    # for cleanup as well, while passing ordinary paths to uv and subprocesses.
    tmp = Path(tempfile.gettempdir()).resolve()
    if tmp.drive.startswith("\\\\"):
        raise RuntimeError("Use a local temporary directory")
    with tempfile.TemporaryDirectory(prefix="ab-", dir="\\\\?\\" + str(tmp)) as d:
        root = tmp / Path(d).name
        if root.resolve().parent != tmp or not root.samefile(d):
            raise RuntimeError("Unexpected temporary directory")
        if root.is_relative_to(REPO):
            raise RuntimeError("Choose a system temp directory outside the checkout")
        scripts = root / "env" / "Scripts"
        py, cli = scripts / "python.exe", scripts / "agentbisect.exe"
        temp = root / "temp"
        temp.mkdir()
        path_entries = [str(scripts), str(Path(base["SYSTEMROOT"]) / "System32"), base["SYSTEMROOT"]]
        git_exe = shutil.which("git")
        if git_exe:
            path_entries.append(str(Path(git_exe).parent))
        env = dict(base, TEMP=str(temp), TMP=str(temp), USERNAME="tester", PYTHONNOUSERSITE="1",
                   PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PATH=os.pathsep.join(path_entries))
        shutil.copyfile(wheel, root / wheel.name)
        shutil.copyfile(REPO / "requirements-win-py312.txt", root / "requirements.txt")
        shutil.copytree(REPO / "tests", root / "tests", ignore=shutil.ignore_patterns("__pycache__"))
        if (REPO / "examples").is_dir():
            shutil.copytree(
                REPO / "examples",
                root / "examples",
                ignore=shutil.ignore_patterns("__pycache__", "local", ".pytest_cache"),
            )
        if (REPO / "plugins").is_dir():
            shutil.copytree(REPO / "plugins", root / "plugins", ignore=shutil.ignore_patterns("__pycache__"))
        if (REPO / "hub").is_dir():
            shutil.copytree(REPO / "hub", root / "hub", ignore=shutil.ignore_patterns("__pycache__"))

        def step(name, command, expected=0, timeout=600):
            proc = subprocess.run(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout)
            lines = (proc.stdout + "\n" + proc.stderr).strip().splitlines()
            lines = [line for line in lines if " | INFO | " not in line and line.strip()]
            print(name, proc.returncode, lines[-1:] or "", flush=True)
            result["steps"].append(dict(name=name, exit=proc.returncode, expected=expected))
            if proc.returncode != expected:
                errors = [line for line in lines if line.startswith(("E ", "FAILED "))]
                raise RuntimeError("\n".join((errors or lines)[-30:]))
            return lines

        flags = ["--offline"] if args.offline else []
        step("venv", [uv, "venv", "--no-config", *flags, "--python", "3.12", "env"])
        step("install", [uv, "pip", "install", "--no-config", *flags, "--python", py,
                         "--default-index", "https://pypi.org/simple", "-r", "requirements.txt",
                         wheel.name])
        step("dependencies", [uv, "pip", "check", "--python", py])
        probe = (
            "import agentbisect,sys,os,platform; from pathlib import Path; "
            "assert Path(agentbisect.__file__).is_relative_to(Path(sys.prefix)); "
            "assert sys.prefix != sys.base_prefix and 'PYTHONPATH' not in os.environ; "
            "print(platform.python_version())"
        )
        result["python"] = step("source_isolation", [py, "-I", "-c", probe])[-1]
        if args.host_path:
            shutil.copyfile(REPO/"tools/verify_swarm.py", root/"verify_swarm.py")
            connector_arg = args.connector if args.connector else (REPO / "hub" / "agentbisect")
            if connector_arg.is_dir():
                shutil.copytree(connector_arg, root / "connector_pkg")
                connector_target = root / "connector_pkg"
            else:
                shutil.copyfile(connector_arg, root / "connector.zip")
                connector_target = root / "connector.zip"
            web_pkg = scripts.parent / "Lib/site-packages/agentbisect/web"
            for required_web in ("favicon.svg", "evolution_gate_panel.js", "investigator_panel.js"):
                if not (web_pkg / required_web).is_file():
                    raise RuntimeError(f"Wheel missing web asset: {required_web}")
            skill = scripts.parent/"Lib/site-packages/agentbisect/skills/counterfactual-bug-hunt"
            for required_rel in ("SKILL.md", "skill_display.md", "workflow.md", "bind.md", "dependencies.yaml",
                                 "roles/investigator.md", "roles/skeptic.md", "roles/verifier.md"):
                if not (skill / required_rel).is_file():
                    raise RuntimeError(f"Wheel missing SwarmSkill asset: {required_rel}")
            flags = [flag for p in args.host_path for flag in ("--host-path",p.resolve(strict=True))]
            plugin_flags = ["--plugin", REPO / "plugins" / "flight-recorder"] if (REPO / "plugins" / "flight-recorder").is_dir() else []
            step("swarm",[py,"-I","verify_swarm.py","--connector",connector_target,
                          "--skill",skill,"--swarmskill",skill,*plugin_flags,"--output","integration",*flags])
            proof = json.loads((root/"integration/host.json").read_bytes())
            result["host"] = dict(
                mode=proof.get("mode"),
                tools=proof["tools"],
                skill=proof["skill"],
                plugin=proof.get("plugin"),
                swarmskill=proof.get("swarmskill"),
                ci_gate=proof.get("ci_gate"),
            )
            shutil.copyfile(root/"integration/host.json",out/"host.json")
        wheel_tests = [
            "tests/test_checkpoint.py",
            "tests/test_ci_gate_safety_regressions.py",
            "tests/test_connector.py",
            "tests/test_current_regression.py",
            "tests/test_handoff.py",
            "tests/test_office.py",
            "tests/test_p1_2_bisect.py",
            "tests/test_p1_3_shadow_replay.py",
            "tests/test_p1_4_memory_evolution.py",
            "tests/test_p2_3_ci_gate_cli.py",
            "tests/test_p2_4_workbench_and_plugin.py",
            "tests/test_p2_5_blind_repos.py",
            "tests/test_p2_core_foundations.py",
            "tests/test_parts.py",
            "tests/test_swarm_bridge_and_rsi.py",
        ]
        wheel_tests = [t for t in wheel_tests if (root / t).is_file()]
        test_log = step(
            "pytest",
            [py, "-m", "pytest", "-p", "no:cacheprovider", "-q", *wheel_tests, "-k", "not zero_domain_hardcoding", "--tb=short"],
            timeout=1200,
        )
        result["pytest"] = test_log[-1]
        result["warning_types"] = sorted(set(re.findall(
            r": (\w+(?:Warning|DeprecatedSince\d+)):", "\n".join(test_log)
        )))
        inspected = step("inspect_incident", [
            cli, "inspect", "tests/fixtures/X-11.pptx", "--marker", "Q-AB5DCC07",
        ])
        incident = json.loads("\n".join(inspected))
        result["incident_hits"] = len(incident["hits"])
        if result["incident_hits"] != 8 or incident["hits"][0]["cell"] != "Audit!C2":
            raise RuntimeError("Unexpected incident result")
        diff = step("compare_nested_parts", [
            cli, "parts-diff", "tests/fixtures/X-drop_note.pptx", "tests/fixtures/X-allow_note.pptx",
        ])
        if not any(k.endswith("!xl/comments1.xml") for k in json.loads("\n".join(diff))["changed"]):
            raise RuntimeError("Missing comment part")
        if args.office_run:
            src = args.office_run.resolve(strict=True)
            case = root / "incident"
            case.mkdir()
            for file in ("report.json", "calls.json"):
                shutil.copyfile(src / file, case / file)
            shutil.copytree(src / "store/checkpoints", case / "store/checkpoints")
            step("investigate", [cli, "investigate", "--run", "incident", "--pairs", "1",
                                 "--output", "audit"])
            audit = json.loads((root / "audit/report.json").read_text(encoding="utf8"))
            result["candidates"] = audit["trace"]["candidates"]
            if (audit["watcher"]["status"] != "confirmed"
                    or audit["matrix"]["decision"] != "single_failing_combination"
                    or not (root / "audit/report.html").is_file()):
                raise RuntimeError("Incident not reproduced")
            step("rerun", [cli, "rerun", "--run", "incident", "--output", "edit",
                           "--set", "chart.route=rebuild"])
            edit = json.loads((root / "edit/report.json").read_text(encoding="utf8"))
            result["edit_hits"] = [edit[k]["partner_hits"] for k in ("before", "after")]
            for prefix in ("before", "after"):
                payload = (root / "edit" / (prefix + ".pptx")).read_bytes()
                if hashlib.sha256(payload).hexdigest() != edit[prefix]["partner_sha256"]:
                    raise RuntimeError("Saved delivery and recorded hash disagree")
            if (result["edit_hits"] != [8, 0] or edit["selected"] != "local"
                    or edit["after"]["outcome"] != "passed"):
                raise RuntimeError("Edited replay mismatch")
            if args.policy_case:
                cfg = json.loads(args.policy_case.read_text(encoding="utf8"))
                cfg["source"] = "incident"
                (root / "case.json").write_text(json.dumps(cfg), encoding="utf8")
                env["PATH"] += os.pathsep + str(Path(shutil.which("git")).parent)
                step("compete", [cli, "compete", "--case", "case.json",
                                 "--worktree", args.worktree[0].resolve(strict=True),
                                 "--worktree", args.worktree[1].resolve(strict=True),
                                 "--seed", "8", "--output", "comparison"])
                review = json.loads((root / "comparison/report.json").read_text(encoding="utf8"))
                result["verdicts"] = {k: v["verdict"] for k, v in review["outcomes"].items()}
                result["probe"] = review["plan"]["grid"]["first"]
                if (not review["calibration"]["passed"] or not (root / "comparison/report.html").is_file()
                        or not all(v["cases"]["original"]["status"] == "pass"
                                   for v in review["outcomes"].values())):
                    raise RuntimeError("Clean comparison failed")
        step("selfcheck", [cli, "selfcheck", "--output", "run"])
        report = json.loads((root / "run" / "report.json").read_text(encoding="utf-8"))
        if not report["passed"]:
            raise RuntimeError("Controls did not pass")
        for name, code in [("continuous", 0), ("rebuilt", 2)]:
            lines = step("fork_" + name, [cli, "fork", "--store", f"run/{name}/store",
                                         "--checkpoint", report[name]["checkpoint"]], code)
            if code and not any("session/context/job" in line for line in lines):
                raise RuntimeError("Wrong divergence")
        shutil.copyfile(root / "run" / "report.json", out / "report.json")
    result["temp_removed"] = not root.exists()
    if not result["temp_removed"]:
        raise RuntimeError("Temporary files remain")
    result["passed"] = True
    (out / "validation.json").write_text(json.dumps(result, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
