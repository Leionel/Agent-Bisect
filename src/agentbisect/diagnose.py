"""Domain-agnostic diagnostic loop, sensitivity prober, and proactive advisor.

Operates strictly on generic RunStore traces, workspace trees, tool call args,
and Level-2 Manifest definitions without hardcoding any domain filenames, tools,
or expected answers.
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

from .checks import RuleRef, build_verdict, evidence, export_regression, update_watch
from .runner import GenericRunner, Manifest
from .runs import Interventions, RunStore, diff_runs, _write_json

_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_.-])(-?\d+(?:\.\d+)?)(?![A-Za-z0-9_.-])")


def _extract_numbers(text: str) -> set[str]:
    return set(_NUMBER_RE.findall(text or ""))


def audit_run(store: RunStore, run_id: str) -> dict[str, Any]:
    """Level-1 read-only check comparing final outputs against tool observations."""
    loaded = store.load_run(run_id)
    meta = loaded["meta"]
    events = loaded["events"]
    tool_finishes = [
        ev for ev in events
        if ev.get("kind") == "tool" and (ev.get("payload") or {}).get("phase") == "finish"
    ]
    tool_text = json.dumps([ev.get("payload") for ev in tool_finishes], ensure_ascii=False)
    tool_nums = _extract_numbers(tool_text)

    findings: list[dict[str, Any]] = []
    if meta.get("error_count", 0) > 0:
        findings.append({
            "kind": "runtime_error",
            "severity": "high",
            "headline": f"运行期捕获到 {meta['error_count']} 处异常事件",
            "detail": "请查看 events.jsonl 中 kind=error 的记录。",
        })

    # Inspect newly added/modified text/markdown artifacts for unsupported numeric claims
    changed = (meta.get("file_diff") or {}).get("added", []) + (meta.get("file_diff") or {}).get("modified", [])
    for rel in changed:
        if rel.lower().endswith((".md", ".txt")):
            p = store.artifact_path(run_id, "after", rel)
            if p.is_file():
                body = p.read_text(encoding="utf-8", errors="replace")
                nums = _extract_numbers(body)
                unsupported = sorted(n for n in nums if n not in tool_nums)
                if unsupported and tool_finishes:
                    findings.append({
                        "kind": "unsupported_numeric_claim",
                        "severity": "medium",
                        "artifact": rel,
                        "headline": f"{rel} 中存在未在工具返回里出现的数值",
                        "detail": f"未匹配数值: {', '.join(unsupported[:6])}",
                    })

    unisolated = (meta.get("capabilities") or {}).get("external_tools_unisolated") or []
    if unisolated:
        findings.append({
            "kind": "unisolated_tools",
            "severity": "info",
            "headline": "存在未声明沙箱桩的外部工具",
            "detail": f"以下工具在分叉实验中应屏蔽或人工确认: {', '.join(unisolated)}",
        })

    return {
        "run_id": run_id,
        "project": meta.get("project"),
        "tool_count": len(tool_finishes),
        "changed_files": changed,
        "findings": findings,
    }


def _discover_probe_candidates(loaded: dict[str, Any]) -> dict[str, Any]:
    """Infer input files, intermediate state files, and tunable boolean tool args."""
    meta = loaded["meta"]
    events = loaded["events"]
    reads: set[str] = set()
    writes: set[str] = set()
    tool_calls: list[dict[str, Any]] = []
    tool_schemas: dict[str, dict[str, Any]] = {}

    for ev in events:
        if ev.get("kind") == "model":
            for ts in (ev.get("payload") or {}).get("tool_schemas") or []:
                if isinstance(ts, dict) and ts.get("name"):
                    tool_schemas[ts["name"]] = ts.get("parameters") or {}
        if ev.get("kind") == "tool" and (ev.get("payload") or {}).get("phase") == "finish":
            reads.update(ev.get("reads") or [])
            writes.update(ev.get("writes") or [])
            raw_args = (ev.get("payload") or {}).get("args")
            parsed_args = raw_args
            if isinstance(raw_args, str):
                try:
                    parsed_args = json.loads(raw_args)
                except ValueError:
                    parsed_args = {}
            if not isinstance(parsed_args, dict):
                parsed_args = {}
            tool_calls.append({
                "name": ev.get("name"),
                "args": parsed_args,
                "reads": ev.get("reads") or [],
                "writes": ev.get("writes") or [],
                "result": (ev.get("payload") or {}).get("result"),
            })

    files_before = meta.get("files_before") or {}
    files_after = meta.get("files_after") or {}

    # Candidate input files: read by a tool and not written, or present before run and unchanged
    input_files = sorted(
        f for f in (reads - writes) if f in files_after and f.lower().endswith((".csv", ".json", ".txt"))
    )
    if not input_files:
        input_files = sorted(
            f for f in files_before if f.lower().endswith((".csv", ".json")) and f in files_after
        )

    # Candidate output documents (reports/summaries) vs state/cache artifacts
    added_or_mod = sorted(set((meta.get("file_diff") or {}).get("added", []) + (meta.get("file_diff") or {}).get("modified", [])))
    report_files = [f for f in added_or_mod if f.lower().endswith((".md", ".txt", ".html"))]
    state_files = [f for f in added_or_mod if f.lower().endswith((".json", ".sqlite", ".db"))]

    # Tunable boolean args on tools (from observed call args OR tool parameter schemas)
    bool_toggles: list[dict[str, Any]] = []
    seen_toggles: set[tuple[str, str]] = set()
    for tc in tool_calls:
        tname = tc["name"] or ""
        for k, v in tc["args"].items():
            if isinstance(v, bool) and (tname, k) not in seen_toggles:
                seen_toggles.add((tname, k))
                bool_toggles.append({"tool": tname, "arg": k, "from": v, "to": not v})
        props = (tool_schemas.get(tname) or {}).get("properties") or {}
        for k, pspec in props.items():
            if isinstance(pspec, dict) and pspec.get("type") == "boolean" and (tname, k) not in seen_toggles:
                default_val = pspec.get("default")
                cur = tc["args"].get(k, default_val if isinstance(default_val, bool) else True)
                seen_toggles.add((tname, k))
                bool_toggles.append({"tool": tname, "arg": k, "from": cur, "to": not cur})

    return {
        "input_files": input_files,
        "report_files": report_files,
        "state_files": state_files,
        "bool_toggles": bool_toggles,
        "tool_calls": tool_calls,
    }


def _perturb_csv_bytes(raw: bytes, protected=(), *, value=None) -> tuple[bytes, dict[str, Any]] | None:
    """Generically perturb the last numeric cell in a CSV file."""
    text = raw.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) < 2:
        return None
    header, body = rows[0], rows[1:]
    for r_idx in range(len(body) - 1, -1, -1):
        for c_idx in range(len(body[r_idx]) - 1, -1, -1):
            if c_idx >= len(header) or header[c_idx] in protected or header.count(header[c_idx]) != 1:
                continue
            cell = body[r_idx][c_idx].strip()
            try:
                num = float(cell)
            except ValueError:
                continue
            new_val = round(num + 30.0, 4) if num >= 0 else round(num - 30.0, 4)
            if value is not None:
                new_val = float(value)
                if not math.isfinite(new_val) or new_val == num:
                    raise ValueError("请填写与原值不同的有限数值")
            old_str = body[r_idx][c_idx]
            body[r_idx][c_idx] = str(new_val)
            buf = io.StringIO(newline="")
            writer = csv.writer(buf)
            writer.writerow(header)
            writer.writerows(body)
            return buf.getvalue().encode("utf-8"), {
                "row": r_idx + 1,
                "column": header[c_idx] if c_idx < len(header) else str(c_idx),
                "old": old_str,
                "new": str(new_val),
            }
    return None


def _read_text_artifacts(store: RunStore, run_id: str, rels: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for rel in rels:
        p = store.artifact_path(run_id, "after", rel)
        if p.is_file():
            out[rel] = p.read_text(encoding="utf-8", errors="replace")
    return out


async def _llm_synthesize(
    manifest: Manifest,
    report_summary: dict[str, Any],
    *,
    env_file: Path | None,
    provider: str | None,
) -> dict[str, Any] | None:
    try:
        from openjiuwen.core.foundation.llm import SystemMessage, UserMessage
        from .agent import configured_model, parse_json
    except Exception:
        return None
    try:
        model, info = configured_model(env_file or Path(".env"), provider)
    except Exception:
        return None

    sys_prompt = (
        "你是 AgentBisect 自主诊断分析员。只根据提供的运行摘要、工具调用、输入输出文件差分"
        "与反事实对照实验结果给出结论。不得编造未提供的事实。"
        '返回 JSON 对象：{"root_cause": str, "recommendation": str, "next_probe": str}。'
    )
    user_prompt = json.dumps(
        {
            "project": manifest.project,
            "description": manifest.description,
            "watches": manifest.watches,
            "evidence": report_summary,
        },
        ensure_ascii=False,
    )
    try:
        resp = await model.invoke([SystemMessage(content=sys_prompt), UserMessage(content=user_prompt)])
        parsed = parse_json(resp.content)
        parsed["_model"] = info
        return parsed
    except Exception:
        return None


async def protected_probe(runner, base, files, columns, candidates, trials, budget, options):
    if not columns:
        return evidence(rule=False)
    if not files or not candidates or len(trials) + 3 > budget:
        return evidence(fact=False)
    for name in candidates:
        if not name.lower().endswith(".csv"):
            continue
        path = runner.manifest.seed_workspace / name
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))
        if len(rows) < 2:
            continue
        column = next((c for c in columns if c in rows[0]), None)
        if column is None or len(rows[-1]) <= rows[0].index(column):
            continue
        idx = rows[0].index(column)
        old = rows[-1][idx]
        rows[-1][idx] = old + "_probe"

        def change(ws):
            with (ws / name).open("w", encoding="utf8", newline="") as stream:
                csv.writer(stream).writerows(rows)
            return dict(file=name, column=column, old=old, new=rows[-1][idx])

        def outputs(result):
            meta = result["meta"]
            if meta["status"] != "completed" or meta["error_count"]:
                return None
            return [meta["files_after"].get(f) for f in files]

        values = [outputs(base)]
        for role, mut in (("repeat", None), ("non_interference", change)):
            result = await runner.execute(mutator=mut, tag=role, origin="fork",
                                          parent_run_id=base["run_id"], **options)
            trials.append(dict(role=role, run_id=result["run_id"], mutation=result["mutation"]))
            values.append(outputs(result))
        if any(not v or not all(v) for v in values) or values[0] != values[1]:
            return evidence(fact=False)
        return evidence(passed=values[1] == values[2])
    return evidence(capability=False)


async def investigate_manifest(
    manifest_path: Path | str,
    store: RunStore,
    *,
    mode: str = "stub",
    budget: int = 6,
    probe_only: bool = False,
    value: float | None = None,
    expected_mutation: dict | None = None,
    parent: str | None = None,
    propose=None,
    env_file: Path | None = None,
    provider: str | None = None,
) -> dict[str, Any]:
    """Autonomously probe a Level-2 agent for state/cache staleness & counterfactual fixes."""
    if not 3 <= budget <= 64:
        raise ValueError("budget must be 3–64 runs, including baseline")
    manifest = Manifest.load(manifest_path)
    runner = GenericRunner(manifest, store)
    diag_id = uuid4().hex[:12]

    # 1. Baseline run on seed workspace
    base = await runner.execute(mode=mode, origin="live", env_file=env_file, provider=provider, tag="base")
    base_loaded = store.load_run(base["run_id"])
    base_audit = audit_run(store, base["run_id"])
    cands = _discover_probe_candidates(base_loaded)

    trials: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = list(base_audit["findings"])
    advices: list[dict[str, Any]] = []
    counterfactuals: list[dict[str, Any]] = []

    state_check = evidence(fact=False)
    if not cands["input_files"]:
        status = "inconclusive"
        advices.append({
            "id": "adv-no-input",
            "kind": "missing_evidence",
            "priority": "info",
            "source": "deterministic",
            "headline": "未检测到可扰动的结构化输入文件",
            "why": "运行记录中未发现独立读入的 .csv/.json/.txt 文件。",
            "evidence_refs": [{"label": "基线运行", "target": f"run/{base['run_id']}"}],
        })
    else:
        perturbed = None
        for target_input in cands["input_files"]:
            if not target_input.lower().endswith(".csv"):
                continue
            raw_input = (Path(base["workspace"]) / target_input).read_bytes()
            try:
                perturbed = _perturb_csv_bytes(raw_input, manifest.protected_columns, value=value)
            except (UnicodeError, csv.Error):
                continue
            if perturbed:
                break

        if perturbed is None:
            state_check = evidence(capability=False)
            status = "inconclusive"
        else:
            new_bytes, change_desc = perturbed
            if expected_mutation and {"file": target_input, **change_desc} != expected_mutation:
                raise ValueError("输入位置或原值已变化，请另建调查")

            def _apply_perturbation(ws: Path) -> dict[str, Any]:
                (ws / target_input).write_bytes(new_bytes)
                return {"file": target_input, **change_desc}

            # 2. Sensitivity probe on POST-BASELINE workspace (retains caches/intermediate state)
            carried = await runner.execute(
                source_workspace=Path(base["workspace"]),
                mutator=_apply_perturbation,
                mode=mode,
                parent_run_id=base["run_id"],
                origin="fork",
                env_file=env_file,
                provider=provider,
                tag="probe-carried",
            )
            diff_carried = diff_runs(store, base["run_id"], carried["run_id"])
            trials.append({"role": "carried_state_probe", "run_id": carried["run_id"], "mutation": carried["mutation"]})

            # 3. Clean-seed control with the exact same perturbed input (no carried cache/state)
            clean_ctrl = await runner.execute(
                source_workspace=manifest.seed_workspace,
                mutator=_apply_perturbation,
                mode=mode,
                parent_run_id=base["run_id"],
                origin="fork",
                env_file=env_file,
                provider=provider,
                tag="probe-clean",
            )
            trials.append({"role": "clean_seed_control", "run_id": clean_ctrl["run_id"], "mutation": clean_ctrl["mutation"]})

            diff_clean = diff_runs(store, base["run_id"], clean_ctrl["run_id"])
            check_files = cands["report_files"] or sorted(diff_carried["output_files"]["unchanged"])
            carried_texts = _read_text_artifacts(store, carried["run_id"], check_files)
            clean_texts = _read_text_artifacts(store, clean_ctrl["run_id"], check_files)
            base_texts = _read_text_artifacts(store, base["run_id"], check_files)

            clean_state = _read_text_artifacts(store, clean_ctrl["run_id"], cands["state_files"])
            base_state = _read_text_artifacts(store, base["run_id"], cands["state_files"])

            def _nums_map(texts: dict[str, str]) -> dict[str, set[str]]:
                return {k: _extract_numbers(v) for k, v in texts.items()}

            state_stale = any(
                f in diff_carried["output_files"]["unchanged"]
                and f not in diff_clean["output_files"]["unchanged"]
                for f in cands["state_files"]
            )
            nums_diverged = _nums_map(carried_texts) != _nums_map(clean_texts)
            text_diverged_deterministic = (mode != "live") and (carried_texts != clean_texts)
            stale_detected = nums_diverged or text_diverged_deterministic

            counterfactuals: list[dict[str, Any]] = []
            resolved_by: dict[str, Any] | None = None

            valid = bool(cands["report_files"]) and all(
                r["meta"]["status"] == "completed" and not r["meta"]["error_count"]
                for r in (base, carried, clean_ctrl)) and all(
                len(t) == len(check_files) for t in (base_texts, carried_texts, clean_texts))
            state_check = evidence(fact=valid and base_texts != clean_texts,
                                   passed=not stale_detected)
            if not valid:
                status = "inconclusive"
            elif stale_detected:
                findings.append({
                    "kind": "stale_state_or_cache",
                    "severity": "high",
                    "headline": f"修改 {target_input}（{change_desc['column']}: {change_desc['old']} → {change_desc['new']}）后，携带旧状态的输出与干净重建不一致",
                    "carried_outputs": carried_texts,
                    "clean_outputs": clean_texts,
                    "unchanged_state_files": [
                        f for f in cands["state_files"] if f in diff_carried["output_files"]["unchanged"]
                    ],
                })
                advices.append({
                    "id": "adv-stale-detected",
                    "kind": "blind_spot",
                    "priority": "critical",
                    "source": "deterministic",
                    "headline": f"输入 {target_input} 更新后疑似命中过期缓存",
                    "why": "同一扰动输入在保留基线工作区产物时与全新起点输出不一致。",
                    "expected_gain": "定位触发过期的工具参数或状态依赖",
                    "evidence_refs": [
                        {"label": "保留状态试跑", "target": f"run/{carried['run_id']}"},
                        {"label": "干净起点对照", "target": f"run/{clean_ctrl['run_id']}"},
                    ],
                })

                # Test one cause at a time. Only remove files created by the baseline.
                pending = list(cands["bool_toggles"])
                if state_stale:
                    pending.extend({"remove_state": f, "hypothesis": f"移除 {f} 后可恢复干净对照的结果"}
                                   for f in findings[-1]["unchanged_state_files"]
                                   if f in base["meta"]["file_diff"]["added"])
                while not probe_only and len(trials) + 1 < budget and resolved_by is None:
                    # A trusted planner can refine its next experiment after every observation.
                    if propose:
                        toggle = propose(cands, list(counterfactuals), findings)
                    else:
                        toggle = pending.pop(0) if pending else None
                    if not toggle:
                        break
                    if any(t["intervention"] == toggle for t in counterfactuals):
                        break
                    remove = toggle.get("remove_state")
                    if remove:
                        if remove not in cands["state_files"] or remove not in base["meta"]["file_diff"]["added"]:
                            raise ValueError("Not a generated state file")
                        iv = None
                        action = f"移除 {remove}"
                    else:
                        if toggle["tool"] not in {call["name"] for call in cands["tool_calls"]}:
                            raise ValueError("Unknown hypothesis tool")
                        iv = Interventions(tool_arg_overrides={toggle["tool"]: {toggle["arg"]: toggle["to"]}})
                        action = f"强制 {toggle['tool']}({toggle['arg']}={toggle['to']})"

                    def experiment(ws):
                        if remove:
                            (ws / remove).unlink()
                        return _apply_perturbation(ws)

                    cf = await runner.execute(
                        source_workspace=Path(base["workspace"]),
                        mutator=experiment,
                        mode=mode,
                        parent_run_id=carried["run_id"],
                        origin="fork",
                        interventions=iv,
                        env_file=env_file,
                        provider=provider,
                        tag="counterfactual",
                    )
                    cf_texts = _read_text_artifacts(store, cf["run_id"], check_files)
                    cf_state = _read_text_artifacts(store, cf["run_id"], cands["state_files"])
                    state_fixed = (not cands["state_files"]) or (cf_state == clean_state and cf_state != base_state)
                    nums_fixed = any(_nums_map(clean_texts).values()) and _nums_map(cf_texts) == _nums_map(clean_texts)
                    matches_clean = bool(
                        cf["meta"]["status"] == "completed" and not cf["meta"]["error_count"]
                        and (remove or cf["meta"]["interventions_applied"]) and state_fixed
                        and (cf_texts == clean_texts if mode == "stub" else
                             nums_fixed and cf_texts.keys() == clean_texts.keys()))
                    diff_cf = diff_runs(store, carried["run_id"], cf["run_id"])
                    entry = {
                        "run_id": cf["run_id"],
                        "intervention": toggle,
                        "hypothesis": toggle.get("hypothesis") or f"{action} 可恢复干净对照的结果",
                        "outcome": "supported" if matches_clean else "not_supported",
                        "matches_clean_control": matches_clean,
                        "modified_files": diff_cf["output_files"]["modified"],
                    }
                    counterfactuals.append(entry)
                    trials.append({"role": "counterfactual", **entry})
                    if matches_clean and resolved_by is None:
                        resolved_by = entry

                if resolved_by is not None:
                    advices.append({
                        "id": "adv-fix-verified",
                        "kind": "fix_proposal",
                        "priority": "high",
                        "source": "deterministic",
                        "headline": f"{action} 可消除本次过期输出",
                        "why": f"在相同带缓存工作区上施加该干预后，报告通过干净起点对照检查（修改了 {', '.join(resolved_by['modified_files'])}）。",
                        "expected_gain": "建议按文件内容摘要校验缓存键，并将本次数值扰动固化为回归测试",
                        "evidence_refs": [{"label": "反事实修复分支", "target": f"run/{resolved_by['run_id']}"}],
                        "status": "adopted_hit",
                    })
                    status = "confirmed_and_mitigated"
                else:
                    status = "confirmed_unmitigated"
            else:
                status = "no_signal"
                if base_texts == clean_texts:
                    status = "inconclusive"

    protected = await protected_probe(
        runner, base, cands["report_files"], manifest.protected_columns, cands["input_files"],
        trials, budget, dict(mode=mode, env_file=env_file, provider=provider))
    checks = {"state_consistency": state_check, "non_interference": protected}
    if protected == "fail":
        findings.append(dict(kind="non_interference", severity="high",
                             headline="同输入复跑稳定，但替换受保护字段后报告发生变化"))
        if status in ("no_signal", "inconclusive"):
            status = "confirmed_unmitigated"
    rule_refs: list[dict[str, Any]] = []
    if getattr(manifest, "description", ""):
        rule_refs.append(
            RuleRef(
                rule_id=f"{manifest.project}:description",
                text=str(manifest.description),
                source=str(manifest.path),
                version="1",
                scope="project",
                verifier="manifest_description",
            ).to_dict()
        )
    for spec in manifest.watches:
        req = str(spec.get("requirement") or "").strip()
        if req:
            targets = spec.get("target_checks") or []
            rule_refs.append(
                RuleRef(
                    rule_id=f"{manifest.project}:{spec.get('id', 'watch')}",
                    text=req,
                    source=str(manifest.path),
                    version="1",
                    scope="watch",
                    verifier=",".join(str(t) for t in targets) if targets else "manual",
                ).to_dict()
            )
    verdict = build_verdict(
        checks=checks,
        findings=findings,
        counterfactuals=counterfactuals,
        rule_refs=rule_refs,
        has_reverse_check=False,
    )
    diag_dir = store.root / "diagnoses"
    diag_dir.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "diag_id": diag_id,
        "parent": parent,
        "operation": "recheck" if parent else "probe" if probe_only else "investigate",
        "protected_columns": list(manifest.protected_columns),
        "project": manifest.project,
        "manifest": str(manifest.path),
        "mode": mode,
        "status": status,
        "verdict": verdict,
        "baseline_run_id": base["run_id"],
        "candidates": {k: cands[k] for k in ("input_files", "report_files", "state_files", "bool_toggles")},
        "trials": trials,
        "findings": findings,
        "advices": advices,
        "watches": manifest.watches,
        "budget": budget,
        "checks": checks,
        "watch_results": [update_watch(store, manifest.project, spec, checks, diag_id,
                                       base["meta"].get("revision_set", {})) for spec in manifest.watches],
    }
    if state_check in ("pass", "fail") and mode == "stub":
        report["regression"] = export_regression(store.root / "regressions", report)

    if mode == "live":
        llm_notes = await _llm_synthesize(
            manifest,
            {
                "status": status,
                "findings": findings,
                "trials": trials,
            },
            env_file=env_file,
            provider=provider,
        )
        if llm_notes is not None:
            report["llm_synthesis"] = llm_notes
            advices.append({
                "id": "adv-llm-summary",
                "kind": "fix_proposal",
                "priority": "info",
                "source": "llm_assisted",
                "headline": re.split(r"(?<=[。！？])|\n", str(llm_notes.get("root_cause") or "模型分析").strip(), maxsplit=1)[0],
                "why": str(llm_notes.get("recommendation", "")),
                "expected_gain": str(llm_notes.get("next_probe", "")),
                "evidence_refs": [{"label": "基线运行", "target": f"run/{base['run_id']}"}],
            })

    _write_json(diag_dir / f"{diag_id}.json", report)
    return report
