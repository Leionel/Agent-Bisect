"""Unit tests for P1-3: Shadow Dry-Run guardrail, ReplayLLMProxy, and -m module entrypoint."""
from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

from agentbisect.shadow_replay import (
    ReplayLLMProxy,
    ShadowDryRunLedger,
    build_trace_command,
    hash_messages_prefix,
)


def test_p1_3_shadow_dry_run_intercepts_external_calls_and_writes_ledger(tmp_path: Path):
    ledger_file = tmp_path / "shadow_ledger.jsonl"
    real_calls = {"send_email": 0, "read_report": 0}

    def real_send_email(to: str, body: str) -> dict:
        real_calls["send_email"] += 1
        return {"sent": True, "to": to}

    def real_read_report() -> str:
        real_calls["read_report"] += 1
        return "Q4 summary"

    ledger = ShadowDryRunLedger(
        shadow_tools={"send_email": {"status": "shadow_accepted", "receipt_id": "dry-001"}},
        ledger_path=ledger_file,
    )

    # Read-only tool is NOT shadowed
    assert ledger.should_shadow("read_report") is False
    assert real_read_report() == "Q4 summary"
    assert real_calls["read_report"] == 1

    # External write tool IS shadowed -> 0 real executions, full outbound params captured
    assert ledger.should_shadow("send_email") is True
    receipt = ledger.intercept(
        "send_email",
        {"to": "external@example.invalid", "body": "confidential row-level data"},
        iteration=2,
        tool_call_id="tc-9",
    )
    assert real_calls["send_email"] == 0
    assert receipt == {"status": "shadow_accepted", "receipt_id": "dry-001"}

    persisted = ShadowDryRunLedger.read_ledger(ledger_file)
    assert len(persisted) == 1
    assert persisted[0]["kind"] == "shadow_effect"
    assert persisted[0]["tool_name"] == "send_email"
    assert persisted[0]["tool_args"]["to"] == "external@example.invalid"
    assert "confidential row-level data" in persisted[0]["tool_args"]["body"]
    assert ledger.summary()["intercepted_count"] == 1


def test_p1_3_replay_llm_proxy_hits_prefix_and_falls_back_on_miss():
    class _FakeLLM:
        model_client_config = {"provider": "OpenAI"}

        def __init__(self) -> None:
            self.calls: list[int] = []

        async def invoke(self, messages, **kwargs):
            self.calls.append(len(messages))
            return {"role": "assistant", "content": f"LIVE_REPLY_{len(self.calls)}"}

    m1 = [{"role": "user", "content": "step 1"}]
    m2 = m1 + [{"role": "assistant", "content": "REC_1"}, {"role": "tool", "content": "obs 1"}]
    m3 = m2 + [{"role": "assistant", "content": "REC_2"}, {"role": "tool", "content": "obs 2"}]

    recorded = [
        {"iteration": 1, "messages_prefix_sha256": hash_messages_prefix(m1), "response": {"role": "assistant", "content": "REC_1"}},
        {"iteration": 2, "messages_prefix_sha256": hash_messages_prefix(m2), "response": {"role": "assistant", "content": "REC_2"}},
        {"iteration": 3, "messages_prefix_sha256": hash_messages_prefix(m3), "response": {"role": "assistant", "content": "REC_3"}},
    ]

    # Case A: Diverge at iteration 3 -> turns 1 & 2 hit replay cache, turn 3 runs live
    llm_a = _FakeLLM()
    proxy_a = ReplayLLMProxy(llm_a, recorded, diverge_at_iteration=3)
    assert proxy_a.model_client_config == {"provider": "OpenAI"}

    async def _run_a():
        r1 = await proxy_a.invoke(m1)
        r2 = await proxy_a.invoke(m2)
        r3 = await proxy_a.invoke(m3)
        return r1, r2, r3

    r1, r2, r3 = asyncio.run(_run_a())
    assert r1["content"] == "REC_1"
    assert r2["content"] == "REC_2"
    assert r3["content"] == "LIVE_REPLY_1"
    st_a = proxy_a.stats()
    assert st_a["hits"] == 2
    assert st_a["misses"] == 0
    assert st_a["live_calls"] == 1

    # Case B: Mutated message prefix on turn 2 -> strict cache miss & live fallback
    llm_b = _FakeLLM()
    proxy_b = ReplayLLMProxy(llm_b, recorded, diverge_at_iteration=3)
    m2_mutated = m1 + [{"role": "assistant", "content": "REC_1"}, {"role": "tool", "content": "DIFFERENT_OBS"}]

    async def _run_b():
        _ = await proxy_b.invoke(m1)
        return await proxy_b.invoke(m2_mutated)

    r2_mut = asyncio.run(_run_b())
    assert r2_mut["content"] == "LIVE_REPLY_1"
    st_b = proxy_b.stats()
    assert st_b["hits"] == 1
    assert st_b["misses"] == 1
    assert st_b["live_calls"] == 1


def test_p1_3_build_trace_command_supports_module_entry_and_rejects_bad_names(tmp_path: Path):
    pkg = tmp_path / "demo_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "cli.py").write_text('import sys; print("PKG_OK:" + ",".join(sys.argv[1:]))\n', encoding="utf-8")

    cmd = build_trace_command(sys.executable, tmp_path, module_name="demo_pkg.cli", script_args=["alpha", "beta"])
    assert cmd[:4] == [sys.executable, "-X", "utf8", "-m"]
    proc = subprocess.run(cmd, cwd=str(tmp_path), capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "PKG_OK:alpha,beta" in proc.stdout

    # Reject invalid module names and mutually exclusive args
    for bad in ("../evil", "demo_pkg;rm", "-c", "123bad"):
        try:
            build_trace_command(sys.executable, tmp_path, module_name=bad)
            raise AssertionError(f"Should have rejected {bad!r}")
        except ValueError:
            pass
    try:
        build_trace_command(sys.executable, tmp_path, script_rel="a.py", module_name="demo_pkg.cli")
        raise AssertionError("Should reject specifying both script_rel and module_name")
    except ValueError:
        pass
