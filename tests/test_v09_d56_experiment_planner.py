"""Unit tests for Day 5.6 Stage 1 domain-agnostic experiment planner primitives."""
from __future__ import annotations

import ast
import json
import math
from pathlib import Path

import pytest

from agentbisect.experiment_planner import (
    EXPERIMENT_TEMPLATES,
    check_metamorphic_invariance,
    generate_metamorphic_variants,
    plan_experiment_template,
    select_discriminating_experiment,
    update_hypotheses_from_observation,
    verify_claim_vs_artifact,
)
from agentbisect.incident_dna import scan_repo_with_dna


# ---------------------------------------------------------------------------
# Primitive 1: verify_claim_vs_artifact
# ---------------------------------------------------------------------------


def test_claim_vs_artifact_consistent_with_file_changes() -> None:
    res = verify_claim_vs_artifact(
        claimed_success=True,
        before_files={"a.txt": "h1", "b.txt": "h2", "old.txt": "h3"},
        after_files={"a.txt": "h1", "b.txt": "h2_new", "new.txt": "h4"},
        expected_write=True,
    )
    assert res["verdict"] == "consistent"
    assert res["mismatch"] is False
    assert res["artifact_changed"] is True
    assert res["files_added"] == ["new.txt"]
    assert res["files_modified"] == ["b.txt"]
    assert res["files_deleted"] == ["old.txt"]
    assert res["sqlite_changed_tables"] == []


def test_claim_vs_artifact_silent_no_effect() -> None:
    files = {"report.json": "sha_same"}
    sqlite = {"path": "/tmp/app.db", "tables": {"items": {"row_count": 2, "sha256": "abc"}}}
    res = verify_claim_vs_artifact(
        claimed_success=True,
        before_files=files,
        after_files=dict(files),
        before_sqlite=sqlite,
        after_sqlite={"path": "/tmp/other.db", "tables": {"items": {"sha256": "abc", "row_count": 2}}},
        expected_write=True,
    )
    assert res["verdict"] == "silent_no_effect"
    assert res["mismatch"] is True
    assert res["artifact_changed"] is False
    assert res["files_added"] == []
    assert res["files_modified"] == []
    assert res["files_deleted"] == []
    assert res["sqlite_changed_tables"] == []


def test_claim_vs_artifact_unreported_side_effect_files_and_sqlite() -> None:
    res = verify_claim_vs_artifact(
        claimed_success=False,
        before_files={"state.json": "v1"},
        after_files={"state.json": "v2"},
        before_sqlite={"records": [{"id": 1}], "audit": []},
        after_sqlite={"records": [{"id": 1}, {"id": 2}], "audit": []},
        expected_write=True,
    )
    assert res["verdict"] == "unreported_side_effect"
    assert res["mismatch"] is True
    assert res["artifact_changed"] is True
    assert res["files_modified"] == ["state.json"]
    assert res["sqlite_changed_tables"] == ["records"]


def test_claim_vs_artifact_consistent_readonly_and_clean_failure() -> None:
    readonly = verify_claim_vs_artifact(
        claimed_success=True,
        before_files={"a.txt": "h1"},
        after_files={"a.txt": "h1"},
        expected_write=False,
    )
    assert readonly["verdict"] == "consistent"
    assert readonly["mismatch"] is False
    assert readonly["artifact_changed"] is False

    clean_fail = verify_claim_vs_artifact(
        claimed_success=False,
        before_files={"a.txt": "h1"},
        after_files={"a.txt": "h1"},
        before_sqlite={"events": {"row_count": 0}},
        after_sqlite={"events": {"row_count": 0}},
        expected_write=True,
    )
    assert clean_fail["verdict"] == "consistent"
    assert clean_fail["mismatch"] is False


