"""Public SDK surface for attaching AgentBisect to arbitrary openJiuwen agents."""
from __future__ import annotations

from .artifacts import compare_containers, inspect_container
from .behavior_memory import BehaviorMemoryStore, BehaviorRule, parse_behavior_markdown
from .bisect_git import bisect_commits, make_pytest_predicate, make_script_predicate
from .checks import RuleRef, build_verdict, classify_rule, evidence
from .evolution_gate import EvolutionVerificationGate, PendingSkillChange
from .intake import draft_manifest, scan_repo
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
    "classify_rule",
    "clone_workspace",
    "compare_containers",
    "compete_patches",
    "diff_runs",
    "diff_sqlite",
    "diff_trees",
    "draft_manifest",
    "evidence",
    "export_compete_pytest",
    "gate_case_from_repro_export",
    "hash_messages_prefix",
    "inspect_container",
    "make_pytest_predicate",
    "make_script_predicate",
    "parse_behavior_markdown",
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
