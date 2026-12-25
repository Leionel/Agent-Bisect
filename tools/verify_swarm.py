"""Exercise real JiuwenSwarm backend loaders (9 universal MCP tools, native plugin & SwarmSkill)."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

EXPECTED_UNIVERSAL_TOOLS = [
    "compare_runs",
    "diff_snapshots",
    "export_repro_test",
    "inspect_container_artifact",
    "run_ci_gate_check",
    "run_isolated_trial",
    "scan_agent_repo",
    "snapshot_workspace",
    "verify_patch_candidate",
]


def _git(repo: Path, no_hooks: Path, *args: str) -> str:
    cmd = [
        "git", "-C", str(repo),
        "-c", "user.name=SwarmVerifier",
        "-c", "user.email=verify@example.invalid",
        "-c", "commit.gpgSign=false",
        "-c", f"core.hooksPath={no_hooks}",
        *args,
    ]
    return subprocess.check_output(cmd, stdin=subprocess.DEVNULL, text=True, encoding="utf-8").strip()


def _build_sample_git_repo(repo: Path, no_hooks: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "main.py").write_text(
        "import json, pathlib\n"
        "cfg = json.loads(pathlib.Path('state.json').read_text(encoding='utf-8'))\n"
        "print(f\"TOTAL={cfg['base'] + 15}\")\n",
        encoding="utf-8",
    )
    (repo / "state.json").write_text('{"base": 100}\n', encoding="utf-8")
    with ZipFile(repo / "bundle.zip", "w") as zf:
        zf.writestr("notes.txt", "internal_note=ok\n")
    _git(repo, no_hooks, "init", "-q")
    _git(repo, no_hooks, "add", "main.py", "state.json", "bundle.zip")
    _git(repo, no_hooks, "commit", "-qm", "initial buggy calculation")
    return _git(repo, no_hooks, "rev-parse", "HEAD")


def _load_connector_dir(connector_path: Path, dst_packages: Path) -> Path:
    dst_packages.mkdir(parents=True, exist_ok=True)
    if connector_path.is_dir():
        target = dst_packages / "agentbisect"
        shutil.copytree(connector_path, target)
        return target
    with ZipFile(connector_path) as zf:
        zf.extractall(dst_packages)
    direct = dst_packages / "agentbisect"
    return direct if direct.is_dir() else dst_packages


def _resolve_mcp_command(raw_command: str) -> str:
    exe_name = raw_command if raw_command.lower().endswith(".exe") else f"{raw_command}.exe"
    candidate = Path(sys.executable).with_name(exe_name)
    if candidate.is_file():
        return str(candidate)
    posix_candidate = Path(sys.executable).with_name(raw_command)
    if posix_candidate.is_file():
        return str(posix_candidate)
    found = shutil.which(raw_command)
    if found:
        return found
    raise FileNotFoundError(f"Installed MCP entrypoint not found for {raw_command!r}")


def _validate_native_plugin(plugin_dir: Path) -> dict:
    from openjiuwen.harness.resources import find_plugin_manifest, load_plugin_package

    manifest = Path(find_plugin_manifest(plugin_dir))
    spec = load_plugin_package(manifest)
    summary = {
        "manifest": str(manifest.name),
        "id": spec.id,
        "name": spec.name,
        "rails": len(spec.rails),
        "tools": len(spec.tools),
        "skills": len(spec.skills),
    }
    assert summary["rails"] >= 2, f"Expected >=2 rails, got {summary}"
    assert summary["tools"] >= 3, f"Expected >=3 tools, got {summary}"
    assert summary["skills"] >= 3, f"Expected >=3 skills, got {summary}"
    return summary


def _validate_native_swarmskill(skill_dir: Path, host_paths: list[Path]) -> dict:
    validator: Path | None = None
    for hp in host_paths:
        cand = (
            hp / "jiuwenswarm" / "resources" / "agent" / "workspace" / "skills"
            / "workswarm-builtin" / "references" / "capabilities"
            / "swarmskill-creator" / "scripts" / "validate_swarmskill.py"
        )
        if cand.is_file():
            validator = cand
            break
    if validator is None:
        raise FileNotFoundError("Official validate_swarmskill.py not found in --host-path")
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", str(validator), str(skill_dir)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    assert proc.returncode == 0, f"validate_swarmskill failed:\n{output}"
    assert "0 warning(s), 0 error(s)" in output, f"Expected 0 warnings and 0 errors:\n{output}"
    return {"passed": True, "returncode": proc.returncode, "summary": output.splitlines()[-1]}


async def verify(args: argparse.Namespace) -> None:
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    root = out / "host"
    root.mkdir()
    os.environ.update(USERPROFILE=str(root), HOME=str(root))
    os.chdir(root)
    sys.path[:0] = [str(p) for p in args.host_path]

    from jiuwenswarm.common.mcp_package_manifest import load_mcp_package
    from jiuwenswarm.common.mcp_config import build_mcp_server_config, fetch_mcp_tools_via_temp_connection
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager, parse_skill_frontmatter
    from openjiuwen.core.runner.resources_manager.tool_manager import ToolMgr
    from agentbisect.jiuwen import Runtime
    import yaml

    pkg_dir = _load_connector_dir(args.connector, root / "packages")
    pkg = load_mcp_package(pkg_dir, expected_id="agentbisect")
    assert pkg.integration_type == "stdio-mcp"

    no_hooks = out / "no-hooks"
    sample_repo = out / "sample_repo"
    exports_dir = out / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    runs_dir = out / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    head_bug = _build_sample_git_repo(sample_repo, no_hooks)

    base_args = list(pkg.server_config.get("args") or [])
    if args.legacy_demo:
        base_args = [a for a in base_args if a != "--universal"]
        extra_args = ["--output", str(runs_dir)]
    else:
        if "--universal" not in base_args:
            base_args.append("--universal")
        extra_args = [
            "--output", str(runs_dir),
            "--allow-root", str(sample_repo),
            "--allow-root", str(exports_dir),
        ]

    entry = dict(
        name=pkg.server_name,
        enabled=True,
        transport="stdio",
        command=_resolve_mcp_command(pkg.server_config["command"]),
        args=[*base_args, *extra_args],
        timeout_s=300,
    )
    assert Path(entry["command"]).is_file()

    config = out / "config.yaml"
    config.write_text(yaml.safe_dump(dict(mcp=dict(servers=[entry])), sort_keys=False), encoding="utf-8")
    entry = yaml.safe_load(config.read_text(encoding="utf-8"))["mcp"]["servers"][0]

    manager = SkillManager(workspace_dir=str(root / "workspace"), persist_skills_state=False)
    directory = manager._skills_dir / args.skill.name
    shutil.copytree(args.skill, directory)
    text = (directory / "SKILL.md").read_text(encoding="utf-8")
    meta, _ = parse_skill_frontmatter(text)
    assert meta["name"] == args.skill.name
    listed = await manager.handle_skills_list({"refresh_marketplaces": False})
    assert any(s.get("name") == args.skill.name for s in listed["skills"])

    rt = Runtime.new(root / "vcs")
    assert await rt.read_skill(directory) == text

    plugin_report = _validate_native_plugin(args.plugin) if args.plugin else None
    swarmskill_report = (
        _validate_native_swarmskill(args.swarmskill, args.host_path) if args.swarmskill else None
    )

    cards = await fetch_mcp_tools_via_temp_connection(entry)
    tools = sorted(c["name"] for c in cards)
    print("tools", tools, flush=True)
    if args.legacy_demo:
        assert tools == ["export_regression", "inspect_receipts", "replay_ticket"]
    else:
        assert tools == EXPECTED_UNIVERSAL_TOOLS, f"Unexpected tools: {tools}"

    client = ToolMgr._create_client(build_mcp_server_config(entry))
    assert await client.connect()

    async def call(name: str, params: dict):
        response = await client.call_tool(name, params)
        if getattr(response, "success", True) is False:
            raise RuntimeError("Connector returned a tool error: " + name)
        if isinstance(response, list):
            response = response[0]
        return json.loads(response) if isinstance(response, str) else response

    try:
        if args.legacy_demo:
            receipts = await call("inspect_receipts", dict(rows=[
                dict(intent="T17/note", active=True, authorized_version=1, current_version=1, committed=None),
                dict(intent="T17/notice", active=False, authorized_version=1, current_version=2, committed=0),
            ]))
            assert [a["decision"] for a in receipts["findings"]] == ["defer", "block_stale_grant"]
            result = await call("export_regression", {})
            assert result["regression"] == "passed" and result["approval"] == "draft"
            assert hashlib.sha256(Path(result["archive"]).read_bytes()).hexdigest() == result["sha256"]
            record = dict(
                passed=True,
                mode="legacy_demo",
                package=pkg.package_id,
                version=pkg.version,
                tools=tools,
                skill=meta["name"],
                plugin=plugin_report,
                swarmskill=swarmskill_report,
                result=result,
            )
        else:
            # 1. scan_agent_repo
            scan = await call("scan_agent_repo", {"repo_path": str(sample_repo)})
            assert isinstance(scan.get("profile"), dict) and "draft_yaml" in scan

            # 2 & 3. snapshot_workspace + diff_snapshots
            snap_before = await call("snapshot_workspace", {"path": str(sample_repo), "label": "before"})
            (sample_repo / "scratch_note.txt").write_text("temp\n", encoding="utf-8")
            snap_after = await call("snapshot_workspace", {"path": str(sample_repo), "label": "after"})
            diff = await call("diff_snapshots", {
                "before_id": snap_before["snapshot_id"],
                "after_id": snap_after["snapshot_id"],
            })
            assert "scratch_note.txt" in diff.get("files", {}).get("added", [])
            (sample_repo / "scratch_note.txt").unlink()

            # 4. inspect_container_artifact
            artifact = await call("inspect_container_artifact", {
                "file_path": str(sample_repo / "bundle.zip"),
                "forbidden_patterns": ["internal_note"],
            })
            assert artifact.get("part_count", 0) >= 1 or artifact.get("pattern_hits")

            # 5. run_isolated_trial (plan_only + 2 confirmed trials)
            plan = await call("run_isolated_trial", {
                "repo_path": str(sample_repo),
                "script_rel": "main.py",
                "confirm": False,
            })
            assert plan["status"] == "plan_only"
            t1 = await call("run_isolated_trial", {
                "repo_path": str(sample_repo),
                "script_rel": "main.py",
                "confirm": True,
            })
            t2 = await call("run_isolated_trial", {
                "repo_path": str(sample_repo),
                "script_rel": "main.py",
                "file_overrides": {"state.json": '{"base": 200}\n'},
                "confirm": True,
            })
            assert t1["returncode"] == 0 and "TOTAL=115" in t1["stdout"]
            assert t2["returncode"] == 0 and "TOTAL=215" in t2["stdout"]

            # 6. compare_runs
            compared = await call("compare_runs", {
                "left_run_id": t1["run_id"],
                "right_run_id": t2["run_id"],
            })
            assert compared.get("output_changed") is True or compared.get("first_divergence") is not None

            # 7. verify_patch_candidate
            patched_main = (
                "import json, pathlib\n"
                "cfg = json.loads(pathlib.Path('state.json').read_text(encoding='utf-8'))\n"
                "print(f\"TOTAL={cfg['base']}\")\n"
            )
            assertions = [
                {"kind": "returncode", "equals": 0},
                {"kind": "stdout_contains", "text": "TOTAL=100"},
            ]
            verified = await call("verify_patch_candidate", {
                "repo_path": str(sample_repo),
                "script_rel": "main.py",
                "patch_overrides": {"main.py": patched_main},
                "assertions": assertions,
                "confirm": True,
            })
            assert verified["verdict"] == "fix_verified"
            assert verified["unpatched"]["passed"] is False
            assert verified["patched"]["passed"] is True
            assert verified["writes_original_repo"] is False

            # 8. export_repro_test (guard_fix + reproduce_bug negative check)
            exported_guard = await call("export_repro_test", {
                "name": "total_guard",
                "repo_path": str(sample_repo),
                "script_rel": "main.py",
                "assertions": assertions,
                "mode": "continuous_regression",
                "intent": "guard_fix",
                "output_dir": str(exports_dir / "guard"),
                "run_self_check": False,
            })
            assert exported_guard["zero_agentbisect_import"] is True
            exported_repro = await call("export_repro_test", {
                "name": "bug_only",
                "repo_path": str(sample_repo),
                "script_rel": "main.py",
                "assertions": [{"kind": "stdout_contains", "text": "TOTAL=115"}],
                "mode": "continuous_regression",
                "intent": "reproduce_bug",
                "output_dir": str(exports_dir / "repro"),
                "run_self_check": False,
            })

            # 9. run_ci_gate_check (buggy HEAD -> block; reproduce_bug -> block; fixed HEAD -> allow)
            gate_bug = await call("run_ci_gate_check", {
                "repo_path": str(sample_repo),
                "repro_tests": [exported_guard["test_file"]],
            })
            assert gate_bug["release"] == "block", gate_bug
            assert gate_bug["tested_commit"] == head_bug, gate_bug

            gate_repro_only = await call("run_ci_gate_check", {
                "repo_path": str(sample_repo),
                "repro_tests": [exported_repro["test_file"]],
            })
            assert gate_repro_only["release"] == "block", gate_repro_only

            (sample_repo / "main.py").write_text(patched_main, encoding="utf-8")
            _git(sample_repo, no_hooks, "add", "main.py")
            _git(sample_repo, no_hooks, "commit", "-qm", "fix total calculation")
            head_fix = _git(sample_repo, no_hooks, "rev-parse", "HEAD")

            gate_fix = await call("run_ci_gate_check", {
                "repo_path": str(sample_repo),
                "repro_tests": [exported_guard["test_file"]],
            })
            assert gate_fix["release"] == "allow", gate_fix
            assert gate_fix["tested_commit"] == head_fix, gate_fix

            record = dict(
                passed=True,
                mode="universal_9tools",
                package=pkg.package_id,
                version=pkg.version,
                entrypoint=Path(entry["command"]).name,
                tools=tools,
                tool_count=len(tools),
                skill=meta["name"],
                skill_reads=len(rt.events),
                plugin=plugin_report,
                swarmskill=swarmskill_report,
                ci_gate={
                    "bug_commit": head_bug,
                    "bug_release": gate_bug["release"],
                    "reproduce_bug_release": gate_repro_only["release"],
                    "fix_commit": head_fix,
                    "fix_release": gate_fix["release"],
                },
                verify_patch_verdict=verified["verdict"],
            )
    finally:
        await client.disconnect()

    (out / "host.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print("VERIFIED", record["mode"], len(tools), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--connector", type=lambda p: Path(p).resolve(strict=True), required=True)
    parser.add_argument("--skill", type=lambda p: Path(p).resolve(strict=True), required=True)
    parser.add_argument("--output", type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--host-path", action="append", type=lambda p: Path(p).resolve(strict=True), required=True)
    parser.add_argument("--plugin", type=lambda p: Path(p).resolve(strict=True))
    parser.add_argument("--swarmskill", type=lambda p: Path(p).resolve(strict=True))
    parser.add_argument("--legacy-demo", action="store_true")
    asyncio.run(verify(parser.parse_args()))