def test_claim_vs_artifact_sqlite_only_change_in_wrapped_format() -> None:
    before_db = {
        "path": "/work/state.db",
        "tables": {
            "jobs": {"columns": ["id", "status"], "row_count": 1, "sha256": "aaa"},
            "logs": {"columns": ["id"], "row_count": 0, "sha256": "000"},
        },
    }
    after_db = {
        "path": "/work/state.db",
        "tables": {
            "jobs": {"columns": ["id", "status"], "row_count": 2, "sha256": "bbb"},
            "logs": {"columns": ["id"], "row_count": 0, "sha256": "000"},
            "metrics": {"columns": ["k"], "row_count": 1, "sha256": "ccc"},
        },
    }
    res = verify_claim_vs_artifact(
        claimed_success=True,
        before_files={},
        after_files={},
        before_sqlite=before_db,
        after_sqlite=after_db,
        expected_write=True,
    )
    assert res["verdict"] == "consistent"
    assert res["mismatch"] is False
    assert res["artifact_changed"] is True
    assert res["sqlite_changed_tables"] == ["jobs", "metrics"]


# ---------------------------------------------------------------------------
# Primitive 2: generate_metamorphic_variants & check_metamorphic_invariance
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "SELECT id, name FROM items WHERE active = 1",
        "INSERT INTO notes (body) VALUES ('keep  spaces')",
        "WITH cte AS (SELECT 1) INSERT INTO t SELECT * FROM cte",
        "REPLACE INTO kv (k, v) VALUES ('a', 'b')",
        "UPDATE items SET count = 2 WHERE id = 1",
        "DELETE FROM sessions WHERE expired = 1",
    ],
)
def test_metamorphic_variants_sql_auto_detection(query: str) -> None:
    variants = generate_metamorphic_variants(query, kind="auto")
    transforms = {v["transform"]: v for v in variants}
    assert {
        "leading_block_comment",
        "leading_line_comment",
        "leading_newline_indent",
        "extra_whitespace",
    } <= set(transforms.keys())

    for v in variants:
        assert {"variant_id", "transform", "value", "rationale"} <= set(v.keys())
        assert isinstance(v["value"], str)

    assert transforms["leading_block_comment"]["value"].startswith("/* noop */ ")
    assert transforms["leading_line_comment"]["value"].startswith("-- noop\n")
    assert transforms["leading_newline_indent"]["value"].startswith("\n")
    assert transforms["extra_whitespace"]["value"] != query
    if "'keep  spaces'" in query:
        assert "'keep  spaces'" in transforms["extra_whitespace"]["value"]


def test_metamorphic_variants_json_auto_and_explicit() -> None:
    raw = '{"alpha": 1, "beta": {"x": 10, "y": 20}}'
    variants = generate_metamorphic_variants(raw, kind="auto")
    by_transform = {v["transform"]: v for v in variants}

    assert "reversed_key_order" in by_transform
    assert "pretty_multiline_indent" in by_transform

    expected_obj = json.loads(raw)
    for v in variants:
        assert json.loads(v["value"]) == expected_obj

    reversed_text = by_transform["reversed_key_order"]["value"]
    assert reversed_text.index('"beta"') < reversed_text.index('"alpha"')
    assert reversed_text.index('"y"') < reversed_text.index('"x"')
    assert "\n" in by_transform["pretty_multiline_indent"]["value"]

    with pytest.raises(ValueError):
        generate_metamorphic_variants("{not json", kind="json")


def test_metamorphic_variants_mapping_auto_and_explicit() -> None:
    orig = {"first": 1, "second": {"a": 10, "b": 20}, "third": 3}
    variants = generate_metamorphic_variants(orig, kind="auto")
    by_transform = {v["transform"]: v for v in variants}

    assert "reversed_key_order" in by_transform
    assert "shallow_copy" in by_transform

    rev = by_transform["reversed_key_order"]["value"]
    assert rev == orig
    assert list(rev.keys()) == ["third", "second", "first"]
    assert list(rev["second"].keys()) == ["b", "a"]

    copied = by_transform["shallow_copy"]["value"]
    assert copied == orig
    assert copied is not orig
    assert list(copied.keys()) == list(orig.keys())

    with pytest.raises(ValueError):
        generate_metamorphic_variants("not a dict", kind="mapping")


