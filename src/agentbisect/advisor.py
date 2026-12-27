"""Read-only change impact analysis. Discovery never imports the project or a test."""
from __future__ import annotations

import ast
from collections import Counter, defaultdict
from hashlib import sha256
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
from statistics import median
from typing import Any

from .behavior_memory import parse_behavior_markdown
from .investigator import InvestigationStore
from .memory_guard import parse_dreaming_markdown
from .postmortem import compute_incident_fingerprint
from .sanitize import sanitize_text


def _relative(name):
    path = PureWindowsPath(name)
    if path.anchor or ".." in path.parts or not path.parts or ":" in str(path):
        raise ValueError("改动文件必须是仓库内相对路径。")
    return path.as_posix()


def _local_file(root, file):
    """Reject linked directories as well as linked files, including Windows junctions."""
    if ".." in file.parts or not file.is_relative_to(root):
        return False
    path = root
    for part in file.relative_to(root).parts:
        path = path / part
        if path.is_symlink() or path.is_junction():
            return False
    return path.is_file()


def _source_symbols(repo, changes):
    symbols = defaultdict(set)
    remaining = 4 * 1024 * 1024
    for name in sorted(changes):
        path = repo / name
        try:
            if path.suffix != ".py" or not _local_file(repo, path):
                continue
            size = path.stat().st_size
            if size > min(remaining, 512 * 1024):
                continue
            remaining -= size
            tree = ast.parse(path.read_bytes())
            for node in ast.walk(tree):
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    symbols[node.name.casefold()].add(name)
        except (OSError, SyntaxError, ValueError, RecursionError):
            continue
    return symbols


def _match(meta, changes, modules, symbols):
    brief = meta.get("intake_brief") or {}
    facts = [meta.get("question"), meta.get("script_rel"), meta.get("affected_files"),
             meta.get("hypotheses"), meta.get("verdict"), meta.get("bisect_result"),
             brief.get("drift_suspects"), brief.get("static_hypotheses")]
    # Do not match against an entire intake inventory: that would implicate every module.
    text = json.dumps(facts, ensure_ascii=False).replace("\\\\", "/").casefold()
    paths = set(re.findall(r"[\w./-]+\.\w+", text))
    direct = {name for name in changes if name.casefold() in paths}
    if direct:
        return "path", direct
    words = set(re.findall(r"\w+", text))
    for reason, index in (("module", modules), ("symbol", symbols)):
        matched = {file for word in words.intersection(index) for file in index[word]}
        if matched:
            return reason, matched
    return "", set()


def _advisories(repo, changes, memory, ledger, project, source_id, *, shared):
    # Legacy project memories without an owner are unsafe in a shared ledger.
    stale, bindings = [], defaultdict(set)
    for path in sorted((memory / "behavior_memory").glob("*.md")):
        try:
            if not _local_file(memory, path):
                continue
            rule = parse_behavior_markdown(path.read_text("utf-8"))
            if (rule.status != "active" or rule.project not in ("", project)
                    or rule.source_id not in ("", source_id)):
                continue
            files = {_relative(f) for f in rule.affected_files}
            related = changes & files
            if not related:
                continue
            missing = sorted(f for f in related if not _local_file(repo, repo / f))
            if missing:
                stale.append(dict(rule_id=rule.rule_id, reason="missing_file", files=missing))
            modified = []
            for name in sorted(related - set(missing)):
                baseline = rule.verified_hashes.get(name)
                if baseline:
                    with (repo / name).open("rb") as src:
                        if hashlib.file_digest(src, "sha256").hexdigest() == baseline:
                            continue
                modified.append(name)
            if modified:
                stale.append(dict(rule_id=rule.rule_id, reason="modified_since_verified", files=modified,
                                  verified_commit=rule.verified_commit,
                                  comparison="sha256" if all(n in rule.verified_hashes for n in modified)
                                  else "changed_files"))
            if not missing and rule.repro_test:
                bindings[rule.repro_test.replace("\\", "/")].update(related)
        except (OSError, ValueError, TypeError):
            continue
    for path in sorted((ledger / "dreaming_memory").glob("*.md")):
        try:
            if not _local_file(ledger, path):
                continue
            entry = parse_dreaming_markdown(path.read_text("utf-8"))
            if entry.project and entry.project != project:
                continue
            if shared and not entry.project and entry.scope != "global":
                continue
            if entry.status == "active" and not entry.tombstone and entry.is_expired():
                stale.append(dict(rule_id=entry.memory_id, reason="expired", expires_at=entry.expires_at))
        except (OSError, ValueError, TypeError):
            continue
    return stale, bindings


