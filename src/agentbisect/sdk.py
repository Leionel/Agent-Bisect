"""Public SDK surface for attaching AgentBisect to arbitrary openJiuwen agents."""
from __future__ import annotations

from .artifacts import compare_containers, inspect_container, scrub_container_artifact
from .behavior_memory import BehaviorMemoryStore, BehaviorRule, parse_behavior_markdown
from .bisect_git import bisect_commits, make_pytest_predicate, make_script_predicate
from .bundle import export_html_bundle, render_incident_html
from .chaos import run_chaos_suite, run_demo_chaos_suite
from .checkpoint_fork import run_checkpoint_fork
from .checks import RuleRef, build_verdict, calibrate_trials, classify_rule, detect_tool_loop, evidence
from .ci_gate import build_sarif_report, render_ci_template, render_pr_markdown, run_ci_gate, run_doctor, run_quickstart
from .contract_diff import diff_git_contracts, diff_profiles
from .evolution_gate import EvolutionVerificationGate, PendingSkillChange
from .folder_snapshots import FolderSnapshotStore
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
from .regression_suite import RegressionSuiteRunner, build_postmortem_markdown, compute_incident_fingerprint
from .runs import (
    Interventions,
    Revision,
    RunStore,
    clone_workspace,
    detect_tool_loops,
    diff_runs,
    diff_sqlite,
    diff_trees,
    snapshot_sqlite,
    snapshot_tree,
)
from .sanitize import sanitize_path, sanitize_payload, sanitize_text, scan_for_secrets, scan_prompt_injection, strip_zero_width
from .shadow_replay import (
    ReplayLLMProxy,
    ShadowDryRunLedger,
    build_trace_command,
    hash_messages_prefix,
    simulate_time_travel_fork,
)
from .step_bisect import bisect_stateful_pipeline, bisect_steps

__all__ = [
    "AgentBisectRail",
    "BehaviorMemoryStore",
    "BehaviorRule",
    "CounterfactualOperator",
    "EvolutionGateRail",
    "EvolutionVerificationGate",
    "FolderSnapshotStore",
    "GateCase",
    "Interventions",
    "PatchCandidate",
    "PendingSkillChange",
    "RegressionSuiteRunner",
    "ReplayLLMProxy",
    "Revision",
    "RuleRef",
    "RunStore",
    "ShadowDryRunLedger",
    "bisect_commits",
    "bisect_stateful_pipeline",
    "bisect_steps",
    "build_postmortem_markdown",
    "build_trace_command",
    "build_verdict",
    "calibrate_trials",
    "classify_rule",
    "clone_workspace",
    "compare_containers",
    "compete_patches",
    "compute_incident_fingerprint",
    "detect_tool_loop",
    "detect_tool_loops",
    "diff_git_contracts",
    "diff_profiles",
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
    "render_ci_template",
    "render_incident_html",
    "run_chaos_suite",
    "run_demo_chaos_suite",
    "sanitize_path",
    "sanitize_payload",
    "sanitize_text",
    "scan_for_secrets",
    "scan_prompt_injection",
    "scan_repo",
    "scrub_container_artifact",
    "simulate_time_travel_fork",
    "run_checkpoint_fork",
    "snapshot_sqlite",
    "snapshot_tree",
    "strip_zero_width",
]


def __getattr__(name: str):
    if name == "AgentBisectRail":
        from .rail import AgentBisectRail
        return AgentBisectRail
    if name == "EvolutionGateRail":
        from .rail import EvolutionGateRail
        return EvolutionGateRail
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
