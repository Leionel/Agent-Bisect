"""Generic failure-case minimizer and self-contained repro bundle exporter.

Pure Python 3.12 standard library implementation (zero third-party deps).
Supports 3-dimensional delta-debugging minimization with explicit reverse-drop
verification:
  1. Workspace files (`minimize_workspace_files`) — isolated temp-dir probes,
     never modifies `repo_root`.
  2. Text / prompt / log contexts (`minimize_text_context`) — paragraph, line,
     or dialogue turn granularity.
  3. Agent step sequences (`minimize_step_sequence`) — order-preserving step
     subsequence reduction retaining 1-based original step indices.

Also exports sanitized, zero-agentbisect-dependency minimal reproduction
bundles with in-toto Statement/v1 hash-chain provenance receipts and optional
container-verified ZIP archives (`export_minimal_repro_bundle`).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Callable, Sequence

from .artifacts import inspect_container
from .minimizer_replay import _relative, exit_matches, replay_bundle
from .provenance import build_provenance_receipt, sha256_file
from .sanitize import sanitize_payload, sanitize_text
from .security_utils import atomic_write_text, is_link, is_secret_name
from .step_bisect import ddmin_factors

_VALID_GRANULARITIES = frozenset({"paragraph", "line", "turn"})
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_TURN_MARKER_RE = re.compile(
    r"(?mi)^(?:(?:User|Assistant|System|Tool|Agent)\b|\[Step\s+\d+\]|###\s+Step\b)"
)
_BUNDLE_SCHEMA_VERSION = "agentbisect.minimal_repro_bundle.v1"
_TOKEN_ESTIMATE_METHOD = "chars_div_4_approx"


def _normalize_probe(res: bool | dict[str, Any]) -> tuple[bool, str]:
    """Normalize an oracle return value (bool or dict) into (matched, detail)."""
    if isinstance(res, dict):
        for key in ("reproduced", "matched", "failed", "passed"):
            if key in res:
                return bool(res[key]), str(res.get("detail") or "")
        return False, str(res.get("detail") or "")
    return bool(res), ""


def _approx_tokens(text: str) -> int:
    """Rough char-based token approximation (max(1, len // 4) when non-empty)."""
    return max(1, len(text) // 4) if text else 0


def _ratio(original: int, minimized: int) -> float:
    if original <= 0:
        return 0.0
    return round(1.0 - (minimized / original), 4)


def _validate_repo_root(repo_root: Path | str) -> tuple[Path, Path]:
    root = Path(repo_root)
    if is_link(root) or any(is_link(p) for p in root.parents):
        raise ValueError(f"Repository root must not be a symlink or junction: {repo_root}")
    resolved = root.resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError(f"Repository root does not exist or is not a directory: {repo_root}")
    return root, resolved


def _validate_relative_repo_file(root: Path, root_resolved: Path, raw_rel: str) -> str:
    """Strictly validate a repo-relative file path and return normalized POSIX path."""
    if not isinstance(raw_rel, str) or not raw_rel.strip():
        raise ValueError("File path must be a non-empty string")
    if "\x00" in raw_rel:
        raise ValueError("Null bytes are not permitted in file paths")

    cleaned = raw_rel.strip()
    if cleaned.startswith(("/", "\\")) or _DRIVE_PREFIX_RE.match(cleaned):
        raise ValueError(f"Absolute or drive-prefixed path is not permitted: {raw_rel}")
    if ":" in cleaned:
        raise ValueError("Invalid relative path")

    raw_segments = re.split(r"[\\/]+", cleaned)
    if any(seg == ".." for seg in raw_segments):
        raise ValueError(f"Parent traversal ('..') is not permitted: {raw_rel}")

    rel_path = Path(*[seg for seg in raw_segments if seg and seg != "."])
    if not rel_path.parts:
        raise ValueError(f"File path resolves to repository root: {raw_rel}")
    if rel_path.is_absolute() or rel_path.drive:
        raise ValueError(f"Absolute path is not permitted: {raw_rel}")
    if ".." in rel_path.parts:
        raise ValueError(f"Parent traversal ('..') is not permitted: {raw_rel}")

    for part in rel_path.parts:
        if is_secret_name(part):
            raise ValueError(f"Secret credential file is not permitted: {raw_rel}")

    cursor = root
    for part in rel_path.parts:
        cursor = cursor / part
        if is_link(cursor):
            raise ValueError(f"Symlinks and junctions are not permitted: {raw_rel}")

    resolved = (root_resolved / rel_path).resolve()
    if not resolved.is_relative_to(root_resolved) or resolved == root_resolved:
        raise ValueError(f"File path escapes repository root: {raw_rel}")
    if is_link(resolved):
        raise ValueError(f"Symlinks and junctions are not permitted: {raw_rel}")
    if not resolved.exists() or not resolved.is_file():
        raise ValueError(f"File does not exist or is not a regular file: {raw_rel}")

    return _relative("/".join(rel_path.parts))


def _dedup_preserve_order(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _copy_subset_to_workspace(
    root_resolved: Path,
    workspace: Path,
    rel_files: Sequence[str],
) -> None:
    for rel in rel_files:
        src = root_resolved / rel
        dst = workspace / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)


def _run_reverse_drop_check(
    minimal_items: Sequence[Any],
    probe_fn: Callable[[list[Any]], tuple[bool, str]],
) -> bool:
    """Explicitly drop each element one by one and confirm failure no longer reproduces."""
    if not minimal_items:
        return False
    items = list(minimal_items)
    for idx in range(len(items)):
        dropped = items[:idx] + items[idx + 1 :]
        matched, _ = probe_fn(dropped)
        if matched:
            return False
    return True


def minimize_workspace_files(
    repo_root: Path | str,
    candidate_files: list[str],
    oracle: Callable[[Path], bool | dict[str, Any]],
    *,
    keep_files: list[str] | None = None,
    max_trials: int = 64,
    verify_minimality: bool = True,
) -> dict[str, Any]:
    """Minimize workspace files required to reproduce a failure without modifying `repo_root`."""
    if max_trials < 1:
        raise ValueError("max_trials must be >= 1")

    root, root_resolved = _validate_repo_root(repo_root)

    validated_keep = _dedup_preserve_order([
        _validate_relative_repo_file(root, root_resolved, rel)
        for rel in (keep_files or [])
    ])
    keep_set = set(validated_keep)

    validated_candidates = _dedup_preserve_order([
        _validate_relative_repo_file(root, root_resolved, rel)
        for rel in candidate_files
    ])
    validated_candidates = [rel for rel in validated_candidates if rel not in keep_set]

    if not validated_candidates:
        return {
            "status": "missing_fact",
            "reason": "empty_candidates",
            "kind": "workspace_files",
            "original_count": 0,
            "minimized_count": 0,
            "reduction_ratio": 0.0,
            "minimal_files": [],
            "removed_files": [],
            "keep_files": validated_keep,
            "verified_1_minimal": False,
            "reverse_drop_verified": False,
            "budget_exhausted": False,
            "trials": 0,
            "cache_hits": 0,
            "writes_original_repo": False,
        }

    def _probe_files(subset: list[str]) -> tuple[bool, str]:
        materialized = validated_keep + list(subset)
        with tempfile.TemporaryDirectory(prefix="agentbisect_min_ws_") as tmp_dir:
            ws = Path(tmp_dir)
            _copy_subset_to_workspace(root_resolved, ws, materialized)
            return _normalize_probe(oracle(ws))

    def _ddmin_oracle(subset: list[str]) -> dict[str, Any]:
        hit, detail = _probe_files(subset)
        return {"passed": hit, "detail": detail}

    dd = ddmin_factors(
        validated_candidates,
        _ddmin_oracle,
        verify_minimality=verify_minimality,
        max_trials=max_trials,
        order_sensitive=False,
    )

    status = str(dd["status"])
    original_count = len(validated_candidates)
    if status == "missing_fact":
        minimal_files: list[str] = []
        removed_files: list[str] = []
        minimized_count = 0
        reduction_ratio = 0.0
        reverse_drop_verified = False
    else:
        minimal_files = list(dd["minimal_factors"])
        minimal_set = set(minimal_files)
        removed_files = [f for f in validated_candidates if f not in minimal_set]
        minimized_count = len(minimal_files)
        reduction_ratio = _ratio(original_count, minimized_count)
        reverse_drop_verified = (
            _run_reverse_drop_check(minimal_files, _probe_files)
            if status == "found" and minimal_files
            else False
        )

    return {
        "status": status,
        "reason": str(dd.get("reason") or ""),
        "kind": "workspace_files",
        "original_count": original_count,
        "minimized_count": minimized_count,
        "reduction_ratio": reduction_ratio,
        "minimal_files": minimal_files,
        "removed_files": removed_files,
        "keep_files": validated_keep,
        "verified_1_minimal": bool(dd["verified_1_minimal"]),
        "reverse_drop_verified": reverse_drop_verified,
        "budget_exhausted": bool(dd["budget_exhausted"]),
        "trials": int(dd["trials"]),
        "cache_hits": int(dd["cache_hits"]),
        "writes_original_repo": False,
    }


def minimize_exit_check(
    root: Path, candidates: list[str], entry: str, expected_exit: int, *,
    keep_files: list[str] | None = None, assertion: str = "", max_trials: int = 64,
) -> dict[str, Any]:
    """Run an explicit read-only Python check, never a shell fragment or arbitrary argv."""
    src, resolved = _validate_repo_root(root)
    entry = _validate_relative_repo_file(src, resolved, entry)
    spec = {"type": "python_exit", "entry": entry, "expected_exit": expected_exit, "assertion": assertion}
    if not candidates or not 1 <= max_trials <= 64 or len(candidates) + len(keep_files or []) > 64:
        raise ValueError("请选择候选文件，候选与固定文件共不超过 64 个，试验预算 1–64。")
    size = 0
    for name in [entry, *(keep_files or []), *candidates]:
        path = resolved / _validate_relative_repo_file(src, resolved, name)
        size += path.stat().st_size
        if size > 2 * 1024 * 1024 or (name == entry and path.stat().st_size > 16_384):
            raise ValueError("入口脚本上限 16 KiB，选中文件合计上限 2 MiB。")
        if "\0" in path.read_text(encoding="utf-8"):
            raise ValueError("仅支持 UTF-8 文本文件。")
    result = minimize_workspace_files(
        root, candidates, lambda ws: exit_matches(ws, spec), keep_files=[entry, *(keep_files or [])],
        max_trials=max_trials,
    )
    return {**result, "replay_oracle": spec}


def _split_paragraphs(text: str) -> tuple[list[str], str]:
    raw_chunks = re.split(r"\r?\n[ \t]*\r?\n", text)
    units = [chunk for chunk in raw_chunks if chunk.strip()]
    return units, "\n\n"


def _split_text_units(text: str, granularity: str) -> tuple[list[str], str]:
    if granularity not in _VALID_GRANULARITIES:
        raise ValueError(
            f"Unsupported granularity {granularity!r}; expected one of: line, paragraph, turn"
        )
    if not text:
        return [], "\n\n" if granularity != "line" else "\n"

    if granularity == "paragraph":
        return _split_paragraphs(text)

    if granularity == "line":
        return text.splitlines(), "\n"

    # granularity == "turn"
    starts = [m.start() for m in _TURN_MARKER_RE.finditer(text)]
    if not starts:
        return _split_paragraphs(text)

    units: list[str] = []
    has_blank_sep = False
    if starts[0] > 0:
        preamble = text[: starts[0]].rstrip("\r\n")
        if preamble.strip():
            units.append(preamble)
        if "\n\n" in text[: starts[0]] or "\r\n\r\n" in text[: starts[0]]:
            has_blank_sep = True

    for idx, start in enumerate(starts):
        end = starts[idx + 1] if idx + 1 < len(starts) else len(text)
        raw_segment = text[start:end]
        if idx + 1 < len(starts) and re.search(r"\r?\n[ \t]*\r?\n\Z", raw_segment):
            has_blank_sep = True
        cleaned_segment = raw_segment.rstrip("\r\n")
        if cleaned_segment.strip():
            units.append(cleaned_segment)

    if not units:
        return _split_paragraphs(text)
    return units, "\n\n" if has_blank_sep else "\n"


def minimize_text_context(
    text: str,
    oracle: Callable[[str], bool | dict[str, Any]],
    *,
    granularity: str = "paragraph",
    max_trials: int = 64,
    verify_minimality: bool = True,
) -> dict[str, Any]:
    """Minimize a text context (prompt, logs, conversation) at paragraph/line/turn granularity."""
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    if granularity not in _VALID_GRANULARITIES:
        raise ValueError(
            f"Unsupported granularity {granularity!r}; expected one of: line, paragraph, turn"
        )
    if max_trials < 1:
        raise ValueError("max_trials must be >= 1")

    units, joiner = _split_text_units(text, granularity)
    original_units = len(units)
    original_chars = len(text)
    original_approx_tokens = _approx_tokens(text)

    if not units:
        return {
            "status": "missing_fact",
            "reason": "empty_input",
            "kind": "text_context",
            "granularity": granularity,
            "original_units": 0,
            "minimized_units": 0,
            "original_chars": original_chars,
            "minimized_chars": 0,
            "original_approx_tokens": original_approx_tokens,
            "minimized_approx_tokens": 0,
            "token_estimate_method": _TOKEN_ESTIMATE_METHOD,
            "reduction_ratio": 0.0,
            "unit_reduction_ratio": 0.0,
            "minimized_text": "",
            "kept_indices": [],
            "verified_1_minimal": False,
            "reverse_drop_verified": False,
            "budget_exhausted": False,
            "trials": 0,
            "cache_hits": 0,
        }

    indices = list(range(original_units))

    def _render(sub_indices: Sequence[int]) -> str:
        return joiner.join(units[i] for i in sub_indices)

    def _probe_indices(sub_indices: list[int]) -> tuple[bool, str]:
        return _normalize_probe(oracle(_render(sub_indices)))

    def _ddmin_oracle(sub_indices: list[int]) -> dict[str, Any]:
        hit, detail = _probe_indices(sub_indices)
        return {"passed": hit, "detail": detail}

    dd = ddmin_factors(
        indices,
        _ddmin_oracle,
        verify_minimality=verify_minimality,
        max_trials=max_trials,
        order_sensitive=True,
    )

    status = str(dd["status"])
    if status == "missing_fact":
        kept_indices: list[int] = []
        minimized_text = ""
        minimized_units = 0
        minimized_chars = 0
        minimized_approx_tokens = 0
        reduction_ratio = 0.0
        unit_reduction_ratio = 0.0
        reverse_drop_verified = False
    else:
        kept_indices = [int(i) for i in dd["minimal_factors"]]
        minimized_text = _render(kept_indices)
        minimized_units = len(kept_indices)
        minimized_chars = len(minimized_text)
        minimized_approx_tokens = _approx_tokens(minimized_text)
        reduction_ratio = _ratio(original_chars, minimized_chars)
        unit_reduction_ratio = _ratio(original_units, minimized_units)
        reverse_drop_verified = (
            _run_reverse_drop_check(kept_indices, _probe_indices)
            if status == "found" and kept_indices
            else False
        )

    return {
        "status": status,
        "reason": str(dd.get("reason") or ""),
        "kind": "text_context",
        "granularity": granularity,
        "original_units": original_units,
        "minimized_units": minimized_units,
        "original_chars": original_chars,
        "minimized_chars": minimized_chars,
        "original_approx_tokens": original_approx_tokens,
        "minimized_approx_tokens": minimized_approx_tokens,
        "token_estimate_method": _TOKEN_ESTIMATE_METHOD,
        "reduction_ratio": reduction_ratio,
        "unit_reduction_ratio": unit_reduction_ratio,
        "minimized_text": minimized_text,
        "joiner": joiner,
        "unit_lengths": [len(units[i]) for i in kept_indices],
        "kept_indices": kept_indices,
        "verified_1_minimal": bool(dd["verified_1_minimal"]),
        "reverse_drop_verified": reverse_drop_verified,
        "budget_exhausted": bool(dd["budget_exhausted"]),
        "trials": int(dd["trials"]),
        "cache_hits": int(dd["cache_hits"]),
    }


def minimize_step_sequence(
    steps: list[dict[str, Any]],
    oracle: Callable[[list[dict[str, Any]]], bool | dict[str, Any]],
    *,
    max_trials: int = 64,
    verify_minimality: bool = True,
) -> dict[str, Any]:
    """Minimize an ordered sequence of agent steps while preserving 1-based original indices."""
    if max_trials < 1:
        raise ValueError("max_trials must be >= 1")
    if not isinstance(steps, list):
        raise ValueError("steps must be a list of dicts")

    for idx, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            raise ValueError(f"Step #{idx} must be a dict")

    original_count = len(steps)
    if original_count == 0:
        return {
            "status": "missing_fact",
            "reason": "empty_input",
            "kind": "step_sequence",
            "original_count": 0,
            "minimized_count": 0,
            "reduction_ratio": 0.0,
            "minimal_steps": [],
            "kept_step_indices": [],
            "removed_step_indices": [],
            "verified_1_minimal": False,
            "reverse_drop_verified": False,
            "budget_exhausted": False,
            "trials": 0,
            "cache_hits": 0,
        }

    indices = list(range(original_count))

    def _slice_steps(sub_indices: Sequence[int]) -> list[dict[str, Any]]:
        return [dict(steps[i]) for i in sub_indices]

    def _probe_indices(sub_indices: list[int]) -> tuple[bool, str]:
        return _normalize_probe(oracle(_slice_steps(sub_indices)))

    def _ddmin_oracle(sub_indices: list[int]) -> dict[str, Any]:
        hit, detail = _probe_indices(sub_indices)
        return {"passed": hit, "detail": detail}

    dd = ddmin_factors(
        indices,
        _ddmin_oracle,
        verify_minimality=verify_minimality,
        max_trials=max_trials,
        order_sensitive=True,
    )

    status = str(dd["status"])
    if status == "missing_fact":
        minimal_steps: list[dict[str, Any]] = []
        kept_step_indices: list[int] = []
        removed_step_indices: list[int] = []
        minimized_count = 0
        reduction_ratio = 0.0
        reverse_drop_verified = False
    else:
        kept_zero = [int(i) for i in dd["minimal_factors"]]
        kept_zero_set = set(kept_zero)
        minimal_steps = []
        for zero_idx in kept_zero:
            entry = dict(steps[zero_idx])
            entry.setdefault("original_step_index", zero_idx + 1)
            minimal_steps.append(entry)
        kept_step_indices = [zero_idx + 1 for zero_idx in kept_zero]
        removed_step_indices = [i + 1 for i in range(original_count) if i not in kept_zero_set]
        minimized_count = len(minimal_steps)
        reduction_ratio = _ratio(original_count, minimized_count)
        reverse_drop_verified = (
            _run_reverse_drop_check(kept_zero, _probe_indices)
            if status == "found" and kept_zero
            else False
        )

    return {
        "status": status,
        "reason": str(dd.get("reason") or ""),
        "kind": "step_sequence",
        "original_count": original_count,
        "minimized_count": minimized_count,
        "reduction_ratio": reduction_ratio,
        "minimal_steps": minimal_steps,
        "kept_step_indices": kept_step_indices,
        "removed_step_indices": removed_step_indices,
        "verified_1_minimal": bool(dd["verified_1_minimal"]),
        "reverse_drop_verified": reverse_drop_verified,
        "budget_exhausted": bool(dd["budget_exhausted"]),
        "trials": int(dd["trials"]),
        "cache_hits": int(dd["cache_hits"]),
    }


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            delete=False,
            prefix=f".{target.name}.",
            suffix=".tmp",
        ) as tmp:
            tmp_name = tmp.name
            tmp.write(data)
            tmp.flush()
            try:
                os.fsync(tmp.fileno())
            except OSError:
                pass
        os.replace(tmp_name, target)
        tmp_name = None
    except Exception:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def _build_default_verify_script() -> str:
    """Return a zero-dependency standalone verification script (no agentbisect import)."""
    replay = Path(__file__).with_name("minimizer_replay.py").read_text(encoding="utf-8")
    return "#!/usr/bin/env python3\n" + replay + '''
import hashlib

EXPECTED_STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
EXPECTED_SCOPE = "hash_chain_only_no_sigstore_private_key"


def _sha256_canonical_json(obj: object) -> str:
    canonical = json.dumps(
        obj,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def _compute_statement_digest(statement: dict) -> str:
    predicate = statement.get("predicate")
    if isinstance(predicate, dict):
        integrity = predicate.get("integrity")
        if isinstance(integrity, dict):
            stripped = {k: v for k, v in integrity.items() if k != "statement_digest"}
            predicate_copy = {**predicate, "integrity": stripped}
        else:
            predicate_copy = dict(predicate)
        statement_copy = {**statement, "predicate": predicate_copy}
    else:
        statement_copy = dict(statement)
    return _sha256_canonical_json(statement_copy)


def main() -> int:
    bundle_dir = Path(__file__).resolve().parent
    summary_path = bundle_dir / "summary.json"
    receipt_path = bundle_dir / "provenance_receipt.json"
    self_path = Path(__file__).resolve()

    errors: list[str] = []

    if not summary_path.is_file():
        errors.append("Missing summary.json")
        summary: dict = {}
    else:
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            errors.append(f"Invalid summary.json: {exc}")
            summary = {}

    if not isinstance(summary, dict) or not summary:
        errors.append("summary.json root must be a non-empty JSON object")
    else:
        for forbidden_key in ("bundle_dir", "zip_path"):
            if forbidden_key in summary:
                errors.append(f"summary.json must not contain host path key: {forbidden_key}")

        artifact_files = summary.get("artifact_files")
        artifact_hashes = summary.get("artifact_hashes")
        if not isinstance(artifact_files, list) or not isinstance(artifact_hashes, dict):
            errors.append("summary.json missing artifact_files or artifact_hashes")
        else:
            for rel in artifact_files:
                if not isinstance(rel, str) or not rel or rel.startswith(("/", "\\\\")) or ".." in Path(rel).parts:
                    errors.append(f"Unsafe artifact path: {rel!r}")
                    continue
                target = (bundle_dir / rel).resolve()
                if not target.is_relative_to(bundle_dir) or not target.is_file():
                    errors.append(f"Missing artifact file: {rel}")
                    continue
                expected_hash = artifact_hashes.get(rel)
                actual_hash = _sha256_file(target)
                if expected_hash != actual_hash:
                    errors.append(f"Artifact hash mismatch for {rel}: expected {expected_hash}, got {actual_hash}")

    if not receipt_path.is_file():
        errors.append("Missing provenance_receipt.json")
        receipt: dict = {}
    else:
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            errors.append(f"Invalid provenance_receipt.json: {exc}")
            receipt = {}

    if not isinstance(receipt, dict) or not receipt:
        errors.append("Empty or invalid provenance receipt")
    else:
        if receipt.get("_type") != EXPECTED_STATEMENT_TYPE:
            errors.append(f"Unexpected receipt _type: {receipt.get('_type')!r}")
        predicate = receipt.get("predicate") if isinstance(receipt.get("predicate"), dict) else {}
        if predicate.get("attestation_scope") != EXPECTED_SCOPE:
            errors.append(f"Unexpected attestation_scope: {predicate.get('attestation_scope')!r}")

        integrity = predicate.get("integrity") if isinstance(predicate.get("integrity"), dict) else {}
        recorded_stmt_digest = integrity.get("statement_digest")
        recomputed_stmt_digest = _compute_statement_digest(receipt)
        if not recorded_stmt_digest or recorded_stmt_digest != recomputed_stmt_digest:
            errors.append("provenance_receipt.json statement_digest mismatch")

        if summary:
            actual_summary_sha256 = _sha256_canonical_json(summary)
            recorded_report_sha256 = predicate.get("report_sha256")
            subjects = receipt.get("subject") if isinstance(receipt.get("subject"), list) else []
            primary_sha256 = (
                subjects[0].get("digest", {}).get("sha256")
                if subjects and isinstance(subjects[0], dict)
                else None
            )
            if actual_summary_sha256 != recorded_report_sha256 or actual_summary_sha256 != primary_sha256:
                errors.append("summary.json canonical SHA-256 does not match provenance_receipt.json")

            self_sha256 = _sha256_file(self_path)
            matched_self = any(
                isinstance(item, dict)
                and item.get("name") == self_path.name
                and isinstance(item.get("digest"), dict)
                and item["digest"].get("sha256") == self_sha256
                for item in subjects[1:]
            )
            if not matched_self:
                errors.append(f"{self_path.name} SHA-256 does not match provenance_receipt.json subjects")

    if errors:
        for err in errors:
            print(f"[FAIL] {err}", file=sys.stderr)
        return 1

    try:
        replay_result = replay_bundle(summary, bundle_dir / "artifacts")
    except (ValueError, OSError, KeyError, TypeError, RecursionError) as exc:
        print(f"[FAIL] Replay failed: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "status": "ok",
                **replay_result,
                "kind": summary.get("kind"),
                "artifact_count": len(summary.get("artifact_files", [])),
                "statement_digest": receipt["predicate"]["integrity"]["statement_digest"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _build_reduction_summary(kind: str, clean_result: dict[str, Any]) -> dict[str, Any]:
    if kind == "workspace_files":
        return {
            "original_count": int(clean_result.get("original_count", 0)),
            "minimized_count": int(clean_result.get("minimized_count", 0)),
            "reduction_ratio": float(clean_result.get("reduction_ratio", 0.0)),
            "minimal_files": list(clean_result.get("minimal_files") or []),
            "keep_files": list(clean_result.get("keep_files") or []),
            "removed_files": list(clean_result.get("removed_files") or []),
            "writes_original_repo": bool(clean_result.get("writes_original_repo", False)),
        }
    if kind == "text_context":
        return {
            "granularity": str(clean_result.get("granularity") or "paragraph"),
            "original_units": int(clean_result.get("original_units", 0)),
            "minimized_units": int(clean_result.get("minimized_units", 0)),
            "unit_reduction_ratio": float(clean_result.get("unit_reduction_ratio", 0.0)),
            "original_chars": int(clean_result.get("original_chars", 0)),
            "minimized_chars": int(clean_result.get("minimized_chars", 0)),
            "reduction_ratio": float(clean_result.get("reduction_ratio", 0.0)),
            "original_approx_tokens": int(clean_result.get("original_approx_tokens", 0)),
            "minimized_approx_tokens": int(clean_result.get("minimized_approx_tokens", 0)),
            "token_estimate_method": str(
                clean_result.get("token_estimate_method") or _TOKEN_ESTIMATE_METHOD
            ),
            "kept_indices": list(clean_result.get("kept_indices") or []),
            "joiner": clean_result.get("joiner"),
            "unit_lengths": clean_result.get("unit_lengths"),
        }
    if kind == "step_sequence":
        return {
            "original_count": int(clean_result.get("original_count", 0)),
            "minimized_count": int(clean_result.get("minimized_count", 0)),
            "reduction_ratio": float(clean_result.get("reduction_ratio", 0.0)),
            "kept_step_indices": list(clean_result.get("kept_step_indices") or []),
            "removed_step_indices": list(clean_result.get("removed_step_indices") or []),
        }
    return {
        "reduction_ratio": float(clean_result.get("reduction_ratio", 0.0)),
    }


def _render_bundle_readme(
    *,
    title: str,
    summary: dict[str, Any],
    receipt: dict[str, Any],
) -> str:
    kind = str(summary.get("kind") or "unknown")
    reduction = summary.get("reduction") if isinstance(summary.get("reduction"), dict) else {}
    verification = summary.get("verification") if isinstance(summary.get("verification"), dict) else {}

    rows: list[tuple[str, str, str, str]] = []
    if kind == "workspace_files":
        orig = int(reduction.get("original_count", 0))
        mini = int(reduction.get("minimized_count", 0))
        pct = f"{float(reduction.get('reduction_ratio', 0.0)) * 100:.2f}%"
        rows.append(("Files", str(orig), str(mini), pct))
    elif kind == "text_context":
        rows.append((
            f"Units ({reduction.get('granularity', 'paragraph')})",
            str(int(reduction.get("original_units", 0))),
            str(int(reduction.get("minimized_units", 0))),
            f"{float(reduction.get('unit_reduction_ratio', 0.0)) * 100:.2f}%",
        ))
        rows.append((
            "Characters",
            str(int(reduction.get("original_chars", 0))),
            str(int(reduction.get("minimized_chars", 0))),
            f"{float(reduction.get('reduction_ratio', 0.0)) * 100:.2f}%",
        ))
        orig_tok = int(reduction.get("original_approx_tokens", 0))
        mini_tok = int(reduction.get("minimized_approx_tokens", 0))
        rows.append((
            f"Approx tokens ({reduction.get('token_estimate_method', _TOKEN_ESTIMATE_METHOD)})",
            str(orig_tok),
            str(mini_tok),
            f"{_ratio(orig_tok, mini_tok) * 100:.2f}%",
        ))
    elif kind == "step_sequence":
        orig = int(reduction.get("original_count", 0))
        mini = int(reduction.get("minimized_count", 0))
        pct = f"{float(reduction.get('reduction_ratio', 0.0)) * 100:.2f}%"
        rows.append(("Steps", str(orig), str(mini), pct))
    else:
        rows.append((
            "Reduction",
            "-",
            "-",
            f"{float(reduction.get('reduction_ratio', 0.0)) * 100:.2f}%",
        ))

    table_lines = [
        "| Metric | Before | After | Reduction |",
        "| --- | ---: | ---: | ---: |",
    ]
    for metric, before, after, pct in rows:
        table_lines.append(f"| {metric} | {before} | {after} | {pct} |")

    artifact_lines = [f"- `{rel}`" for rel in summary.get("artifact_files", [])]
    if not artifact_lines:
        artifact_lines = ["- _(none)_"]

    predicate = receipt.get("predicate") if isinstance(receipt.get("predicate"), dict) else {}
    integrity = predicate.get("integrity") if isinstance(predicate.get("integrity"), dict) else {}
    stmt_digest = str(integrity.get("statement_digest") or "")
    scope = str(predicate.get("attestation_scope") or "")

    lines = [
        f"# {title}",
        "",
        f"- **Kind**: `{kind}`",
        f"- **Status**: `{summary.get('status')}`",
        "",
        "## Reduction Summary",
        "",
        *table_lines,
        "",
        "## Minimality & Verification",
        "",
        f"- **1-Minimal Verified (`verified_1_minimal`)**: `{bool(verification.get('verified_1_minimal', False))}`",
        f"- **Reverse-Drop Verified (`reverse_drop_verified`)**: `{bool(verification.get('reverse_drop_verified', False))}`",
        f"- **Budget Exhausted**: `{bool(verification.get('budget_exhausted', False))}`",
        f"- **Trials / Cache Hits**: `{int(verification.get('trials', 0))}` / `{int(verification.get('cache_hits', 0))}`",
        f"- **Provenance Scope**: `{scope}` (unsigned SHA-256 hash chain; no private-key signature)",
        f"- **Statement Digest**: `{stmt_digest}`",
        "",
        "## Standalone Reproduction & Verification",
        "",
        f"Verification scope is \x60{verification.get('scope')}\x60.",
        ("The verifier checks the declared predicate, an empty control and every single deletion."
         if summary.get("replay_oracle") else
         "No portable predicate was provided. The default verifier checks integrity only."),
        "Inspect the scripts before running. The hash receipt does not authenticate the sender.",
        "",
        "Run with zero external dependencies and without installing `agentbisect`:",
        "",
        "```bash",
        "python -I -B repro_verify.py",
        "```",
        "",
        "## Bundle Contents",
        "",
        "- `summary.json`",
        "- `repro_verify.py`",
        "- `provenance_receipt.json`",
        "- `README.md`",
        *artifact_lines,
        "",
    ]
    return "\n".join(lines)


def _write_verified_zip(bundle_dir: Path, zip_path: Path, rel_paths: Sequence[str]) -> dict[str, Any]:
    """Write bundle files into a clean ZIP archive atomically and inspect it via inspect_container."""
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=bundle_dir,
            delete=False,
            prefix=f".{zip_path.name}.",
            suffix=".tmp",
        ) as tmp:
            tmp_name = tmp.name

        with zipfile.ZipFile(tmp_name, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.comment = b""
            for rel in sorted(rel_paths):
                src = bundle_dir / rel
                info = zipfile.ZipInfo(filename=rel, date_time=(2025, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.comment = b""
                zf.writestr(info, src.read_bytes())

        os.replace(tmp_name, zip_path)
        tmp_name = None
    except Exception:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise

    inspection = inspect_container(zip_path)
    if any(inspection[k] for k in ("comment_parts", "hidden_sheets", "embedded_parts", "uninspected")):
        raise ValueError(
            "Exported minimal repro ZIP failed container integrity inspection: "
            f"comments={len(inspection['comment_parts'])}, "
            f"hidden_sheets={len(inspection['hidden_sheets'])}, "
            f"uninspected={len(inspection['uninspected'])}"
        )
    return inspection


def export_minimal_repro_bundle(
    out_dir: Path | str,
    *,
    title: str,
    minimized_result: dict[str, Any],
    source_root: Path | str | None = None,
    replay_oracle: dict[str, Any] | None = None,
    verify_script_text: str | None = None,
    include_zip: bool = True,
    model_id: str = "",
) -> dict[str, Any]:
    """Export a sanitized, standalone minimal reproduction bundle with provenance receipt."""
    if not isinstance(minimized_result, dict):
        raise ValueError("minimized_result must be a dict")

    bundle_dir = Path(out_dir)
    if is_link(bundle_dir):
        raise ValueError(f"out_dir must not be a symlink or junction: {out_dir}")
    for parent in bundle_dir.parents:
        if parent.exists() and is_link(parent):
            raise ValueError(f"Parent of out_dir must not be a symlink or junction: {out_dir}")

    bundle_dir.mkdir(parents=True, exist_ok=True)
    artifacts_dir = bundle_dir / "artifacts"
    if is_link(artifacts_dir):
        raise ValueError("Refusing linked artifacts directory")
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    clean_title, _ = sanitize_text(
        str(title).strip() or "Minimal Reproduction Bundle",
        workspace_root=source_root,
    )
    clean_result, sanitize_receipt = sanitize_payload(
        minimized_result,
        workspace_root=source_root,
    )
    kind = str(clean_result.get("kind") or "unknown")
    if replay_oracle is not None:
        if verify_script_text is not None or clean_result.get("status") != "found":
            raise ValueError("Executable replay requires a found result and default verifier")
        clean_oracle, oracle_receipt = sanitize_payload(replay_oracle, workspace_root=source_root)
        if oracle_receipt["total_redactions"]:
            raise ValueError("Replay predicate contains sensitive data")
    else:
        clean_oracle = None

    artifact_files: list[str] = []
    artifact_hashes: dict[str, str] = {}

    if kind == "workspace_files":
        if source_root is None:
            raise ValueError("source_root is required for workspace bundles")
        src_root, src_root_resolved = _validate_repo_root(source_root)
        raw_minimal_files = _dedup_preserve_order([
            *(minimized_result.get("keep_files") or []), *(minimized_result.get("minimal_files") or []),
        ])
        for raw_rel in raw_minimal_files:
            rel = _validate_relative_repo_file(src_root, src_root_resolved, str(raw_rel))
            src_file = src_root_resolved / rel
            dst_file = artifacts_dir / rel
            if any(is_link(p) for p in (dst_file, *dst_file.parents)):
                raise ValueError("Refusing linked output path")
            raw_bytes = src_file.read_bytes()
            try:
                decoded = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                _atomic_write_bytes(dst_file, raw_bytes)
            else:
                sanitized_body, _ = sanitize_text(decoded, workspace_root=source_root)
                atomic_write_text(dst_file, sanitized_body)
            bundle_rel = f"artifacts/{rel}"
            artifact_files.append(bundle_rel)
            artifact_hashes[bundle_rel] = sha256_file(dst_file)
    elif kind == "text_context":
        ctx_path = artifacts_dir / "minimized_context.txt"
        atomic_write_text(ctx_path, str(clean_result.get("minimized_text") or ""))
        bundle_rel = "artifacts/minimized_context.txt"
        artifact_files.append(bundle_rel)
        artifact_hashes[bundle_rel] = sha256_file(ctx_path)
    elif kind == "step_sequence":
        steps_path = artifacts_dir / "minimized_steps.json"
        steps_json = json.dumps(
            clean_result.get("minimal_steps") or [],
            indent=2,
            ensure_ascii=False,
        ) + "\n"
        atomic_write_text(steps_path, steps_json)
        bundle_rel = "artifacts/minimized_steps.json"
        artifact_files.append(bundle_rel)
        artifact_hashes[bundle_rel] = sha256_file(steps_path)
    else:
        payload_path = artifacts_dir / "minimized_payload.json"
        payload_json = json.dumps(clean_result, indent=2, ensure_ascii=False) + "\n"
        atomic_write_text(payload_path, payload_json)
        bundle_rel = "artifacts/minimized_payload.json"
        artifact_files.append(bundle_rel)
        artifact_hashes[bundle_rel] = sha256_file(payload_path)

    summary: dict[str, Any] = {
        "schema_version": _BUNDLE_SCHEMA_VERSION,
        "title": clean_title,
        "kind": kind,
        "status": clean_result.get("status"),
        "reason": str(clean_result.get("reason") or ""),
        "replay_oracle": clean_oracle,
        "source": clean_result.get("source"),
        "reduction": _build_reduction_summary(kind, clean_result),
        "verification": {
            "scope": (clean_oracle["type"] if clean_oracle else
                      "custom_script" if verify_script_text is not None else "integrity_only"),
            "verified_1_minimal": bool(clean_result.get("verified_1_minimal", False)),
            "reverse_drop_verified": bool(clean_result.get("reverse_drop_verified", False)),
            "budget_exhausted": bool(clean_result.get("budget_exhausted", False)),
            "trials": int(clean_result.get("trials", 0)),
            "cache_hits": int(clean_result.get("cache_hits", 0)),
        },
        "artifact_files": list(artifact_files),
        "artifact_hashes": dict(artifact_hashes),
        "sanitize_receipt": sanitize_receipt,
    }

    # Check the actual redacted artifacts before hashing or publishing the ZIP.
    summary["verification"].update(replay_bundle(summary, artifacts_dir) if clean_oracle else {})
    summary_path = bundle_dir / "summary.json"
    atomic_write_text(summary_path, json.dumps(summary, indent=2, ensure_ascii=False) + "\n")

    verify_script_path = bundle_dir / "repro_verify.py"
    if verify_script_text is not None:
        cleaned_script, _ = sanitize_text(verify_script_text, workspace_root=source_root)
        atomic_write_text(verify_script_path, cleaned_script)
    else:
        atomic_write_text(verify_script_path, _build_default_verify_script())

    receipt_path = bundle_dir / "provenance_receipt.json"
    receipt = build_provenance_receipt(
        subject_name="summary.json",
        report_payload=summary,
        model_id=model_id,
        repro_test_files=[verify_script_path],
        out_path=receipt_path,
    )

    readme_path = bundle_dir / "README.md"
    readme_text = _render_bundle_readme(title=clean_title, summary=summary, receipt=receipt)
    atomic_write_text(readme_path, readme_text)

    zip_path: Path | None = None
    zip_sha256: str | None = None
    zip_inspection: dict[str, Any] | None = None
    if include_zip:
        zip_path = bundle_dir / "minimal_repro_bundle.zip"
        zip_entries = [
            "README.md",
            "summary.json",
            "repro_verify.py",
            "provenance_receipt.json",
            *artifact_files,
        ]
        zip_inspection = _write_verified_zip(bundle_dir, zip_path, zip_entries)
        zip_sha256 = sha256_file(zip_path)

    return {
        "bundle_dir": str(bundle_dir.resolve()),
        "summary_path": str(summary_path.resolve()),
        "readme_path": str(readme_path.resolve()),
        "verify_script_path": str(verify_script_path.resolve()),
        "provenance_receipt_path": str(receipt_path.resolve()),
        "artifact_files": list(artifact_files),
        "summary": summary,
        "provenance_receipt": receipt,
        "zip_path": str(zip_path.resolve()) if zip_path is not None else None,
        "zip_sha256": zip_sha256,
        "zip_inspection": zip_inspection,
    }


__all__ = [
    "minimize_workspace_files",
    "minimize_text_context",
    "minimize_step_sequence",
    "export_minimal_repro_bundle",
]
