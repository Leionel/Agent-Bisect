"""Derive scoped protection rules only from server-owned, verified exports."""
from __future__ import annotations

import json
from pathlib import Path
import re

from .advisor import _local_file, _read_guard, _relative
from .behavior_memory import BehaviorRule


def _evidence(root, investigations, request):
    origin = request["origin"]
    if origin == "L4":
        uid = request["uid"]
        if not isinstance(uid, str) or not re.fullmatch(r"[a-f0-9]{12}", uid):
            raise ValueError("请选择已验证的补丁记录。")
        file = root / "patch_competes" / f"{uid}.json"
        if not _local_file(root, file):
            raise ValueError("补丁记录不可用。")
        meta = json.loads(file.read_bytes())
        result = meta["result"]
        winner = next(c for c in result["candidates"] if c["name"] == result["winner"])
        exp = result["export"]
        if (meta["preset"] != "custom" or meta["uid"] != uid or not meta["baseline_failed"]
                or not winner["passed_all_four_gates"] or not exp["self_check"]["passed"]):
            raise ValueError("需要原版失败、四关通过且已自检的胜出补丁。")
        return meta, exp, meta, winner["modified_files"], file.parent / f"{uid}_export"
    if origin == "L3":
        uid = request["inv_id"]
        if not isinstance(uid, str):
            raise ValueError("请选择调查记录。")
        meta = investigations.load(uid)["meta"]
        exp = next(e for e in meta["exports"] if e["name"] == request["name"]
                   and e.get("intent") == "guard_fix" and e["mode"] == "continuous_regression")
        if not (exp.get("guard_fix_verification") or {}).get("passed"):
            raise ValueError("请重新导出保护测试，验证它能拦住原版错误。")
        return meta, exp, exp, exp.get("verified_files", []), investigations.base / uid / "exports"
    raise ValueError("请选择 L3 或 L4 的持续回归导出。")


def protect_export(store, tracker, investigations, request):
    try:
        origin = request["origin"]
        keys = {"uid"} if origin == "L4" else {"inv_id", "name"}
        if set(request) != keys | {"action", "project", "origin"}:
            raise ValueError("仅接受项目与导出记录编号。")
        meta, exp, proof, files, base = _evidence(store.root, investigations, request)
        source = meta["source_id"]
        with tracker.lock:
            row = tracker.rows.get(source)
            if (not row or row["kind"] not in ("local", "sync")
                    or row["project"] != request["project"] or meta["project"] != row["project"]
                    or (origin == "L3" and Path(meta["repo_root"]).resolve() != Path(row["target"]).resolve())):
                raise ValueError("该导出与当前项目的追踪来源不匹配。")
            path = Path(exp["test_file"])
            if exp["mode"] != "continuous_regression" or not _local_file(store.root, path):
                raise ValueError("只能保存当前工作台的持续回归测试。")
            check = _read_guard(path, base, proof, files, origin, True, source, {})
            if not check:
                raise ValueError("导出内容已变化，请重新验证并导出。")
            # Two winners can share a pytest body but protect different edits.
            rule_id = "guard-" + check["id"] + "-" + (request.get("uid") or path.parent.name)
            try:
                existing = store.load(rule_id)
            except FileNotFoundError:
                existing = None
            if existing:
                if existing.status != "active":
                    raise ValueError("该规则已有替代版本，请在规则本中复核。")
                return existing.to_dict()
            rule = BehaviorRule(
                rule_id=rule_id, project=row["project"], source_id=source,
                summary=f"{check['entry']} 的持续回归保护",
                affected_files=sorted({_relative(name) for name in check["files"]}),
                verified_hashes=exp.get("verified_hashes", {}),
                repro_test=path.relative_to(store.root).as_posix(),
                body=f"{origin} 导出 · {path.name}\n\n测试 SHA-256 `{check['digest']}`\n\n"
                     "再次修改关联文件时，请在当前来源运行该检查。保存规则不会应用补丁。",
            )
            return store.save(rule)
    except (KeyError, TypeError, StopIteration, SyntaxError, AttributeError) as exc:
        raise ValueError("未找到可以保存的已验证导出。") from exc
