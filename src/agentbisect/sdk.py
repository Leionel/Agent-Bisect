"""Public SDK surface for attaching AgentBisect to arbitrary openJiuwen agents."""
from __future__ import annotations

from .artifacts import compare_containers, inspect_container
from .behavior_memory import BehaviorMemoryStore, BehaviorRule, parse_behavior_markdown
from .bisect_git import bisect_commits, make_pytest_predicate, make_script_predicate
from .bundle import export_html_bundle, render_incident_html
from .checks import RuleRef, build_verdict, calibrate_trials, classify_rule, detect_tool_loop, evidence
from .ci_gate import build_sarif_report, render_pr_markdown, run_ci_gate, run_doctor, run_quickstart
from .evolution_gate import EvolutionVerificationGate, PendingSkillChange
from .intake import draft_manifest, scan_repo
from .operators import (
    CounterfactualOperator,
    execute_artifact_deep_scan,
    execute_non_interference_snapshot,
    op_artifact_deep_scan,
    op_bool_param_flip,
    op_cold_vs_warm_state,
    op_metamorphic_scale,
    op_non_interference,
    plan_operators_from_profile,
)
from .patch_compete import (
    GateCase,
    PatchCandidate,
    compete_patches,
    export_compete_pytest,
    gate_case_from_repro_export,
)
from .runs import (
    Interventions,
    Revision,
    RunStore,
    clone_workspace,
    diff_runs,
    diff_sqlite,
    diff_trees,
    snapshot_sqlite,
    snapshot_tree,
)
from .sanitize import sanitize_path, sanitize_payload, sanitize_text, scan_for_secrets
from .shadow_replay import (
    ReplayLLMProxy,
    ShadowDryRunLedger,
    build_trace_command,
    hash_messages_prefix,
)
from .step_bisect import bisect_stateful_pipeline, bisect_steps

__all__ = [
    "AgentBisectRail",
    "BehaviorMemoryStore",
    "BehaviorRule",
    "CounterfactualOperator",
    "EvolutionGateRail",
    "EvolutionVerificationGate",
    "GateCase",
    "Interventions",
    "PatchCandidate",
    "PendingSkillChange",
    "ReplayLLMProxy",
    "Revision",
    "RuleRef",
    "RunStore",
    "ShadowDryRunLedger",
    "bisect_commits",
    "bisect_stateful_pipeline",
    "bisect_steps",
    "build_trace_command",
    "build_verdict",
    "calibrate_trials",
    "classify_rule",
    "clone_workspace",
    "compare_containers",
    "compete_patches",
    "detect_tool_loop",
    "diff_runs",
    "diff_sqlite",
    "diff_trees",
    "draft_manifest",
    "evidence",
    "execute_artifact_deep_scan",
    "execute_non_interference_snapshot",
    "export_compete_pytest",
    "export_html_bundle",
    "gate_case_from_repro_export",
    "hash_messages_prefix",
    "inspect_container",
    "make_pytest_predicate",
    "make_script_predicate",
    "op_artifact_deep_scan",
    "op_bool_param_flip",
    "op_cold_vs_warm_state",
    "op_metamorphic_scale",
    "op_non_interference",
    "parse_behavior_markdown",
    "plan_operators_from_profile",
    "render_incident_html",
    "sanitize_path",
    "sanitize_payload",
    "sanitize_text",
    "scan_for_secrets",
    "scan_repo",
    "snapshot_sqlite",
    "snapshot_tree",
]


def __getattr__(name: str):
    if name == "AgentBisectRail":
        from .rail import AgentBisectRail
        return AgentBisectRail
    if name == "EvolutionGateRail":
        from .rail import EvolutionGateRail
        return EvolutionGateRail
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
