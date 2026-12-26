"""Pure-stdlib in-toto Statement/v1 reproducible evaluation receipts.

Provides hash-chain provenance generation and verification for AgentBisect
evaluation reports and reproduction test suites without external dependencies.
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Sequence

from .security_utils import atomic_write_text

IN_TOTO_STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PREDICATE_TYPE = "https://agentbisect.dev/provenance/evaluation-receipt/v1"
BUILDER_ID = "agentbisect/0.9.0"
ATTESTATION_SCOPE = "hash_chain_only_no_sigstore_private_key"
_STREAM_CHUNK_SIZE = 65536


def sha256_canonical_json(obj: Any) -> str:
    """Return lowercase 64-char SHA-256 hex digest of canonical JSON encoding."""
    canonical = json.dumps(
        obj,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def sha256_file(path: Path | str) -> str:
    """Stream-read a file and return its lowercase 64-char SHA-256 hex digest."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while chunk := handle.read(_STREAM_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _repro_entries_digest(entries: Sequence[tuple[str, str]]) -> str:
    """Compute canonical SHA-256 digest over sorted (filename, sha256) pairs."""
    sorted_records = [
        {"name": name, "sha256": file_sha256}
        for name, file_sha256 in sorted(entries, key=lambda item: (item[0], item[1]))
    ]
    return sha256_canonical_json(sorted_records)


def _compute_statement_digest(statement: dict[str, Any]) -> str:
    """Compute SHA-256 digest of a statement excluding integrity.statement_digest."""
    predicate = statement.get("predicate")
    if isinstance(predicate, dict):
        integrity = predicate.get("integrity")
        if isinstance(integrity, dict):
            integrity_without_digest = {
                key: value for key, value in integrity.items() if key != "statement_digest"
            }
            predicate_copy = {**predicate, "integrity": integrity_without_digest}
        else:
            predicate_copy = dict(predicate)
        statement_copy = {**statement, "predicate": predicate_copy}
    else:
        statement_copy = dict(statement)
    return sha256_canonical_json(statement_copy)