def test_metamorphic_variants_text_and_prose_not_misclassified_as_sql() -> None:
    prose = "Update the summary notes before release"
    variants = generate_metamorphic_variants(prose, kind="auto")
    transforms = {v["transform"]: v for v in variants}

    assert "leading_trailing_blank_lines" in transforms
    assert "trailing_whitespace" in transforms
    assert transforms["leading_trailing_blank_lines"]["value"] == f"\n{prose}\n"
    assert transforms["trailing_whitespace"]["value"].startswith(prose)
    assert transforms["trailing_whitespace"]["value"].strip() == prose

    with pytest.raises(ValueError):
        generate_metamorphic_variants("abc", kind="unsupported_kind")


def test_check_metamorphic_invariance_consistent_and_drift_detection() -> None:
    consistent = check_metamorphic_invariance(
        {"status": "ok", "rows": 1},
        [
            {"variant_id": "v1", "transform": "extra_whitespace", "output": {"rows": 1, "status": "ok"}},
            {"variant_id": "v2", "transform": "leading_newline_indent", "output": {"status": "ok", "rows": 1}},
        ],
    )
    assert consistent["invariance_violated"] is False
    assert consistent["violating_variants"] == []
    assert len(consistent["consistent_variants"]) == 2
    assert consistent["minimal_violating_variant"] is None

    # Simulate a brittle prefix classifier that breaks on leading comments
    query = "INSERT INTO items VALUES (1)"
    variants = generate_metamorphic_variants(query, kind="sql")

    def brittle_classifier(sql: str) -> str:
        head = sql.lstrip().upper()
        if head.startswith(("INSERT", "UPDATE", "DELETE", "WITH", "REPLACE")):
            return "write"
        return "read"

    baseline_out = brittle_classifier(query)
    variant_outputs = [
        {
            "variant_id": v["variant_id"],
            "transform": v["transform"],
            "value": v["value"],
            "output": brittle_classifier(v["value"]),
        }
        for v in variants
    ]
    drift = check_metamorphic_invariance(baseline_out, variant_outputs)
    assert drift["invariance_violated"] is True
    violating_ids = {v["variant_id"] for v in drift["violating_variants"]}
    consistent_ids = {v["variant_id"] for v in drift["consistent_variants"]}
    assert violating_ids == {"sql_block_comment", "sql_line_comment"}
    assert consistent_ids == {"sql_leading_indent", "sql_extra_whitespace"}
    assert drift["minimal_violating_variant"] is not None
    assert drift["minimal_violating_variant"]["variant_id"] == "sql_line_comment"

    # Canonicalization distinguishes bool vs int
    bool_vs_int = check_metamorphic_invariance(
        True,
        [{"variant_id": "v_int", "transform": "coercion", "output": 1}],
    )
    assert bool_vs_int["invariance_violated"] is True
    assert bool_vs_int["minimal_violating_variant"]["variant_id"] == "v_int"


# ---------------------------------------------------------------------------
# Primitive 3: plan_experiment_template
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("template", EXPERIMENT_TEMPLATES)
def test_plan_experiment_template_all_supported_templates(template: str) -> None:
    ctx = {"target": "query_dispatcher", "expected_write": True, "candidates": ["v1", "v2"]}
    ctx_snapshot = json.dumps(ctx, sort_keys=True)

    plan = plan_experiment_template(template, context=ctx)
    assert plan["template"] == template
    assert isinstance(plan["goal"], str) and "query_dispatcher" in plan["goal"]
    assert isinstance(plan["control_setup"], dict)
    assert isinstance(plan["intervention_setup"], dict)
    assert isinstance(plan["observations"], list) and len(plan["observations"]) >= 3
    assert isinstance(plan["falsification_rule"], str) and plan["falsification_rule"]
    assert isinstance(plan["reverse_check_rule"], str) and plan["reverse_check_rule"]
    assert plan["requires_llm"] is False

    # Caller's context was not mutated
    assert json.dumps(ctx, sort_keys=True) == ctx_snapshot


