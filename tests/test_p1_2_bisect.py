"""Unit tests for P1-2: Dual-layer Bisect (Git Commit Bisect + Trajectory Step Bisect)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from agentbisect.bisect_git import bisect_commits, git, make_pytest_predicate, make_script_predicate
from agentbisect.step_bisect import bisect_stateful_pipeline, bisect_steps


def _init_git_repo_with_8_commits(root: Path) -> tuple[Path, list[str]]:
    repo = root / "hist_repo"
    repo.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }

    def _run_git(*args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    _run_git("init", "-q")
    _run_git("checkout", "-q", "-b", "main")

    shas: list[str] = []
    for i in range(1, 9):
        # Commit 1..4 are good (append_only=True); Commit 5 introduces the silent overwrite bug!
        append_default = "True" if i < 5 else "False"
        (repo / "notes.json").write_text('["existing-1"]\n', encoding="utf-8")
        (repo / "main.py").write_text(
            f'# revision {i}\n'
            'import json, sys\n'
            'from pathlib import Path\n\n'
            f'def save_note(text: str, append_only: bool = {append_default}) -> None:\n'
            '    p = Path("notes.json")\n'
            '    existing = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else []\n'
            '    data = existing + [text] if append_only else [text]\n'
            '    p.write_text(json.dumps(data), encoding="utf-8")\n\n'
            'if __name__ == "__main__":\n'
            '    save_note(sys.argv[1] if len(sys.argv) > 1 else "new-note")\n',
            encoding="utf-8",
        )
        _run_git("add", "-A")
        _run_git("commit", "-q", "-m", f"rev {i}: {'flip default' if i == 5 else 'routine update'}")
        shas.append(_run_git("rev-parse", "HEAD"))
    return repo, shas


def test_p1_2_commit_bisect_8_commits_in_at_most_3_probes(tmp_path: Path):
    repo, shas = _init_git_repo_with_8_commits(tmp_path)
    head_before = git(repo, "rev-parse", "HEAD").decode("utf-8").strip()

    def _check_preserves_existing(ws: Path, proc: subprocess.CompletedProcess[str]) -> bool:
        if proc.returncode != 0:
            return False
        data = json.loads((ws / "notes.json").read_text(encoding="utf-8"))
        return "existing-1" in data and "probe-note" in data

    pred = make_script_predicate("main.py", script_args=["probe-note"], check_fn=_check_preserves_existing)
    res = bisect_commits(repo, shas[0], shas[-1], pred)

    assert res["status"] == "found"
    assert res["first_bad_commit"] == shas[4]  # 5th commit (0-indexed 4)
    assert res["parent_good_commit"] == shas[3]  # 4th commit
    assert res["binary_search_probes"] <= 3
    assert "tool_code" in res["change_categories"]
    assert "main.py" in res["changed_files"]
    assert "append_only: bool = False" in res["diff"]
    # Original repo HEAD must remain untouched
    assert git(repo, "rev-parse", "HEAD").decode("utf-8").strip() == head_before


def test_p1_2_commit_bisect_with_external_pytest_predicate(tmp_path: Path):
    repo, shas = _init_git_repo_with_8_commits(tmp_path)
    ext_test = tmp_path / "test_external_repro.py"
    ext_test.write_text(
        'import json, os, subprocess, sys\n'
        'from pathlib import Path\n\n'
        'def test_preserves_existing():\n'
        '    ws = Path(os.environ["AGENTBISECT_TARGET_REPO"])\n'
        '    proc = subprocess.run([sys.executable, str(ws / "main.py"), "ci-note"], cwd=str(ws), check=False)\n'
        '    assert proc.returncode == 0\n'
        '    data = json.loads((ws / "notes.json").read_text(encoding="utf-8"))\n'
        '    assert "existing-1" in data and "ci-note" in data\n',
        encoding="utf-8",
    )
    res = bisect_commits(repo, shas[0], shas[-1], make_pytest_predicate(ext_test))
    assert res["status"] == "found"
    assert res["first_bad_commit"] == shas[4]
    assert res["binary_search_probes"] <= 3


def test_p1_2_step_bisect_6_step_pipeline_pinpoints_step_3(tmp_path: Path):
    """6-step task where step 3 writes stale cache and step 6 emits wrong summary."""
    def _noop(st: dict) -> dict:
        st["log"].append("ok")
        return st

    def _step3_buggy(st: dict) -> dict:
        st["cache_stale"] = True
        st["log"].append("step3_poison")
        return st

    def _step3_fixed(st: dict) -> dict:
        st["cache_stale"] = False
        st["log"].append("step3_clean")
        return st

    def _step6_summarize(st: dict) -> dict:
        st["summary"] = "STALE_WRONG" if st.get("cache_stale") else "FRESH_CORRECT"
        return st

    steps = [
        ("load_input", _noop, _noop),
        ("parse_schema", _noop, _noop),
        ("refresh_cache", _step3_buggy, _step3_fixed),
        ("compute_metrics", _noop, _noop),
        ("format_table", _noop, _noop),
        ("emit_summary", _step6_summarize, _step6_summarize),
    ]

    res = bisect_stateful_pipeline(
        steps,
        initial_state={"cache_stale": False, "log": []},
        evaluator=lambda st: st.get("summary") == "FRESH_CORRECT",
        verify_stability=True,
    )
    assert res["status"] == "found"
    assert res["culprit_step"] == 3
    assert res["culprit_label"] == "refresh_cache"
    assert res["clean_prefix_steps"] == 2
    assert res["binary_search_forks"] <= 3
    assert res["checkpoints_recorded"] == 7


def test_p1_2_step_bisect_reports_missing_fact_on_flaky_trajectory():
    """Non-deterministic / flaky task must return missing_fact instead of guessing."""
    start_calls = {"n": 0}

    def _flaky_runner(diverge_after: int, apply_fix: bool) -> bool:
        if diverge_after == 0 and apply_fix:
            start_calls["n"] += 1
            return start_calls["n"] % 2 == 1
        return False

    res = bisect_steps(6, _flaky_runner, verify_stability=True)
    assert res["status"] == "missing_fact"
    assert res["culprit_step"] is None
    assert "non_deterministic" in res["reason"]