def _is_sha256_hex(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(ch in "0123456789abcdef" for ch in value)


def _copy_extra_subject(entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise ValueError("Each extra_subjects entry must be a dict")
    name = entry.get("name")
    digest = entry.get("digest")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Each extra_subjects entry must have a non-empty string 'name'")
    if not isinstance(digest, dict) or not digest:
        raise ValueError("Each extra_subjects entry must have a non-empty dict 'digest'")
    copied = dict(entry)
    copied["digest"] = dict(digest)
    return copied


def build_provenance_receipt(
    *,
    subject_name: str,
    report_payload: dict[str, Any],
    tested_commit: str | None = None,
    dirty: bool | None = None,
    tool_pin_sha256: str | None = None,
    model_id: str = "",
    repro_test_files: Sequence[Path | str] | None = None,
    extra_subjects: Sequence[dict[str, Any]] | None = None,
    out_path: Path | str | None = None,
) -> dict[str, Any]:
    """Build an in-toto Statement/v1 evaluation receipt (and optionally write atomically)."""
    if not isinstance(subject_name, str) or not subject_name.strip():
        raise ValueError("subject_name must be a non-empty string")
    if not isinstance(report_payload, dict):
        raise ValueError("report_payload must be a dict")

    report_sha256 = sha256_canonical_json(report_payload)
    subjects: list[dict[str, Any]] = [
        {"name": subject_name, "digest": {"sha256": report_sha256}}
    ]

    repro_entries: list[tuple[str, str]] = []
    if repro_test_files:
        for raw_file in repro_test_files:
            file_path = Path(raw_file)
            file_hash = sha256_file(file_path)
            repro_entries.append((file_path.name, file_hash))
            subjects.append({"name": file_path.name, "digest": {"sha256": file_hash}})

    if extra_subjects:
        for entry in extra_subjects:
            subjects.append(_copy_extra_subject(entry))

    repro_tests_sha256 = _repro_entries_digest(repro_entries)
    generated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")

    statement: dict[str, Any] = {
        "_type": IN_TOTO_STATEMENT_TYPE,
        "subject": subjects,
        "predicateType": PREDICATE_TYPE,
        "predicate": {
            "builder": {
                "id": BUILDER_ID,
                "pure_stdlib": True,
            },
            "buildMetadata": {
                "generated_at": generated_at,
                "tested_commit": tested_commit,
                "dirty": dirty,
                "tool_pin_sha256": tool_pin_sha256,
                "model_id": model_id,
            },
            "repro_tests_sha256": repro_tests_sha256,
            "report_sha256": report_sha256,
            "attestation_scope": ATTESTATION_SCOPE,
            "integrity": {
                "algorithm": "sha256",
            },
        },
    }
    statement["predicate"]["integrity"]["statement_digest"] = _compute_statement_digest(statement)

    if out_path is not None:
        serialized = json.dumps(statement, indent=2, ensure_ascii=False) + "\n"
        atomic_write_text(Path(out_path), serialized)

    return statement


def _load_receipt(receipt_or_path: Path | str | dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    if isinstance(receipt_or_path, dict):
        return receipt_or_path, None
    if isinstance(receipt_or_path, (str, Path)):
        try:
            raw_text = Path(receipt_or_path).read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return None, f"Failed to load receipt: {exc}"
        if not isinstance(parsed, dict):
            return None, "Receipt JSON root must be an object"
        return parsed, None
    return None, "receipt_or_path must be a dict, str, or Path"


def verify_provenance_receipt(
    receipt_or_path: Path | str | dict[str, Any],
    *,
    report_payload: dict[str, Any] | None = None,
    report_path: Path | str | None = None,
    repro_test_files: Sequence[Path | str] | None = None,
    expected_tool_pin_sha256: str | None = None,
) -> dict[str, Any]:
    """Verify an in-toto Statement/v1 evaluation receipt and optional bound artifacts."""
    receipt, load_error = _load_receipt(receipt_or_path)
    if receipt is None:
        return {
            "valid": False,
            "checks": {"receipt_loaded": False},
            "errors": [load_error or "Failed to load receipt"],
            "tested_commit": None,
            "dirty": None,
            "statement_digest": None,
        }

    checks: dict[str, bool] = {}
    errors: list[str] = []

    predicate = receipt.get("predicate")
    predicate_dict = predicate if isinstance(predicate, dict) else {}
    build_meta = predicate_dict.get("buildMetadata")
    build_meta_dict = build_meta if isinstance(build_meta, dict) else {}
    integrity = predicate_dict.get("integrity")
    integrity_dict = integrity if isinstance(integrity, dict) else {}

    tested_commit = build_meta_dict.get("tested_commit")
    dirty = build_meta_dict.get("dirty")
    recorded_digest = integrity_dict.get("statement_digest")

    statement_type_ok = receipt.get("_type") == IN_TOTO_STATEMENT_TYPE
    checks["statement_type"] = statement_type_ok
    if not statement_type_ok:
        errors.append(f"Unexpected _type: {receipt.get('_type')!r}")

    predicate_type_ok = receipt.get("predicateType") == PREDICATE_TYPE
    checks["predicate_type"] = predicate_type_ok
    if not predicate_type_ok:
        errors.append(f"Unexpected predicateType: {receipt.get('predicateType')!r}")

    subjects = receipt.get("subject")
    subject_structure_ok = False
    if isinstance(subjects, list) and subjects:
        subject_structure_ok = True
        for idx, item in enumerate(subjects):
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("name"), str)
                or not item["name"].strip()
                or not isinstance(item.get("digest"), dict)
                or not item["digest"]
            ):
                subject_structure_ok = False
                break
            if idx == 0 and not _is_sha256_hex(item["digest"].get("sha256")):
                subject_structure_ok = False
                break
    checks["subject_structure"] = subject_structure_ok
    if not subject_structure_ok:
        errors.append("Receipt subject list is missing or malformed")

    scope_ok = predicate_dict.get("attestation_scope") == ATTESTATION_SCOPE
    checks["attestation_scope"] = scope_ok
    if not scope_ok:
        errors.append(f"Unexpected attestation_scope: {predicate_dict.get('attestation_scope')!r}")

    algorithm_ok = integrity_dict.get("algorithm") == "sha256"
    checks["integrity_algorithm"] = algorithm_ok
    if not algorithm_ok:
        errors.append(f"Unsupported integrity algorithm: {integrity_dict.get('algorithm')!r}")

    digest_ok = False
    if _is_sha256_hex(recorded_digest):
        try:
            recomputed_digest = _compute_statement_digest(receipt)
            digest_ok = recomputed_digest == recorded_digest
            if not digest_ok:
                errors.append(
                    f"statement_digest mismatch: expected {recorded_digest}, got {recomputed_digest}"
                )
        except TypeError as exc:
            errors.append(f"Failed to canonicalize receipt for digest check: {exc}")
    else:
        errors.append("Missing or malformed integrity.statement_digest")
    checks["statement_digest"] = digest_ok

    recorded_report_sha256 = predicate_dict.get("report_sha256")
    primary_subject_sha256: str | None = None
    if isinstance(subjects, list) and subjects and isinstance(subjects[0], dict):
        first_digest = subjects[0].get("digest")
        if isinstance(first_digest, dict):
            primary_subject_sha256 = first_digest.get("sha256")

    if report_payload is not None:
        payload_ok = False
        try:
            actual_payload_sha256 = sha256_canonical_json(report_payload)
            payload_ok = (
                _is_sha256_hex(recorded_report_sha256)
                and actual_payload_sha256 == recorded_report_sha256
                and actual_payload_sha256 == primary_subject_sha256
            )
            if not payload_ok:
                errors.append("report_payload does not match receipt report_sha256 / primary subject digest")
        except TypeError as exc:
            errors.append(f"Failed to hash report_payload: {exc}")
        checks["report_payload_sha256"] = payload_ok

    if report_path is not None:
        path_ok = False
        try:
            report_text = Path(report_path).read_text(encoding="utf-8")
            parsed_report = json.loads(report_text)
            actual_path_sha256 = sha256_canonical_json(parsed_report)
            path_ok = (
                _is_sha256_hex(recorded_report_sha256)
                and actual_path_sha256 == recorded_report_sha256
                and actual_path_sha256 == primary_subject_sha256
            )
            if not path_ok:
                errors.append(f"report_path ({report_path}) does not match receipt report_sha256")
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
            errors.append(f"Failed to verify report_path ({report_path}): {exc}")
        checks["report_path_sha256"] = path_ok

    if repro_test_files is not None:
        repro_ok = True
        actual_entries: list[tuple[str, str]] = []
        subject_pool: dict[tuple[str, str], int] = {}
        if isinstance(subjects, list):
            for item in subjects[1:]:
                if isinstance(item, dict) and isinstance(item.get("name"), str):
                    digest_map = item.get("digest")
                    if isinstance(digest_map, dict) and _is_sha256_hex(digest_map.get("sha256")):
                        key = (item["name"], digest_map["sha256"])
                        subject_pool[key] = subject_pool.get(key, 0) + 1

        for raw_file in repro_test_files:
            file_path = Path(raw_file)
            if not file_path.is_file():
                repro_ok = False
                errors.append(f"Missing repro test file: {file_path}")
                continue
            try:
                file_hash = sha256_file(file_path)
            except OSError as exc:
                repro_ok = False
                errors.append(f"Failed to read repro test file ({file_path}): {exc}")
                continue
            pair = (file_path.name, file_hash)
            actual_entries.append(pair)
            remaining = subject_pool.get(pair, 0)
            if remaining <= 0:
                repro_ok = False
                errors.append(
                    f"Repro test file {file_path.name} hash mismatch against receipt subjects"
                )
            else:
                subject_pool[pair] = remaining - 1

        recorded_repro_sha256 = predicate_dict.get("repro_tests_sha256")
        actual_repro_sha256 = _repro_entries_digest(actual_entries)
        if not _is_sha256_hex(recorded_repro_sha256) or actual_repro_sha256 != recorded_repro_sha256:
            repro_ok = False
            errors.append("Aggregate repro_tests_sha256 does not match provided repro_test_files")

        checks["repro_test_files_sha256"] = repro_ok

    if expected_tool_pin_sha256 is not None:
        recorded_pin = build_meta_dict.get("tool_pin_sha256")
        pin_ok = recorded_pin == expected_tool_pin_sha256
        checks["tool_pin_sha256"] = pin_ok
        if not pin_ok:
            errors.append(
                f"tool_pin_sha256 mismatch: expected {expected_tool_pin_sha256!r}, got {recorded_pin!r}"
            )

    valid = bool(checks) and all(checks.values()) and not errors
    return {
        "valid": valid,
        "checks": checks,
        "errors": errors,
        "tested_commit": tested_commit,
        "dirty": dirty,
        "statement_digest": recorded_digest,
    }


__all__ = [
    "IN_TOTO_STATEMENT_TYPE",
    "PREDICATE_TYPE",
    "sha256_canonical_json",
    "sha256_file",
    "build_provenance_receipt",
    "verify_provenance_receipt",
]
