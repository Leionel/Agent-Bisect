from pathlib import Path
from agentbisect.ci_gate import run_ci_gate
from agentbisect.repro_export import export_repro_test_package


def test_ci_checks_current_implementation_not_archived_copy(tmp_path: Path):
    repo = tmp_path / "project"
    repo.mkdir()
    script = repo / "main.py"
    script.write_text("print(100)")
    exported = export_repro_test_package(
        name="quote", repo_path=repo, script_rel="main.py",
        assertions=[{"kind": "returncode", "equals": 0}, {"kind": "stdout_contains", "text": "100"}],
        output_dir=tmp_path / "export",
    )
    assert exported["self_check"]["passed"]
    tests = [exported["test_file"]]
    script.write_text("print(115)")
    assert run_ci_gate(repo, repro_tests=tests)["verdict"]["release"] == "block"
    assert exported["fixture_dir"] is None and not (tmp_path / "export" / "fixture").exists()
    script.write_text("print(100)")
    assert run_ci_gate(repo, repro_tests=tests)["verdict"]["release"] == "allow"
    script.unlink()
    assert run_ci_gate(repo, repro_tests=tests)["verdict"]["release"] == "block"


def test_old_snapshot_cannot_authorize_release(tmp_path: Path):
    test = tmp_path / "test_old.py"
    test.write_text('"""Standalone reproduction test exported by AgentBisect"""\n'
                    'FIXTURE_DIR = "fixture"\ndef test_old(): assert True\n')
    result = run_ci_gate(tmp_path, repro_tests=[test])
    assert result["verdict"]["release"] == "block"
    assert "Re-export" in result["repro_results"][0]["detail"]


def test_l4_checks_project_instead_of_bundled_winner(tmp_path: Path):
    from agentbisect.patch_compete import GateCase, render_compete_pytest

    project = tmp_path / "project"
    project.mkdir()
    archive = tmp_path / "fixture"
    archive.mkdir()
    (archive / "app.py").write_text("print(100)")
    test = tmp_path / "test_winner.py"
    case = GateCase("repro", "total", [{"kind": "stdout_contains", "text": "100"}])
    test.write_text(render_compete_pytest(suite_name="winner", script_rel="app.py",
                                          cases=[case.validate()]), encoding="utf-8")
    (project / "app.py").write_text("print(115)")
    assert run_ci_gate(project, repro_tests=[test])["exit_code"] == 1
    (project / "app.py").write_text("print(100)")
    assert run_ci_gate(project, repro_tests=[test])["exit_code"] == 0


def test_git_ci_and_offline_modes(tmp_path, monkeypatch):
    import json
    import os
    import subprocess
    import sys
    import shutil

    repo = tmp_path / "billing"
    repo.mkdir()
    monkeypatch.delenv("AGENTBISECT_TARGET_REPO", raising=False)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    script = repo / "main.py"
    script.write_text("print(100)")
    git("add", "main.py")
    git("-c", "user.name=Tester", "-c", "user.email=test@example.invalid", "commit", "-qm", "initial")
    kwargs = dict(name="total", repo_path=repo, script_rel="main.py", run_self_check=False,
                  assertions=[{"kind": "stdout_contains", "text": "100"}])
    hist = export_repro_test_package(**kwargs, output_dir=tmp_path / "old", mode="historical_repro")
    import pytest
    with pytest.raises(ValueError, match="Existing fixture"):
        export_repro_test_package(**kwargs, output_dir=tmp_path / "old")
    reg = export_repro_test_package(**kwargs, output_dir=tmp_path / "new")
    assert not (tmp_path / "new" / "fixture").exists()
    script.write_text("print(115)")
    git("-c", "user.name=Tester", "-c", "user.email=test@example.invalid", "commit", "-qam", "regression")
    head = git("rev-parse", "HEAD")
    pr, sarif = tmp_path / "pr.md", tmp_path / "out.sarif"
    cli = subprocess.run([sys.executable, "-m", "agentbisect", "ci-gate", str(repo),
                          "--repro", reg["test_file"], "--pr-md", str(pr), "--sarif", str(sarif)],
                         capture_output=True, text=True, env=dict(os.environ, PYTHONUTF8="1"), encoding="utf-8")
    assert cli.returncode == 1, cli.stderr
    report = json.loads(cli.stdout)
    assert report["verdict"]["release"] == "block" and report["tested_commit"] == head
    assert head in pr.read_text(encoding="utf8")
    assert json.loads(sarif.read_text(encoding="utf8"))["runs"][0]["properties"]["tested_commit"] == head
    assert run_ci_gate(repo, repro_tests=[hist["test_file"]])["exit_code"] == 1
    elsewhere = shutil.copytree(tmp_path / "old", tmp_path / "elsewhere")
    for path, expected in ((elsewhere, True), (tmp_path / "new", False)):
        proc = subprocess.run([sys.executable, "-I", "-m", "pytest", "-q", "--rootdir", ".", "--noconftest", "test_total.py"],
                              cwd=path, capture_output=True)
        assert (proc.returncode == 0) == expected, proc.stdout
        if not expected:
            assert b"AGENTBISECT_TARGET_REPO" in proc.stdout


def test_python_trace_records_process(tmp_path):
    from agentbisect.trace import trace_script
    from agentbisect.runs import RunStore, diff_runs
    repo = tmp_path / "work"
    repo.mkdir()
    (repo / "main.py").write_text("import sys, pathlib; print(sys.argv[1]); pathlib.Path('out').write_text(sys.argv[1])")
    def trial(value):
        return trace_script(repo, "main.py", output_dir=tmp_path / "store", script_args=[value], attach_rail=False)
    a, b = trial("100"), trial("115")
    store = RunStore(Path(a["store_dir"]))
    run = store.load_run(a["run_id"])
    assert run["events"][0]["name"] == "process_exit"
    assert run["meta"]["output"]["returncode"] == 0
    assert run["meta"]["output"]["stdout"].strip() == "100"
    assert "out" not in run["meta"]["files_before"] and "out" in run["meta"]["files_after"]
    assert diff_runs(store, a["run_id"], b["run_id"])["output_changed"]


def test_checkpoint_opposite_interventions():
    import asyncio
    from agentbisect.checkpoint_fork import run_checkpoint_fork
    for checkpoint in (1, 4):
        for block in (False, True):
            result = asyncio.run(run_checkpoint_fork(checkpoint=checkpoint, items=[12, 23], block_all=block))
            original, full, branch = (result["runs"][key] for key in ("original", "full", "fork"))
            assert original["content"] == '{"total": 50}'
            assert branch["content"] == ('{"rejected": true}' if block else '{"total": 35}')
            assert branch["content"] == full["content"]
            assert branch["prefix_hits"] == result["saved_planner_calls"] == checkpoint
            assert len(branch["executed"]) == 7 - checkpoint
            assert result["billed_calls"] == 0 and result["diff"]
