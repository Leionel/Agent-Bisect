"""Counterfactual checks for trusted, deterministic callbacks in disposable workspaces.

Only work inside the supplied workspace. File copies isolate edits, not arbitrary
code, environment variables, network access or external side effects. The public
report binds the workspace and deliverables by digest, never by raw contents.
"""
from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .patch_compete import GATE_SET, GateCase, PatchCandidate, compete_patches
from .provenance import build_provenance_receipt, sha256_canonical_json
from .repro_export import export_repro_test_package
from .runs import snapshot_tree
from .sanitize import sanitize_text
from .step_bisect import ddmin_factors
from .trace import _copy_isolated


def _digest(value: Any) -> str:
    # Avoid the truncation of SDK previews when checking that a failure recurred.
    try:
        return sha256_canonical_json(value)
    except (TypeError, ValueError):
        return sha256_canonical_json([type(value).__qualname__, repr(value)])


@dataclass(frozen=True)
class CustomCounterfactualLab:
    """Supply three callbacks. Empty interventions mean run the original program.

    Workspaces use trace exclusions for secret files, links, builds and virtual
    environments. The reader may invoke a local script with cwd=ws.
    Give custom deliverables a stable JSON form or repr. Pass only public labels and messages to the rule.
    """

    repo_root: Path | str
    apply_intervention: Callable[[Path, dict], None]
    read_deliverable: Callable[[Path], Any]
    check_rule: Callable[[Any], tuple[bool, str]]

    def __post_init__(self):
        root = Path(self.repo_root).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("repo_root must be a directory")
        object.__setattr__(self, "repo_root", root)

    def _trial(self, source, changes):
        with TemporaryDirectory(prefix="ab_trial_") as scratch:
            ws = Path(scratch) / "workspace"
            _copy_isolated(source, ws)
            self.apply_intervention(ws, deepcopy(changes))
            value = self.read_deliverable(ws)
            digest = _digest(value)
            verdict = self.check_rule(value)
            if (not isinstance(verdict, tuple) or len(verdict) != 2
                    or not isinstance(verdict[0], bool) or not isinstance(verdict[1], str)):
                raise TypeError("check_rule must return (bool, str)")
            detail = sanitize_text(verdict[1], workspace_root=ws)[0]
            return {"passed": verdict[0], "detail": detail, "deliverable_sha256": digest}

    def run(self, intervention: dict, *, max_trials: int = 64) -> dict[str, Any]:
        """Validate failure → success → same failure and reduce successful changes.

        max_trials limits the ddmin probes in addition to the three state checks.
        Verify the unsigned receipt against the returned report minus 'receipt'.
        """
        if not isinstance(intervention, dict) or not intervention or not all(
                isinstance(k, str) and k.strip() for k in intervention):
            raise ValueError("Provide a nonempty dict with named factors")
        if type(max_trials) is not int or max_trials < 1:
            raise ValueError("max_trials must be a positive integer")
        with TemporaryDirectory(prefix="ab_lab_") as scratch:
            src = Path(scratch) / "pristine"
            _copy_isolated(self.repo_root, src)
            files = snapshot_tree(src)
            baseline = self._trial(src, {})
            intervened = self._trial(src, intervention)
            stable = True

            def probe(keys):
                nonlocal stable
                trial = self._trial(src, {key: intervention[key] for key in keys})
                if not keys:
                    stable &= trial == baseline
                elif len(keys) == len(intervention):
                    stable &= trial == intervened
                return trial["passed"]

            reduction = ddmin_factors(list(intervention), probe, max_trials=max_trials)
            withdrawn = self._trial(src, {})
            after = Path(scratch) / "after"
            _copy_isolated(self.repo_root, after)
            if snapshot_tree(after) != files or snapshot_tree(src) != files:
                raise RuntimeError("Workspace changed outside the trial")

        if baseline["passed"]:
            reason = "baseline_already_passed"
        elif not intervened["passed"]:
            reason = "intervention_failed"
        elif baseline["deliverable_sha256"] == intervened["deliverable_sha256"]:
            reason = "inconsistent_rule"
        elif baseline != withdrawn:
            reason = "withdrawal_did_not_reproduce"
        elif not stable:
            reason = "unstable_boundaries"
        elif not reduction["verified_1_minimal"]:
            reason = reduction["reason"] or "minimality_unverified"
        else:
            reason = ""
        report = {
            "status": "confirmed" if not reason else "missing_fact", "confirmed": not reason,
            "reason": reason, "baseline": baseline, "intervened": intervened, "withdrawn": withdrawn,
            "minimal_factors": reduction["minimal_factors"] if not reason else [], "ddmin": reduction,
            "source_sha256": sha256_canonical_json(files), "intervention_sha256": _digest(intervention),
        }
        report["receipt"] = build_provenance_receipt(subject_name="counterfactual.json", report_payload=report)
        return report

    def patch_candidate(self, name: str, intervention: dict, *, kind: str = "code_patch") -> PatchCandidate:
        """Materialize a callback's text edits for the four-gate runner without applying them upstream."""
        with TemporaryDirectory(prefix="ab_patch_") as scratch:
            ws = Path(scratch) / "workspace"
            _copy_isolated(self.repo_root, ws)
            before = snapshot_tree(ws)
            self.apply_intervention(ws, deepcopy(intervention))
            after = snapshot_tree(ws)
            if before.keys() - after.keys():
                raise ValueError("Patch candidates cannot represent file deletions")
            changes = {p: (ws / p).read_text(encoding="utf-8")
                       for p in after if before.get(p) != after[p]}
            if not changes:
                raise ValueError("Intervention did not produce a patch")
            patch = PatchCandidate(name, kind, file_overrides=changes)
            patch.validate()
            return patch

    def compete(self, script_rel: str, candidates: list[PatchCandidate], cases: list[GateCase], **options):
        """Check executable patches against normal, incident, anti-lazy and mutation controls."""
        if {case.gate for case in cases} != GATE_SET:
            raise ValueError("Supply all four gates: regression, repro, anti_lazy and mutation")
        return compete_patches(self.repo_root, script_rel, candidates, cases, **options)

    def export_pytest(self, output_dir: Path | str, *, script_rel: str, assertions: list[dict],
                      name: str = "counterfactual", **options):
        """Export an independent guard for the current project using explicit script assertions.

        The guard does not embed the intervention. Set AGENTBISECT_TARGET_REPO
        to a corrected checkout when running it. For an unpatched source, set
        run_self_check=False or expect the self-check to report the defect.
        """
        out = Path(output_dir).resolve()
        if out.is_relative_to(self.repo_root) or self.repo_root.is_relative_to(out):
            raise ValueError("Choose an output directory separate from the project")
        result = export_repro_test_package(name=name, repo_path=self.repo_root, output_dir=out,
                                           script_rel=script_rel, assertions=assertions, **options)
        result["receipt"] = build_provenance_receipt(
            subject_name="regression.json", report_payload=result, repro_test_files=[result["test_file"]])
        return result
