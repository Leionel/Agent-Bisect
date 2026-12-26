"""L3 persistent Investigation store and openJiuwen ReActAgent chief investigator.

Storage layer (InvestigationStore) is pure Python standard library with zero
openJiuwen top-level imports. Execution layer lazily imports openJiuwen.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import tempfile
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from .checks import RuleRef, build_verdict
from .intake import scan_repo
from .repro_export import export_repro_test_package
from .runs import snapshot_tree, RunStore, _write_json, diff_runs, safe_json
from .swarm_bridge import build_rsi_cases_from_investigation, export_rsi_dataset_file
from .trace import _copy_isolated, trace_script

_INV_ID_RE = re.compile(r"^[0-9a-f]{12,32}$")
_RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
HYP_STATUSES = frozenset({"pending", "confirmed", "refuted", "missing_fact", "needs_rule", "missing_tool"})
INV_STATUSES = frozenset({"open", "awaiting_rule", "awaiting_approval", "budget_exhausted", "completed", "failed"})
_SECRET_NAME_RE = re.compile(
    r"(^\.env($|\.))|(\.(pem|key|p12|pfx|crt)$)|(^id_rsa)|(^id_ed25519)|secret|credential",
    re.IGNORECASE,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _default_budget() -> dict[str, int]:
    return {
        "max_steps": 8,
        "max_trials": 4,
        "max_llm_calls": 6,
        "steps_used": 0,
        "trials_used": 0,
        "llm_calls_used": 0,
    }


def _is_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    if hasattr(path, "is_junction"):
        try:
            return bool(path.is_junction())
        except OSError:
            return False
    return False


def _is_secret_name(name: str) -> bool:
    if name.lower() in {".env.example", ".env.sample", ".env.template"}:
        return False
    return bool(_SECRET_NAME_RE.search(name))


def _build_intake_brief(repo_root: Path | str) -> dict[str, Any] | None:
    """Run fast pure-stdlib L1 static scan to seed L3 investigator context."""
    root = Path(repo_root)
    if not root.exists() or not root.is_dir():
        return None
    try:
        profile = scan_repo(root)
    except Exception:
        return None
    compact_tools = [
        {
            "name": t.get("name"),
            "file": t.get("file"),
            "line": t.get("line"),
            "effect": t.get("effect"),
            "bool_params": list(t.get("bool_params") or [])[:6],
        }
        for t in (profile.get("tools") or [])[:10]
    ]
    auto_harness_info: dict[str, Any] | None = None
    try:
        from .auto_harness import synthesize_probe_harness
        h = synthesize_probe_harness(root, scan_result=profile)
        auto_harness_info = {
            "status": h.get("status"),
            "target_rel": h.get("target_rel"),
            "has_sqlite_state": bool(h.get("has_sqlite_state")),
            "boolean_toggles": list(h.get("boolean_toggles") or [])[:10],
            "public_signatures": list(h.get("public_signatures") or [])[:10],
        }
    except Exception:
        auto_harness_info = None
    return {
        "classification": profile.get("classification"),
        "frameworks": list(profile.get("frameworks") or [])[:6],
        "python_files": list(profile.get("python_files") or [])[:15],
        "entrypoints": list(profile.get("entrypoints") or [])[:6],
        "tools": compact_tools,
        "state_paths": list(profile.get("state_paths") or [])[:10],
        "rules": list(profile.get("rules") or [])[:8],
        "drift_suspects": list(profile.get("drift_suspects") or [])[:6],
        "static_hypotheses": list(profile.get("static_hypotheses") or [])[:6],
        **({"auto_harness": auto_harness_info} if auto_harness_info else {}),
    }


def _format_intake_brief_for_prompt(brief: dict[str, Any] | None) -> str:
    """Render a concise L1 static preflight summary for the L3 ReActAgent prompt."""
    if not isinstance(brief, dict) or not brief:
        return ""
    lines: list[str] = ["\n\n[L1 静态预检简报（已自动扫描，优先直接读疑点代码并跑隔离对照，无需重复盲扫拓扑）]"]
    if brief.get("classification"):
        lines.append(f"- 仓库类型: {brief['classification']} | Python 文件: {', '.join(brief.get('python_files') or [])}")
    if brief.get("state_paths"):
        lines.append(f"- 状态/持久化文件: {', '.join(brief['state_paths'])}")
    rules = brief.get("rules") or []
    if rules:
        lines.append("- 已提取业务规则:")
        for r in rules[:5]:
            lines.append(f"  * [{r.get('rule_id', '')}] {str(r.get('text') or '')[:140]}")
    suspects = brief.get("drift_suspects") or []
    if suspects:
        lines.append("- 高优先级 Spec-vs-Code 漂移疑点:")
        for s in suspects[:5]:
            lines.append(
                f"  * ({s.get('severity', 'medium')}) {s.get('kind')} @ {s.get('file')}:L{s.get('line')} [{s.get('symbol')}] "
                f"— {s.get('summary')} | 建议算子: {s.get('suggested_operator')} | 建议实验: {s.get('suggested_experiment')}"
            )
    elif brief.get("static_hypotheses"):
        lines.append("- 静态风险线索:")
        for h in (brief.get("static_hypotheses") or [])[:4]:
            lines.append(f"  * ({h.get('severity', 'medium')}) {h.get('file')}:L{h.get('line')} — {h.get('summary')}")
    ah = brief.get("auto_harness")
    if isinstance(ah, dict) and ah.get("target_rel"):
        lines.append(
            f"- L1 Auto-Harness 探针定位: target={ah.get('target_rel')} | sqlite_state={bool(ah.get('has_sqlite_state'))}"
        )
        sigs = ah.get("public_signatures") or []
        if sigs:
            sig_txt = ", ".join(f"{s.get('name')}({', '.join(s.get('params') or [])})" for s in sigs[:8])
            lines.append(f"  * 公开函数签名: {sig_txt}")
        toggles = ah.get("boolean_toggles") or []
        if toggles:
            tog_txt = ", ".join(f"{t.get('func')}.{t.get('param')}={t.get('default')}" for t in toggles[:8])
            lines.append(f"  * 可翻转布尔开关: {tog_txt}")
    return "\n".join(lines)


class InvestigationStore:
    """Pure-stdlib persistent storage for Investigation records and timelines."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()
        self.base = self.root / "investigations"

    @property
    def runs(self) -> RunStore:
        return RunStore(self.root)

    def _dir(self, inv_id: str) -> Path:
        if not _INV_ID_RE.fullmatch(inv_id):
            raise ValueError(f"Invalid investigation id: {inv_id}")
        return self.base / inv_id

    def create(
        self,
        project: str,
        question: str,
        *,
        repo_root: Path | str | None = None,
        script_rel: str | None = None,
        budget: dict[str, int] | None = None,
        source_id: str | None = None,
        auto_intake: bool = True,
        initial_hypotheses: list[dict[str, Any]] | None = None,
        shadow_events: list[dict[str, Any]] | None = None,
        intake_brief_override: dict[str, Any] | None = None,
        swarm_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not project or not isinstance(question, str) or not question.strip():
            raise ValueError("project and non-empty question are required")
        inv_id = uuid4().hex[:16]
        folder = self._dir(inv_id)
        folder.mkdir(parents=True, exist_ok=False)
        b = _default_budget()
        if budget:
            for k in ("max_steps", "max_trials", "max_llm_calls"):
                if k in budget:
                    v = int(budget[k])
                    if v < 1 or v > 64:
                        raise ValueError(f"Invalid budget {k}={v}")
                    b[k] = v
        resolved_repo = str(Path(repo_root).resolve()) if repo_root else None
        if isinstance(intake_brief_override, dict) and intake_brief_override:
            intake_brief = safe_json(intake_brief_override)
        else:
            intake_brief = _build_intake_brief(resolved_repo) if (auto_intake and resolved_repo) else None
        seeded_rules = list((intake_brief or {}).get("rules") or [])
        clean_shadow = [safe_json(ev) for ev in (shadow_events or []) if isinstance(ev, dict)][:50]
        clean_swarm = safe_json(swarm_context) if isinstance(swarm_context, dict) and swarm_context else None
        meta: dict[str, Any] = {
            "schema": 1,
            "inv_id": inv_id,
            "project": project,
            "question": question.strip()[:2000],
            "source_id": source_id,
            "repo_root": resolved_repo,
            "script_rel": script_rel,
            "status": "open",
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
            "budget": b,
            "hypotheses": [],
            "rule_refs": [],
            "intake_brief": intake_brief,
            "swarm_context": clean_swarm,
            "execution_mode": "sequential_single_agent",
            "review_escalation": None,
            "shadow_events": clean_shadow,
            "bisect_result": None,
            "trials": [],
            "exports": [],
            "rsi_exports": [],
            "pending_decision": None,
            "verdict": None,
            "decisions": [],
        }
        _write_json(folder / "meta.json", meta)
        (folder / "timeline.jsonl").write_text("", encoding="utf-8")
        self.append_event(inv_id, "user_question", "user", {"question": meta["question"]})
        if intake_brief:
            self.append_event(
                inv_id,
                "intake_brief",
                "intake",
                {
                    "classification": intake_brief.get("classification"),
                    "rules_count": len(seeded_rules),
                    "drift_suspects_count": len(intake_brief.get("drift_suspects") or []),
                    "top_suspects": [
                        {
                            "kind": s.get("kind"),
                            "severity": s.get("severity"),
                            "file": s.get("file"),
                            "line": s.get("line"),
                            "symbol": s.get("symbol"),
                            "suggested_operator": s.get("suggested_operator"),
                        }
                        for s in (intake_brief.get("drift_suspects") or [])[:5]
                    ],
                },
            )
        if clean_swarm:
            self.append_event(
                inv_id,
                "swarm_archive_imported",
                "swarm_bridge",
                {
                    "session_id": clean_swarm.get("session_id"),
                    "archive_version": clean_swarm.get("archive_version"),
                    "replay_mode": clean_swarm.get("replay_mode"),
                    "causal_evidence_eligible": clean_swarm.get("causal_evidence_eligible"),
                    "diagnosis_id": (clean_swarm.get("diagnosis") or {}).get("diagnosis_id"),
                },
            )
        seeded_hyps = list(initial_hypotheses or [])
        if not seeded_hyps and isinstance(clean_swarm, dict):
            seeded_hyps = list(clean_swarm.get("seed_hypotheses") or [])
        for idx, ih in enumerate(seeded_hyps[:10], start=1):
            if not isinstance(ih, dict):
                continue
            stmt = str(ih.get("statement") or "").strip()
            if not stmt:
                continue
            # Seeded initial hypotheses are strictly pending (non-LLM iron rule).
            self.upsert_hypothesis(
                inv_id,
                {
                    "hyp_id": str(ih.get("hyp_id") or f"H{idx}")[:24],
                    "statement": stmt,
                    "prediction": str(ih.get("prediction") or "").strip(),
                    "status": "pending",
                    "evidence_ref": "",
                    "reverse_checked": False,
                    "claim_minimal": False,
                    "origin": ih.get("origin"),
                    "diagnosis_item_id": ih.get("diagnosis_item_id"),
                    "evidence_anchors": ih.get("evidence_anchors"),
                },
            )
        if clean_shadow:
            self.append_event(inv_id, "shadow_events", "rail", {"count": len(clean_shadow)})
        return self.load(inv_id)["meta"]

    def load(self, inv_id: str) -> dict[str, Any]:
        folder = self._dir(inv_id)
        meta_path = folder / "meta.json"
        if not meta_path.is_file():
            raise FileNotFoundError(f"Investigation not found: {inv_id}")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        timeline: list[dict[str, Any]] = []
        tl_path = folder / "timeline.jsonl"
        if tl_path.is_file():
            for line in tl_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    timeline.append(json.loads(line))
        return {"meta": meta, "timeline": timeline}

    def list_all(self, *, project: str | None = None) -> list[dict[str, Any]]:
        if not self.base.is_dir():
            return []
        rows: list[dict[str, Any]] = []
        for entry in sorted(self.base.iterdir(), key=lambda p: p.stat().st_mtime_ns, reverse=True):
            mp = entry / "meta.json"
            if not mp.is_file() or not _INV_ID_RE.fullmatch(entry.name):
                continue
            try:
                meta = json.loads(mp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if project is not None and meta.get("project") != project:
                continue
            rows.append({
                "inv_id": meta["inv_id"],
                "project": meta["project"],
                "question": meta["question"],
                "status": meta["status"],
                "updated_at": meta.get("updated_at"),
                "budget": meta.get("budget"),
                "hypotheses_count": len(meta.get("hypotheses") or []),
                "trials_count": len(meta.get("trials") or []),
                "verdict": meta.get("verdict"),
                "pending_decision": meta.get("pending_decision"),
            })
        return rows

    def _save_meta(self, meta: dict[str, Any]) -> dict[str, Any]:
        meta["updated_at"] = _utc_now()
        _write_json(self._dir(meta["inv_id"]) / "meta.json", meta)
        return meta

    def append_event(self, inv_id: str, kind: str, actor: str, payload: Any) -> dict[str, Any]:
        folder = self._dir(inv_id)
        tl = folder / "timeline.jsonl"
        seq = 1
        if tl.is_file():
            existing = [ln for ln in tl.read_text(encoding="utf-8").splitlines() if ln.strip()]
            seq = len(existing) + 1
        rec = {
            "seq": seq,
            "utc": _utc_now(),
            "kind": kind,
            "actor": actor,
            "payload": safe_json(payload),
        }
        with tl.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    def _run_exists(self, run_id: str) -> bool:
        if not _RUN_ID_RE.fullmatch(run_id):
            return False
        # Check both this store's root and nested runs_store from trace_script
        if (self.root / "runs" / run_id / "run.json").is_file():
            return True
        if (self.root / "runs_store" / "runs" / run_id / "run.json").is_file():
            return True
        return False

    def _owned_trial(self, meta, run_id):
        """Only trust completed runs registered by this investigation."""
        if not self._run_exists(run_id):
            raise ValueError(f"evidence_ref '{run_id}' does not exist in RunStore")
        trial = next((t for t in meta["trials"] if t.get("run_id") == run_id), None)
        if trial is None:
            raise ValueError("evidence_ref is outside this investigation")
        run = _run_store_for_id(self, run_id).load_run(run_id)["meta"]
        tag = run.get("metadata") or {}
        if (run["project"] != meta["project"]
                or (tag.get("investigation_id") and tag["investigation_id"] != meta["inv_id"])
                or (trial.get("trial_id") and trial["trial_id"] != (tag.get("trial_id") or tag.get("shim_entry")))
                or (run.get("origin") == "isolated_trial" and run["thread_id"] not in (meta["inv_id"], run_id))):
            raise ValueError("Run does not belong to this investigation")
        if run["status"] != "completed" or trial.get("returncode", 0) != 0:
            raise ValueError("Incomplete or failed execution cannot establish a confirmed observation")
        return trial

    def _proof(self, meta, hyp):
        """Verify a single changed input on the same revision, then its withdrawal."""
        refs = [hyp.get(k) for k in ("control_ref", "evidence_ref", "reverse_ref")]
        expected = hyp.get("expected_stdout")
        if (not all(isinstance(r, str) and _RUN_ID_RE.fullmatch(r) for r in refs)
                or len(set(refs)) != 3 or not isinstance(expected, str) or not expected.strip()):
            return False
        try:
            before, changed, after = rows = [self._owned_trial(meta, rid) for rid in refs]
        except (ValueError, FileNotFoundError):
            return False
        ids = [t.get("run_id") for t in meta["trials"]]
        if not ids.index(refs[0]) < ids.index(refs[1]) < ids.index(refs[2]):
            return False
        if any(not t.get("trial_id") or not t.get("source_digest") or t.get("seed_from_run_id")
               or not t.get("stdout_complete") for t in rows):
            return False
        if any(t.get(k) != before.get(k) for t in rows[1:]
               for k in ("source_digest", "script_rel", "script_args")):
            return False
        if any(t.get("file_overrides") or t.get("interventions") for t in (before, after)):
            return False
        if changed.get("change_count") != 1:
            return False
        original = before["stdout"].strip()
        return (original != expected.strip() == changed["stdout"].strip()
                and original == after["stdout"].strip())

    def upsert_hypothesis(self, inv_id: str, hyp: dict[str, Any]) -> dict[str, Any]:
        status = str(hyp.get("status", "pending"))
        if status not in HYP_STATUSES:
            raise ValueError(f"Unsupported hypothesis status: {status!r}")
        evidence_ref = str(hyp.get("evidence_ref") or "").strip()
        claim_minimal = bool(hyp.get("claim_minimal", False))
        if claim_minimal and status != "confirmed":
            raise ValueError("Cannot claim minimal root cause without a confirmed, reverse_checked experiment")
        meta = self.load(inv_id)["meta"]
        if status in ("confirmed", "refuted"):
            if not evidence_ref:
                raise ValueError(f"Cannot mark hypothesis {status!r} without a real run_id evidence_ref")
            self._owned_trial(meta, evidence_ref)
        reverse_checked = status == "confirmed" and self._proof(meta, hyp)
        entry = {
            "hyp_id": str(hyp.get("hyp_id") or uuid4().hex[:8]),
            "statement": str(hyp.get("statement") or "").strip()[:500],
            "prediction": str(hyp.get("prediction") or "").strip()[:500],
            "status": status,
            "evidence_ref": evidence_ref,
            "reverse_checked": reverse_checked,
            "claim_minimal": claim_minimal and reverse_checked,
            "control_ref": hyp.get("control_ref"),
            "reverse_ref": hyp.get("reverse_ref"),
            "expected_stdout": hyp.get("expected_stdout"),
            "evidence_level": "single_change_reversed" if reverse_checked else (
                "observation" if status == "confirmed" else status
            ),
            "updated_at": _utc_now(),
        }
        if hyp.get("origin"):
            entry["origin"] = str(hyp["origin"])[:80]
        if hyp.get("diagnosis_item_id"):
            entry["diagnosis_item_id"] = str(hyp["diagnosis_item_id"])[:80]
        if isinstance(hyp.get("evidence_anchors"), list) and hyp["evidence_anchors"]:
            entry["evidence_anchors"] = safe_json(hyp["evidence_anchors"][:8])
        hyps = [h for h in (meta.get("hypotheses") or []) if h.get("hyp_id") != entry["hyp_id"]]
        hyps.append(entry)
        meta["hypotheses"] = hyps
        self._save_meta(meta)
        self.append_event(inv_id, "hypothesis", "investigator", entry)
        return entry

    def record_trial(self, inv_id: str, trial: dict[str, Any]) -> dict[str, Any]:
        meta = self.load(inv_id)["meta"]
        meta.setdefault("trials", []).append(safe_json(trial))
        meta["budget"]["trials_used"] = int(meta["budget"].get("trials_used", 0)) + 1
        self._save_meta(meta)
        self.append_event(inv_id, "trial", "investigator", trial)
        return meta

    def bump_budget(self, inv_id: str, *, llm_calls: int = 0, steps: int = 0) -> dict[str, int]:
        meta = self.load(inv_id)["meta"]
        b = meta["budget"]
        b["llm_calls_used"] = int(b.get("llm_calls_used", 0)) + llm_calls
        b["steps_used"] = int(b.get("steps_used", 0)) + steps
        self._save_meta(meta)
        return dict(b)

    def save_bisect_result(self, inv_id: str, result: dict[str, Any]) -> dict[str, Any]:
        meta = self.load(inv_id)["meta"]
        clean = safe_json(result)
        meta["bisect_result"] = clean
        self._save_meta(meta)
        self.append_event(
            inv_id,
            "bisect",
            "bisect_git",
            {
                "status": clean.get("status"),
                "first_bad_commit": clean.get("first_bad_commit"),
                "probes_count": len(clean.get("probes") or []),
            },
        )
        return meta

    def save_step_bisect_result(self, inv_id: str, result: dict[str, Any]) -> dict[str, Any]:
        meta = self.load(inv_id)["meta"]
        clean = safe_json(result)
        meta["step_bisect_result"] = clean
        self._save_meta(meta)
        self.append_event(
            inv_id,
            "step_bisect",
            "step_bisect",
            {
                "status": clean.get("status"),
                "culprit_step": clean.get("culprit_step"),
                "culprit_label": clean.get("culprit_label"),
                "binary_search_forks": clean.get("binary_search_forks"),
            },
        )
        return meta

    def set_status(
        self,
        inv_id: str,
        status: str,
        *,
        pending_decision: dict[str, Any] | None = None,
        verdict: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if status not in INV_STATUSES:
            raise ValueError(f"Unsupported investigation status: {status!r}")
        meta = self.load(inv_id)["meta"]
        meta["status"] = status
        meta["pending_decision"] = pending_decision
        if verdict is not None:
            meta["verdict"] = verdict
        self._save_meta(meta)
        self.append_event(inv_id, "status", "system", {"status": status, "pending_decision": pending_decision, "verdict": verdict})
        return meta

    def apply_human_decision(
        self,
        inv_id: str,
        decision: str,
        *,
        rule_text: str = "",
        source: str = "human_decision",
    ) -> dict[str, Any]:
        if not isinstance(decision, str) or not decision.strip():
            raise ValueError("Decision must be non-empty")
        meta = self.load(inv_id)["meta"]
        record = {
            "decision": decision.strip()[:200],
            "rule_text": str(rule_text or "").strip()[:500],
            "source": source,
            "utc": _utc_now(),
        }
        meta.setdefault("decisions", []).append(record)
        if rule_text.strip():
            rr = RuleRef(
                rule_id=f"{inv_id}:rule-{len(meta['decisions'])}",
                text=rule_text.strip()[:500],
                source=source,
                version="1",
                scope="investigation",
                verifier="human_decision",
            ).to_dict()
            meta.setdefault("rule_refs", []).append(rr)
        meta["pending_decision"] = None
        meta["status"] = "open"
        self._save_meta(meta)
        self.append_event(inv_id, "human_decision", "user", record)
        return meta

    def export_confirmed_repro_test(
        self,
        inv_id: str,
        *,
        hyp_id: str | None = None,
        name: str | None = None,
        assertions: list[dict[str, Any]] | None = None,
        file_overrides: dict[str, str] | None = None,
        script_args: list[str] | None = None,
        run_self_check: bool = True,
        mode: str = "continuous_regression",
        intent: str = "reproduce_bug",
        verify_buggy_fails: bool = False,
    ) -> dict[str, Any]:
        """Export a standalone zero-AgentBisect-import pytest from a confirmed L3 hypothesis."""
        meta = self.load(inv_id)["meta"]
        hyps = meta.get("hypotheses") or []
        target_hyp: dict[str, Any] | None = None
        if hyp_id:
            target_hyp = next((h for h in hyps if h.get("hyp_id") == hyp_id), None)
            if target_hyp is None:
                raise ValueError(f"Hypothesis not found: {hyp_id}")
        else:
            confirmed_list = [h for h in hyps if h.get("status") == "confirmed"]
            if confirmed_list:
                target_hyp = confirmed_list[-1]
        if target_hyp is None:
            raise ValueError("No confirmed hypothesis available to export")
        if target_hyp.get("status") != "confirmed":
            raise ValueError(
                f"Hypothesis '{target_hyp.get('hyp_id')}' has status {target_hyp.get('status')!r}; "
                "only 'confirmed' hypotheses can be exported"
            )
        evidence_ref = str(target_hyp.get("evidence_ref") or "").strip()
        if not evidence_ref or not self._run_exists(evidence_ref):
            raise ValueError(f"Confirmed hypothesis '{target_hyp.get('hyp_id')}' lacks a valid RunStore evidence_ref")

        matched_trial = self._owned_trial(meta, evidence_ref)
        if intent == "guard_fix" and not assertions:
            raise ValueError("semantic_inversion_detected: guard_fix requires explicit expected assertions")
        repo_root = meta.get("repo_root")
        script_rel = str((matched_trial or {}).get("script_rel") or meta.get("script_rel") or "").strip()
        if not repo_root or not script_rel:
            raise ValueError("repo_root and script_rel are required to export a reproduction test")
        eff_args = (list(script_args) if script_args is not None else list((matched_trial or {}).get("script_args") or []))
        if file_overrides is not None:
            eff_overrides = dict(file_overrides)
        else:
            raw_ov = (matched_trial or {}).get("file_overrides")
            eff_overrides = dict(raw_ov) if isinstance(raw_ov, dict) else {}

        if assertions is not None:
            eff_assertions = list(assertions)
        else:
            eff_assertions = []
            if matched_trial is not None:
                if matched_trial.get("returncode") is not None:
                    eff_assertions.append({"kind": "returncode", "equals": int(matched_trial["returncode"])})
                stdout_lines = [ln.strip() for ln in str(matched_trial.get("stdout") or "").splitlines() if ln.strip()]
                if stdout_lines:
                    eff_assertions.append({"kind": "stdout_contains", "text": stdout_lines[-1][:200]})
                fdiff = matched_trial.get("file_diff") or {}
                raw_changed = list(fdiff.get("modified") or []) + list(fdiff.get("added") or [])
                changed_files = [
                    p for p in raw_changed
                    if not str(p).startswith(("logs/", ".agentbisect/", "__pycache__/"))
                    and not str(p).endswith(".log")
                ]
                if changed_files:
                    eff_assertions.append({"kind": "file_changed", "path": str(changed_files[0]), "equals": True})
            if not eff_assertions:
                raise ValueError("assertions must be provided when confirmed trial has no derivable output")

        if name:
            safe_name = str(name).strip()
        else:
            slug = re.sub(r"[^a-z0-9_]+", "_", str(target_hyp.get("hyp_id") or "hyp").lower()).strip("_") or "hyp"
            safe_name = f"inv_{inv_id[:8]}_{slug}"[:48]

        if not re.fullmatch(r"[a-z0-9_]{1,48}", safe_name):
            raise ValueError("Invalid test name")
        if mode == "historical_repro":
            store = _run_store_for_id(self, evidence_ref)
            saved = store._run_dir(evidence_ref) / "artifacts_before"
            if script_rel not in eff_overrides and not (saved / script_rel).is_file():
                raise ValueError("Missing original input snapshot for historical reproduction")
            repo_root = saved
        out_dir = self._dir(inv_id) / "exports" / uuid4().hex[:12]
        exported = export_repro_test_package(
            name=safe_name,
            repo_path=Path(repo_root),
            script_rel=str(script_rel),
            assertions=eff_assertions,
            output_dir=out_dir,
            file_overrides=eff_overrides,
            script_args=eff_args,
            run_self_check=run_self_check, mode=mode, intent=intent,
            verify_buggy_fails=verify_buggy_fails,
        )
        record = {
            "hyp_id": target_hyp["hyp_id"],
            "evidence_ref": evidence_ref,
            "name": exported["name"],
            "mode": mode,
            "intent": intent,
            "test_file": exported["test_file"],
            "fixture_dir": exported["fixture_dir"],
            "zero_agentbisect_import": exported["zero_agentbisect_import"],
            "assertions": exported["assertions"],
            "script_args": eff_args,
            "file_overrides": eff_overrides,
            "source_digest": matched_trial.get("source_digest"),
            "self_check": exported["self_check"],
            "utc": _utc_now(),
        }
        exports = [e for e in (meta.get("exports") or []) if (e.get("name"), e.get("mode", "historical_repro")) != (record["name"], mode)]
        exports.append(record)
        meta["exports"] = exports
        self._save_meta(meta)
        self.append_event(inv_id, "export_repro", "investigator", record)
        return record

    def escalate_to_independent_review(
        self,
        inv_id: str,
        *,
        reason: str = "",
        host_supports_swarm: bool = True,
        decisive_counterexample: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Escalate an existing investigation to on-demand independent 3-role review.

        Reuses existing evidence and remaining budget (never resets consumed budget).
        Degrades cleanly to ``sequential_single_agent`` when the host lacks multi-agent support.
        """
        meta = self.load(inv_id)["meta"]
        budget = dict(meta.get("budget") or _default_budget())
        remaining = {
            "steps": max(0, int(budget.get("max_steps", 8)) - int(budget.get("steps_used", 0))),
            "trials": max(0, int(budget.get("max_trials", 4)) - int(budget.get("trials_used", 0))),
            "llm_calls": max(0, int(budget.get("max_llm_calls", 6)) - int(budget.get("llm_calls_used", 0))),
        }
        hyps = list(meta.get("hypotheses") or [])
        missing_rule = any(h.get("status") == "needs_rule" for h in hyps)
        missing_tool = any(h.get("status") == "missing_tool" for h in hyps)

        effective_mode = "swarm_3role" if host_supports_swarm else "sequential_single_agent"
        escalation = {
            "escalated_at": _utc_now(),
            "status": "planned",
            "reason": str(reason or "存在竞争性解释或候选补丁疑似影响正常场景，请求独立复核").strip()[:400],
            "execution_mode": effective_mode,
            "host_supports_swarm": bool(host_supports_swarm),
            "reused_evidence_count": len(meta.get("trials") or []) + len(hyps),
            "remaining_budget": remaining,
            "prerequisites_warning": (
                "缺业务规则：请先裁决 needs_rule"
                if missing_rule
                else ("缺运行环境：请先补齐 missing_tool" if missing_tool else "")
            ),
            "roles_plan": [
                {
                    "role": "investigator",
                    "task": "整理失败样例、可检验预测与候选补丁（复用现有证据）",
                },
                {
                    "role": "skeptic",
                    "task": "先独立审阅原始任务与记录，再核对候选方案并构造正常场景对照反例",
                },
                {
                    "role": "verifier",
                    "task": "固定断言并在隔离副本对比原版、候选与撤回结果，突出改变结论的关键反例",
                },
            ],
            "decisive_counterexample": safe_json(decisive_counterexample) if isinstance(decisive_counterexample, dict) else None,
            "withdrawal_policy": "同任务/模型/预算对照下，若错误归因率、漏报率与人工介入均未下降且耗时或成本增加 >= 30%，仅保留手动升级入口。",
        }
        meta["review_escalation"] = escalation
        self._save_meta(meta)
        self.append_event(inv_id, "independent_review_escalated", "user", escalation)
        return escalation

    def export_rsi_cases(
        self,
        inv_id: str,
        *,
        case_id_prefix: str | None = None,
        normal_control_input: str | None = None,
        normal_control_rubric: str | None = None,
    ) -> dict[str, Any]:
        """Export an investigation's verified counterexample + normal control as JiuwenSwarm RSI cases.json."""
        loaded = self.load(inv_id)
        meta = loaded["meta"]
        dataset = build_rsi_cases_from_investigation(
            loaded,
            case_id_prefix=case_id_prefix,
            normal_control_input=normal_control_input,
            normal_control_rubric=normal_control_rubric,
        )
        out_path = self._dir(inv_id) / "exports" / f"rsi_{uuid4().hex[:10]}" / "cases.json"
        written = export_rsi_dataset_file(dataset, out_path)
        record = {
            "path": written["path"],
            "filename": written["filename"],
            "case_count": written["case_count"],
            "case_ids": written["case_ids"],
            "sha256": written["sha256"],
            "summary": dataset["summary"],
            "utc": _utc_now(),
        }
        meta.setdefault("rsi_exports", []).append(record)
        self._save_meta(meta)
        self.append_event(inv_id, "export_rsi_cases", "swarm_bridge", record)
        return {**record, "content": written["content"], "cases": dataset["cases"]}


_ACTIVE_CTX: ContextVar[dict[str, Any] | None] = ContextVar("ab_inv_ctx", default=None)
_TOOLS_REGISTERED: dict[str, Any] = {}


def _resolve_repo_file(repo_root: Path, rel_path: str) -> Path:
    raw = Path(rel_path)
    if raw.is_absolute() or ".." in raw.parts:
        raise ValueError("Invalid relative path")
    cand = repo_root / rel_path
    if _is_link(cand):
        raise ValueError("Refusing symlink")
    if _is_secret_name(cand.name):
        raise ValueError("Refusing secret file")
    resolved = cand.resolve()
    if not resolved.is_relative_to(repo_root) or not resolved.is_file():
        raise ValueError(f"File not found inside repo: {rel_path}")
    return resolved


def _tool_inspect_topology() -> str:
    ctx = _ACTIVE_CTX.get()
    assert ctx is not None
    repo_root = ctx["repo_root"]
    if not repo_root:
        return json.dumps({"error": "no repo_root configured"})
    return json.dumps(scan_repo(repo_root), ensure_ascii=False)


def _tool_read_file(rel_path: str, start_line: int | None = 1, end_line: int | None = 120) -> str:
    ctx = _ACTIVE_CTX.get()
    assert ctx is not None
    repo_root = ctx["repo_root"]
    if not repo_root:
        return json.dumps({"error": "no repo_root configured"})
    path = _resolve_repo_file(Path(repo_root), rel_path)
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    s = max(1, int(1 if start_line is None else start_line))
    e = min(len(lines), max(s, int((s + 119) if end_line is None else end_line)), s + 199)
    numbered = [f"{i}: {lines[i - 1]}" for i in range(s, e + 1)]
    return json.dumps({"path": rel_path, "start": s, "end": e, "content": "\n".join(numbered)}, ensure_ascii=False)


def _tool_search_code(pattern: str) -> str:
    ctx = _ACTIVE_CTX.get()
    assert ctx is not None
    repo_root = ctx["repo_root"]
    if not repo_root:
        return json.dumps({"error": "no repo_root configured"})
    root = Path(repo_root)
    rx = re.compile(pattern)
    hits: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        cur = Path(dirpath)
        dirnames[:] = [d for d in sorted(dirnames) if d not in {".git", ".venv", "__pycache__", "node_modules"} and not _is_link(cur / d)]
        for fn in sorted(filenames):
            if _is_secret_name(fn) or not fn.endswith((".py", ".md", ".yaml", ".yml", ".json")):
                continue
            fp = cur / fn
            if _is_link(fp):
                continue
            try:
                for lineno, line in enumerate(fp.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if rx.search(line):
                        hits.append({"file": fp.relative_to(root).as_posix(), "line": lineno, "text": line[:160]})
                        if len(hits) >= 30:
                            return json.dumps({"hits": hits, "truncated": True}, ensure_ascii=False)
            except OSError:
                continue
    return json.dumps({"hits": hits, "truncated": False}, ensure_ascii=False)


def _run_store_for_id(store: InvestigationStore, run_id: str) -> RunStore:
    if (store.root / "runs" / run_id / "run.json").is_file():
        return store.runs
    nested = RunStore(store.root / "runs_store")
    if (nested.root / "runs" / run_id / "run.json").is_file():
        return nested
    raise FileNotFoundError(f"Run not found: {run_id}")


def _tool_read_run(run_id: str) -> str:
    ctx = _ACTIVE_CTX.get()
    assert ctx is not None
    st: InvestigationStore = ctx["store"]
    rs = _run_store_for_id(st, run_id)
    loaded = rs.load_run(run_id)
    meta = loaded["meta"]
    return json.dumps({
        "run_id": meta["run_id"],
        "status": meta["status"],
        "error_count": meta["error_count"],
        "output": meta["output"],
        "file_diff": meta.get("file_diff"),
        "interventions_applied": meta.get("interventions_applied"),
    }, ensure_ascii=False)


def _tool_compare_runs(left_run_id: str, right_run_id: str) -> str:
    ctx = _ACTIVE_CTX.get()
    assert ctx is not None
    st: InvestigationStore = ctx["store"]
    rs = _run_store_for_id(st, left_run_id)
    return json.dumps(diff_runs(rs, left_run_id, right_run_id), ensure_ascii=False)


def investigation_digest(staged: Path) -> str:
    return hashlib.sha256(json.dumps(snapshot_tree(staged), sort_keys=True).encode()).hexdigest()


def _config_changes(path: Path, content: str) -> int:
    if path.suffix.lower() != ".json" or not path.is_file():
        return 2
    try:
        old, new = json.loads(path.read_text("utf8")), json.loads(content)
    except (ValueError, OSError):
        return 2
    if not isinstance(old, dict) or not isinstance(new, dict) or old.keys() != new.keys():
        return 2
    changed = [k for k in old if json.dumps(old[k]) != json.dumps(new[k])]
    if len(changed) != 1 or any(isinstance(d[changed[0]], (list, dict)) for d in (old, new)):
        return 2
    return 1


def _tool_run_experiment(
    label: str,
    script_args: list[str] | None = None,
    file_overrides: dict[str, str] | None = None,
    interventions: dict[str, Any] | None = None,
    seed_from_run_id: str | None = None,
    probe_code: str | None = None,
) -> str:
    ctx = _ACTIVE_CTX.get()
    assert ctx is not None
    st: InvestigationStore = ctx["store"]
    inv_id: str = ctx["inv_id"]
    meta = st.load(inv_id)["meta"]
    b = meta["budget"]
    if int(b["trials_used"]) >= int(b["max_trials"]):
        return json.dumps({"error": "trial_budget_exhausted"}, ensure_ascii=False)
    repo_root = meta.get("repo_root")
    eff_overrides: dict[str, str] = dict(file_overrides) if isinstance(file_overrides, dict) else {}
    if probe_code and str(probe_code).strip():
        eff_script_rel = "_ab_probe.py"
        eff_overrides[eff_script_rel] = str(probe_code)
    else:
        eff_script_rel = str(meta.get("script_rel") or "").strip()
    if not repo_root or not eff_script_rel:
        return json.dumps({"error": "repo_root and script_rel (or probe_code) are required to run experiments"}, ensure_ascii=False)

    with tempfile.TemporaryDirectory(prefix="ab_inv_seed_") as td:
        src_repo = Path(repo_root)
        stage_dir = Path(td) / "staged"
        _copy_isolated(src_repo, stage_dir)
        source_digest = investigation_digest(stage_dir)
        change_count = 0
        if interventions:
            overrides = interventions.get("tool_arg_overrides") or {}
            if (set(interventions) == {"tool_arg_overrides"} and len(overrides) == 1
                    and isinstance(args := next(iter(overrides.values())), dict) and len(args) == 1
                    and type(next(iter(args.values()))) in (str, int, float, bool)):
                change_count = 1
            else:
                change_count = 2  # multiple or unsupported changes
        if seed_from_run_id:
            if not any(t.get("run_id") == seed_from_run_id for t in meta["trials"]):
                raise ValueError("Seed is outside this investigation")
            rs = _run_store_for_id(st, seed_from_run_id)
            art_after = rs._run_dir(seed_from_run_id) / "artifacts_after"
            if art_after.is_dir():
                for fp in art_after.rglob("*"):
                    if fp.is_file() and not _is_link(fp):
                        rel = fp.relative_to(art_after)
                        dest = stage_dir / rel
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(fp, dest)
        for rel_s, content in eff_overrides.items():
            p_raw = Path(rel_s)
            if p_raw.is_absolute() or ".." in p_raw.parts or _is_secret_name(p_raw.name):
                raise ValueError(f"Invalid override path: {rel_s}")
            dest = (stage_dir / rel_s).resolve()
            if not dest.is_relative_to(stage_dir.resolve()):
                raise ValueError("Override path escapes workspace")
            dest.parent.mkdir(parents=True, exist_ok=True)
            # Only count independently checkable scalar configuration edits.
            change_count += _config_changes(dest, str(content))
            dest.write_text(str(content), encoding="utf-8")

        res = trace_script(
            stage_dir,
            eff_script_rel,
            output_dir=st.root,
            script_args=tuple(script_args or ()),
            project=meta["project"],
            investigation_id=inv_id,
            interventions=interventions,
            offline=True,
            timeout=90,
        )
    run_id = res["run_ids"][0] if res["run_ids"] else None
    if run_id is None:
        rs = st.runs
        run_id = rs.start_run(
            project=meta["project"],
            agent_id="isolated-trial",
            origin="isolated_trial",
            thread_id=inv_id,
            revisions={"script_rel": eff_script_rel, "script_args": list(script_args or ())},
            metadata={"label": label, "returncode": res["returncode"]},
        )
        rs.append_event(
            run_id,
            kind="tool",
            name="trace_script",
            actor="agentbisect",
            payload={
                "script_rel": eff_script_rel,
                "script_args": list(script_args or ()),
                "returncode": res["returncode"],
                "file_diff": res["file_diff"],
                "sqlite_diff": res["sqlite_diff"],
                "stdout": res["stdout"][-500:],
            },
        )
        rs.finish_run(
            run_id,
            status="completed" if res["returncode"] == 0 else "failed",
            error_count=0 if res["returncode"] == 0 else 1,
            output={"returncode": res["returncode"], "stdout": res["stdout"][-500:]},
        )
    trial_summary = {
        "source_digest": source_digest,
        "trial_id": res["trial_id"],
        "change_count": change_count if not interventions or any(
            r.get("interventions_applied") for r in res["runs"]
        ) else 0,
        "stdout_complete": len(res["stdout"]) <= 500,
        "label": label,
        "run_id": run_id,
        "script_rel": eff_script_rel,
        "returncode": res["returncode"],
        "script_args": list(script_args or ()),
        "file_overrides": eff_overrides,
        "seed_from_run_id": seed_from_run_id,
        "interventions": interventions,
        "file_diff": res["file_diff"],
        "sqlite_diff": res["sqlite_diff"],
        "stdout": res["stdout"][-500:],
        "runs": res["runs"],
    }
    st.record_trial(inv_id, trial_summary)
    meta_after = st.load(inv_id)["meta"]
    b_after = meta_after.get("budget") or {}
    llm_rem = max(0, int(b_after.get("max_llm_calls", 6)) - int(b_after.get("llm_calls_used", 0)))
    trials_used = int(b_after.get("trials_used", 0))
    hyps_after = meta_after.get("hypotheses") or []
    confirmed_cnt = sum(1 for h in hyps_after if h.get("status") == "confirmed")
    exports_cnt = len(meta_after.get("exports") or [])
    tool_resp = dict(trial_summary)
    if res["returncode"]:
        # Report only the exception class and safe import identifiers. Never copy raw stderr.
        lines = str(res.get("stderr") or "").strip().splitlines()
        last = lines[-1] if lines else ""
        match = re.match(
            r"(?:ImportError: cannot import name '[\w.]+' from '[\w.]+'"
            r"|ModuleNotFoundError: No module named '[\w.]+'"
            r"|[A-Za-z_][\w.]*Error\b)", last,
        )
        tool_resp["error_summary"] = match.group() if match else f"exit {res['returncode']}"
    tool_resp["budget_remaining"] = {
        "llm_calls": llm_rem,
        "trials": max(0, int(b_after.get("max_trials", 4)) - trials_used),
    }
    tool_resp["ledger_status"] = {
        "confirmed_hypotheses": confirmed_cnt,
        "exports": exports_cnt,
    }
    if trials_used >= 2 and confirmed_cnt == 0:
        tool_resp["next_action_hint"] = (
            "You have executed >=2 isolated trials with 0 recorded confirmed hypotheses. "
            "Immediately call inv_record_hypothesis with your strongest run_id evidence "
            "(confirmed/refuted with evidence, missing_fact for failed setup) before running more probes."
        )
    elif llm_rem <= 3 and confirmed_cnt > 0 and exports_cnt == 0:
        tool_resp["next_action_hint"] = (
            "Low LLM budget remaining with confirmed hypothesis. "
            "Immediately call inv_export_repro_test (intent='reproduce_bug' for unfixed bug reproduction) "
            "to persist a standalone pytest."
        )
    return json.dumps(tool_resp, ensure_ascii=False)


def _tool_record_hypothesis(
    hyp_id: str,
    statement: str,
    prediction: str,
    status: str,
    evidence_ref: str | None = "",
    reverse_checked: bool | None = False,
    claim_minimal: bool | None = False,
    control_ref: str | None = None,
    reverse_ref: str | None = None,
    expected_stdout: str | None = None,
) -> str:
    ctx = _ACTIVE_CTX.get()
    assert ctx is not None
    st: InvestigationStore = ctx["store"]
    inv_id: str = ctx["inv_id"]
    entry = st.upsert_hypothesis(inv_id, {
        "hyp_id": hyp_id,
        "statement": statement,
        "prediction": prediction,
        "status": status,
        "evidence_ref": str(evidence_ref or ""),
        "reverse_checked": bool(reverse_checked),
        "claim_minimal": bool(claim_minimal),
        "control_ref": control_ref,
        "reverse_ref": reverse_ref,
        "expected_stdout": expected_stdout,
    })
    return json.dumps(entry, ensure_ascii=False)


def _tool_request_decision(kind: str, question: str, options: list[str] | None = None) -> str:
    ctx = _ACTIVE_CTX.get()
    assert ctx is not None
    st: InvestigationStore = ctx["store"]
    inv_id: str = ctx["inv_id"]
    target_status = "awaiting_rule" if kind == "rule" else "awaiting_approval"
    pending = {"kind": kind, "question": question, "options": list(options or [])}
    st.set_status(inv_id, target_status, pending_decision=pending)
    return json.dumps({"status": target_status, "pending_decision": pending}, ensure_ascii=False)


def _tool_export_repro_test(
    hyp_id: str | None = "",
    name: str | None = "",
    assertions: list[dict[str, Any]] | None = None,
    file_overrides: dict[str, str] | None = None,
    script_args: list[str] | None = None,
    run_self_check: bool | None = True,
    mode: str = "continuous_regression",
    intent: str | None = "reproduce_bug",
) -> str:
    ctx = _ACTIVE_CTX.get()
    assert ctx is not None
    st: InvestigationStore = ctx["store"]
    inv_id: str = ctx["inv_id"]
    eff_intent = str(intent or "").strip() or "reproduce_bug"
    record = st.export_confirmed_repro_test(
        inv_id,
        hyp_id=hyp_id or None,
        name=name or None,
        assertions=assertions,
        file_overrides=file_overrides,
        script_args=script_args,
        mode=mode,
        intent=eff_intent, verify_buggy_fails=eff_intent == "guard_fix",
        run_self_check=True if run_self_check is None else bool(run_self_check),
    )
    return json.dumps(record, ensure_ascii=False)


def _ensure_inv_tools():
    from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
    from openjiuwen.core.runner import Runner

    specs = [
        ("ab.inv.inspect_topology", "inv_inspect_topology", "Statically inspect repository topology.", {"type": "object", "properties": {}}, _tool_inspect_topology),
        ("ab.inv.read_file", "inv_read_file", "Read lines from a file inside the repository.", {
            "type": "object",
            "properties": {"rel_path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}},
            "required": ["rel_path"],
        }, _tool_read_file),
        ("ab.inv.search_code", "inv_search_code", "Search repository source with a regex pattern.", {
            "type": "object",
            "properties": {"pattern": {"type": "string"}},
            "required": ["pattern"],
        }, _tool_search_code),
        ("ab.inv.read_run", "inv_read_run", "Read a recorded RunStore summary.", {
            "type": "object",
            "properties": {"run_id": {"type": "string"}},
            "required": ["run_id"],
        }, _tool_read_run),
        ("ab.inv.compare_runs", "inv_compare_runs", "Compare two recorded runs.", {
            "type": "object",
            "properties": {"left_run_id": {"type": "string"}, "right_run_id": {"type": "string"}},
            "required": ["left_run_id", "right_run_id"],
        }, _tool_compare_runs),
        ("ab.inv.run_experiment", "inv_run_experiment", "Run an isolated offline experiment from clean or seeded state. For libraries or MCP servers without a direct CLI entry script, pass probe_code (short Python script written to _ab_probe.py inside the isolated copy with repo root and src/ on PYTHONPATH) to verify behavior directly.", {
            "type": "object",
            "properties": {
                "label": {"type": "string"},
                "script_args": {"type": "array", "items": {"type": "string"}},
                "file_overrides": {"type": "object"},
                "interventions": {"type": "object"},
                "seed_from_run_id": {"type": "string"},
                "probe_code": {"type": "string", "description": "Optional Python probe script executed as _ab_probe.py inside the isolated copy (useful for libraries/MCP servers without a CLI entry script)."},
            },
            "required": ["label"],
        }, _tool_run_experiment),
        ("ab.inv.record_hypothesis", "inv_record_hypothesis", "Record or update a hypothesis in the ledger. Allowed status values: pending, confirmed, refuted, missing_fact, needs_rule, missing_tool.", {
            "type": "object",
            "properties": {
                "hyp_id": {"type": "string"},
                "statement": {"type": "string"},
                "prediction": {"type": "string"},
                "status": {"type": "string", "enum": sorted(HYP_STATUSES)},
                "evidence_ref": {"type": "string", "description": "Single 32-hex RunStore run_id from inv_run_experiment (required when status is confirmed)."},
                "control_ref": {"type": "string", "description": "Original baseline run_id, before a single intervention."},
                "reverse_ref": {"type": "string", "description": "Run after withdrawing that change, with identical inputs."},
                "expected_stdout": {"type": "string", "description": "Exact expected stdout of intervention from the task."},
                "reverse_checked": {"type": "boolean", "description": "Legacy hint only. Verification is computed from trials."},
                "claim_minimal": {"type": "boolean"},
            },
            "required": ["hyp_id", "statement", "prediction", "status"],
        }, _tool_record_hypothesis),
        ("ab.inv.request_decision", "inv_request_decision", "Pause investigation and ask user for approval or rule decision.", {
            "type": "object",
            "properties": {"kind": {"type": "string", "enum": ["rule", "approval"]}, "question": {"type": "string"}, "options": {"type": "array", "items": {"type": "string"}}},
            "required": ["kind", "question"],
        }, _tool_request_decision),
        ("ab.inv.export_repro_test", "inv_export_repro_test", "Export a standalone zero-AgentBisect-import regression pytest from a confirmed hypothesis. If assertions is omitted, deterministic assertions are auto-derived from the confirmed trial; custom assertions use: {kind:'returncode', equals:0}, {kind:'stdout_contains'|'stdout_not_contains', text:'...'}, {kind:'file_exists'|'file_changed', path:'...', equals:true}, {kind:'file_contains'|'file_not_contains', path:'...', text:'...'}.", {
            "type": "object",
            "properties": {
                "hyp_id": {"type": "string"},
                "name": {"type": "string"},
                "assertions": {"type": "array", "items": {"type": "object"}},
                "file_overrides": {"type": "object"},
                "script_args": {"type": "array", "items": {"type": "string"}},
                "mode": {"type": "string", "enum": ["continuous_regression", "historical_repro"]},
                "intent": {"type": "string", "enum": ["reproduce_bug", "guard_fix"], "description": "Use 'reproduce_bug' when assertions verify the current buggy behavior passes on the unfixed repo; use 'guard_fix' ONLY when assertions verify the fixed behavior (fails before fix, passes after fix)."},
                "run_self_check": {"type": "boolean"},
            },
        }, _tool_export_repro_test),
    ]
    cards = []
    for tid, name, desc, params, fn in specs:
        if Runner.resource_mgr.get_tool(tid) is None:
            card = ToolCard(id=tid, name=name, description=desc, input_params=params)
            Runner.resource_mgr.add_tool(LocalFunction(card=card, func=fn))
            _TOOLS_REGISTERED[tid] = card
        else:
            card = _TOOLS_REGISTERED.get(tid) or ToolCard(id=tid, name=name, description=desc, input_params=params)
        cards.append(card)
    return cards


def _make_budget_rail(store: InvestigationStore, inv_id: str):
    from openjiuwen.core.single_agent.rail.base import AgentRail, ToolCallInputs

    class InvestigatorBudgetRail(AgentRail):
        priority = 100

        def __init__(self) -> None:
            super().__init__()
            self.budget_hit = False

        async def before_model_call(self, ctx: Any) -> None:
            b = store.bump_budget(inv_id, llm_calls=1)
            if b["llm_calls_used"] > b["max_llm_calls"]:
                self.budget_hit = True
                store.set_status(inv_id, "budget_exhausted")
                ctx.request_force_finish({"output": "budget_exhausted: max_llm_calls", "result_type": "cancelled"})

        async def before_tool_call(self, ctx: Any) -> None:
            inputs = ctx.inputs
            if not isinstance(inputs, ToolCallInputs):
                return
            b = store.bump_budget(inv_id, steps=1)
            if b["steps_used"] > b["max_steps"]:
                self.budget_hit = True
                store.set_status(inv_id, "budget_exhausted")
                ctx.request_force_finish({"output": "budget_exhausted: max_steps", "result_type": "cancelled"})
                return
            store.append_event(inv_id, "tool_call", "investigator", {"tool": inputs.tool_name, "args": safe_json(inputs.tool_args)})

        async def after_tool_call(self, ctx: Any) -> None:
            inputs = ctx.inputs
            if not isinstance(inputs, ToolCallInputs):
                return
            store.append_event(inv_id, "tool_result", "investigator", {"tool": inputs.tool_name, "result": safe_json(inputs.tool_result, max_str=2000)})

    return InvestigatorBudgetRail()


async def run_investigation(
    store_root: Path | str,
    inv_id: str,
    *,
    mode: str = "stub",
    scripted_plan: Any | None = None,
    live_model: Any | None = None,
    env_file: Path | None = None,
    provider: str | None = None,
) -> dict[str, Any]:
    """Execute one investigation turn using a real openJiuwen ReActAgent + InvestigatorBudgetRail."""
    from openjiuwen.core.foundation.llm import AssistantMessage, ModelClientConfig, ModelRequestConfig, ToolCall
    from openjiuwen.core.single_agent import AgentCard, ReActAgent, ReActAgentConfig, create_agent_session

    store = InvestigationStore(store_root)
    loaded = store.load(inv_id)
    meta = loaded["meta"]

    cards = _ensure_inv_tools()
    agent = ReActAgent(AgentCard(id=f"ab-investigator-{inv_id}", name="agentbisect-investigator", description="Chief Investigator"))
    max_iters = max(4, int(meta["budget"]["max_steps"]) + 2)
    system_prompt = (
        "你是 AgentBisect 首席调查 Agent。只能通过工具读取仓库、执行隔离实验并更新假设账本。"
        "confirmed 只记录本调查成功试跑的观察。单项干预须在原版试跑后执行，再撤销并复跑；"
        "按顺序给出 control_ref、evidence_ref、reverse_ref 和任务规定的 expected_stdout。不得用布尔标记代替试跑。"
        "若下方 L1 静态预检简报已给出高危漂移疑点与建议实验，优先直接读取对应行并设计隔离对照实验，不必重复盲扫拓扑。"
        "若目标仓库是库或 MCP Server 无直接 CLI 入口，可通过 inv_run_experiment(probe_code=...) 在隔离副本中运行短小 Python 反事实探针脚本，导入目标模块验证干净输入与触发输入差异。"
        "假设 confirmed 后，可调用 inv_export_repro_test 导出零依赖回归 pytest。"
        "若预算剩余不足 3 次调用且已有 confirmed 假设，优先立即调用 inv_export_repro_test 导出最小独立回归 pytest 并结束，不要因探索次要疑点而耗尽预算。"
        "调用 inv_export_repro_test 时：若断言验证当前未修仓库复现出缺陷，传 intent='reproduce_bug'；仅当断言验证修复后正确行为时才传 intent='guard_fix'。"
        "思考过程保持简明，每轮优先直接发起工具调用；拿到实证 run_id 后及时调用 inv_record_hypothesis 更新账本，若已 confirmed 则调用 inv_export_repro_test 导出持续回归测试并简洁收尾。"
        "涉及缺失业务规则或需要审批时，调用 inv_request_decision。"
        + _format_intake_brief_for_prompt(meta.get("intake_brief"))
    )
    agent.configure(
        ReActAgentConfig()
        .configure_prompt_template([
            {
                "role": "system",
                "content": system_prompt,
            }
        ])
        .configure_max_iterations(max_iters)
    )
    for card in cards:
        agent.ability_manager.add(card)

    if mode == "live":
        if live_model is None:
            from .agent import configured_model
            model, _info = configured_model(env_file, provider)
        else:
            model = live_model
        agent._llm = model
        agent._get_llm = lambda: model
    elif mode == "stub":
        class _StubPlanner:
            def __init__(self, planner):
                self.model_client_config = ModelClientConfig(
                    client_provider="OpenAI", api_key="unused", api_base="http://127.0.0.1:9/v1"
                )
                self.model_config = ModelRequestConfig(model="local-investigator-stub")
                self._planner = planner
                self.step = 0

            async def invoke(self, messages, **kwargs):
                self.step += 1
                last_content = str(getattr(messages[-1], "content", "")) if messages else ""
                if self._planner is not None:
                    action = self._planner(self.step, last_content)
                else:
                    action = None
                if isinstance(action, tuple) and len(action) == 2:
                    tname, targs = action
                    return AssistantMessage(
                        content="",
                        tool_calls=[ToolCall(id=f"inv-{self.step}", type="function", name=tname, arguments=json.dumps(targs, ensure_ascii=False))],
                    )
                if isinstance(action, str):
                    return AssistantMessage(content=action)
                return AssistantMessage(content="调查轮次已结束。")

            async def stream(self, messages, **kwargs):
                yield await self.invoke(messages, **kwargs)

        def _make_default_stub_planner(inv_meta: dict[str, Any]):
            repo_raw = inv_meta.get("repo_root")
            repo_p = Path(repo_raw) if repo_raw else None
            has_repo = bool(repo_p and repo_p.is_dir())
            script_rel = str(inv_meta.get("script_rel") or "").strip()
            has_script = bool(has_repo and script_rel and (repo_p / script_rel).is_file())
            brief = inv_meta.get("intake_brief") or {}
            suspects = brief.get("drift_suspects") or []
            state: dict[str, Any] = {"run_id": None}

            def _plan(step: int, last_content: str):
                if not has_repo:
                    return "离线 stub 模式未关联本地仓库，已结束本轮。"
                if step == 1:
                    return ("inv_inspect_topology", {})
                if step == 2 and has_script:
                    return ("inv_run_experiment", {"label": "offline_baseline"})
                if step == 3 and has_script:
                    try:
                        parsed = json.loads(last_content)
                        if isinstance(parsed, dict) and parsed.get("run_id"):
                            state["run_id"] = parsed["run_id"]
                    except (ValueError, TypeError):
                        pass
                    if suspects:
                        s0 = suspects[0]
                        return (
                            "inv_record_hypothesis",
                            {
                                "hyp_id": "H1",
                                "statement": f"[离线基线已采证] {s0.get('summary') or inv_meta.get('question')}",
                                "prediction": s0.get("suggested_experiment") or "需在隔离副本执行反事实干预进一步证伪或确认",
                                "status": "missing_fact",
                                **({"evidence_ref": state["run_id"]} if state["run_id"] else {}),
                            },
                        )
                return (
                    f"已完成离线拓扑检查"
                    f"{'与隔离基线试跑' if has_script else ''}。"
                    "如需开放式推理并自动证伪假设，请切换 live 模式或运行 Git/步级二分。"
                )

            return _plan

        model = _StubPlanner(scripted_plan if scripted_plan is not None else _make_default_stub_planner(meta))
        agent._llm = model
        agent._get_llm = lambda: model
    else:
        raise ValueError(f"Unsupported mode: {mode}")

    rail = _make_budget_rail(store, inv_id)
    await agent.register_rail(rail)

    token = _ACTIVE_CTX.set({"store": store, "inv_id": inv_id, "repo_root": meta.get("repo_root")})
    try:
        query_text = meta["question"]
        for attempt in range(2):
            try:
                await agent.invoke(
                    {"query": query_text},
                    session=create_agent_session(session_id=f"inv-{inv_id}-a{attempt}"),
                )
                break
            except Exception as exc:
                err_msg = str(exc)
                transient = any(
                    k in err_msg
                    for k in ("APIConnectionError", "Connection error", "Timeout", "finish_reason=length")
                )
                retry = live_model is None and transient and attempt == 0 and not rail.budget_hit
                store.append_event(
                    inv_id,
                    "transient_retry" if retry else "last_error",
                    "investigator",
                    {"attempt": attempt, "error": err_msg[:500]},
                )
                if retry:
                    cur = store.load(inv_id)["meta"]
                    trials_brief = [
                        {"label": t.get("label"), "run_id": t.get("run_id"), "returncode": t.get("returncode"), "stdout": str(t.get("stdout") or "")[-300:]}
                        for t in (cur.get("trials") or [])[-5:]
                    ]
                    hyps_brief = [
                        {"hyp_id": h.get("hyp_id"), "status": h.get("status"), "evidence_ref": h.get("evidence_ref")}
                        for h in (cur.get("hypotheses") or [])
                    ]
                    query_text = (
                        "请基于当前调查单已有试跑证据与假设账本，继续完成剩余核验、更新假设状态并视情况导出回归测试。"
                        f"\n已有试跑: {json.dumps(trials_brief, ensure_ascii=False)}"
                        f"\n当前假设: {json.dumps(hyps_brief, ensure_ascii=False)}"
                    )
                    await asyncio.sleep(2.0)
                    continue
                cur = store.load(inv_id)["meta"]
                if not rail.budget_hit and cur["status"] == "open":
                    store.set_status(inv_id, "failed", verdict=build_verdict(
                        checks={"investigation": "abstained_missing_fact"},
                        findings=[], counterfactuals=[], rule_refs=cur.get("rule_refs") or [],
                        has_reverse_check=False,
                    ))
                if cur.get("trials") or cur.get("budget", {}).get("steps_used", 0) > 0:
                    break
                raise
    finally:
        _ACTIVE_CTX.reset(token)

    final_loaded = store.load(inv_id)
    fmeta = final_loaded["meta"]
    if fmeta["status"] in {"open", "budget_exhausted"}:
        hyps = fmeta.get("hypotheses") or []
        confirmed = [h for h in hyps if h.get("status") == "confirmed"]
        needs_rule = [h for h in hyps if h.get("status") == "needs_rule"]
        missing_fact = [h for h in hyps if h.get("status") == "missing_fact"]
        checks: dict[str, str] = {}
        if confirmed:
            checks["investigation"] = "fail"
        elif needs_rule:
            checks["investigation"] = "needs_rule_decision"
        elif missing_fact:
            checks["investigation"] = "abstained_missing_fact"
        elif hyps and all(h.get("status") == "refuted" for h in hyps):
            checks["investigation"] = "pass"
        else:
            checks["investigation"] = "abstained_missing_fact"
        proofs = [store._proof(fmeta, h) for h in confirmed]
        # A partial proof cannot promote the entire investigation.
        has_rev = bool(proofs) and all(proofs) and all(h.get("claim_minimal") for h in confirmed)
        cfs = [{"matches_clean_control": True, "evidence_ref": h["evidence_ref"]}
               for h in confirmed] if all(proofs) else []
        verdict = build_verdict(
            checks=checks,
            findings=[{"kind": h["hyp_id"], "headline": h["statement"]} for h in confirmed],
            counterfactuals=cfs,
            rule_refs=fmeta.get("rule_refs") or [],
            has_reverse_check=has_rev,
        )
        if cfs:
            verdict["reasons"][-1] = (
                "Single input change matched expected stdout. Withdrawal restored original stdout."
                + (" Minimality applies only to this one changed input." if has_rev else "")
            )
        if rail.budget_hit or fmeta["status"] == "budget_exhausted":
            reasons = list(verdict.get("reasons") or [])
            if "budget_exhausted" not in reasons:
                reasons.append("budget_exhausted")
            verdict["reasons"] = reasons
            if confirmed and not (fmeta.get("exports") or []):
                try:
                    store.export_confirmed_repro_test(
                        inv_id,
                        hyp_id=str(confirmed[-1].get("hyp_id") or "") or None,
                        mode="continuous_regression",
                        intent="reproduce_bug",
                        run_self_check=False,
                    )
                except Exception:
                    pass
            store.set_status(inv_id, "budget_exhausted", verdict=verdict)
        else:
            store.set_status(inv_id, "completed", verdict=verdict)
    return store.load(inv_id)
