"""External autonomous-discovery benchmark harness (Arm A / Arm B / Arm C).

Compares three approaches under the same model & budget against a frozen,
zero-AgentBisect-import external repository (never mutating the target repo):
  - Arm A: static scan + CI gate (0 LLM calls)
  - Arm B: passive LLM reading L1 summary + code excerpts (no experiment tools)
  - Arm C: AgentBisect L1 -> openJiuwen ReActAgent active counterfactual investigation
"""
from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentbisect.ci_gate import run_ci_gate
from agentbisect.intake import scan_repo
from agentbisect.investigator import InvestigationStore, run_investigation
from agentbisect.sanitize import sanitize_payload, scan_for_secrets

_SKIP_DIRS = frozenset({".git", ".venv", "__pycache__", "node_modules", ".pytest_cache", "dist", "build"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _git_out(repo: Path, *args: str) -> str:
    try:
        cp = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
        return cp.stdout.strip() if cp.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _check_zero_agentbisect_imports(repo: Path) -> tuple[bool, int, list[str]]:
    py_count = 0
    hits: list[str] = []
    for fp in sorted(repo.rglob("*.py")):
        if any(p in _SKIP_DIRS for p in fp.parts) or fp.is_symlink():
            continue
        py_count += 1
        try:
            text = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "import agentbisect" in text or "from agentbisect" in text:
            hits.append(fp.relative_to(repo).as_posix())
    return len(hits) == 0, py_count, hits


def _collect_code_excerpts(repo: Path, profile: dict[str, Any], *, max_chars: int = 6000) -> str:
    chunks: list[str] = []
    used = 0
    seen: set[str] = set()
    ordered: list[str] = []
    for sp in profile.get("drift_suspects") or []:
        f = str(sp.get("file") or "")
        if f and f not in seen:
            seen.add(f)
            ordered.append(f)
    for f in profile.get("python_files") or []:
        if f not in seen:
            seen.add(f)
            ordered.append(f)
    for rel in ordered[:8]:
        fp = (repo / rel).resolve()
        if not fp.is_file() or not fp.is_relative_to(repo):
            continue
        try:
            snippet = fp.read_text(encoding="utf-8", errors="replace")[:1500]
        except OSError:
            continue
        block = f"### {rel}\n```python\n{snippet}\n```\n"
        if used + len(block) > max_chars:
            break
        chunks.append(block)
        used += len(block)
    return "\n".join(chunks)


def _write_sanitized_json(path: Path, payload: dict[str, Any], workspace_root: Path) -> dict[str, Any]:
    clean, receipt = sanitize_payload(payload, workspace_root=workspace_root)
    residual = scan_for_secrets(json.dumps(clean, ensure_ascii=False))
    if residual:
        raise RuntimeError(f"Refusing to write unsanitized artifact {path.name}: residual={residual}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    return receipt


async def _run_arm_b_live(
    repo: Path,
    profile: dict[str, Any],
    *,
    env_file: Path,
    provider: str | None,
    live_model: Any | None = None,
) -> dict[str, Any]:
    from openjiuwen.core.foundation.llm import UserMessage
    from agentbisect.agent import configured_model

    t0 = time.perf_counter()
    if live_model is None:
        model, info = configured_model(env_file, provider)
    else:
        model = live_model
        info = {"provider": provider, "model": model.model_name}
    excerpts = _collect_code_excerpts(repo, profile)
    brief = {
        "classification": profile.get("classification"),
        "frameworks": profile.get("frameworks") or [],
        "tools_count": len(profile.get("tools") or []),
        "drift_suspects": (profile.get("drift_suspects") or [])[:8],
        "rules_count": len(profile.get("rules") or []),
    }
    prompt = (
        "你只能阅读下面的静态摘要与代码片段（禁止执行工具或实验）。"
        "请列出你怀疑可能存在的真实缺陷或风险，并明确说明哪些缺少运行时证据无法确认。\n\n"
        f"静态摘要：{json.dumps(brief, ensure_ascii=False)}\n\n代码片段：\n{excerpts}"
    )
    resp = await model.invoke([UserMessage(content=prompt)])
    elapsed = round(time.perf_counter() - t0, 3)
    text = str(getattr(resp, "content", resp) or "")
    reasoning = str(getattr(resp, "reasoning_content", "") or "")
    return {
        "mode": "live",
        "skipped": False,
        "provider": info.get("provider"),
        "model": info.get("model"),
        "llm_calls": 1,
        "elapsed_s": elapsed,
        "response_excerpt": text[:4000],
        "reasoning_excerpt": reasoning[:1500] if (not text.strip() and reasoning) else "",
    }


def run_benchmark(
    repo_path: Path | str,
    output_dir: Path | str,
    *,
    slug: str | None = None,
    script_rel: str | None = None,
    mode: str = "offline",
    confirm_live: bool = False,
    max_llm_calls: int = 6,
    max_steps: int = 10,
    provider: str | None = None,
    env_file: Path | None = None,
    live_model: Any | None = None,
    passive_unavailable: bool = False,
) -> dict[str, Any]:
    repo = Path(repo_path).resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"External repo directory not found: {repo}")
    if mode == "live" and not confirm_live:
        raise ValueError("mode='live' requires explicit --confirm-live confirmation flag")

    out = Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    bench_slug = slug or repo.name
    env_path = Path(env_file or Path(".env"))

    zero_imports, py_files_count, import_hits = _check_zero_agentbisect_imports(repo)
    frozen_sha = _git_out(repo, "rev-parse", "HEAD") or "non-git"
    remote_url = _git_out(repo, "remote", "get-url", "origin") or "local"

    manifest = {
        "generated_at": _utc_now(),
        "slug": bench_slug,
        "repo_name": repo.name,
        "remote_url": remote_url,
        "frozen_commit_sha": frozen_sha,
        "python_files_scanned": py_files_count,
        "zero_agentbisect_imports": zero_imports,
        "agentbisect_import_hits": import_hits,
        "mode": mode,
        "budget": {
            "max_llm_calls": int(max_llm_calls),
            "max_steps": int(max_steps),
            "max_trials": int(max_steps),
        },
    }
    _write_sanitized_json(out / "manifest.json", manifest, repo)

    # Arm A: static scan + fail-closed CI gate
    t0 = time.perf_counter()
    profile = scan_repo(repo)
    gate = run_ci_gate(repo)
    arm_a_elapsed = round(time.perf_counter() - t0, 3)
    arm_a = {
        "arm": "A_static",
        "llm_calls": 0,
        "elapsed_s": arm_a_elapsed,
        "classification": profile.get("classification"),
        "frameworks": profile.get("frameworks") or [],
        "tools_count": len(profile.get("tools") or []),
        "rules_count": len(profile.get("rules") or []),
        "drift_suspects_count": len(profile.get("drift_suspects") or []),
        "drift_suspects": (profile.get("drift_suspects") or [])[:15],
        "recommended_operators_count": len(profile.get("recommended_operators") or []),
        "ci_gate_release": (gate.get("verdict") or {}).get("release"),
        "ci_executed_probes": gate.get("executed_probes", 0),
    }
    _write_sanitized_json(out / "arm_a_static.json", arm_a, repo)

    # Arm B: passive LLM reading static summary + excerpts (no experiment tools)
    if mode == "live" and passive_unavailable:
        arm_b = {"arm": "B_passive_llm", "mode": "live", "skipped": True,
                 "llm_calls": 0, "elapsed_s": None, "prior_attempt": "transport_unknown"}
    elif mode == "live":
        arm_b = asyncio.run(_run_arm_b_live(repo, profile, env_file=env_path, provider=provider, live_model=live_model))
    else:
        arm_b = {
            "arm": "B_passive_llm",
            "mode": "offline_dry_run",
            "skipped": True,
            "llm_calls": 0,
            "elapsed_s": 0.0,
            "note": "Re-run with --mode live --confirm-live to evaluate passive LLM under matched budget.",
        }
    _write_sanitized_json(out / "arm_b_passive_llm.json", arm_b, repo)

    # Arm C: AgentBisect L1 -> ReActAgent persistent Investigation
    t0_c = time.perf_counter()
    inv_store = InvestigationStore(out / "inv_store")
    drift_list = profile.get("drift_suspects") or []
    init_hyps = [
        {
            "hyp_id": f"H{idx + 1}",
            "statement": f"[{s.get('kind', 'drift')}] {s.get('summary', '')} ({s.get('file', '.')}:L{s.get('line', 1)})",
            "prediction": s.get("suggested_experiment") or "在隔离副本执行对照实验后复核输出差异",
        }
        for idx, s in enumerate(drift_list[:5])
    ]
    auto_harness_info: dict[str, Any] | None = None
    try:
        from agentbisect.auto_harness import synthesize_probe_harness
        h = synthesize_probe_harness(repo, scan_result=profile)
        auto_harness_info = {
            "status": h.get("status"),
            "target_rel": h.get("target_rel"),
            "has_sqlite_state": bool(h.get("has_sqlite_state")),
            "boolean_toggles": list(h.get("boolean_toggles") or [])[:10],
            "public_signatures": list(h.get("public_signatures") or [])[:10],
        }
    except Exception:
        auto_harness_info = None
    entry_script = script_rel
    if not entry_script:
        py_list = profile.get("python_files") or []
        entry_script = next((f for f in py_list if f.lower().endswith(("main.py", "app.py", "server.py", "agent.py"))), None)
    if not entry_script and auto_harness_info and auto_harness_info.get("target_rel"):
        entry_script = str(auto_harness_info["target_rel"])
    question = (
        f"自主调查外部仓库 {repo.name}（提交 {frozen_sha[:8]}）："
        + (f"重点核验 {len(drift_list)} 条 L1 静态漂移疑点并设计隔离反事实实验。" if drift_list else "扫描工具契约、状态路径与潜在静默风险。")
    )
    created = inv_store.create(
        bench_slug,
        question,
        repo_root=str(repo),
        script_rel=entry_script,
        budget={
            "max_llm_calls": int(max_llm_calls),
            "max_steps": int(max_steps),
            "max_trials": int(max_steps),
        },
        initial_hypotheses=init_hyps or None,
        intake_brief_override={
            "classification": profile.get("classification"),
            "frameworks": profile.get("frameworks") or [],
            "python_files": (profile.get("python_files") or [])[:40],
            "tools": (profile.get("tools") or [])[:30],
            "rules": (profile.get("rules") or [])[:20],
            "drift_suspects": drift_list[:15],
            "recommended_operators": (profile.get("recommended_operators") or [])[:15],
            **({"auto_harness": auto_harness_info} if auto_harness_info else {}),
        },
    )
    loaded = asyncio.run(
        run_investigation(
            inv_store.root,
            created["inv_id"],
            mode="live" if mode == "live" else "stub",
            env_file=env_path,
            provider=provider,
            live_model=live_model,
        )
    )
    arm_c_elapsed = round(time.perf_counter() - t0_c, 3)
    meta = loaded.get("meta") or {}
    hyps = meta.get("hypotheses") or []
    budget_info = meta.get("budget") or {}
    arm_c = {
        "arm": "C_agentbisect",
        "mode": mode,
        "inv_id": meta.get("inv_id"),
        "status": meta.get("status"),
        "entry_script": entry_script,
        "elapsed_s": arm_c_elapsed,
        "hypotheses_total": len(hyps),
        "hypotheses_confirmed": sum(1 for h in hyps if h.get("status") == "confirmed"),
        "hypotheses_refuted": sum(1 for h in hyps if h.get("status") == "refuted"),
        "hypotheses_missing_fact": sum(1 for h in hyps if h.get("status") == "missing_fact"),
        "hypotheses_needs_rule": sum(1 for h in hyps if h.get("status") == "needs_rule"),
        "trials_executed": len(meta.get("trials") or []),
        "exports_count": len(meta.get("exports") or []),
        "steps_used": budget_info.get("steps_used", 0),
        "llm_calls_used": budget_info.get("llm_calls_used", 0) if mode == "live" else 0,
        "verdict": meta.get("verdict"),
    }
    _write_sanitized_json(out / "arm_c_agentbisect.json", arm_c, repo)

    summary = {
        "generated_at": _utc_now(),
        "slug": bench_slug,
        "frozen_commit_sha": frozen_sha,
        "zero_agentbisect_imports": zero_imports,
        "mode": mode,
        "comparison": {
            "arm_a_static": {
                "drift_suspects": arm_a["drift_suspects_count"],
                "ci_gate_release": arm_a["ci_gate_release"],
                "llm_calls": 0,
                "elapsed_s": arm_a["elapsed_s"],
            },
            "arm_b_passive_llm": {
                "skipped": arm_b.get("skipped", False),
                "llm_calls": arm_b.get("llm_calls", 0),
                "elapsed_s": arm_b.get("elapsed_s", 0.0),
            },
            "arm_c_agentbisect": {
                "status": arm_c["status"],
                "hypotheses_total": arm_c["hypotheses_total"],
                "hypotheses_confirmed": arm_c["hypotheses_confirmed"],
                "trials_executed": arm_c["trials_executed"],
                "exports_count": arm_c["exports_count"],
                "llm_calls": arm_c["llm_calls_used"],
                "elapsed_s": arm_c["elapsed_s"],
            },
        },
        "clean_verified": frozen_sha != "non-git" and not _git_out(repo, "status", "--porcelain"),
    }
    _write_sanitized_json(out / "summary.json", summary, repo)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Run AgentBisect external repository 3-arm benchmark")
    parser.add_argument("--repo", type=Path, required=True, help="Path to frozen external repository")
    parser.add_argument("--output", type=Path, required=True, help="Output evidence directory")
    parser.add_argument("--slug", help="Short identifier for this external benchmark")
    parser.add_argument("--script", help="Optional entry script relative to repo root")
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    parser.add_argument("--confirm-live", action="store_true", help="Explicit confirmation for paid live LLM calls")
    parser.add_argument("--max-llm-calls", type=int, default=6)
    parser.add_argument("--max-steps", type=int, default=10)
    parser.add_argument("--provider", choices=("openai", "scnet"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args()

    try:
        summary = run_benchmark(
            args.repo,
            args.output,
            slug=args.slug,
            script_rel=args.script,
            mode=args.mode,
            confirm_live=args.confirm_live,
            max_llm_calls=args.max_llm_calls,
            max_steps=args.max_steps,
            provider=args.provider,
            env_file=args.env_file,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
