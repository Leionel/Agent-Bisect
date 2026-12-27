"""Domain-agnostic autonomous experiment design primitives and hypothesis discrimination.

Pure Python 3.12 standard library (zero third-party dependencies, zero target-repo specialization).
Implements four core experimental primitives plus a hypothesis ledger updater:

1. Claim vs. real artifact reconciliation (`verify_claim_vs_artifact`)
2. Metamorphic equivalence variant generation & invariance checking
   (`generate_metamorphic_variants`, `check_metamorphic_invariance`)
3. Structured experiment template planning (`plan_experiment_template`)
4. Minimum-cost competing-hypothesis discrimination (`select_discriminating_experiment`)
5. Observation-driven hypothesis falsification (`update_hypotheses_from_observation`)
"""
from __future__ import annotations

from collections import defaultdict
import copy
import json
import math
from typing import Any

EXPERIMENT_TEMPLATES: tuple[str, ...] = (
    "claim_vs_artifact",
    "metamorphic_invariance",
    "cache_or_state_isolation",
    "differential_candidate_probe",
)

_SUPPORTED_METAMORPHIC_KINDS = frozenset({"auto", "sql", "json", "mapping", "text"})

_SQLITE_WRAPPER_META_KEYS = frozenset({
    "tables",
    "path",
    "db_path",
    "database",
    "file",
    "sha256",
    "size_bytes",
    "metadata",
})

_SQL_SELECT_FOLLOWERS = frozenset({
    "FROM",
    "WHERE",
    "UNION",
    "LIMIT",
    "AS",
    "GROUP",
    "ORDER",
    "JOIN",
    "HAVING",
    "DISTINCT",
})
_SQL_WITH_FOLLOWERS = frozenset({
    "AS",
    "RECURSIVE",
    "SELECT",
    "INSERT",
    "UPDATE",
    "DELETE",
    "REPLACE",
})
_SQL_DDL_FOLLOWERS = frozenset({
    "TABLE",
    "INDEX",
    "VIEW",
    "TRIGGER",
    "DATABASE",
    "SCHEMA",
    "TEMP",
    "TEMPORARY",
    "UNIQUE",
    "VIRTUAL",
})
_SQL_STANDALONE_STARTERS = frozenset({"PRAGMA", "EXPLAIN", "VACUUM", "TRUNCATE"})


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (set, frozenset)):
        return sorted((repr(item) for item in obj))
    return repr(obj)


def _canonicalize(value: Any) -> str:
    """Serialize any Python value into a deterministic canonical string."""
    try:
        return json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            default=_json_default,
        )
    except TypeError:
        return json.dumps(repr(value), ensure_ascii=False)