def _history(folder, scope):
    history = defaultdict(list)
    for filename in ("suite_runs.jsonl", "advisor_runs.jsonl"):
        path = folder / filename
        if not _local_file(folder, path):
            continue
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                    if row.get("scope", scope) != scope:
                        continue
                    for item in row["tests"]:
                        if not isinstance(item, dict) or "passed" not in item or type(item["passed"]) not in (bool, type(None)):
                            continue
                        key = item.get("id") or item.get("name")
                        if isinstance(key, str):
                            history[key].append({**item, "run_at": row.get("run_at"),
                                                 "revision": row.get("revision")})
                except (KeyError, ValueError, TypeError, AttributeError):
                    continue
    return history


def _test_fields(source):
    # Only read literals. Never load a conftest, import a test module or evaluate an expression.
    fields = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            key = node.targets[0].id
            if key in ("EXPORT_MODE", "EXPORT_INTENT", "SCRIPT_REL", "FILE_OVERRIDES", "CASES"):
                fields[key] = ast.literal_eval(node.value)
    return fields


def _read_guard(path, base, metadata, files, origin, web, scope, bindings):
    if not _local_file(base, path) or not re.fullmatch(r"test_[a-z0-9_]{1,48}\.py", path.name):
        return None
    if path.stat().st_size > 2 * 1024 * 1024:
        return None
    source = path.read_bytes()
    digest = sha256(source).hexdigest()
    if web and digest != metadata.get("test_digest"):
        return None
    fields = _test_fields(source)
    if fields.get("EXPORT_MODE") != "continuous_regression" or fields.get("EXPORT_INTENT") != "guard_fix":
        return None
    script = _relative(fields["SCRIPT_REL"])
    touched = {script, *files, *fields.get("FILE_OVERRIDES", {})}
    for case in fields.get("CASES", []):
        touched.update(case.get("file_overrides", {}))
    for name, targets in bindings.items():
        if path.as_posix().endswith("/" + name) or path.as_posix() == name:
            touched.update(targets)
    key = sha256(f"{scope}/{origin}/{path.relative_to(base).as_posix()}/{digest}".encode()).hexdigest()[:24]
    return dict(id=key, name=path.name, origin=origin, entry=script, digest=digest,
                files=touched, path=path, llm_calls_required=0)


