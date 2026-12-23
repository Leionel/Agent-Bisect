"""O(log N) Git Commit Bisect in isolated hook-free temporary checkouts.

Pure Python standard library: never imports openJiuwen, never mutates the user's
working tree or Git HEAD, and disables all Git hooks and network protocols.
"""
from __future__ import annotations

import math
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from io import BytesIO
from pathlib import Path
from typing import Any, Callable

_SAFE_ENV_KEYS = ("SystemRoot", "WINDIR", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE")
_SECRET_ENV_SUBSTRS = ("API_KEY", "SECRET", "TOKEN", "PASSWORD", "CREDENTIAL")


def git(repo: Path | str, *args: str, data: bytes | None = None, timeout: float = 30.0) -> bytes:
    """Run a local read-only Git command with hooks and network protocols disabled."""
    env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
    )
    run_kwargs: dict[str, Any] = {
        "env": env,
        "capture_output": True,
        "timeout": timeout,
        "check": False,
    }
    if data is None:
        run_kwargs["stdin"] = subprocess.DEVNULL
    else:
        run_kwargs["input"] = data
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            f"core.hooksPath={os.devnull}",
            "-c",
            "protocol.allow=never",
            "-c",
            "protocol.file.allow=always",
            *args,
        ],
        **run_kwargs,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {' '.join(args)} failed (rc={proc.returncode}): {err}")
    return proc.stdout


def _classify_changed_files(files: list[str]) -> list[str]:
    categories: list[str] = []
    for rel in files:
        lower = rel.lower()
        name = Path(lower).name
        if "skill" in name or "prompt" in lower or lower.endswith((".md", ".txt")):
            cat = "prompt_or_skill"
        elif lower.endswith((".yaml", ".yml", ".toml", ".ini", ".cfg")) or "config" in name:
            cat = "config"
        elif lower.endswith((".json", ".csv", ".db", ".sqlite", ".sqlite3")):
            cat = "state_seed"
        elif lower.endswith((".py", ".js", ".ts", ".mjs", ".cjs")):
            cat = "tool_code"
        else:
            cat = "other"
        if cat not in categories:
            categories.append(cat)
    return categories


def _export_commit_tree(repo: Path, sha: str, dst: Path) -> None:
    """Materialize a commit's tree into dst via `git archive` (no hooks, no .git)."""
    raw_tar = git(repo, "archive", "--format=tar", sha)
    dst.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=BytesIO(raw_tar), mode="r:") as tf:
        for member in tf.getmembers():
            rel = Path(member.name)
            if rel.is_absolute() or ".." in rel.parts or member.issym() or member.islnk():
                continue
            target = (dst / rel).resolve()
            if not target.is_relative_to(dst.resolve()):
                continue
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is not None:
                    target.write_bytes(extracted.read())


def _normalize_predicate_result(res: bool | dict[str, Any]) -> tuple[bool, str]:
    if isinstance(res, dict):
        return bool(res.get("passed")), str(res.get("detail") or "")
    return bool(res), ""


def make_pytest_predicate(
    test_file: Path | str,
    *,
    timeout: float = 60.0,
) -> Callable[[Path], dict[str, Any]]:
    """Build a commit-bisect predicate that runs an external pytest file against each checkout."""
    src_test = Path(test_file).resolve()
    if not src_test.is_file():
        raise FileNotFoundError(f"Test file not found: {test_file}")

    def _predicate(work_dir: Path) -> dict[str, Any]:
        # Keep runtime env needed by uv/venv launchers on Windows while stripping PYTHONPATH & secrets
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() != "PYTHONPATH" and not any(tok in k.upper() for tok in _SECRET_ENV_SUBSTRS)
        }
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["AGENTBISECT_TARGET_REPO"] = str(work_dir)
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "--rootdir",
                str(src_test.parent),
                "--noconftest",
                "-p",
                "no:cacheprovider",
                str(src_test),
            ],
            cwd=str(work_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-500:]
        return {"passed": proc.returncode == 0, "detail": out}

    return _predicate


def make_script_predicate(
    script_rel: str,
    *,
    script_args: list[str] | None = None,
    check_fn: Callable[[Path, subprocess.CompletedProcess[str]], bool] | None = None,
    timeout: float = 30.0,
) -> Callable[[Path], dict[str, Any]]:
    """Build a commit-bisect predicate that runs a Python script inside each isolated checkout."""
    raw_rel = str(script_rel or "").strip()
    rel_path = Path(raw_rel)
    if not raw_rel or rel_path.is_absolute() or ".." in rel_path.parts:
        raise ValueError(f"Invalid script_rel for git bisect: {script_rel!r}")
    if any(part.lower().startswith(".env") for part in rel_path.parts):
        raise ValueError(f"Refusing secret script_rel for git bisect: {script_rel!r}")
    args = [str(a) for a in (script_args or [])]

    def _predicate(work_dir: Path) -> dict[str, Any]:
        root = work_dir.resolve()
        cur = root
        for part in rel_path.parts:
            cur = cur / part
            if cur.is_symlink() or (hasattr(cur, "is_junction") and cur.is_junction()):
                raise ValueError(f"Refusing symlink script in bisect checkout: {script_rel!r}")
        script_path = cur.resolve()
        if not script_path.is_relative_to(root):
            raise ValueError(f"Bisect script escapes checkout root: {script_rel!r}")
        if not script_path.is_file():
            return {"passed": False, "detail": f"missing script {script_rel}"}
        env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
        env["TEMP"] = str(work_dir)
        env["TMP"] = str(work_dir)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [sys.executable, "-B", str(script_path), *args],
            cwd=str(work_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        passed = bool(check_fn(work_dir, proc)) if check_fn is not None else (proc.returncode == 0)
        return {"passed": passed, "detail": ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-300:]}

    return _predicate