def _extract_sqlite_tables(snapshot: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize either a raw {table: state} mapping or a {'path', 'tables': {...}} record."""
    if not snapshot:
        return {}
    tables_val = snapshot.get("tables")
    if isinstance(tables_val, dict):
        keys = set(snapshot.keys())
        if len(keys) == 1 or keys <= _SQLITE_WRAPPER_META_KEYS or "path" in keys or "db_path" in keys:
            return {str(k): v for k, v in tables_val.items()}
    return {str(k): v for k, v in snapshot.items()}


def verify_claim_vs_artifact(
    *,
    claimed_success: bool,
    before_files: dict[str, str],
    after_files: dict[str, str],
    before_sqlite: dict[str, Any] | None = None,
    after_sqlite: dict[str, Any] | None = None,
    expected_write: bool = True,
) -> dict[str, Any]:
    """Reconcile a claimed outcome against before/after file hash and SQLite snapshots."""
    before_map = {str(k): str(v) for k, v in (before_files or {}).items()}
    after_map = {str(k): str(v) for k, v in (after_files or {}).items()}

    files_added = sorted(path for path in after_map if path not in before_map)
    files_deleted = sorted(path for path in before_map if path not in after_map)
    files_modified = sorted(
        path for path in before_map if path in after_map and before_map[path] != after_map[path]
    )

    before_tables = _extract_sqlite_tables(before_sqlite)
    after_tables = _extract_sqlite_tables(after_sqlite)
    sqlite_changed_tables: list[str] = []
    for table in sorted(before_tables.keys() | after_tables.keys()):
        if table not in before_tables or table not in after_tables:
            sqlite_changed_tables.append(table)
        elif _canonicalize(before_tables[table]) != _canonicalize(after_tables[table]):
            sqlite_changed_tables.append(table)

    artifact_changed = bool(
        files_added or files_modified or files_deleted or sqlite_changed_tables
    )

    claimed = bool(claimed_success)
    expect_write = bool(expected_write)

    if expect_write and claimed and not artifact_changed:
        verdict = "silent_no_effect"
        mismatch = True
        summary = (
            "Operation claimed success with expected write, but no file or SQLite artifact changed."
        )
    elif not expect_write and artifact_changed:
        verdict = "unexpected_write"
        mismatch = True
        summary = "A read-only operation mutated file or SQLite artifacts."
    elif (not claimed) and artifact_changed:
        verdict = "unreported_side_effect"
        mismatch = True
        summary = (
            "Operation reported failure, yet real file or SQLite artifacts were mutated."
        )
    else:
        verdict = "consistent"
        mismatch = False
        summary = "Claimed outcome is consistent with observed file and SQLite artifact state."

    return {
        "claimed_success": claimed,
        "expected_write": expect_write,
        "files_added": files_added,
        "files_modified": files_modified,
        "files_deleted": files_deleted,
        "sqlite_changed_tables": sqlite_changed_tables,
        "artifact_changed": artifact_changed,
        "verdict": verdict,
        "mismatch": mismatch,
        "summary": summary,
    }


def _strip_leading_sql_comments(text: str) -> str:
    """Strip leading whitespace and SQL line/block comments without regex."""
    s = text
    while True:
        s = s.lstrip()
        if s.startswith("--"):
            nl = s.find("\n")
            if nl == -1:
                return ""
            s = s[nl + 1 :]
        elif s.startswith("/*"):
            end = s.find("*/", 2)
            if end == -1:
                return ""
            s = s[end + 2 :]
        else:
            return s


def _looks_like_sql(text: str) -> bool:
    """Heuristically detect SQL statements while avoiding ordinary prose false positives."""
    cleaned = _strip_leading_sql_comments(text)
    if not cleaned:
        return False

    raw_tokens = cleaned.split()
    tokens = [tok.strip("();,").upper() for tok in raw_tokens if tok.strip("();,")]
    if not tokens:
        return False

    first = tokens[0]
    rest = set(tokens[1:])

    if first in _SQL_STANDALONE_STARTERS:
        return True
    if first == "SELECT":
        if len(tokens) < 2:
            return False
        second = raw_tokens[1].strip(";,")
        return (
            second == "*"
            or second.lstrip("+-").isdigit()
            or bool(rest & _SQL_SELECT_FOLLOWERS)
            or "(" in cleaned
            or ";" in cleaned
            or "," in cleaned
        )
    if first == "INSERT":
        return "INTO" in rest or (len(tokens) >= 2 and tokens[1] == "OR")
    if first == "REPLACE":
        return "INTO" in rest
    if first == "UPDATE":
        return "SET" in rest
    if first == "DELETE":
        return "FROM" in rest
    if first == "WITH":
        return bool(rest & _SQL_WITH_FOLLOWERS)
    if first in {"CREATE", "ALTER", "DROP"}:
        return bool(rest & _SQL_DDL_FOLLOWERS)
    return False


def _looks_like_json_string(text: str) -> bool:
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return False
    try:
        parsed = json.loads(stripped)
    except (ValueError, TypeError):
        return False
    return isinstance(parsed, (dict, list))


def _expand_unquoted_whitespace(sql: str) -> str:
    """Expand whitespace runs outside single/double-quoted literals to two spaces."""
    out: list[str] = []
    in_single = False
    in_double = False
    changed = False
    i = 0
    n = len(sql)

    while i < n:
        ch = sql[i]
        if in_single:
            out.append(ch)
            if ch == "'":
                if i + 1 < n and sql[i + 1] == "'":
                    out.append(sql[i + 1])
                    i += 2
                    continue
                in_single = False
            i += 1
            continue
        if in_double:
            out.append(ch)
            if ch == '"':
                if i + 1 < n and sql[i + 1] == '"':
                    out.append(sql[i + 1])
                    i += 2
                    continue
                in_double = False
            i += 1
            continue

        if ch == "'":
            in_single = True
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            out.append(ch)
            i += 1
            continue
        if ch in (" ", "\t"):
            start = i
            while i < n and sql[i] in (" ", "\t"):
                i += 1
            run = sql[start:i]
            out.append(run + " ")
            changed = True
            continue

        out.append(ch)
        i += 1

    result = "".join(out)
    if not changed:
        return f"  {sql}  "
    return result


def _reverse_dict_keys_recursive(obj: Any) -> Any:
    if isinstance(obj, dict):
        items = list(obj.items())
        return {k: _reverse_dict_keys_recursive(v) for k, v in reversed(items)}
    if isinstance(obj, list):
        return [_reverse_dict_keys_recursive(item) for item in obj]
    return copy.deepcopy(obj)


def _resolve_metamorphic_kind(value: Any, kind: str) -> str:
    normalized = str(kind or "auto").strip().lower()
    if normalized not in _SUPPORTED_METAMORPHIC_KINDS:
        raise ValueError(
            f"Unsupported metamorphic kind: {kind!r}. Supported: {sorted(_SUPPORTED_METAMORPHIC_KINDS)}"
        )
    if normalized != "auto":
        return normalized
    if isinstance(value, dict):
        return "mapping"
    if isinstance(value, str):
        if _looks_like_json_string(value):
            return "json"
        if _looks_like_sql(value):
            return "sql"
        return "text"
    return "text"


def generate_metamorphic_variants(
    value: Any,
    *,
    kind: str = "auto",
) -> list[dict[str, Any]]:
    """Generate domain-agnostic semantics-preserving metamorphic perturbation variants."""
    resolved = _resolve_metamorphic_kind(value, kind)

    if resolved == "sql":
        raw = str(value)
        return [
            {
                "variant_id": "sql_block_comment",
                "transform": "leading_block_comment",
                "value": f"/* noop */ {raw}",
                "rationale": "A leading SQL block comment should not alter query classification or execution semantics.",
            },
            {
                "variant_id": "sql_line_comment",
                "transform": "leading_line_comment",
                "value": f"-- noop\n{raw}",
                "rationale": "A leading SQL line comment should not alter query classification or execution semantics.",
            },
            {
                "variant_id": "sql_leading_indent",
                "transform": "leading_newline_indent",
                "value": f"\n    {raw}",
                "rationale": "Leading newlines and indentation should be ignored by SQL parsers and routers.",
            },
            {
                "variant_id": "sql_extra_whitespace",
                "transform": "extra_whitespace",
                "value": _expand_unquoted_whitespace(raw),
                "rationale": "Extra whitespace between unquoted SQL tokens should preserve statement meaning.",
            },
        ]

    if resolved == "json":
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except (ValueError, TypeError) as exc:
                raise ValueError("Value is not valid JSON for kind='json'") from exc
        else:
            parsed = copy.deepcopy(value)

        reversed_obj = _reverse_dict_keys_recursive(parsed)
        return [
            {
                "variant_id": "json_reversed_keys",
                "transform": "reversed_key_order",
                "value": json.dumps(reversed_obj, ensure_ascii=False),
                "rationale": "JSON object member order is unordered; reversing keys should preserve parsed semantics.",
            },
            {
                "variant_id": "json_pretty_multiline",
                "transform": "pretty_multiline_indent",
                "value": json.dumps(parsed, indent=2, ensure_ascii=False),
                "rationale": "Pretty-printing JSON with multiline indentation should not alter parsed meaning.",
            },
            {
                "variant_id": "json_compact_sorted",
                "transform": "compact_sorted_keys",
                "value": json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
                "rationale": "Compact JSON with sorted keys and no inter-token spaces should parse identically.",
            },
        ]

    if resolved == "mapping":
        if not isinstance(value, dict):
            raise ValueError("kind='mapping' requires a dict value")
        return [
            {
                "variant_id": "mapping_reversed_keys",
                "transform": "reversed_key_order",
                "value": _reverse_dict_keys_recursive(value),
                "rationale": "Dictionary key insertion order should not change key-based lookup behavior.",
            },
            {
                "variant_id": "mapping_shallow_copy",
                "transform": "shallow_copy",
                "value": dict(value),
                "rationale": "A distinct shallow copy with equal items should not trigger object-identity drift.",
            },
        ]

    # resolved == "text"
    raw = str(value)
    return [
        {
            "variant_id": "text_surrounding_blank_lines",
            "transform": "leading_trailing_blank_lines",
            "value": f"\n{raw}\n",
            "rationale": "Harmless leading and trailing blank lines should preserve normalized text behavior.",
        },
        {
            "variant_id": "text_trailing_whitespace",
            "transform": "trailing_whitespace",
            "value": f"{raw}   ",
            "rationale": "Appending harmless trailing spaces should not alter trimmed or tokenized text handling.",
        },
        {
            "variant_id": "text_leading_whitespace",
            "transform": "leading_whitespace",
            "value": f"   {raw}",
            "rationale": "Prepending harmless leading spaces should not alter trimmed text parsing.",
        },
    ]


def check_metamorphic_invariance(
    baseline_output: Any,
    variant_outputs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compare variant execution outputs against baseline_output to detect invariance drift."""
    baseline_canon = _canonicalize(baseline_output)
    violating_variants: list[dict[str, Any]] = []
    consistent_variants: list[dict[str, Any]] = []

    for idx, item in enumerate(variant_outputs):
        record = copy.deepcopy(item)
        variant_id = str(record.get("variant_id", f"variant_{idx}"))
        transform = str(record.get("transform", "unknown"))
        record["variant_id"] = variant_id
        record["transform"] = transform
        output = record.get("output")
        if _canonicalize(output) == baseline_canon:
            consistent_variants.append(record)
        else:
            violating_variants.append(record)

    minimal_violating_variant: dict[str, Any] | None = None
    if violating_variants:
        if all("value" in v for v in violating_variants):
            minimal_violating_variant = copy.deepcopy(
                min(
                    enumerate(violating_variants),
                    key=lambda pair: (len(_canonicalize(pair[1]["value"])), pair[0]),
                )[1]
            )
        else:
            minimal_violating_variant = copy.deepcopy(violating_variants[0])

    return {
        "baseline_output": copy.deepcopy(baseline_output),
        "total_variants": len(variant_outputs),
        "invariance_violated": bool(violating_variants),
        "violating_variants": violating_variants,
        "consistent_variants": consistent_variants,
        "minimal_violating_variant": minimal_violating_variant,
    }


def plan_experiment_template(
    template: str,
    *,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a deterministic, domain-agnostic structured experiment plan sheet."""
    if not isinstance(template, str) or template not in EXPERIMENT_TEMPLATES:
        raise ValueError(
            f"Unsupported experiment template: {template!r}. Supported: {list(EXPERIMENT_TEMPLATES)}"
        )

    ctx = copy.deepcopy(context) if context is not None else {}
    target = str(ctx.get("target", "subject_under_test"))

    if template == "claim_vs_artifact":
        return {
            "template": "claim_vs_artifact",
            "goal": (
                f"Reconcile claimed execution status of '{target}' against real before/after "
                "filesystem and SQLite artifact snapshots."
            ),
            "control_setup": {
                "description": "Capture clean pre-operation file hashes and read-only SQLite table snapshots.",
                "expected_write": bool(ctx.get("expected_write", True)),
                "artifact_scope": copy.deepcopy(ctx.get("artifact_scope", ["files", "sqlite"])),
            },
            "intervention_setup": {
                "description": (
                    "Execute the target operation once, record claimed_success, reopen storage handles, "
                    "and capture post-operation file hashes and SQLite table snapshots."
                ),
                "operation": copy.deepcopy(ctx.get("operation", target)),
            },
            "observations": [
                "claimed_success and returned status payload",
                "files_added, files_modified, files_deleted from before/after file hash snapshots",
                "sqlite_changed_tables from before/after read-only SQLite snapshots",
                "reconciliation verdict (consistent | silent_no_effect | unreported_side_effect) and mismatch flag",
            ],
            "falsification_rule": (
                "Falsify the claimed outcome if expected_write=True and claimed_success=True with "
                "artifact_changed=False (silent_no_effect), or if claimed_success=False with "
                "artifact_changed=True (unreported_side_effect)."
            ),
            "reverse_check_rule": (
                "Re-run after applying the minimal fix to the implicated write/commit or error-handling path "
                "and verify verdict == 'consistent' and mismatch == False."
            ),
            "requires_llm": False,
            "context": ctx,
        }

    if template == "metamorphic_invariance":
        return {
            "template": "metamorphic_invariance",
            "goal": (
                f"Verify whether '{target}' preserves output and side-effect invariance across "
                "semantics-preserving input perturbations."
            ),
            "control_setup": {
                "description": "Execute the target on the unmodified baseline input in a clean state.",
                "input_kind": str(ctx.get("kind", "auto")),
                "has_baseline_input": "input" in ctx,
            },
            "intervention_setup": {
                "description": (
                    "Generate semantics-preserving variants (comments, whitespace, key order, formatting) "
                    "and execute each variant under identical clean preconditions."
                ),
                "variant_generator": "generate_metamorphic_variants",
            },
            "observations": [
                "canonicalized baseline_output",
                "per-variant output and execution status",
                "invariance_violated flag, violating_variants, and minimal_violating_variant",
            ],
            "falsification_rule": (
                "Falsify parser/router invariance if any semantics-preserving metamorphic variant produces "
                "a canonically different output or side effect from baseline_output."
            ),
            "reverse_check_rule": (
                "Normalize or structurally parse the input before branching/dispatching and confirm all "
                "previously violating variants match baseline_output (invariance_violated == False)."
            ),
            "requires_llm": False,
            "context": ctx,
        }

    if template == "cache_or_state_isolation":
        return {
            "template": "cache_or_state_isolation",
            "goal": (
                f"Isolate whether '{target}' failure is caused by stale/corrupted persisted or cached state "
                "versus stateless code logic."
            ),
            "control_setup": {
                "description": (
                    "Execute the operation in a clean cold directory/state store with zero pre-existing "
                    "cache or residual state artifacts."
                ),
                "state_scope": copy.deepcopy(ctx.get("state_scope", "isolated_cold_dir")),
            },
            "intervention_setup": {
                "description": (
                    "Seed warm, stale, truncated, or post-failure residual state under identical input "
                    "parameters and re-execute the same operation."
                ),
                "perturbation": copy.deepcopy(
                    ctx.get("perturbation", "warm_stale_or_partial_state")
                ),
            },
            "observations": [
                "output, status, and artifacts produced in cold clean state",
                "output, status, cache-hit decision, and artifacts produced in warm/stale state",
                "delta between cold and warm execution outcomes",
            ],
            "falsification_rule": (
                "Falsify state-independence if cold clean execution and warm/stale execution diverge "
                "on identical input."
            ),
            "reverse_check_rule": (
                "Invalidate/clear the implicated state artifact or enforce content-hash freshness checks "
                "and verify warm execution reproduces the cold clean outcome."
            ),
            "requires_llm": False,
            "context": ctx,
        }

    # template == "differential_candidate_probe"
    return {
        "template": "differential_candidate_probe",
        "goal": (
            f"Discriminate competing hypotheses or candidate implementations for '{target}' via "
            "paired differential probing on identical inputs."
        ),
        "control_setup": {
            "description": "Pin shared deterministic probe inputs and clean initial state for the reference baseline.",
            "candidates": copy.deepcopy(ctx.get("candidates", [])),
        },
        "intervention_setup": {
            "description": (
                "Execute each candidate or hypothesis probe against the exact same pinned input set and "
                "clean state, bucketing canonicalized outcomes."
            ),
            "probe_selection": "select_discriminating_experiment",
        },
        "observations": [
            "per-candidate canonicalized output, error class, and artifact diff",
            "partition of competing hypotheses by predicted vs observed outcome bucket",
            "exact input(s) exhibiting differential divergence",
        ],
        "falsification_rule": (
            "Falsify every active hypothesis whose predicted outcome bucket disagrees with the "
            "observed differential probe outcome."
        ),
        "reverse_check_rule": (
            "Apply the surviving hypothesis's minimal targeted fix (or toggle the implicated branch) "
            "and confirm the differential discrepancy disappears across all probe cases."
        ),
        "requires_llm": False,
        "context": ctx,
    }


def _compute_partition_metrics(
    active_hypotheses: list[dict[str, Any]],
    exp_id: str,
) -> tuple[int, int, float, float, dict[str, list[str]]]:
    """Compute distinguished pair count, total pairs, ratio, base-2 split entropy, and buckets."""
    m = len(active_hypotheses)
    total_pairs = m * (m - 1) // 2

    buckets: dict[str, list[str]] = defaultdict(list)
    for hyp in active_hypotheses:
        predictions = hyp.get("predictions")
        if not isinstance(predictions, dict) or exp_id not in predictions:
            continue
        bucket_key = _canonicalize(predictions[exp_id])
        buckets[bucket_key].append(str(hyp["hyp_id"]))

    sizes = [len(ids) for ids in buckets.values()]
    distinguished_pairs = 0
    for i in range(len(sizes)):
        for j in range(i + 1, len(sizes)):
            distinguished_pairs += sizes[i] * sizes[j]

    discrimination_ratio = (
        float(distinguished_pairs) / float(total_pairs) if total_pairs > 0 else 0.0
    )

    n_predicted = sum(sizes)
    if n_predicted <= 0 or len(sizes) <= 1:
        split_entropy = 0.0
    else:
        split_entropy = -sum(
            (count / n_predicted) * math.log2(count / n_predicted)
            for count in sizes
            if count > 0
        )

    ordered_buckets = {k: list(v) for k, v in sorted(buckets.items())}
    return (
        distinguished_pairs,
        total_pairs,
        discrimination_ratio,
        split_entropy,
        ordered_buckets,
    )


def select_discriminating_experiment(
    hypotheses: list[dict[str, Any]],
    candidate_experiments: list[dict[str, Any]],
) -> dict[str, Any]:
    """Select the optimal next experiment: zero-LLM first, max distinguished pairs, min cost."""
    active_hypotheses = [
        h for h in hypotheses if str(h.get("status", "active")).lower() != "refuted"
    ]
    m = len(active_hypotheses)
    total_pairs = m * (m - 1) // 2

    ranked_candidates: list[dict[str, Any]] = []
    filtered_out_exp_ids: list[str] = []

    for cand in candidate_experiments:
        exp_id = str(cand["exp_id"])
        description = str(cand.get("description", ""))
        cost = float(cand.get("cost", 1.0))
        requires_llm = bool(cand.get("requires_llm", False))

        (
            distinguished_pairs,
            cand_total_pairs,
            discrimination_ratio,
            split_entropy,
            outcome_buckets,
        ) = _compute_partition_metrics(active_hypotheses, exp_id)

        if distinguished_pairs == 0:
            filtered_out_exp_ids.append(exp_id)
            continue

        ranked_candidates.append(
            {
                "exp_id": exp_id,
                "description": description,
                "cost": cost,
                "requires_llm": requires_llm,
                "distinguished_pairs": distinguished_pairs,
                "total_pairs": cand_total_pairs,
                "discrimination_ratio": discrimination_ratio,
                "split_entropy": split_entropy,
                "outcome_buckets": outcome_buckets,
            }
        )

    ranked_candidates.sort(
        key=lambda item: (
            bool(item["requires_llm"]),
            -int(item["distinguished_pairs"]),
            float(item["cost"]),
            str(item["exp_id"]),
        )
    )

    if not ranked_candidates:
        return {
            "selected": None,
            "reason": "no_discriminating_experiment",
            "ranked_candidates": [],
            "filtered_out_exp_ids": filtered_out_exp_ids,
            "active_hypotheses_count": m,
            "total_pairs": total_pairs,
        }

    return {
        "selected": copy.deepcopy(ranked_candidates[0]),
        "reason": "selected",
        "ranked_candidates": ranked_candidates,
        "filtered_out_exp_ids": filtered_out_exp_ids,
        "active_hypotheses_count": m,
        "total_pairs": total_pairs,
    }


def update_hypotheses_from_observation(
    hypotheses: list[dict[str, Any]],
    *,
    exp_id: str,
    observed_outcome: Any,
) -> dict[str, Any]:
    """Deep-copy hypothesis ledger, refute conflicting predictions, and recommend next action."""
    updated = copy.deepcopy(hypotheses)
    observed_canon = _canonicalize(observed_outcome)
    exp_key = str(exp_id)

    refuted_ids: list[str] = []
    all_refuted_ids: list[str] = []
    remaining_active_ids: list[str] = []

    for hyp in updated:
        hyp_id = str(hyp["hyp_id"])
        status = str(hyp.get("status", "active")).lower()
        if status == "refuted":
            all_refuted_ids.append(hyp_id)
            continue

        predictions = hyp.get("predictions")
        if isinstance(predictions, dict) and exp_key in predictions:
            predicted_canon = _canonicalize(predictions[exp_key])
            if predicted_canon != observed_canon:
                hyp["status"] = "refuted"
                hyp["refuted_by"] = exp_key
                refuted_ids.append(hyp_id)
                all_refuted_ids.append(hyp_id)
                continue

        if "status" not in hyp or not hyp["status"]:
            hyp["status"] = "active"
        remaining_active_ids.append(hyp_id)

    remaining_count = len(remaining_active_ids)
    if remaining_count == 1:
        next_action = "run_reverse_check"
    elif remaining_count == 0:
        next_action = "form_new_hypothesis"
    else:
        next_action = "run_next_discriminating_experiment"

    return {
        "exp_id": exp_key,
        "observed_outcome": copy.deepcopy(observed_outcome),
        "hypotheses": updated,
        "refuted_ids": refuted_ids,
        "all_refuted_ids": all_refuted_ids,
        "remaining_active_ids": remaining_active_ids,
        "next_action": next_action,
    }


__all__ = [
    "EXPERIMENT_TEMPLATES",
    "verify_claim_vs_artifact",
    "generate_metamorphic_variants",
    "check_metamorphic_invariance",
    "plan_experiment_template",
    "select_discriminating_experiment",
    "update_hypotheses_from_observation",
]