def _discover(store, repo, folder, changes, bindings, source_id, scope, explicit, project):
    modules = defaultdict(set)
    for name in changes:
        modules[Path(name).stem.casefold()].add(name)
    symbols = _source_symbols(repo, changes)
    incidents, candidates, skipped = [], [], 0
    web = source_id is not None
    for summary in store.list_all():
        inv_id = summary["inv_id"]
        try:
            meta = store.load(inv_id)["meta"]
            if not meta.get("repo_root") or Path(meta["repo_root"]).resolve() != repo:
                continue
            if project and meta.get("project") != project:
                continue
            if web and meta.get("source_id") != source_id:
                continue
            reason, matched = _match(meta, changes, modules, symbols)
            if reason:
                question = sanitize_text(str(meta["question"]), workspace_root=repo)[0][:140]
                incidents.append(dict(inv_id=inv_id, question=question, status=meta["status"],
                                      fingerprint=compute_incident_fingerprint(meta), match=reason,
                                      files=sorted(matched)))
            for record in meta.get("exports", []):
                if record.get("mode") == "continuous_regression" and record.get("intent") == "guard_fix":
                    candidates.append((Path(record["test_file"]), store.base / inv_id / "exports",
                                       record, {*matched, *record.get("verified_files", [])}, "L3"))
        except (OSError, TypeError, ValueError, KeyError, AttributeError):
            skipped += 1
    counts = Counter(i["fingerprint"] for i in incidents)
    for item in incidents:
        item["occurrences"] = counts[item["fingerprint"]]
    pc = folder / "patch_competes"
    sources = [source_id] if web else _sources_for(repo, folder)
    for path in sorted(pc.glob("*.json")):
        try:
            if not _local_file(folder, path):
                continue
            rec = json.loads(path.read_bytes())
            if rec.get("preset") != "custom" or not rec.get("baseline_failed"):
                continue
            if rec.get("source_id") not in sources or (project and rec.get("project") != project):
                continue
            result = rec["result"]
            exp = result.get("export") or {}
            if exp.get("mode") != "continuous_regression" or not exp.get("self_check", {}).get("passed"):
                continue
            winner = next(c for c in result["candidates"] if c["name"] == result["winner"])
            candidates.append((Path(exp["test_file"]), pc / f"{path.stem}_export", rec,
                               winner["modified_files"], "L4"))
        except (OSError, ValueError, TypeError, KeyError, StopIteration, AttributeError):
            skipped += 1
    if not web:
        # Only SDK callers can opt into arbitrary suite directories. These entries are hints only.
        for parent in (folder, folder / "exports", folder / "guard"):
            for test in sorted(parent.glob("test_*.py")):
                candidates.append((test, folder, {}, [], "suite"))
        if explicit:
            for test in sorted(folder.glob("*/test_*.py")):
                candidates.append((test, folder, {}, [], "suite"))
    checks = {}
    for path, base, metadata, files, origin in candidates:
        try:
            if not _local_file(store.root if origin == "L3" else folder, path):
                skipped += 1
                continue
            check = _read_guard(path, base, metadata, files, origin, web, scope, bindings)
            if not check:
                skipped += 1
                continue
            overlap = changes.intersection(check.pop("files"))
            if overlap:
                check["matched_files"] = sorted(overlap)
                checks[check["id"]] = check
        except (KeyError, OSError, TypeError, ValueError, SyntaxError, RecursionError, AttributeError):
            skipped += 1
    return incidents, checks, skipped


def _source_rows(repo, folder):
    tracking = folder / "tracking.json"
    if not _local_file(folder, tracking):
        return []
    try:
        rows = json.loads(tracking.read_bytes())
        return [r for r in rows.values()
                if r["kind"] in ("local", "sync") and Path(r["target"]).resolve() == repo]
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return []


def _sources_for(repo, folder):
    return [r["id"] for r in _source_rows(repo, folder)]


def resolve_scope(repo, folder, project=None, source_id=None):
    tracked = _source_rows(repo, folder)
    rows = [r for r in tracked if not project or r["project"] == project]
    if tracked and not rows:
        raise ValueError("指定项目未追踪此仓库，请核对项目编号。")
    if source_id:
        rows = [r for r in rows if r["id"] == source_id]
        if not rows:
            raise ValueError("追踪来源与目录或项目不匹配。")
    if len(rows) > 1:
        raise ValueError("多个项目追踪同一仓库，请指定 project 或 source_id。")
    if rows:
        return rows[0]["project"], rows[0]["id"]
    return project or repo.name, None


