"""Cross-version tool contract & behavioral rule breaking-change detector.

Pure Python standard library (zero openJiuwen import).
Compares two RepoProfile snapshots (or two Git commits unpacked via `git archive`)
to surface BREAKING contract regressions (removed tools, escalated side-effects,
newly introduced risky boolean defaults) and BEHAVIORAL shifts (rule edits, new tools).
"""
from __future__ import annotations

import io
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Any

from .intake import scan_repo

_EFFECT_RANK = {
    "read": 0,
    "read_only": 0,
    "unknown": 1,
    "local_write": 2,
    "external_write": 3,
    "external_irreversible": 3,
}


def _safe_extract_tar(raw_bytes: bytes, dest: Path) -> None:
    """Safely extract git-archive tar bytes into dest without path traversal or links."""
    root = dest.resolve()
    with tarfile.open(fileobj=io.BytesIO(raw_bytes), mode="r:") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            target = (root / member.name).resolve()
            if not target.is_relative_to(root):
                continue
            extracted = tf.extractfile(member)
            if extracted is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with extracted:
                target.write_bytes(extracted.read())


def _rule_key(rule: dict[str, Any]) -> str:
    return " ".join(str(rule.get("text") or "").strip().lower().split())


def diff_profiles(before_profile: dict[str, Any], after_profile: dict[str, Any]) -> dict[str, Any]:
    """Compare two scan_repo() profiles and classify BREAKING vs BEHAVIORAL changes."""
    before_tools: dict[str, dict[str, Any]] = {
        str(t.get("name")): t for t in (before_profile.get("tools") or []) if t.get("name")
    }
    after_tools: dict[str, dict[str, Any]] = {
        str(t.get("name")): t for t in (after_profile.get("tools") or []) if t.get("name")
    }

    breaking: list[dict[str, Any]] = []
    behavioral: list[dict[str, Any]] = []

    for name in sorted(before_tools.keys() - after_tools.keys()):
        bt = before_tools[name]
        breaking.append({
            "kind": "tool_removed",
            "severity": "breaking",
            "tool": name,
            "file": str(bt.get("file") or "."),
            "line": int(bt.get("line") or 1),
            "summary": f"工具 `{name}` 已被移除（可能导致既有调用链中断）",
        })

    for name in sorted(after_tools.keys() - before_tools.keys()):
        at = after_tools[name]
        behavioral.append({
            "kind": "tool_added",
            "severity": "behavioral",
            "tool": name,
            "file": str(at.get("file") or "."),
            "line": int(at.get("line") or 1),
            "summary": f"新增工具 `{name}`（副作用级别：{at.get('effect', 'unknown')}）",
        })

    for name in sorted(before_tools.keys() & after_tools.keys()):
        bt = before_tools[name]
        at = after_tools[name]
        be = str(bt.get("effect") or "unknown")
        ae = str(at.get("effect") or "unknown")
        if _EFFECT_RANK.get(ae, 1) > _EFFECT_RANK.get(be, 1):
            breaking.append({
                "kind": "effect_escalated",
                "severity": "breaking",
                "tool": name,
                "file": str(at.get("file") or "."),
                "line": int(at.get("line") or 1),
                "before": be,
                "after": ae,
                "summary": f"工具 `{name}` 副作用级别升级：{be} → {ae}",
            })
        b_bools = set(bt.get("bool_params") or [])
        a_bools = set(at.get("bool_params") or [])
        for bp in sorted(a_bools - b_bools):
            behavioral.append({
                "kind": "bool_param_added",
                "severity": "behavioral",
                "tool": name,
                "file": str(at.get("file") or "."),
                "line": int(at.get("line") or 1),
                "param": bp,
                "summary": f"工具 `{name}` 新增布尔开关参数 `{bp}`",
            })

    # Detect newly introduced high-severity drift suspects (e.g., risky_bool_default, stale cache)
    def _suspect_sig(sp: dict[str, Any]) -> tuple[str, str, str]:
        return (str(sp.get("kind") or ""), str(sp.get("file") or ""), str(sp.get("symbol") or ""))

    before_suspects = {_suspect_sig(s) for s in (before_profile.get("drift_suspects") or [])}
    for sp in after_profile.get("drift_suspects") or []:
        sig = _suspect_sig(sp)
        if sig in before_suspects:
            continue
        sev = str(sp.get("severity") or "medium").lower()
        kind = str(sp.get("kind") or "drift")
        if kind == "risky_bool_default" or sev in {"high", "critical", "error"}:
            breaking.append({
                "kind": "risky_bool_default_introduced" if kind == "risky_bool_default" else "drift_introduced",
                "severity": "breaking",
                "file": str(sp.get("file") or "."),
                "line": int(sp.get("line") or 1),
                "summary": f"新引入高危漂移/默认开关：{sp.get('summary') or kind}",
            })
        else:
            behavioral.append({
                "kind": "drift_notice",
                "severity": "behavioral",
                "file": str(sp.get("file") or "."),
                "line": int(sp.get("line") or 1),
                "summary": str(sp.get("summary") or kind),
            })

    # Compare extracted rules
    before_rules = {_rule_key(r): r for r in (before_profile.get("rules") or []) if _rule_key(r)}
    after_rules = {_rule_key(r): r for r in (after_profile.get("rules") or []) if _rule_key(r)}
    for rk in sorted(after_rules.keys() - before_rules.keys()):
        ar = after_rules[rk]
        behavioral.append({
            "kind": "rule_added",
            "severity": "behavioral",
            "file": str(ar.get("source") or ".").split("#", 1)[0],
            "line": 1,
            "summary": f"新增规则条款：{str(ar.get('text') or '')[:120]}",
        })
    for rk in sorted(before_rules.keys() - after_rules.keys()):
        br = before_rules[rk]
        behavioral.append({
            "kind": "rule_removed",
            "severity": "behavioral",
            "file": str(br.get("source") or ".").split("#", 1)[0],
            "line": 1,
            "summary": f"移除/改动规则条款：{str(br.get('text') or '')[:120]}",
        })

    # Compare state files
    before_states = set(before_profile.get("state_files") or [])
    after_states = set(after_profile.get("state_files") or [])
    for sf in sorted(after_states - before_states):
        behavioral.append({
            "kind": "state_file_added",
            "severity": "behavioral",
            "file": str(sf),
            "line": 1,
            "summary": f"新增持久化状态文件：{sf}",
        })

    has_breaking = len(breaking) > 0
    summary = (
        f"检测到 {len(breaking)} 项契约破坏（BREAKING）、{len(behavioral)} 项行为变更（BEHAVIORAL）"
        if (breaking or behavioral)
        else "未检测到工具契约或规则条款变更"
    )
    return {
        "breaking": breaking,
        "behavioral": behavioral,
        "has_breaking": has_breaking,
        "summary": summary,
    }


