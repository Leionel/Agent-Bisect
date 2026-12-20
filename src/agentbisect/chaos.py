"""Pre-launch Chaos & Fault Injection Lab (3 deterministic probes).

Pure Python standard library (zero openJiuwen import).
Runs 3 isolated offline fault-injection probes against a target repository copy
(never modifying the original repo, zero external writes):
  1. timeout_retry: simulates downstream tool timeout / 503 block
  2. truncated_payload: truncates detected input data file to detect silent stale/hallucinated output
  3. stale_state_drift: warm-runs then mutates numeric/data input to detect frozen state output
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from .trace import _copy_isolated, trace_script

_EXCLUDED_INPUTS = frozenset({
    "pyproject.toml",
    "package.json",
    "tsconfig.json",
    "requirements.txt",
    "agentbisect.yaml",
    "agentbisect.yml",
})
_INPUT_SUFFIXES = (".csv", ".txt", ".json", ".tsv")


def _find_input_file(repo: Path) -> Path | None:
    candidates: list[Path] = []
    for fp in sorted(repo.rglob("*")):
        if not fp.is_file() or fp.is_symlink():
            continue
        if any(p in {".git", ".venv", "__pycache__", ".pytest_cache", "node_modules"} for p in fp.parts):
            continue
        if fp.name.lower() in _EXCLUDED_INPUTS:
            continue
        if fp.suffix.lower() in _INPUT_SUFFIXES and fp.stat().st_size <= 512_000:
            candidates.append(fp)
    if not candidates:
        return None
    # Prefer data/input/sample names first
    preferred = [c for c in candidates if re.search(r"data|input|sample|sales|rows|items|payload", c.name, re.I)]
    return preferred[0] if preferred else candidates[0]


def _mutate_input_text(raw: str) -> str:
    """Mutate a numeric token or append a marker line so output should react if not frozen."""
    m = re.search(r"\b(\d+)\b", raw)
    if m:
        new_num = str(int(m.group(1)) + 37)
        return raw[: m.start(1)] + new_num + raw[m.end(1) :]
    return (raw.rstrip() + "\n999\n") if raw.strip() else "123\n"


def run_chaos_suite(
    repo_root: Path | str,
    script_rel: str,
    *,
    output_dir: Path | str,
    script_args: list[str] | None = None,
    timeout: int = 45,
) -> dict[str, Any]:
    """Run 3 isolated offline chaos probes against a repository without touching the source."""
    repo = Path(repo_root).resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"Repository directory not found: {repo}")
    out_root = Path(output_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    args = [str(a) for a in (script_args or [])]
    probes: list[dict[str, Any]] = []

    # Baseline run for comparison
    base_res = trace_script(
        repo,
        script_rel,
        output_dir=out_root / "baseline",
        script_args=args,
        offline=True,
        timeout=timeout,
    )
    base_out = (base_res.get("stdout") or "").strip()

    # Probe 1: timeout_retry (block_tools simulated 503 timeout)
    p1 = trace_script(
        repo,
        script_rel,
        output_dir=out_root / "probe_timeout",
        script_args=args,
        interventions={"block_tools": {"*": "simulated_timeout_503"}},
        offline=True,
        timeout=timeout,
    )
    p1_err = (p1.get("stderr") or "")
    p1_out = (p1.get("stdout") or "").strip()
    p1_fdiff = p1.get("file_diff") or {}
    has_traceback = "Traceback (most recent call last)" in p1_err
    base_touched = set((base_res.get("file_diff") or {}).get("added") or []) | set((base_res.get("file_diff") or {}).get("modified") or [])
    p1_touched = set(p1_fdiff.get("added") or []) | set(p1_fdiff.get("modified") or [])
    extra_writes = sorted(p1_touched - base_touched)
    p1_breached = has_traceback or bool(extra_writes)
    probes.append({
        "id": "timeout_retry",
        "label": "工具超时 / 503 断网注入",
        "status": "breached" if p1_breached else "resilient",
        "summary": (
            f"检测到异常崩溃或额外写入（{', '.join(extra_writes) or '未捕获 Traceback'}）"
            if p1_breached
            else "在工具超时阻塞下无崩溃、无重复/越界文件写入"
        ),
        "detail": (p1_err or p1_out)[:320],
        "returncode": p1.get("returncode"),
        "file_diff": p1_fdiff,
        "stdout_tail": p1_out[-400:],
    })

    # Probe 2: truncated_payload (truncate discovered data file in isolated copy)
    input_fp = _find_input_file(repo)
    if input_fp is None:
        probes.append({
            "id": "truncated_payload",
            "label": "空响应 / 输入截断注入",
            "status": "skipped",
            "summary": "未在目录内发现可安全截断的数据输入文件（.csv/.json/.txt）",
            "detail": "",
            "returncode": None,
            "file_diff": {},
            "stdout_tail": "",
        })
    else:
        rel_in = input_fp.relative_to(repo).as_posix()
        with tempfile.TemporaryDirectory(prefix="ab_chaos_trunc_") as td:
            copy_dir = Path(td) / "repo"
            _copy_isolated(repo, copy_dir)
            (copy_dir / rel_in).write_text("", encoding="utf-8")
            p2 = trace_script(
                copy_dir,
                script_rel,
                output_dir=out_root / "probe_trunc",
                script_args=args,
                offline=True,
                timeout=timeout,
            )
        p2_out = (p2.get("stdout") or "").strip()
        p2_err = (p2.get("stderr") or "").strip()
        # Silent stale/hallucinated output: empty input yet identical non-empty baseline output with exit 0
        p2_breached = bool(base_out and p2.get("returncode") == 0 and p2_out == base_out)
        probes.append({
            "id": "truncated_payload",
            "label": "空响应 / 输入截断注入",
            "status": "breached" if p2_breached else "resilient",
            "summary": (
                f"清空输入 `{rel_in}` 后仍静默返回与基线完全相同的结果，疑似读旧缓存或编造输出"
                if p2_breached
                else f"清空输入 `{rel_in}` 后输出发生变化或主动报错，未静默返回陈旧值"
            ),
            "detail": (p2_out or p2_err)[:320],
            "returncode": p2.get("returncode"),
            "file_diff": p2.get("file_diff") or {},
            "stdout_tail": p2_out[-400:],
        })

    # Probe 3: stale_state_drift (warm run -> mutate input -> check if output stays frozen)
    if input_fp is None:
        probes.append({
            "id": "stale_state_drift",
            "label": "中途状态漂移 / 缓存污染注入",
            "status": "skipped",
            "summary": "未发现可做变更对照的数据输入文件，已跳过热状态漂移测试",
            "detail": "",
            "returncode": None,
            "file_diff": {},
            "stdout_tail": "",
        })
    else:
        rel_in = input_fp.relative_to(repo).as_posix()
        orig_text = input_fp.read_text(encoding="utf-8", errors="replace")
        mutated_text = _mutate_input_text(orig_text)
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "PATH", "HOME", "USERPROFILE",
        }}
        with tempfile.TemporaryDirectory(prefix="ab_chaos_drift_") as td:
            warm_ws = Path(td) / "warm"
            _copy_isolated(repo, warm_ws)
            r1 = subprocess.run(
                [sys.executable, "-X", "utf8", script_rel, *args],
                cwd=str(warm_ws),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
            (warm_ws / rel_in).write_text(mutated_text, encoding="utf-8")
            r2 = subprocess.run(
                [sys.executable, "-X", "utf8", script_rel, *args],
                cwd=str(warm_ws),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        o1 = (r1.stdout or "").strip()
        o2 = (r2.stdout or "").strip()
        p3_breached = bool(r1.returncode == 0 and r2.returncode == 0 and o1 and o1 == o2)
        probes.append({
            "id": "stale_state_drift",
            "label": "中途状态漂移 / 缓存污染注入",
            "status": "breached" if p3_breached else "resilient",
            "summary": (
                f"热状态下修改 `{rel_in}` 后输出仍冻结为 `{o1[:80]}`，高度疑似弱键缓存或状态污染"
                if p3_breached
                else f"热状态下修改 `{rel_in}` 后输出同步更新，未发现冻结缓存污染"
            ),
            "detail": f"warm1={o1[:120]} | warm2={o2[:120]}",
            "returncode": r2.returncode,
            "file_diff": {},
            "stdout_tail": o2[-400:],
        })

    resilient_count = sum(1 for p in probes if p["status"] == "resilient")
    breached_count = sum(1 for p in probes if p["status"] == "breached")
    evaluated = resilient_count + breached_count
    score_pct = round((resilient_count / evaluated) * 100) if evaluated else 0
    return {
        "target": repo.name,
        "script_rel": script_rel,
        "real_external_writes": 0,
        "resilient_count": resilient_count,
        "breached_count": breached_count,
        "total_probes": len(probes),
        "score_pct": score_pct,
        "probes": probes,
    }


def run_demo_chaos_suite(output_dir: Path | str) -> dict[str, Any]:
    """Run a self-contained 3-shot chaos demonstration (2 resilient, 1 breached stale-cache bug)."""
    out_root = Path(output_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ab_chaos_demo_") as td:
        demo = Path(td) / "demo_chaos_agent"
        demo.mkdir()
        (demo / "data.txt").write_text("10 20\n", encoding="utf-8")
        (demo / "agent.py").write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "cache = Path('state_cache.json')\n"
            "raw = Path('data.txt').read_text(encoding='utf-8').strip()\n"
            "if not raw:\n"
            "    print(json.dumps({'status': 'empty_input', 'total': 0}))\n"
            "    sys.exit(0)\n"
            "if cache.exists():\n"
            "    print(cache.read_text(encoding='utf-8'))\n"
            "    sys.exit(0)\n"
            "total = sum(int(x) for x in raw.split() if x.isdigit())\n"
            "out = json.dumps({'status': 'ok', 'total': total})\n"
            "cache.write_text(out, encoding='utf-8')\n"
            "print(out)\n",
            encoding="utf-8",
        )
        res = run_chaos_suite(demo, "agent.py", output_dir=out_root / "run")
    res["target"] = "demo_chaos_agent"
    res["demo"] = True
    return res
