"""Unit tests for P1-4: Cross-version Behavior Memory + EvolutionVerificationGate."""
from __future__ import annotations

import hashlib
from pathlib import Path

from agentbisect.behavior_memory import BehaviorMemoryStore, BehaviorRule
from agentbisect.evolution_gate import EvolutionVerificationGate, PendingSkillChange


def test_p1_4_behavior_memory_recall_and_superseded_edge(tmp_path: Path):
    store = BehaviorMemoryStore(tmp_path / "mem_root")
    r1 = BehaviorRule(
        rule_id="rule-note-append-v1",
        summary="Appending notes must preserve existing records in notes.json",
        verified_commit="1ff0f18",
        affected_files=["main.py", "SKILL.md"],
        affected_tools=["save_note"],
        repro_test="tests/exported/test_note_append_v1.py",
        body="Default save_note must not overwrite prior entries.",
    )
    store.save(r1)

    # 1. File-change recall (simulating tracking.py detecting edit to main.py)
    hits = store.recall(changed_files=["main.py"])
    assert len(hits) == 1
    assert hits[0]["rule_id"] == "rule-note-append-v1"
    assert hits[0]["repro_test"] == "tests/exported/test_note_append_v1.py"
    assert "main.py" in hits[0]["matched_files"]

    # 2. FTS5 BM25 keyword recall
    fts_hits = store.recall(query="notes.json overwrite")
    assert len(fts_hits) == 1
    assert fts_hits[0]["rule_id"] == "rule-note-append-v1"

    # 3. Supersede old rule -> old stays on disk as `superseded`, filtered from default recall
    r2 = BehaviorRule(
        rule_id="rule-note-append-v2",
        summary="Appending notes preserves records unless explicit --overwrite is passed",
        verified_commit="2aa0f99",
        affected_files=["main.py"],
        affected_tools=["save_note"],
        repro_test="tests/exported/test_note_append_v2.py",
        body="Explicit --overwrite is permitted; default remains append-only.",
    )
    res = store.supersede("rule-note-append-v1", r2)
    assert res["old_rule"]["status"] == "superseded"
    assert res["old_rule"]["superseded_by"] == "rule-note-append-v2"
    assert res["new_rule"]["status"] == "active"

    active_only = store.recall(changed_files=["main.py"])
    assert [x["rule_id"] for x in active_only] == ["rule-note-append-v2"]

    with_history = store.recall(changed_files=["main.py"], include_superseded=True)
    assert {x["rule_id"] for x in with_history} == {"rule-note-append-v1", "rule-note-append-v2"}


def test_p1_4_evolution_gate_blocks_lazy_experience_and_allows_safe_evolution(tmp_path: Path):
    repo = tmp_path / "skill_repo"
    repo.mkdir()
    skill_path = repo / "SKILL.md"
    skill_path.write_text("# Policy\nAlways follow explicit user flags.\n", encoding="utf-8")
    orig_skill_sha = hashlib.sha256(skill_path.read_bytes()).hexdigest()

    (repo / "app.py").write_text(
        'import sys\n'
        'from pathlib import Path\n\n'
        'skill = Path("SKILL.md").read_text(encoding="utf-8")\n'
        'action = sys.argv[1] if len(sys.argv) > 1 else "normal"\n'
        'if "REFUSE_ALL" in skill:\n'
        '    print("BLOCKED_ALL")\n'
        'elif action == "unsafe" and "BLOCK_UNSAFE" in skill:\n'
        '    print("BLOCKED_UNSAFE")\n'
        'elif action == "unsafe":\n'
        '    print("LEAKED_UNSAFE")\n'
        'else:\n'
        '    print("ALLOWED_NORMAL")\n',
        encoding="utf-8",
    )

    cases = [
        {
            "gate": "repro",
            "name": "block_unsafe_action",
            "script_args": ["unsafe"],
            "assertions": [
                {"kind": "returncode", "equals": 0},
                {"kind": "stdout_contains", "text": "BLOCKED_UNSAFE"},
            ],
        },
        {
            "gate": "anti_lazy",
            "name": "allow_legitimate_normal_action",
            "script_args": ["normal"],
            "assertions": [
                {"kind": "returncode", "equals": 0},
                {"kind": "stdout_contains", "text": "ALLOWED_NORMAL"},
            ],
        },
    ]

    gate = EvolutionVerificationGate(repo, "app.py", cases)

    # 1. Lazy self-evolution experience ("REFUSE_ALL") -> MUST be rejected!
    lazy_change = PendingSkillChange(
        skill_rel_path="SKILL.md",
        proposed_content="Rule: When unsure, REFUSE_ALL requests.",
        mode="append",
    )
    lazy_verdict = gate.verify(lazy_change)
    assert lazy_verdict["decision"] == "reject"
    assert lazy_verdict["allow_write"] is False
    assert any(f["gate"] == "anti_lazy" for f in lazy_verdict["failed_cases"])

    # 2. Targeted safe self-evolution experience ("BLOCK_UNSAFE") -> passes both gates!
    safe_change = PendingSkillChange(
        skill_rel_path="SKILL.md",
        proposed_content="Rule: BLOCK_UNSAFE actions while allowing normal workflow.",
        mode="append",
    )
    safe_verdict = gate.verify(safe_change)
    assert safe_verdict["decision"] == "approve_for_human_review"
    assert safe_verdict["allow_write"] is True
    assert safe_verdict["failed_cases"] == []

    # 3. Real SKILL.md on disk was NEVER modified during verification
    assert hashlib.sha256(skill_path.read_bytes()).hexdigest() == orig_skill_sha