def _validate_git_ref(ref: str) -> str:
    s = str(ref or "").strip()
    if not s or s.startswith("-") or any(ch.isspace() for ch in s) or "\x00" in s:
        raise ValueError(f"Invalid Git ref: {ref!r}")
    return s


def _archive_commit(repo: Path, ref: str, dest: Path) -> bool:
    clean_ref = _validate_git_ref(ref)
    cp = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", clean_ref, "--"],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=30,
        check=False,
    )
    if cp.returncode != 0 or not cp.stdout:
        return False
    _safe_extract_tar(cp.stdout, dest)
    return True


def diff_git_contracts(
    repo_path: Path | str,
    *,
    base_ref: str = "HEAD~1",
    head_ref: str = "HEAD",
) -> dict[str, Any]:
    """Compare tool contracts & behavioral rules between two Git refs without mutating the repo."""
    base_ref = _validate_git_ref(base_ref)
    head_ref = _validate_git_ref(head_ref)
    repo = Path(repo_path).resolve()
    if not (repo / ".git").exists():
        raise ValueError(f"Not a Git repository: {repo}")
    with tempfile.TemporaryDirectory(prefix="ab_cdiff_") as td:
        base_dir = Path(td) / "base"
        head_dir = Path(td) / "head"
        base_dir.mkdir()
        head_dir.mkdir()
        if not _archive_commit(repo, base_ref, base_dir):
            raise ValueError(f"Could not archive Git ref: {base_ref}")
        if not _archive_commit(repo, head_ref, head_dir):
            raise ValueError(f"Could not archive Git ref: {head_ref}")
        before_profile = scan_repo(base_dir)
        after_profile = scan_repo(head_dir)
    res = diff_profiles(before_profile, after_profile)
    res["base_ref"] = base_ref
    res["head_ref"] = head_ref
    return res