def _impact(repo_root, changed_files, *, store_root, memory_root=None, suite_dir=None, ledger_dir=None,
            source_id=None, revision=None, project=None):
    repo, root = Path(repo_root).resolve(), Path(store_root).resolve()
    if not repo.is_dir():
        raise ValueError("项目目录不可用，请重新检查来源。")
    changes = {_relative(item["path"] if isinstance(item, dict) else item) for item in changed_files}
    store = InvestigationStore(root / "sdk_store" if (root / "sdk_store/investigations").is_dir() else root)
    folder = Path(suite_dir or root).resolve()
    memory = Path(memory_root or root).resolve()
    owner, bound = resolve_scope(repo, folder, project, source_id)
    stale, bindings = _advisories(repo, changes, memory, Path(ledger_dir or memory).resolve(),
                                  owner, bound, shared=bool(bound or project or (folder / "tracking.json").exists()))
    scope = bound or sha256(os.fsencode(repo)).hexdigest()[:20]
    incidents, candidates, skipped = _discover(store, repo, folder, changes, bindings,
                                                bound, scope, suite_dir is not None, project or (owner if bound else None))
    history = _history(folder, scope)
    checks, paths = [], {}
    for uid, item in candidates.items():
        paths[uid] = item.pop("path")
        records = history[uid]
        # Old suites recorded only file names. They may inform time, never a regression verdict.
        samples = [r["elapsed_ms"] for r in records or history[item["name"]]
                   if type(r.get("elapsed_ms")) in (int, float) and 0 <= r["elapsed_ms"] <= 3600000]
        latest = records[-1] if records else {}
        previous = next((r for r in reversed(records) if r["passed"] is not None), {})
        current = latest if revision and latest.get("revision") == revision else {}
        passed_before = any(r["passed"] for r in records)
        checks.append(dict(**item, estimated_seconds=round(median(samples[-5:]) / 1000, 2) if samples else None,
                           previous_passed=previous.get("passed"), last_run=previous.get("run_at"),
                           current_passed=current.get("passed"),
                           current_error=bool(current) and current["passed"] is None,
                           ever_passed=passed_before, reemerged=passed_before and previous.get("passed") is False))
    checks.sort(key=lambda c: (-c["reemerged"], -len(c["matched_files"]), c["name"], c["id"]))
    recurrences = [c["id"] for c in checks if c["reemerged"]]
    times = [c["estimated_seconds"] for c in checks]
    total = round(sum(times), 2) if times and None not in times else None
    risk = "high" if recurrences else "review" if checks or incidents or stale else "unknown"
    current_passed = sum(c["current_passed"] is True for c in checks)
    current_failed = sum(c["current_passed"] is False for c in checks)
    if current_failed:
        risk = "high"
        summary = f"本次改动有 {current_failed} 项检查未通过，请先修复后再更新基准。"
    elif any(c["current_error"] for c in checks):
        risk = "incomplete"
        summary = "本次有检查未完成。请确认脚本入口和环境依赖后再试。"
    elif checks and current_passed == len(checks):
        risk = "checked"
        summary = f"当前文件版本已通过 {current_passed} 项建议检查。可以查看明细或再次运行。"
    elif recurrences:
        summary = f"上次复验有 {len(recurrences)} 项曾通过又失败，请先确认本次改动是否修复。"
    elif checks:
        summary = f"有 {len(checks)} 项回归检查覆盖本次改动，建议在更新基准前复验。"
    elif changes:
        summary = "当前没有可直接运行的保护用例。可先调查受影响的文件，导出持续回归测试。"
    else:
        summary = "没有可分析的文件变化。"
    actions = [dict(id="view_impact", label="查看影响", enabled=bool(incidents or checks or stale)),
               dict(id="run_recommended_checks", label="运行建议检查", enabled=bool(checks)),
               dict(id="dismiss", label="暂时收起", enabled=True)]
    return dict(risk=risk, summary=summary, related_incidents=incidents, recommended_checks=checks,
                stale_rules=stale, reemerged=recurrences, llm_calls_required=0, estimated_seconds=total,
                actions=actions, excluded_count=skipped), paths


def advise_on_changes(repo_root, changed_files, *, store_root, memory_root=None,
                      suite_dir=None, ledger_dir=None, project=None, source_id=None) -> dict[str, Any]:
    """Rank related current-project guard_fix tests without running code or writing files.

    Pass a workbench root or InvestigationStore root. Optional suite_dir also accepts
    standalone exports. Durations use the latest five samples, null before a first run.
    A recurrence requires a prior pass of the same bound test, never a filename alone.
    """
    return _impact(repo_root, changed_files, store_root=store_root, memory_root=memory_root,
                   suite_dir=suite_dir, ledger_dir=ledger_dir, project=project, source_id=source_id)[0]
