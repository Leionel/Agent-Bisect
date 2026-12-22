"""Safety regressions for CI gate false-allows and same-name test collisions."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from agentbisect.ci_gate import run_ci_gate
from agentbisect.repro_export import export_repro_test_package


def _init_sample_git_repo(root: Path) -> tuple[Path, callable]:
    repo = root / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        cmd = [
            "git", "-C", str(repo),
            "-c", "user.name=Sample",
            "-c", "user.email=tmp@example.invalid",
            "-c", "commit.gpgSign=false",
            "-c", "core.hooksPath=" + str(root / "no-hooks"),
            *args,
        ]
        return subprocess.check_output(cmd, stdin=subprocess.DEVNULL, text=True).strip()

    git("init", "-q")

    def commit_value(n: int) -> str:
        (repo / "main.py").write_text(f"print({n})\n", encoding="utf-8")
        git("add", "main.py")
        git("commit", "-qm", str(n))
        return git("rev-parse", "HEAD")

    return repo, commit_value


def test_ci_gate_blocks_reproduce_bug_override_and_same_name_collision(tmp_path: Path) -> None:
    repo, commit_value = _init_sample_git_repo(tmp_path)
    head_bug = commit_value(115)

    def _export(label: str, expected: int, *, intent: str = "guard_fix", files: dict | None = None, name: str | None = None) -> str:
        return export_repro_test_package(
            name=name or label,
            repo_path=repo,
            script_rel="main.py",
            file_overrides=files or {},
            output_dir=tmp_path / label,
            assertions=[
                {"kind": "returncode", "equals": 0},
                {"kind": "stdout_contains", "text": str(expected)},
            ],
            intent=intent,
            mode="continuous_regression",
            run_self_check=False,
        )["test_file"]

    # 1. Normal guard_fix blocks buggy 115 commit
    good = _export("good", 100)
    r_guard = run_ci_gate(repo, repro_tests=[good])
    assert r_guard["verdict"]["release"] == "block"
    assert r_guard["tested_commit"] == head_bug

    # 2. reproduce_bug asserting buggy 115 must NEVER authorize release
    bug_probe = _export("bug", 115, intent="reproduce_bug")
    r_bug = run_ci_gate(repo, repro_tests=[bug_probe])
    assert r_bug["verdict"]["release"] == "block"
    assert r_bug["repro_results"][0]["passed"] is False
    assert "reproduce_bug" in r_bug["repro_results"][0]["detail"]

    # 3. continuous_regression must reject overriding existing implementation file main.py
    with pytest.raises(ValueError, match="cannot override existing project implementation file"):
        _export("masked", 100, files={"main.py": "print(100)\n"})

    # 4. Same test filename in two directories: fail-first and pass-first must BOTH block
    dup_bug_pass = _export("dup", 115, name="good")
    r_ab = run_ci_gate(repo, repro_tests=[good, dup_bug_pass])
    r_ba = run_ci_gate(repo, repro_tests=[dup_bug_pass, good])
    assert r_ab["verdict"]["release"] == "block"
    assert r_ba["verdict"]["release"] == "block"
    assert [x["passed"] for x in r_ab["repro_results"]] == [False, True]
    assert [x["passed"] for x in r_ba["repro_results"]] == [True, False]
    assert r_ab["repro_results"][0]["test_id"] != r_ab["repro_results"][1]["test_id"]

    # 5. Fixing main.py to print 100 allows release and reports updated HEAD
    head_fix = commit_value(100)
    r_fix = run_ci_gate(repo, repro_tests=[good])
    assert r_fix["verdict"]["release"] == "allow"
    assert r_fix["tested_commit"] == head_fix


def test_continuous_regression_still_allows_new_probe_and_data_override(tmp_path: Path) -> None:
    repo = tmp_path / "app_repo"
    repo.mkdir()
    (repo / "config.json").write_text('{"mode": "stale"}\n', encoding="utf-8")
    (repo / "logic.py").write_text(
        'import json, pathlib\n'
        'def run():\n'
        '    return json.loads(pathlib.Path("config.json").read_text(encoding="utf-8"))["mode"]\n',
        encoding="utf-8",
    )
    exported = export_repro_test_package(
        name="probe_with_data",
        repo_path=repo,
        script_rel="_ab_probe.py",
        file_overrides={
            "_ab_probe.py": "from logic import run\nprint('MODE=' + run())\n",
            "config.json": '{"mode": "fresh"}\n',
        },
        assertions=[{"kind": "stdout_contains", "text": "MODE=fresh"}],
        output_dir=tmp_path / "out",
        mode="continuous_regression",
        intent="guard_fix",
        run_self_check=True,
    )
    assert exported["self_check"]["passed"] is True
    gate = run_ci_gate(repo, repro_tests=[exported["test_file"]])
    assert gate["verdict"]["release"] == "allow"
