"""Public SDK surface for attaching AgentBisect to arbitrary openJiuwen agents."""
from __future__ import annotations

from .artifacts import compare_containers, inspect_container
from .checks import RuleRef, build_verdict, classify_rule, evidence
from .intake import draft_manifest, scan_repo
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

__all__ = [
    "AgentBisectRail",
    "Interventions",
    "RuleRef",
    "RunStore",
    "Revision",
    "build_verdict",
    "classify_rule",
    "clone_workspace",
    "compare_containers",
    "diff_runs",
    "diff_sqlite",
    "diff_trees",
    "draft_manifest",
    "evidence",
    "inspect_container",
    "scan_repo",
    "snapshot_sqlite",
    "snapshot_tree",
]


def __getattr__(name: str):
    if name == "AgentBisectRail":
        from .rail import AgentBisectRail
        return AgentBisectRail
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