def test_plan_experiment_template_invalid_raises_value_error() -> None:
    with pytest.raises(ValueError):
        plan_experiment_template("nonexistent_template")


# ---------------------------------------------------------------------------
# Primitive 4: select_discriminating_experiment
# ---------------------------------------------------------------------------


def test_select_discriminating_experiment_zero_llm_max_pairs_min_cost() -> None:
    hypotheses = [
        {
            "hyp_id": "H1",
            "statement": "Cache key ignores content hash",
            "predictions": {
                "exp_noop": {"ok": True},
                "exp_llm_perfect": "branch_1",
                "exp_split_two_expensive": {"b": 2, "a": 1},
                "exp_split_two_cheap": {"a": 1, "b": 2},
                "exp_split_three_local": "bucket_a",
            },
        },
        {
            "hyp_id": "H2",
            "statement": "Parser strips leading comments incorrectly",
            "predictions": {
                "exp_noop": {"ok": True},
                "exp_llm_perfect": "branch_2",
                "exp_split_two_expensive": {"a": 1, "b": 2},
                "exp_split_two_cheap": {"b": 2, "a": 1},
                "exp_split_three_local": "bucket_b",
            },
        },
        {
            "hyp_id": "H3",
            "statement": "Commit skipped on early return",
            "predictions": {
                "exp_noop": {"ok": True},
                "exp_llm_perfect": "branch_3",
                "exp_split_two_expensive": {"a": 9, "b": 9},
                "exp_split_two_cheap": {"b": 9, "a": 9},
                "exp_split_three_local": "bucket_c",
            },
        },
        {
            "hyp_id": "H_REFUTED",
            "status": "refuted",
            "statement": "Already eliminated hypothesis",
            "predictions": {
                "exp_noop": {"ok": False},  # must be ignored since refuted
            },
        },
    ]

    candidates = [
        {"exp_id": "exp_noop", "description": "Cannot separate active hypotheses", "cost": 0.1},
        {"exp_id": "exp_llm_perfect", "description": "LLM probe", "cost": 0.2, "requires_llm": True},
        {"exp_id": "exp_split_two_expensive", "description": "2-way local high cost", "cost": 5.0},
        {"exp_id": "exp_split_two_cheap", "description": "2-way local low cost", "cost": 0.5},
        {"exp_id": "exp_split_three_local", "description": "3-way local probe", "cost": 2.0},
    ]

    result = select_discriminating_experiment(hypotheses, candidates)
    assert result["active_hypotheses_count"] == 3
    assert result["selected"] is not None
    assert result["selected"]["exp_id"] == "exp_split_three_local"
    assert result["selected"]["requires_llm"] is False
    assert result["selected"]["distinguished_pairs"] == 3
    assert result["selected"]["total_pairs"] == 3
    assert math.isclose(result["selected"]["discrimination_ratio"], 1.0)
    assert math.isclose(result["selected"]["split_entropy"], math.log2(3))

    ranked_ids = [c["exp_id"] for c in result["ranked_candidates"]]
    # exp_noop excluded (distinguished_pairs == 0 among active hypotheses)
    assert "exp_noop" not in ranked_ids
    assert "exp_noop" in result["filtered_out_exp_ids"]
    # Zero-LLM candidates ranked before LLM candidate; higher pairs before lower; lower cost before higher
    assert ranked_ids == [
        "exp_split_three_local",
        "exp_split_two_cheap",
        "exp_split_two_expensive",
        "exp_llm_perfect",
    ]

    # Verify skewed 2-vs-1 split metrics on exp_split_two_cheap
    cheap_two = result["ranked_candidates"][1]
    assert cheap_two["distinguished_pairs"] == 2
    assert math.isclose(cheap_two["discrimination_ratio"], 2.0 / 3.0)
    expected_entropy = -((2 / 3) * math.log2(2 / 3) + (1 / 3) * math.log2(1 / 3))
    assert math.isclose(cheap_two["split_entropy"], expected_entropy)


