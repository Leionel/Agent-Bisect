"""AgentBisect long-horizon soak & stability stress test (pure stdlib).

Exercises RunStore writes, BehaviorMemoryStore save/recall/supersede, L1 scan_repo,
Fail-Closed run_ci_gate, secret sanitization, and offline HTML bundle export in a
continuous loop. Tracks latency p50/p95, tracemalloc peak memory, and zero errors.

Usage:
    python scripts/soak_test.py --duration 15 --out soak_report.json
    python scripts/soak_test.py --duration 1800 --out soak_30min.json
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from agentbisect.behavior_memory import BehaviorMemoryStore, BehaviorRule
from agentbisect.bundle import render_incident_html
from agentbisect.ci_gate import run_ci_gate
from agentbisect.intake import scan_repo
from agentbisect.runs import RunStore
from agentbisect.sanitize import scan_for_secrets


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


def run_soak(duration_sec: float) -> dict:
    tracemalloc.start()
    t_start = time.monotonic()
    deadline = t_start + max(1.0, float(duration_sec))

    latencies_ms: list[float] = []
    iterations = 0
    errors: list[str] = []
    mem_samples_kb: list[float] = []

    with tempfile.TemporaryDirectory(prefix="ab_soak_") as td:
        base = Path(td)
        store = RunStore(base / "runs")
        mem = BehaviorMemoryStore(base / "mem")
        sample_repo = base / "repo"
        sample_repo.mkdir()
        (sample_repo / "app.py").write_text(
            "def compute(x: int, safe_mode: bool = True) -> int:\n    return x + 1\n",
            encoding="utf-8",
        )

        while time.monotonic() < deadline:
            iter_t0 = time.perf_counter()
            iterations += 1
            try:
                # 1. RunStore lifecycle
                rid = store.start_run(project="soak", agent_id="soak-agent", origin="soak")
                store.append_event(
                    rid,
                    kind="tool",
                    name="compute",
                    actor="agent",
                    payload={"iter": iterations, "note": "sk-dummy123456789012345678901234"},
                )
                store.finish_run(rid, status="completed", output={"ok": True, "iter": iterations})

                # 2. BehaviorMemoryStore save + recall
                rule_id = f"soak-rule-{iterations % 20}"
                mem.save(
                    BehaviorRule(
                        rule_id=rule_id,
                        summary=f"压测规则 {iterations} 禁止未核验外发",
                        affected_files=["app.py"],
                        body=f"iteration={iterations}",
                    )
                )
                recalled = mem.recall(changed_files=["app.py"], query="压测规则", limit=5)
                if not recalled:
                    raise AssertionError("BehaviorMemoryStore recall returned empty")

                # 3. L1 scan + CI Gate + sanitized offline HTML bundle
                profile = scan_repo(sample_repo)
                gate = run_ci_gate(sample_repo, memory_root=base / "mem")
                html_str, receipt = render_incident_html(
                    {
                        "meta": {"inv_id": f"soak-{iterations}", "project": "soak", "verdict": gate["verdict"]},
                        "profile": profile,
                        "leak_probe": "OPENAI_API_KEY=sk-test1234567890abcdefghijkl",
                    },
                    sanitize=True,
                    workspace_root=sample_repo,
                )
                if scan_for_secrets(html_str):
                    raise AssertionError("Residual secret detected in rendered HTML bundle")
                if receipt["total_redactions"] < 1:
                    raise AssertionError("Expected at least 1 redaction in soak probe")
            except Exception as exc:
                errors.append(f"iter={iterations}: {type(exc).__name__}: {exc}")

            latencies_ms.append((time.perf_counter() - iter_t0) * 1000.0)
            cur_bytes, _ = tracemalloc.get_traced_memory()
            mem_samples_kb.append(round(cur_bytes / 1024.0, 1))

    elapsed = round(time.monotonic() - t_start, 2)
    cur_bytes, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    return {
        "duration_requested_sec": duration_sec,
        "duration_actual_sec": elapsed,
        "iterations": iterations,
        "error_count": len(errors),
        "errors": errors[:10],
        "latency_ms": {
            "p50": _percentile(latencies_ms, 50),
            "p95": _percentile(latencies_ms, 95),
            "max": round(max(latencies_ms), 2) if latencies_ms else 0.0,
        },
        "memory_kb": {
            "start": mem_samples_kb[0] if mem_samples_kb else 0.0,
            "end": round(cur_bytes / 1024.0, 1),
            "peak": round(peak_bytes / 1024.0, 1),
        },
        "passed": len(errors) == 0 and iterations >= 1,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run AgentBisect soak stability test.")
    parser.add_argument("--duration", type=float, default=15.0, help="Duration in seconds (use 1800 for 30-min soak).")
    parser.add_argument("--out", type=str, default="", help="Optional JSON report output path.")
    args = parser.parse_args(argv)
    report = run_soak(args.duration)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
