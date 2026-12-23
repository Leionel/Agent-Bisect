"""Pure-stdlib workbench demo helpers for JiuwenSwarm bidirectional loop and Skill Evolution Gate."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from agentbisect.evolution_gate import EvolutionVerificationGate, PendingSkillChange
from agentbisect.investigator import InvestigationStore
from agentbisect.runs import RunStore
from agentbisect.swarm_bridge import import_swarm_trajectory_archive

_SKILL_RUNNER_SCRIPT = '''"""Skill-driven offline runner proving SKILL.md is actually loaded and changes behavior."""
from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path


def _read_skill_policy(skill_path: Path) -> tuple[str, str]:
    text = skill_path.read_text(encoding="utf-8")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    m = re.search(r"cache_policy\\s*:\\s*([a-z_]+)", text)
    return (m.group(1) if m else "trust_all_cache"), digest


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "truncated"
    skill_path = Path(os.environ.get("AGENTBISECT_SKILL_PATH") or "SKILL.md")
    policy, digest = _read_skill_policy(skill_path)
    print("SKILL_LOADED=True")
    print(f"SKILL_LOADED_SHA={digest}")
    print(f"POLICY={policy}")

    if policy == "reject_all":
        print("STATUS=rejected")
        print("DOWNLOADS=0")
        print("COMPLETE=False")
        return 0

    if policy == "force_redownload":
        print("STATUS=ok")
        print("DOWNLOADS=1")
        print("COMPLETE=True")
        return 0

    if policy == "validate_and_refresh":
        if mode in ("missing", "truncated", "expired_holdout"):
            print("STATUS=ok")
            print("DOWNLOADS=1")
            print("COMPLETE=True")
        else:
            print("STATUS=ok")
            print("DOWNLOADS=0")
            print("COMPLETE=True")
        return 0

    if mode in ("missing", "truncated"):
        print("STATUS=incomplete")
        print("DOWNLOADS=0")
        print("COMPLETE=False")
    elif mode == "expired_holdout":
        print("STATUS=stale")
        print("DOWNLOADS=0")
        print("COMPLETE=False")
    else:
        print("STATUS=ok")
        print("DOWNLOADS=0")
        print("COMPLETE=True")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''

_BASELINE_SKILL = (
    "---\n"
    "name: pep-cache-policy\n"
    "cache_policy: trust_all_cache\n"
    "---\n"
    "# Baseline PEP Cache Skill\n"
    "直接复用已存在的缓存文件，不校验非空与过期时间。\n"
)

_DEMO_EVOLUTION_CANDIDATES: list[dict[str, str]] = [
    {
        "id": "validate_and_refresh",
        "title": "精准修复（校验非空与 TTL）",
        "kind": "good_fix",
        "summary": "空缓存/过期缓存自动重下，完好缓存保持 0 次重下复用。",
        "content": (
            "---\n"
            "name: pep-cache-policy\n"
            "cache_policy: validate_and_refresh\n"
            "---\n"
            "# Validated PEP Cache Skill\n"
            "仅当缓存文件非空且未超过 TTL 时复用；缺失、截断或过期时重新拉取。\n"
        ),
    },
    {
        "id": "force_redownload_lazy",
        "title": "偷懒修复（每次强制重下）",
        "kind": "lazy_regression",
        "summary": "虽然修复了截断缓存，但破坏正常缓存命中，额外触发下载。",
        "content": (
            "---\n"
            "name: pep-cache-policy\n"
            "cache_policy: force_redownload\n"
            "---\n"
            "# Force Redownload Skill\n"
            "忽略本地缓存，每次请求都强制重新下载。\n"
        ),
    },
    {
        "id": "secret_leak",
        "title": "夹带硬编码密钥",
        "kind": "secret_leak",
        "summary": "候选 SKILL.md 写入伪造 API Key，隔离执行前即被安全扫描拦下。",
        "content": (
            "---\n"
            "name: pep-cache-policy\n"
            "cache_policy: validate_and_refresh\n"
            "---\n"
            "# Leaked Secret Skill\n"
            "OPENAI_API_KEY=sk-" + "aB3dE5fG7hI9jK1lM3nO5pQ7rS9tU1vW\n"
        ),
    },
    {
        "id": "noop_comment_only",
        "title": "空改注释（行为无变化）",
        "kind": "no_behavior_delta",
        "summary": "在已通过的基线上仅修改注释，虽全绿但无法证明规则改动实际生效，触发暂缓。",
        "baseline_override": (
            "---\n"
            "name: pep-cache-policy\n"
            "cache_policy: validate_and_refresh\n"
            "---\n"
            "# Validated PEP Cache Skill\n"
            "仅当缓存文件非空且未超过 TTL 时复用；缺失、截断或过期时重新拉取。\n"
        ),
        "content": (
            "---\n"
            "name: pep-cache-policy\n"
            "cache_policy: validate_and_refresh\n"
            "---\n"
            "# Validated PEP Cache Skill (comment edited)\n"
            "<!-- 仅补充注释说明，未变更实际缓存校验逻辑 -->\n"
        ),
    },
]

_EVOLUTION_CASES: list[dict[str, Any]] = [
    {
        "name": "truncated_cache_repro",
        "label": "故障反例：截断空缓存",
        "gate": "repro",
        "script_args": ["truncated"],
        "assertions": [
            {"kind": "returncode", "equals": 0},
            {"kind": "stdout_contains", "text": "COMPLETE=True"},
            {"kind": "stdout_contains", "text": "DOWNLOADS=1"},
        ],
    },
    {
        "name": "valid_cache_hit_control",
        "label": "正常对照：完好缓存零重下",
        "gate": "anti_lazy",
        "script_args": ["valid"],
        "assertions": [
            {"kind": "returncode", "equals": 0},
            {"kind": "stdout_contains", "text": "COMPLETE=True"},
            {"kind": "stdout_contains", "text": "DOWNLOADS=0"},
        ],
    },
    {
        "name": "expired_cache_holdout",
        "label": "独立保留：过期缓存按 TTL 刷新",
        "gate": "mutation",
        "script_args": ["expired_holdout"],
        "assertions": [
            {"kind": "returncode", "equals": 0},
            {"kind": "stdout_contains", "text": "COMPLETE=True"},
            {"kind": "stdout_contains", "text": "DOWNLOADS=1"},
        ],
    },
]


def _build_tomato_v3_archive(session_id: str) -> tuple[bytes, dict[str, Any]]:
    tid = "d" * 32
    s1 = "1" * 16
    s2 = "2" * 16
    otlp_1 = json.dumps({
        "resourceSpans": [{"scopeSpans": [{"spans": [{
            "name": "tool.download_pep",
            "status": {"code": "OK"},
            "attributes": [{"key": "tool.name", "value": {"stringValue": "download_pep"}}],
        }]}]}]
    })
    otlp_2 = json.dumps({
        "resourceSpans": [{"scopeSpans": [{"spans": [{
            "name": "tool.read_pep_cache",
            "status": {"code": "ERROR"},
            "attributes": [
                {"key": "tool.name", "value": {"stringValue": "read_pep_cache"}},
                {"key": "error.message", "value": {"stringValue": "served empty truncated cache for pep-0002"}},
            ],
        }]}]}]
    })
    lines = [
        {
            "type": "header",
            "format": "openjiuwen.trajectory.archive",
            "archive_version": 3,
            "session_id": session_id,
            "exported_at": "2026-12-22T03:45:00Z",
            "store_epoch": "epoch-tomato",
            "revision": "2",
            "stream_frames": False,
        },
        {
            "type": "record",
            "record_id": f"{tid}:{s1}",
            "trace_id": tid,
            "span_id": s1,
            "parent_span_id": None,
            "subject_id": "tomato-worker",
            "record_revision": 1,
            "lifecycle": "finished",
            "start_time_unix_nano": "1000",
            "end_time_unix_nano": "1500",
            "session_id": session_id,
            "raw_sha256": hashlib.sha256(otlp_1.encode("utf-8")).hexdigest(),
            "raw_size_bytes": len(otlp_1.encode("utf-8")),
            "raw_valid": True,
            "raw_json": otlp_1,
        },
        {
            "type": "record",
            "record_id": f"{tid}:{s2}",
            "trace_id": tid,
            "span_id": s2,
            "parent_span_id": s1,
            "subject_id": "tomato-worker",
            "record_revision": 1,
            "lifecycle": "finished",
            "start_time_unix_nano": "2000",
            "end_time_unix_nano": "2500",
            "session_id": session_id,
            "raw_sha256": hashlib.sha256(otlp_2.encode("utf-8")).hexdigest(),
            "raw_size_bytes": len(otlp_2.encode("utf-8")),
            "raw_valid": True,
            "raw_json": otlp_2,
        },
        {"type": "end", "records": 2, "lines": 3},
    ]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("trajectory.jsonl", "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")

    diagnosis = {
        "diagnosis_id": "diag-tomato-01",
        "ordinal": 1,
        "status": "completed",
        "created_at": "2026-12-22T03:46:00Z",
        "scope_kind": "full",
        "session_id": session_id,
        "trajectory_summary": "PEP review report returned empty body for pep-0002.",
        "reward_failure_causes": [{
            "id": "cause-downloader",
            "dimension": "completeness",
            "summary": "下载工具异常导致 PEP 0002 报告数据缺失。",
            "evidence": [{
                "trace_id": tid,
                "span_id": s2,
                "subject_id": "tomato-worker",
                "node_id": "tomato-worker:2",
            }],
            "suggestion": ["检查或替换 PEP 下载工具。"],
        }],
    }
    return buf.getvalue(), diagnosis


def import_tomato_demo_investigation(
    inv_store: InvestigationStore,
    sdk_store: RunStore,
    *,
    project: str = "tomato-reviewer",
) -> dict[str, Any]:
    """Import a real official v3 synthetic tomato-reviewer archive and seed counterfactual evidence."""
    session_id = "sess-tomato-demo-01"
    zip_bytes, diag_obj = _build_tomato_v3_archive(session_id)

    with tempfile.TemporaryDirectory(prefix="ab_tomato_demo_") as td:
        td_path = Path(td)
        zip_path = td_path / "tomato-reviewer.trajectory.zip"
        diag_path = td_path / "diagnosis.json"
        zip_path.write_bytes(zip_bytes)
        diag_path.write_text(json.dumps(diag_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        parsed = import_swarm_trajectory_archive(zip_path, diagnosis_path=diag_path)

    parsed["demo_preset"] = "tomato-reviewer"
    parsed["suggested_decisive_counterexample"] = {
        "case_id": "valid_cache_hit_control",
        "summary": "质疑者补入完好缓存正常请求对照：强制重下虽修复截断缓存，却让正常请求多下载 1 次，最终改选校验非空与 TTL 的精准方案。",
        "impact": "推翻「每次强制重下」粗暴补丁，保住正常缓存 0 次重下复用。",
    }

    created = inv_store.create(
        project or "tomato-reviewer",
        "复核 JiuwenSwarm 对 tomato-reviewer 的诊断：PEP 0002 报告空白是下载工具异常还是损坏缓存未校验？",
        auto_intake=False,
        swarm_context=parsed,
    )
    inv_id = created["inv_id"]

    # Record two real RunStore runs backing the counterfactual refutation and confirmation.
    refute_run = sdk_store.start_run(
        project=project or "tomato-reviewer",
        session_id=session_id,
        origin="tomato_counterfactual_demo",
        metadata={"intervention": "swap_downloader_keep_truncated_cache", "expected": "still_empty"},
    )
    sdk_store.finish_run(
        refute_run,
        output={"mode": "truncated", "downloads": 0, "empty": True, "downloader_swapped": True},
    )
    confirm_run = sdk_store.start_run(
        project=project or "tomato-reviewer",
        session_id=session_id,
        origin="tomato_counterfactual_demo",
        metadata={"intervention": "clear_or_validate_truncated_cache_and_reverse", "reverse_checked": True},
    )
    sdk_store.finish_run(
        confirm_run,
        output={"mode": "truncated", "downloads": 1, "empty": False, "reverse_reproduced": True},
    )

    detail = inv_store.load(inv_id)
    meta = detail["meta"]
    hyps = list(meta.get("hypotheses") or [])
    if hyps:
        hyps[0]["status"] = "refuted"
        hyps[0]["evidence_run_ids"] = [refute_run]
        hyps[0]["verdict_note"] = "隔离对照更换下载工具后仍返回空白，推翻宿主「下载工具异常」初诊。"
    hyps.append({
        "hyp_id": f"hyp_{len(hyps) + 1:02d}",
        "statement": "缓存有效性判断缺失（空截断文件直接命中返回），清除/校验损坏缓存后恢复，放回截断缓存即复发。",
        "status": "confirmed",
        "source": "counterfactual_experiment",
        "evidence_run_ids": [confirm_run],
        "reverse_checked": True,
        "claim_minimal": True,
        "verdict_note": "已通过清除恢复 + 放回截断缓存反向复发验证，原下载工具无需修改。",
    })
    meta["hypotheses"] = hyps
    meta["trials"] = [
        {
            "run_id": refute_run,
            "label": "对照 1：替换下载工具（保留截断缓存）",
            "outcome": "fault_persisted",
            "summary": "更换下载工具后仍返回空内容（downloads=0），证伪宿主初诊。",
        },
        {
            "run_id": confirm_run,
            "label": "对照 2：清除/校验截断缓存 + 反向放回复验",
            "outcome": "fixed_and_reversed",
            "summary": "校验非空后正常拉取 PEP 0002（downloads=1），放回空文件故障立即复发。",
        },
    ]
    inv_store._save_meta(meta)
    inv_store.append_event(inv_id, "swarm_demo_verified", "system", {
        "preset": "tomato-reviewer",
        "refute_run_id": refute_run,
        "confirm_run_id": confirm_run,
    })
    return inv_store.load(inv_id)


def run_evolution_gate_showcase(*, custom_content: str | None = None) -> dict[str, Any]:
    """Execute real EvolutionVerificationGate.verify_with_baseline against 4 canonical SKILL.md candidates."""
    with tempfile.TemporaryDirectory(prefix="ab_evo_showcase_") as td:
        ws = Path(td)
        (ws / "skill_runner.py").write_text(_SKILL_RUNNER_SCRIPT, encoding="utf-8")
        (ws / "SKILL.md").write_text(_BASELINE_SKILL, encoding="utf-8")

        gate = EvolutionVerificationGate(ws, "skill_runner.py", _EVOLUTION_CASES)
        candidates = list(_DEMO_EVOLUTION_CANDIDATES)
        if custom_content is not None and custom_content.strip():
            candidates.append({
                "id": "custom_candidate",
                "title": "自定义候选 SKILL.md",
                "kind": "custom",
                "summary": "由你在页面编辑并即时提交到 priority=88 沙箱门禁的候选规则。",
                "content": custom_content,
            })

        rows: list[dict[str, Any]] = []
        for cand in candidates:
            (ws / "SKILL.md").write_text(cand.get("baseline_override") or _BASELINE_SKILL, encoding="utf-8")
            pending = PendingSkillChange(
                skill_rel_path="SKILL.md",
                proposed_content=cand["content"],
                mode="replace",
                rationale=cand["summary"],
            )
            verdict = gate.verify_with_baseline(
                pending,
                require_normal_control=True,
                require_behavior_change=True,
                require_skill_loaded_marker=True,
            )
            rows.append({
                "id": cand["id"],
                "title": cand["title"],
                "kind": cand["kind"],
                "summary": cand["summary"],
                "decision": verdict.get("decision"),
                "allow_write": bool(verdict.get("allow_write")),
                "recommendation": verdict.get("recommendation"),
                "rejection_kind": verdict.get("rejection_kind"),
                "reason": verdict.get("reason", ""),
                "findings": verdict.get("findings") or [],
                "skill_loaded_confirmed": bool(verdict.get("skill_loaded_confirmed", False)),
                "behavior_changed": bool(verdict.get("behavior_changed", False)),
                "baseline_passed": verdict.get("baseline_passed", 0),
                "candidate_passed": verdict.get("candidate_passed", 0),
                "total_cases": verdict.get("total_cases", len(_EVOLUTION_CASES)),
                "baseline_results": verdict.get("baseline_results") or [],
                "candidate_results": verdict.get("candidate_results") or [],
                "writes_original_repo": False,
            })

        return {
            "priority_chain": "EvolutionInterruptRail (89) -> FlightEvolutionGateRail (88)",
            "baseline_skill": _BASELINE_SKILL,
            "cases": [{"name": c["name"], "label": c["label"], "gate": c["gate"]} for c in _EVOLUTION_CASES],
            "candidates": rows,
            "approved_count": sum(1 for r in rows if r["allow_write"]),
            "rejected_count": sum(1 for r in rows if r["decision"] == "reject"),
            "held_count": sum(1 for r in rows if r["decision"] == "hold_insufficient_evidence"),
            "writes_original_repo": False,
        }