def bisect_commits(
    repo_path: Path | str,
    good_ref: str,
    bad_ref: str,
    predicate: Callable[[Path], bool | dict[str, Any]],
) -> dict[str, Any]:
    """Locate the exact first bad commit in good_ref..bad_ref in O(log N) isolated runs."""
    repo = Path(repo_path).resolve()
    if not repo.is_dir():
        raise ValueError(f"Repository directory does not exist: {repo_path}")
    for label, ref in (("good_ref", good_ref), ("bad_ref", bad_ref)):
        s = str(ref or "").strip()
        if not s or s.startswith("-") or any(ch.isspace() for ch in s):
            raise ValueError(f"Invalid Git ref for {label}: {ref!r}")

    good_sha = git(repo, "rev-parse", "--verify", f"{good_ref}^{{commit}}").decode("utf-8").strip()
    bad_sha = git(repo, "rev-parse", "--verify", f"{bad_ref}^{{commit}}").decode("utf-8").strip()
    if good_sha == bad_sha:
        return {
            "status": "invalid_range",
            "reason": "good_ref_equals_bad_ref",
            "first_bad_commit": None,
            "parent_good_commit": None,
            "probes": [],
        }

    raw_list = git(repo, "rev-list", "--reverse", "--ancestry-path", f"{good_sha}..{bad_sha}").decode("utf-8").splitlines()
    if not raw_list:
        raw_list = git(repo, "rev-list", "--reverse", f"{good_sha}..{bad_sha}").decode("utf-8").splitlines()
    if not raw_list:
        return {
            "status": "invalid_range",
            "reason": "no_commits_in_range",
            "first_bad_commit": None,
            "parent_good_commit": None,
            "probes": [],
        }

    commits = [good_sha, *[c.strip() for c in raw_list if c.strip()]]
    probes: list[dict[str, Any]] = []

    def _probe(idx: int, phase: str) -> bool:
        sha = commits[idx]
        t0 = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="ab_bisect_git_") as td:
            ws = Path(td) / "tree"
            _export_commit_tree(repo, sha, ws)
            raw_res = predicate(ws)
            passed, detail = _normalize_predicate_result(raw_res)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        probes.append({
            "phase": phase,
            "index": idx,
            "commit": sha,
            "passed": passed,
            "detail": detail[:300],
            "elapsed_ms": elapsed_ms,
        })
        return passed

    # Verify boundaries first
    if not _probe(0, "boundary_good"):
        return {
            "status": "invalid_range",
            "reason": "good_ref_already_fails",
            "first_bad_commit": None,
            "parent_good_commit": None,
            "total_commits_in_range": len(commits),
            "probes": probes,
        }
    if _probe(len(commits) - 1, "boundary_bad"):
        return {
            "status": "invalid_range",
            "reason": "bad_ref_already_passes",
            "first_bad_commit": None,
            "parent_good_commit": None,
            "total_commits_in_range": len(commits),
            "probes": probes,
        }

    lo = 0
    hi = len(commits) - 1
    binary_probes = 0
    while hi - lo > 1:
        mid = (lo + hi) // 2
        binary_probes += 1
        if _probe(mid, "bisect"):
            lo = mid
        else:
            hi = mid

    parent_good = commits[lo]
    first_bad = commits[hi]
    subject = git(repo, "show", "-s", "--format=%s", first_bad).decode("utf-8", errors="replace").strip()
    changed_files = [
        ln.strip()
        for ln in git(repo, "diff", "--name-only", parent_good, first_bad).decode("utf-8", errors="replace").splitlines()
        if ln.strip()
    ]
    diff_text = git(repo, "diff", "--no-ext-diff", parent_good, first_bad).decode("utf-8", errors="replace")

    return {
        "status": "found",
        "reason": "",
        "first_bad_commit": first_bad,
        "parent_good_commit": parent_good,
        "commit_subject": subject,
        "changed_files": changed_files,
        "change_categories": _classify_changed_files(changed_files),
        "diff": diff_text,
        "total_commits_in_range": len(commits),
        "binary_search_probes": binary_probes,
        "theoretical_max_probes": math.ceil(math.log2(max(2, len(commits) - 1))),
        "probes": probes,
    }