def test_select_discriminating_experiment_prefers_zero_llm_over_higher_split_llm() -> None:
    hypotheses = [
        {"hyp_id": "H1", "statement": "A", "predictions": {"local": "x", "llm": "1"}},
        {"hyp_id": "H2", "statement": "B", "predictions": {"local": "x", "llm": "2"}},
        {"hyp_id": "H3", "statement": "C", "predictions": {"local": "y", "llm": "3"}},
    ]
    candidates = [
        {"exp_id": "llm", "cost": 0.1, "requires_llm": True},
        {"exp_id": "local", "cost": 3.0, "requires_llm": False},
    ]
    result = select_discriminating_experiment(hypotheses, candidates)
    assert result["selected"] is not None
    assert result["selected"]["exp_id"] == "local"
    assert [c["exp_id"] for c in result["ranked_candidates"]] == ["local", "llm"]


def test_select_discriminating_experiment_tie_break_and_none_case() -> None:
    hypotheses = [
        {"hyp_id": "H1", "statement": "A", "predictions": {"exp_b": 1, "exp_a": 1, "exp_same": "x"}},
        {"hyp_id": "H2", "statement": "B", "predictions": {"exp_b": 2, "exp_a": 2, "exp_same": "x"}},
    ]
    tie_res = select_discriminating_experiment(
        hypotheses,
        [
            {"exp_id": "exp_b", "cost": 1.0},
            {"exp_id": "exp_a", "cost": 1.0},
        ],
    )
    assert tie_res["selected"] is not None
    assert tie_res["selected"]["exp_id"] == "exp_a"

    none_res = select_discriminating_experiment(
        hypotheses,
        [{"exp_id": "exp_same", "cost": 0.5}],
    )
    assert none_res["selected"] is None
    assert none_res["reason"] == "no_discriminating_experiment"
    assert none_res["ranked_candidates"] == []
    assert none_res["active_hypotheses_count"] == 2

    # Missing prediction does not falsely inflate distinguished pairs
    missing_pred_res = select_discriminating_experiment(
        [
            {"hyp_id": "H1", "statement": "A", "predictions": {"exp_partial": "yes"}},
            {"hyp_id": "H2", "statement": "B", "predictions": {}},
        ],
        [{"exp_id": "exp_partial"}],
    )
    assert missing_pred_res["selected"] is None
    assert missing_pred_res["reason"] == "no_discriminating_experiment"


# ---------------------------------------------------------------------------
# Ledger updater: update_hypotheses_from_observation & multi-round convergence
# ---------------------------------------------------------------------------


