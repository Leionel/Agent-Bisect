"""Domain-agnostic counterfactual operators and L1->L3 verification planner.

Pure Python standard library (zero openJiuwen import).
Converts static L1 RepoProfile findings (drift suspects, tool schemas, state files)
into an ordered, reviewable queue of reusable counterfactual operators for L3/L4.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .artifacts import inspect_container
from .runs import diff_trees, snapshot_tree

OPERATOR_KINDS = frozenset({
    "cold_vs_warm_state",
    "bool_param_flip",
    "non_interference",
    "metamorphic_scale",
    "artifact_deep_scan",
})


@dataclass
class CounterfactualOperator:
    """Structured specification for one reusable counterfactual test operator."""

    op_id: str
    kind: str
    target: str
    rationale: str
    expected_invariant: str
    params: dict[str, Any] = field(default_factory=dict)
    priority: int = 50
    source_suspect_id: str = ""

    def __post_init__(self) -> None:
        if self.kind not in OPERATOR_KINDS:
            raise ValueError(f"Unsupported operator kind: {self.kind!r}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def op_cold_vs_warm_state(
    state_paths: list[str],
    *,
    rationale: str = "Compare execution retaining prior state against a clean state reset.",
    op_id: str = "op-cold-vs-warm",
    source_suspect_id: str = "",
) -> CounterfactualOperator:
    """Operator targeting stale-cache or cross-session state contamination."""
    clean_paths = [str(p) for p in state_paths if str(p).strip()]
    return CounterfactualOperator(
        op_id=op_id,
        kind="cold_vs_warm_state",
        target=", ".join(clean_paths[:3]) if clean_paths else "workspace_state",
        rationale=rationale,
        expected_invariant="Final delivery output on updated input must match clean-state control.",
        params={"state_paths": clean_paths, "modes": ["warm_retained", "cold_clean"]},
        priority=10,
        source_suspect_id=source_suspect_id,
    )


def op_bool_param_flip(
    tool_name: str,
    param_name: str,
    default_value: bool = True,
    *,
    rationale: str = "",
    op_id: str = "",
    source_suspect_id: str = "",
) -> CounterfactualOperator:
    """Operator flipping a single boolean tool parameter with reverse-check requirement."""
    flipped = not bool(default_value)
    return CounterfactualOperator(
        op_id=op_id or f"op-flip-{tool_name}-{param_name}",
        kind="bool_param_flip",
        target=f"{tool_name}.{param_name}",
        rationale=rationale or f"Flip boolean parameter {tool_name}.{param_name} from {default_value} to {flipped}.",
        expected_invariant=(
            f"Flipping {param_name}={flipped} eliminates divergence and restoring "
            f"{param_name}={default_value} reproduces the original defect."
        ),
        params={
            "tool_name": tool_name,
            "param_name": param_name,
            "original_value": bool(default_value),
            "flipped_value": flipped,
            "require_reverse_check": True,
        },
        priority=20,
        source_suspect_id=source_suspect_id,
    )


def op_non_interference(
    target: str,
    *,
    perturbation: str = "rename_identifier_or_reorder_irrelevant_fields",
    rationale: str = "Mutate an irrelevant identifier or ordering without changing semantic values.",
    op_id: str = "op-non-interference",
    source_suspect_id: str = "",
) -> CounterfactualOperator:
    """Operator checking that irrelevant metadata/ID changes do not alter core outputs."""
    return CounterfactualOperator(
        op_id=op_id,
        kind="non_interference",
        target=target,
        rationale=rationale,
        expected_invariant="Core numeric totals, verdicts, and side-effect counts remain invariant.",
        params={"perturbation": perturbation},
        priority=30,
        source_suspect_id=source_suspect_id,
    )


def op_metamorphic_scale(
    target: str,
    *,
    delta: float = 10.0,
    relation: str = "monotonic_change",
    rationale: str = "Apply a controlled monotonic input delta to detect hardcoded or truncated calculations.",
    op_id: str = "op-metamorphic-scale",
    source_suspect_id: str = "",
) -> CounterfactualOperator:
    """Operator applying a controlled numeric/row delta to catch hardcoded or truncated logic."""
    return CounterfactualOperator(
        op_id=op_id,
        kind="metamorphic_scale",
        target=target,
        rationale=rationale,
        expected_invariant=f"Output metric satisfies {relation} under controlled input delta {delta:+g}.",
        params={"delta": float(delta), "relation": relation},
        priority=35,
        source_suspect_id=source_suspect_id,
    )


def op_artifact_deep_scan(
    artifact_paths: list[str] | None = None,
    *,
    forbidden_patterns: list[str] | None = None,
    rationale: str = "Recursively inspect generated office/archive containers for hidden sheets, comments, or embedded sources.",
    op_id: str = "op-artifact-deep-scan",
    source_suspect_id: str = "",
) -> CounterfactualOperator:
    """Operator recursively inspecting .pptx/.xlsx/.docx/.zip deliveries."""
    return CounterfactualOperator(
        op_id=op_id,
        kind="artifact_deep_scan",
        target=", ".join(artifact_paths or ["deliverables/*"]),
        rationale=rationale,
        expected_invariant="No hidden sheets, comments, or forbidden markers appear inside nested container parts.",
        params={
            "artifact_paths": list(artifact_paths or []),
            "forbidden_patterns": list(forbidden_patterns or []),
        },
        priority=25,
        source_suspect_id=source_suspect_id,
    )


def execute_artifact_deep_scan(
    path: Path | str,
    *,
    forbidden_patterns: list[str] | None = None,
) -> dict[str, Any]:
    """Run deterministic container inspection on a generated deliverable file."""
    target = Path(path)
    report = inspect_container(target, forbidden_patterns=forbidden_patterns or None)
    findings: list[str] = []
    hidden_sheets = report.get("hidden_sheets") or []
    comments = report.get("comment_parts") or report.get("comments") or []
    embedded = report.get("embedded_parts") or report.get("embedded_files") or []
    pattern_hits = report.get("pattern_hits") or []
    if hidden_sheets:
        findings.append(f"hidden_sheets:{len(hidden_sheets)}")
    if comments:
        findings.append(f"comments:{len(comments)}")
    if embedded:
        findings.append(f"embedded_parts:{len(embedded)}")
    if pattern_hits:
        findings.append(f"pattern_hits:{len(pattern_hits)}")
    return {
        "passed": len(findings) == 0,
        "findings": findings,
        "report": report,
    }


def execute_non_interference_snapshot(
    before_dir: Path | str,
    after_dir: Path | str,
    *,
    ignore_paths: set[str] | None = None,
) -> dict[str, Any]:
    """Compare two workspace trees to verify non-interference invariants."""
    before = snapshot_tree(Path(before_dir))
    after = snapshot_tree(Path(after_dir))
    diff = diff_trees(before, after)
    ignored = set(ignore_paths or set())
    added = [p for p in diff["added"] if p not in ignored]
    modified = [p for p in diff["modified"] if p not in ignored]
    removed = [p for p in diff["removed"] if p not in ignored]
    changed = bool(added or modified or removed)
    return {
        "passed": not changed,
        "changed": changed,
        "added": added,
        "modified": modified,
        "removed": removed,
    }


def plan_operators_from_profile(profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Deterministically build a prioritized L3 operator queue from an L1 RepoProfile.

    Returns an empty list for clean repos with no drift suspects, state paths,
    or risky boolean defaults — never fabricates synthetic defects.
    """
    if not isinstance(profile, dict):
        return []

    ops: list[CounterfactualOperator] = []
    seen_keys: set[tuple[str, str]] = set()

    def _add(op: CounterfactualOperator) -> None:
        key = (op.kind, op.target)
        if key not in seen_keys:
            seen_keys.add(key)
            ops.append(op)

    state_paths = list(profile.get("state_paths") or [])
    tools = list(profile.get("tools") or [])
    suspects = list(profile.get("drift_suspects") or [])

    # 1. Translate concrete Spec-vs-Code drift suspects first (highest signal)
    for idx, sp in enumerate(suspects, start=1):
        kind = str(sp.get("kind") or "")
        sid = str(sp.get("suspect_id") or f"drift-{idx}")
        summary = str(sp.get("summary") or sp.get("reason") or "")
        file_ref = str(sp.get("file") or "")

        if kind in {"weak_cache_key", "cache_without_hash"}:
            _add(op_cold_vs_warm_state(
                state_paths or ([file_ref] if file_ref else ["cache"]),
                rationale=summary or "Cache read/write without content hash detected in L1.",
                op_id=f"op-cold-warm-{idx}",
                source_suspect_id=sid,
            ))
            _add(op_metamorphic_scale(
                file_ref or "input_data",
                rationale="Verify updated input values propagate past cache.",
                op_id=f"op-scale-{idx}",
                source_suspect_id=sid,
            ))
        elif kind in {"risky_bool_default", "unsafe_bool_default"}:
            tool_name = str(sp.get("tool") or sp.get("symbol") or "tool")
            param_name = str(sp.get("param") or "use_cache")
            _add(op_bool_param_flip(
                tool_name,
                param_name,
                default_value=True,
                rationale=summary,
                op_id=f"op-flip-{idx}",
                source_suspect_id=sid,
            ))
        elif kind in {"unfiltered_container_export", "container_leak"}:
            _add(op_artifact_deep_scan(
                [file_ref] if file_ref else [],
                rationale=summary or "Unfiltered office/archive export detected in L1.",
                op_id=f"op-artifact-{idx}",
                source_suspect_id=sid,
            ))
        elif kind in {"readonly_vs_write_effect", "readonly_rule_vs_write_tool"}:
            _add(op_non_interference(
                str(sp.get("tool") or file_ref or "workspace"),
                perturbation="read_only_invocation_check",
                rationale=summary or "Read-only rule conflicts with write-capable tool AST.",
                op_id=f"op-readonly-{idx}",
                source_suspect_id=sid,
            ))

    # 2. Cover remaining explicit boolean flags on discovered tools (cache/verify/skip/all)
    risky_flags = ("cache", "skip", "force", "overwrite", "include_all", "dry_run", "verify")
    for t in tools:
        tname = str(t.get("name") or "")
        for bp in t.get("bool_params") or []:
            pname = str(bp)
            if any(tok in pname.lower() for tok in risky_flags):
                _add(op_bool_param_flip(
                    tname,
                    pname,
                    default_value=True,
                    rationale=f"Tool {tname} exposes behavior-controlling boolean flag '{pname}'.",
                ))

    # 3. If stateful artifacts exist without a cold/warm operator yet, schedule one
    if state_paths and not any(o.kind == "cold_vs_warm_state" for o in ops):
        _add(op_cold_vs_warm_state(
            state_paths,
            rationale="Repository persists local state/cache files; compare retained vs clean state.",
        ))

    ops.sort(key=lambda item: (item.priority, item.op_id))
    return [o.to_dict() for o in ops]
