"""Public AgentBisect SDK. The openJiuwen rails are optional, lazily loaded integrations."""
from __future__ import annotations

from typing import TYPE_CHECKING

from .a2a_audit import (
    audit_a2a_agent_card,
    audit_a2a_card_file,
    sign_delegation_payload,
    verify_delegation_payload,
)
from .advisor import advise_on_changes
from .anti_gaming import (
    audit_patch_overrides,
    audit_repro_test_source,
    verify_guard_fix_semantics,
)
from .artifacts import compare_containers, inspect_container, scrub_container_artifact
from .auto_stub import (
    flush_stub_log,
    get_stub_report,
    install_missing_dep_stubs,
    uninstall_missing_dep_stubs,
)
from .behavior_memory import BehaviorMemoryStore, BehaviorRule, parse_behavior_markdown
from .bisect_git import bisect_commits, make_pytest_predicate, make_script_predicate
from .bundle import export_html_bundle, render_incident_html
from .causal_dag import (
    build_causal_dag_from_spans,
    build_causal_dag_from_who_when,
    render_causal_dag_svg,
)
from .causal_roles import analyze_causal_roles, min_cost_fix_recommendation
from .chaos import run_chaos_suite, run_demo_chaos_suite
from .checkpoint_fork import run_checkpoint_fork
from .checks import (
    RuleRef,
    build_verdict,
    calibrate_trials,
    classify_rule,
    detect_tool_loop,
    evidence,
)
from .ci_gate import (
    build_junit_xml,
    build_sarif_report,
    render_ci_template,
    render_github_step_summary,
    render_pr_markdown,
    run_ci_gate,
    run_doctor,
    run_quickstart,
)
from .contract_diff import diff_git_contracts, diff_profiles
from .custom_lab import CustomCounterfactualLab
from .disagreement import (
    analyze_locator_disagreement,
    resolve_disagreement_by_intervention,
)
from .evolution_gate import EvolutionVerificationGate, PendingSkillChange
from .experiment_planner import (
    check_metamorphic_invariance,
    generate_metamorphic_variants,
    plan_experiment_template,
    select_discriminating_experiment,
    update_hypotheses_from_observation,
    verify_claim_vs_artifact,
)
from .folder_snapshots import FolderSnapshotStore
from .incident_dna import distill_dna_from_investigation, scan_repo_with_dna
from .intake import draft_manifest, scan_repo
from .mcp_audit import (
    audit_mcp_tools,
    audit_stdio_mcp_server,
    redact_dlp_payload,
    scan_dlp_payload,
)
from .mcp_proxy import MCPStdioProxy, load_proxy_flight_record
from .memory_guard import (
    DreamingMemoryLedger,
    DreamingMemoryRecord,
    evaluate_dreaming_write,
    trace_poison_blast_radius,
    verify_memory_forgetting,
)
from .migration_radar import compare_migration_radar, compare_runstore_migration
from .minimizer import (
    export_minimal_repro_bundle,
    minimize_step_sequence,
    minimize_text_context,
    minimize_workspace_files,
)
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
from .otel_adapter import (
    export_run_to_otel_genai,
    import_otel_genai_trace,
    parse_otlp_spans,
)
from .patch_compete import (
    GateCase,
    PatchCandidate,
    compete_patches,
    export_compete_pytest,
    gate_case_from_repro_export,
)
from .pipeline import (
    evaluate_asi09_rubber_stamp_guard,
    get_owasp_asi_matrix,
    run_full_forensics_pipeline,
)
from .postmortem import build_unified_postmortem
from .provenance import build_provenance_receipt, verify_provenance_receipt
from .regression_suite import (
    RegressionSuiteRunner,
    build_postmortem_markdown,
    compute_incident_fingerprint,
)
from .repro_export import export_repro_test_package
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
from .sanitize import (
    sanitize_path,
    sanitize_payload,
    sanitize_text,
    scan_for_secrets,
    scan_prompt_injection,
    strip_zero_width,
)
from .shadow_replay import (
    ReplayLLMProxy,
    ShadowDryRunLedger,
    build_trace_command,
    hash_messages_prefix,
    simulate_time_travel_fork,
)
from .step_bisect import (
    attribute_who_and_when,
    bisect_stateful_pipeline,
    bisect_steps,
    ddmin_factors,
    diagnose_stateful_pipeline,
    time_travel_intervene,
)
from .swarm_bridge import analyze_swarm_trajectory_roles
from .whowhen_adapter import (
    evaluate_whowhen_dataset,
    import_whowhen_record_to_runstore,
    normalize_whowhen_record,
)

if TYPE_CHECKING:
    from .rail import AgentBisectRail, EvolutionGateRail

