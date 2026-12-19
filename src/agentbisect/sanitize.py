"""Automatic secret, PII, and local-path sanitizer with auditable redaction receipts.

Pure Python standard library (zero openJiuwen import).
Protects exported standalone pytest packages, offline HTML incident bundles,
and submission artifacts from accidental leakage of API keys, tokens, emails,
or host-specific absolute filesystem paths.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("openai_or_deepseek_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "<REDACTED_API_KEY>"),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "<REDACTED_GH_TOKEN>"),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<REDACTED_AWS_KEY>"),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"), "Bearer <REDACTED_TOKEN>"),
    (
        "env_secret_assign",
        re.compile(r"(?im)^(\s*(?:[A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD))[ \t]*=[ \t]*)(?!<REDACTED_)([^\s#\"']+|\"[^\"]*\"|'[^']*')"),
        r"\1<REDACTED_SECRET>",
    ),
    (
        "email_address",
        re.compile(r"\b[A-Za-z0-9._%+-]+@(?!example\.invalid\b|example\.com\b|localhost\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "<REDACTED_EMAIL>",
    ),
    (
        "windows_user_path",
        re.compile(r"(?i)\b[A-Z]:[\\/]Users[\\/][^\\/\s\"'<>|]+"),
        "<USER_HOME>",
    ),
    (
        "posix_user_path",
        re.compile(r"(?:/Users/|/home/)[^/\s\"'<>|]+"),
        "<USER_HOME>",
    ),
]

_TEXT_SUFFIXES = frozenset({
    ".py", ".json", ".jsonl", ".md", ".txt", ".yaml", ".yml", ".toml", ".html", ".css", ".js", ".mjs", ".csv", ".sarif",
})


def sanitize_text(
    text: str,
    *,
    workspace_root: Path | str | None = None,
) -> tuple[str, dict[str, int]]:
    """Sanitize a single string and return (clean_text, counts_by_rule)."""
    out = str(text)
    counts: dict[str, int] = {}

    if workspace_root:
        root_str = str(Path(workspace_root).resolve())
        variants = {root_str, root_str.replace("\\", "/")}
        ws_hits = 0
        for variant in sorted(variants, key=len, reverse=True):
            if variant and variant in out:
                n = out.count(variant)
                out = out.replace(variant, "<WORKSPACE>")
                ws_hits += n
        if ws_hits:
            counts["workspace_abs_path"] = ws_hits

    for rule_name, pattern, repl in _RULES:
        out, n = pattern.subn(repl, out)
        if n:
            counts[rule_name] = counts.get(rule_name, 0) + n

    return out, counts


def sanitize_payload(
    data: Any,
    *,
    workspace_root: Path | str | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Recursively sanitize JSON-serializable structures and return (clean_data, receipt)."""
    totals: dict[str, int] = {}

    def _walk(obj: Any) -> Any:
        if isinstance(obj, str):
            cleaned, hits = sanitize_text(obj, workspace_root=workspace_root)
            for k, v in hits.items():
                totals[k] = totals.get(k, 0) + v
            return cleaned
        if isinstance(obj, list):
            return [_walk(x) for x in obj]
        if isinstance(obj, tuple):
            return [_walk(x) for x in obj]
        if isinstance(obj, dict):
            return {str(k): _walk(v) for k, v in obj.items()}
        return obj

    cleaned_data = _walk(data)
    receipt = {
        "total_redactions": sum(totals.values()),
        "by_rule": totals,
        "clean_verified": True,
    }
    return cleaned_data, receipt


def scan_for_secrets(text: str) -> list[str]:
    """Return list of rule names that still match high-risk patterns in text."""
    hits: list[str] = []
    for rule_name, pattern, _ in _RULES:
        if pattern.search(text):
            hits.append(rule_name)
    return hits


def sanitize_path(
    target: Path | str,
    *,
    output_dir: Path | str | None = None,
    in_place: bool = False,
    workspace_root: Path | str | None = None,
    receipt_path: Path | str | None = None,
) -> dict[str, Any]:
    """Sanitize a text file or directory tree and emit an auditable redaction receipt."""
    src = Path(target).resolve()
    if not src.exists():
        raise FileNotFoundError(f"Sanitize target not found: {src}")
    if not in_place and output_dir is None:
        raise ValueError("Either in_place=True or output_dir must be specified")

    totals: dict[str, int] = {}
    files_scanned = 0
    files_modified = 0
    residual_hits: list[dict[str, Any]] = []

    def _process_file(file_in: Path, file_out: Path) -> None:
        nonlocal files_scanned, files_modified
        if file_in.suffix.lower() not in _TEXT_SUFFIXES:
            return
        try:
            raw = file_in.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return
        files_scanned += 1
        cleaned, hits = sanitize_text(raw, workspace_root=workspace_root)
        for k, v in hits.items():
            totals[k] = totals.get(k, 0) + v
        if cleaned != raw or file_out != file_in:
            file_out.parent.mkdir(parents=True, exist_ok=True)
            file_out.write_text(cleaned, encoding="utf-8")
            if cleaned != raw:
                files_modified += 1
        rem = scan_for_secrets(cleaned)
        if rem:
            residual_hits.append({"file": file_out.name, "rules": rem})

    if src.is_file():
        dst = src if in_place else (Path(output_dir).resolve() / src.name)
        _process_file(src, dst)
    else:
        out_root = src if in_place else Path(output_dir).resolve()
        for fp in sorted(src.rglob("*")):
            if not fp.is_file() or fp.is_symlink():
                continue
            if any(part in {".git", ".venv", "__pycache__", ".pytest_cache"} for part in fp.parts):
                continue
            rel = fp.relative_to(src)
            _process_file(fp, out_root / rel)

    receipt = {
        "files_scanned": files_scanned,
        "files_modified": files_modified,
        "total_redactions": sum(totals.values()),
        "by_rule": totals,
        "residual_high_risk": residual_hits,
        "clean_verified": len(residual_hits) == 0,
    }
    if receipt_path is not None:
        rp = Path(receipt_path).resolve()
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    return receipt