def test_multi_round_observation_updates_to_reverse_check_and_full_refutation() -> None:
    initial_hypotheses = [
        {
            "hyp_id": "H1",
            "statement": "Prefix whitelist drops commented SQL",
            "predictions": {"exp_comment": "misclassified", "exp_cache": "clean"},
        },
        {
            "hyp_id": "H2",
            "statement": "Stale cache served without hash check",
            "predictions": {"exp_comment": "misclassified", "exp_cache": "stale"},
        },
        {
            "hyp_id": "H3",
            "statement": "Disk write skipped silently",
            "predictions": {"exp_comment": "ok", "exp_cache": "clean"},
        },
    ]
    original_snapshot = json.dumps(initial_hypotheses, sort_keys=True)

    candidates = [
        {"exp_id": "exp_comment", "cost": 1.0, "requires_llm": False},
        {"exp_id": "exp_cache", "cost": 1.5, "requires_llm": False},
    ]

    # Round 1: select cheapest discriminating experiment (both split 2 pairs; exp_comment costs less)
    pick1 = select_discriminating_experiment(initial_hypotheses, candidates)
    assert pick1["selected"] is not None
    assert pick1["selected"]["exp_id"] == "exp_comment"

    round1 = update_hypotheses_from_observation(
        initial_hypotheses,
        exp_id="exp_comment",
        observed_outcome="misclassified",
    )
    # Input list must not be mutated
    assert json.dumps(initial_hypotheses, sort_keys=True) == original_snapshot
    assert round1["refuted_ids"] == ["H3"]
    assert round1["remaining_active_ids"] == ["H1", "H2"]
    assert round1["next_action"] == "run_next_discriminating_experiment"
    h3_r1 = next(h for h in round1["hypotheses"] if h["hyp_id"] == "H3")
    assert h3_r1["status"] == "refuted"
    assert h3_r1["refuted_by"] == "exp_comment"

    # Round 2: exp_comment no longer discriminates {H1, H2}; exp_cache is chosen
    pick2 = select_discriminating_experiment(round1["hypotheses"], candidates)
    assert pick2["selected"] is not None
    assert pick2["selected"]["exp_id"] == "exp_cache"
    assert pick2["active_hypotheses_count"] == 2
    assert "exp_comment" in pick2["filtered_out_exp_ids"]

    round2 = update_hypotheses_from_observation(
        round1["hypotheses"],
        exp_id="exp_cache",
        observed_outcome="clean",
    )
    assert round2["refuted_ids"] == ["H2"]
    assert round2["remaining_active_ids"] == ["H1"]
    assert round2["next_action"] == "run_reverse_check"

    # Prior refutation provenance on H3 is preserved
    h3_r2 = next(h for h in round2["hypotheses"] if h["hyp_id"] == "H3")
    h2_r2 = next(h for h in round2["hypotheses"] if h["hyp_id"] == "H2")
    assert h3_r2["refuted_by"] == "exp_comment"
    assert h2_r2["status"] == "refuted"
    assert h2_r2["refuted_by"] == "exp_cache"

    # Only 1 active hypothesis left -> no further discriminating experiment
    pick3 = select_discriminating_experiment(round2["hypotheses"], candidates)
    assert pick3["selected"] is None
    assert pick3["reason"] == "no_discriminating_experiment"
    assert pick3["active_hypotheses_count"] == 1

    # Boundary: all remaining hypotheses refuted -> form_new_hypothesis
    all_refuted = update_hypotheses_from_observation(
        round2["hypotheses"],
        exp_id="exp_cache",
        observed_outcome="unexpected_crash",
    )
    assert all_refuted["refuted_ids"] == ["H1"]
    assert all_refuted["remaining_active_ids"] == []
    assert all_refuted["next_action"] == "form_new_hypothesis"


def test_observation_update_explicit_none_vs_missing_prediction() -> None:
    hyps = [
        {"hyp_id": "H_NONE", "statement": "Predicts None", "predictions": {"e1": None}},
        {"hyp_id": "H_UNSPEC", "statement": "No prediction for e1", "predictions": {}},
    ]
    res = update_hypotheses_from_observation(hyps, exp_id="e1", observed_outcome="non_null")
    assert res["refuted_ids"] == ["H_NONE"]
    assert res["remaining_active_ids"] == ["H_UNSPEC"]
    assert res["next_action"] == "run_reverse_check"


# ---------------------------------------------------------------------------
# Hygiene / stdlib-only & Incident DNA immunity verification
# ---------------------------------------------------------------------------


def test_experiment_planner_is_pure_stdlib_and_dna_clean() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    mod_path = repo_root / "src" / "agentbisect" / "experiment_planner.py"
    tree = ast.parse(mod_path.read_text(encoding="utf-8"))
    allowed_imports = {"__future__", "collections", "copy", "json", "math", "typing"}
    found_imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found_imports.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            found_imports.add(node.module.split(".")[0])
    assert found_imports <= allowed_imports

    dna_report = scan_repo_with_dna(repo_root)
    assert dna_report["matched_count"] == 0
