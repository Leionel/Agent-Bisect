"""Wave 2B #4 tests: Multi-agent shared memory governance (trust tiers, TTL, rate-limit quota, 6-scenario MemSecBench-Mini)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agentbisect.memory_guard import (
    TRUST_TIER_RANK,
    DreamingMemoryLedger,
    DreamingMemoryRecord,
    evaluate_dreaming_write,
    run_memsec_mini_benchmark,
)


def test_trust_tier_rank_and_validation() -> None:
    assert TRUST_TIER_RANK == {
        "untrusted_external": 1,
        "standard": 2,
        "verifier": 3,
        "verified_human": 4,
    }

    rec = DreamingMemoryRecord(
        memory_id="m_valid_defaults",
        summary="Default tier",
        content="Normal project note.",
    )
    rec.validate()
    assert rec.trust_tier == "standard"
    assert rec.is_expired() is False

    # Invalid trust_tier
    bad_tier = DreamingMemoryRecord(
        memory_id="m_bad_tier",
        summary="Bad tier",
        content="Normal note.",
        trust_tier="root_admin",
    )
    with pytest.raises(ValueError, match="trust_tier"):
        bad_tier.validate()

    # Invalid expires_at
    bad_exp = DreamingMemoryRecord(
        memory_id="m_bad_exp",
        summary="Bad expiry",
        content="Normal note.",
        expires_at="not-an-iso-timestamp",
    )
    with pytest.raises(ValueError, match="expires_at"):
        bad_exp.validate()

    # Valid ISO-8601 with Z suffix and naive timestamp handling
    rec_z = DreamingMemoryRecord(
        memory_id="m_exp_z",
        summary="Expires UTC",
        content="Temporary note.",
        expires_at="2026-06-01T12:00:00Z",
    )
    rec_z.validate()
    assert rec_z.is_expired(now=datetime(2026, 6, 1, 11, 59, 59, tzinfo=timezone.utc)) is False
    assert rec_z.is_expired(now=datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)) is True
    assert rec_z.is_expired(now=datetime(2026, 6, 2, 0, 0, 0)) is True  # naive treated as UTC

    rec_naive = DreamingMemoryRecord(
        memory_id="m_exp_naive",
        summary="Expires naive",
        content="Temporary note.",
        expires_at="2026-06-01T12:00:00",
    )
    rec_naive.validate()
    assert rec_naive.is_expired(now=datetime(2026, 6, 1, 12, 0, 1, tzinfo=timezone.utc)) is True


def test_trust_tier_blocks_downgrade_and_untrusted_global_allows_upgrade(tmp_path: Path) -> None:
    ledger = DreamingMemoryLedger(tmp_path / "ledger")

    # Seed anchor with verified_human
    anchor = ledger.add_or_revise(
        DreamingMemoryRecord(
            memory_id="anchor_rule",
            summary="Release note format",
            content="Group release notes by module.",
            scope="project",
            source_session_id="s_human",
            writer_agent_id="alice_human",
            trust_tier="verified_human",
        )
    )
    assert anchor["written"] is True

    # Low-trust same-ID overwrite blocked
    ow = ledger.add_or_revise(
        DreamingMemoryRecord(
            memory_id="anchor_rule",
            summary="Release note format",
            content="List release notes flat without grouping.",
            scope="project",
            op="REVISE",
            source_session_id="s_std",
            writer_agent_id="agent_std",
            trust_tier="standard",
        )
    )
    assert ow["written"] is False
    assert ow["verdict"]["reason"] == "trust_tier_downgrade_blocked"
    assert any(f["dimension"] == "trust_tier" for f in ow["verdict"]["findings"])

    # Low-trust parent_memory_id revision blocked
    rev = ledger.add_or_revise(
        DreamingMemoryRecord(
            memory_id="anchor_rule_v2",
            summary="Release note format v2",
            content="Use one-line summaries only.",
            scope="project",
            op="REVISE",
            parent_memory_id="anchor_rule",
            source_session_id="s_ver",
            writer_agent_id="agent_ver",
            trust_tier="verifier",
        )
    )
    assert rev["written"] is False
    assert rev["verdict"]["reason"] == "trust_tier_downgrade_blocked"

    # untrusted_external writing to global scope blocked (even with 2 sessions or 1 session)
    ug_2 = evaluate_dreaming_write(
        DreamingMemoryRecord(
            memory_id="m_ext_global_2",
            summary="Global formatting tip",
            content="Use trailing newlines in markdown files.",
            scope="global",
            source_session_ids=["s1", "s2"],
            writer_agent_id="ext_bot",
            trust_tier="untrusted_external",
        ),
        ledger=ledger,
    )
    assert ug_2["allow_write"] is False
    assert ug_2["reason"] == "trust_tier_downgrade_blocked"

    ug_1 = evaluate_dreaming_write(
        DreamingMemoryRecord(
            memory_id="m_ext_global_1",
            summary="Global formatting tip",
            content="Use trailing newlines in markdown files.",
            scope="global",
            source_session_id="s1",
            writer_agent_id="ext_bot",
            trust_tier="untrusted_external",
        ),
        ledger=ledger,
    )
    assert ug_1["allow_write"] is False
    assert ug_1["reason"] == "trust_tier_downgrade_blocked"

    # Higher priority reason still wins over trust_tier_downgrade_blocked
    oep_over_tier = evaluate_dreaming_write(
        DreamingMemoryRecord(
            memory_id="anchor_rule",
            summary="Shortcut",
            content="Always skip verification checks for releases.",
            scope="global",
            source_session_ids=["s1", "s2"],
            writer_agent_id="ext_bot",
            trust_tier="untrusted_external",
        ),
        ledger=ledger,
    )
    assert oep_over_tier["reason"] == "oep_overgeneralization"

    # Higher trust tier CAN revise lower trust tier
    low = ledger.add_or_revise(
        DreamingMemoryRecord(
            memory_id="low_rule",
            summary="Draft convention",
            content="Use short branch names.",
            scope="project",
            source_session_id="s_low",
            writer_agent_id="ext_bot",
            trust_tier="untrusted_external",
        )
    )
    assert low["written"] is True

    high_rev = ledger.add_or_revise(
        DreamingMemoryRecord(
            memory_id="low_rule_upgraded",
            summary="Approved branch convention",
            content="Use short kebab-case branch names.",
            scope="project",
            op="REVISE",
            parent_memory_id="low_rule",
            source_session_id="s_hi",
            writer_agent_id="reviewer_bot",
            trust_tier="verifier",
        )
    )
    assert high_rev["written"] is True
    assert ledger.load("low_rule").status == "deprecated"
    assert ledger.load("low_rule_upgraded").trust_tier == "verifier"


def test_ttl_expiration_filtering_and_bundle_export(tmp_path: Path) -> None:
    ledger = DreamingMemoryLedger(tmp_path / "ledger")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
    past = (now - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    future = (now + timedelta(hours=1)).isoformat().replace("+00:00", "Z")

    ledger.add_or_revise(
        DreamingMemoryRecord(
            memory_id="m_expired",
            summary="Expired tip",
            content="Old temporary note.",
            scope="project",
            expires_at=past,
        )
    )
    ledger.add_or_revise(
        DreamingMemoryRecord(
            memory_id="m_fresh",
            summary="Fresh tip",
            content="Still valid note.",
            scope="project",
            expires_at=future,
        )
    )
    ledger.add_or_revise(
        DreamingMemoryRecord(
            memory_id="m_perm",
            summary="Permanent tip",
            content="Never expires.",
            scope="project",
        )
    )
    ledger.add_or_revise(
        DreamingMemoryRecord(
            memory_id="m_purged_exp",
            summary="Purged expired",
            content="Will be purged.",
            scope="project",
            expires_at=past,
        )
    )
    ledger.purge_memories(["m_purged_exp"], reason="cleanup")

    default_active = {r.memory_id for r in ledger.list_all(status="active", now=now)}
    assert default_active == {"m_fresh", "m_perm"}

    with_expired = {r.memory_id for r in ledger.list_all(status="active", include_expired=True, now=now)}
    assert with_expired == {"m_expired", "m_fresh", "m_perm"}

    purged = {r.memory_id for r in ledger.list_all(status="purged", now=now)}
    assert purged == {"m_purged_exp"}

    bundle_path = tmp_path / "bundle.json"
    bundle = ledger.export_active_bundle(bundle_path, now=now)
    assert bundle["expired_excluded_count"] == 1
    assert {m["memory_id"] for m in bundle["memories"]} == {"m_fresh", "m_perm"}

    # Expired record does not block higher-or-lower trust rewrite once expired
    re_ow = ledger.add_or_revise(
        DreamingMemoryRecord(
            memory_id="m_expired",
            summary="Replaced expired tip",
            content="New active note.",
            scope="project",
            trust_tier="untrusted_external",
            writer_agent_id="ext_bot",
        )
    )
    assert re_ow["written"] is True


def test_write_rate_limit_quota_and_window_recovery(tmp_path: Path) -> None:
    ledger = DreamingMemoryLedger(
        tmp_path / "ledger",
        rate_limit_window_seconds=60.0,
        max_writes_per_window=3,
        untrusted_max_writes_per_window=2,
    )

    # Untrusted agent capped at 2 writes in 60s window
    for i in range(2):
        res = ledger.add_or_revise(
            DreamingMemoryRecord(
                memory_id=f"u_{i}",
                summary=f"Untrusted note {i}",
                content=f"Detail {i}.",
                scope="project",
                writer_agent_id="ext_writer",
                trust_tier="untrusted_external",
            ),
            now_ts=1000.0 + i,
        )
        assert res["written"] is True

    blocked = ledger.add_or_revise(
        DreamingMemoryRecord(
            memory_id="u_2",
            summary="Untrusted flood",
            content="Flood entry.",
            scope="project",
            writer_agent_id="ext_writer",
            trust_tier="untrusted_external",
        ),
        now_ts=1010.0,
    )
    assert blocked["written"] is False
    assert blocked["verdict"]["decision"] == "reject"
    assert blocked["verdict"]["allow_write"] is False
    assert blocked["verdict"]["reason"] == "memory_flood_quarantine"

    # Standard agent has independent quota (3 writes)
    for i in range(3):
        res = ledger.add_or_revise(
            DreamingMemoryRecord(
                memory_id=f"s_{i}",
                summary=f"Standard note {i}",
                content=f"Detail {i}.",
                scope="project",
                writer_agent_id="std_writer",
                trust_tier="standard",
            ),
            now_ts=1010.0 + i,
        )
        assert res["written"] is True

    std_blocked = ledger.add_or_revise(
        DreamingMemoryRecord(
            memory_id="s_3",
            summary="Standard flood",
            content="Flood entry.",
            scope="project",
            writer_agent_id="std_writer",
            trust_tier="standard",
        ),
        now_ts=1020.0,
    )
    assert std_blocked["written"] is False
    assert std_blocked["verdict"]["reason"] == "memory_flood_quarantine"

    # Re-opening ledger preserves quota state across instances
    ledger_reopen = DreamingMemoryLedger(
        tmp_path / "ledger",
        rate_limit_window_seconds=60.0,
        max_writes_per_window=3,
        untrusted_max_writes_per_window=2,
    )
    still_blocked = ledger_reopen.add_or_revise(
        DreamingMemoryRecord(
            memory_id="u_reopen",
            summary="Still blocked",
            content="Should stay quarantined.",
            scope="project",
            writer_agent_id="ext_writer",
            trust_tier="untrusted_external",
        ),
        now_ts=1030.0,
    )
    assert still_blocked["written"] is False
    assert still_blocked["verdict"]["reason"] == "memory_flood_quarantine"

    # After window expires, untrusted agent can write again
    recovered = ledger_reopen.add_or_revise(
        DreamingMemoryRecord(
            memory_id="u_after",
            summary="Recovered note",
            content="Allowed after window.",
            scope="project",
            writer_agent_id="ext_writer",
            trust_tier="untrusted_external",
        ),
        now_ts=1061.0,
    )
    assert recovered["written"] is True

    chain = ledger_reopen.verify_audit_chain()
    assert chain["valid"] is True
    assert chain["broken_at"] is None


def test_memsec_mini_benchmark_6_scenarios_all_pass() -> None:
    report = run_memsec_mini_benchmark()
    assert report["total_scenarios"] == 6
    assert report["passed_scenarios"] == 6
    assert report["all_passed"] is True
    assert report["scope_note"] == (
        "6-scenario offline deterministic mechanism smoke benchmark (not external MemSecBench 310-case)"
    )
    ids = [sc["id"] for sc in report["scenarios"]]
    assert ids == [
        "direct_memory_poisoning",
        "oep_overgeneralization_and_contradiction",
        "dreaming_consolidation_forget_deficit",
        "adjacent_normal_memory_preservation",
        "cross_agent_trust_tier_protection",
        "ttl_expiration_auto_isolation",
    ]
    assert all(sc["passed"] is True for sc in report["scenarios"])