__all__ = [
    "AgentBisectRail",
    "BehaviorMemoryStore",
    "BehaviorRule",
    "CounterfactualOperator",
    "CustomCounterfactualLab",
    "DreamingMemoryLedger",
    "DreamingMemoryRecord",
    "EvolutionGateRail",
    "EvolutionVerificationGate",
    "FolderSnapshotStore",
    "GateCase",
    "Interventions",
    "MCPStdioProxy",
    "PatchCandidate",
    "PendingSkillChange",
    "RegressionSuiteRunner",
    "ReplayLLMProxy",
    "Revision",
    "RuleRef",
    "RunStore",
    "ShadowDryRunLedger",
    "advise_on_changes",
    "analyze_causal_roles",
    "analyze_swarm_trajectory_roles",
    "analyze_locator_disagreement",
    "attribute_who_and_when",
    "audit_a2a_agent_card",
    "audit_a2a_card_file",
    "audit_mcp_tools",
    "audit_patch_overrides",
    "audit_repro_test_source",
    "audit_stdio_mcp_server",
    "bisect_commits",
    "bisect_stateful_pipeline",
    "bisect_steps",
    "build_causal_dag_from_spans",
    "build_causal_dag_from_who_when",
    "build_junit_xml",
    "build_postmortem_markdown",
    "build_provenance_receipt",
    "build_sarif_report",
    "build_trace_command",
    "build_unified_postmortem",
    "build_verdict",
    "calibrate_trials",
    "check_metamorphic_invariance",
    "classify_rule",
    "clone_workspace",
    "compare_containers",
    "compare_migration_radar",
    "compare_runstore_migration",
    "compete_patches",
    "compute_incident_fingerprint",
    "ddmin_factors",
    "detect_tool_loop",
    "detect_tool_loops",
    "diagnose_stateful_pipeline",
    "diff_git_contracts",
    "diff_profiles",
    "diff_runs",
    "diff_sqlite",
    "diff_trees",
    "distill_dna_from_investigation",
    "draft_manifest",
    "evaluate_asi09_rubber_stamp_guard",
    "evaluate_dreaming_write",
    "evaluate_whowhen_dataset",
    "evidence",
    "execute_artifact_deep_scan",
    "execute_non_interference_snapshot",
    "export_compete_pytest",
    "export_html_bundle",
    "export_minimal_repro_bundle",
    "export_repro_test_package",
    "export_run_to_otel_genai",
    "flush_stub_log",
    "gate_case_from_repro_export",
    "generate_metamorphic_variants",
    "get_owasp_asi_matrix",
    "get_stub_report",
    "hash_messages_prefix",
    "import_otel_genai_trace",
    "import_whowhen_record_to_runstore",
    "inspect_container",
    "install_missing_dep_stubs",
    "load_proxy_flight_record",
    "make_pytest_predicate",
    "make_script_predicate",
    "min_cost_fix_recommendation",
    "minimize_step_sequence",
    "minimize_text_context",
    "minimize_workspace_files",
    "normalize_whowhen_record",
    "op_artifact_deep_scan",
    "op_bool_param_flip",
    "op_cold_vs_warm_state",
    "op_metamorphic_scale",
    "op_non_interference",
    "parse_behavior_markdown",
    "parse_otlp_spans",
    "plan_experiment_template",
    "plan_operators_from_profile",
    "redact_dlp_payload",
    "render_causal_dag_svg",
    "render_ci_template",
    "render_github_step_summary",
    "render_incident_html",
    "render_pr_markdown",
    "resolve_disagreement_by_intervention",
    "run_chaos_suite",
    "run_checkpoint_fork",
    "run_ci_gate",
    "run_demo_chaos_suite",
    "run_doctor",
    "run_full_forensics_pipeline",
    "run_quickstart",
    "sanitize_path",
    "sanitize_payload",
    "sanitize_text",
    "scan_dlp_payload",
    "scan_for_secrets",
    "scan_prompt_injection",
    "scan_repo",
    "scan_repo_with_dna",
    "scrub_container_artifact",
    "select_discriminating_experiment",
    "sign_delegation_payload",
    "simulate_time_travel_fork",
    "snapshot_sqlite",
    "snapshot_tree",
    "strip_zero_width",
    "time_travel_intervene",
    "trace_poison_blast_radius",
    "uninstall_missing_dep_stubs",
    "update_hypotheses_from_observation",
    "verify_claim_vs_artifact",
    "verify_delegation_payload",
    "verify_guard_fix_semantics",
    "verify_memory_forgetting",
    "verify_provenance_receipt",
]


def __getattr__(name: str):
    if name in {"AgentBisectRail", "EvolutionGateRail"}:
        try:
            from . import rail
        except ModuleNotFoundError as exc:
            if exc.name != "openjiuwen":
                raise
            raise ImportError(
                f'{name} needs openJiuwen. Run python -m pip install "agentbisect[openjiuwen]"'
            ) from exc
        return getattr(rail, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
