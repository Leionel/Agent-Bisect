"""Public SDK surface for attaching AgentBisect to arbitrary openJiuwen agents."""
from __future__ import annotations

from .runs import Interventions, Revision, RunStore, clone_workspace, diff_runs, diff_trees, snapshot_tree

__all__ = [
    "AgentBisectRail",
    "Interventions",
    "RunStore",
    "Revision",
    "clone_workspace",
    "diff_runs",
    "diff_trees",
    "snapshot_tree",
]


def __getattr__(name: str):
    if name == "AgentBisectRail":
        from .rail import AgentBisectRail
        return AgentBisectRail
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
