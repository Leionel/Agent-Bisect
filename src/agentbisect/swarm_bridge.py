"""Pure-stdlib bidirectional bridge for JiuwenSwarm trajectory archives, DiagnosisRecord, and RSI datasets.

Zero top-level openJiuwen/JiuwenSwarm imports:
- Input side: safely imports read-only v3 ``.trajectory.zip`` / ``.trajectory.jsonl`` archives
  (bounded decompression, path traversal guard, SHA-256 & sequence/blob chain checks,
  snapshot deduplication & running-span exclusion, default redaction, zero instruction execution)
  and optionally links a same-session ``DiagnosisRecord`` as *pending* hypotheses.
- Output side: exports RSI-compatible ``cases.json`` datasets (strict separation between
  public ``input`` and private ``reference`` rubric/checks) sharing ``case_id`` and rule versions
  with exported ``guard_fix`` pytest regressions.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import zipfile
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .sanitize import sanitize_text
from .runs import RunStore, _local_path

TRAJECTORY_ARCHIVE_FORMAT = "openjiuwen.trajectory.archive"
SUPPORTED_ARCHIVE_VERSIONS = frozenset({3})
TRAJECTORY_ARCHIVE_ENTRY_NAME = "trajectory.jsonl"

DEFAULT_MAX_ENTRIES = 16
DEFAULT_MAX_UNCOMPRESSED_BYTES = 32 * 1024 * 1024
DEFAULT_MAX_LINES = 50_000
DEFAULT_MAX_TEXT_PREVIEW = 600

_CASE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _clean_text(text: str, *, redact: bool, limit: int = DEFAULT_MAX_TEXT_PREVIEW) -> str:
    s = str(text or "")
    if redact and s:
        s, _ = sanitize_text(s)
    if limit > 0 and len(s) > limit:
        return s[:limit] + "…"
    return s


def _read_zip_trajectory_bytes(
    raw_or_path: Path | bytes,
    *,
    max_entries: int = DEFAULT_MAX_ENTRIES,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
) -> tuple[bytes, dict[str, Any]]:
    source: Any = io.BytesIO(raw_or_path) if isinstance(raw_or_path, (bytes, bytearray)) else raw_or_path
    with zipfile.ZipFile(source, "r") as zf:
        infos = zf.infolist()
        if not infos:
            raise ValueError("Empty trajectory archive zip")
        if len(infos) > max_entries:
            raise ValueError(f"Archive contains too many entries ({len(infos)} > {max_entries})")

        total_declared = 0
        chosen: zipfile.ZipInfo | None = None
        entry_names: list[str] = []
        for info in infos:
            name = info.filename
            if name.startswith("/") or "\\" in name or ".." in Path(name).parts:
                raise ValueError(f"Refusing unsafe archive member path: {name!r}")
            # Reject Unix symlinks stored in external_attr
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                raise ValueError(f"Refusing symlink member in archive: {name!r}")
            total_declared += max(0, int(info.file_size))
            if total_declared > max_uncompressed_bytes:
                raise ValueError(
                    f"Archive exceeds uncompressed byte limit ({total_declared} > {max_uncompressed_bytes})"
                )
            entry_names.append(name)
            if name == TRAJECTORY_ARCHIVE_ENTRY_NAME or name.endswith("/" + TRAJECTORY_ARCHIVE_ENTRY_NAME):
                chosen = info
            elif chosen is None and name.lower().endswith(".jsonl"):
                chosen = info

        if chosen is None:
            raise ValueError(f"No {TRAJECTORY_ARCHIVE_ENTRY_NAME} or .jsonl entry found in archive")

        buf = bytearray()
        with zf.open(chosen, "r") as stream:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > max_uncompressed_bytes:
                    raise ValueError(
                        f"Decompressed trajectory exceeds limit ({len(buf)} > {max_uncompressed_bytes})"
                    )
        return bytes(buf), {"container": "zip", "entry": chosen.filename, "entries": entry_names}


def _extract_otlp_summary(otlp: dict[str, Any] | None, *, redact: bool) -> dict[str, Any]:
    """Extract span name, tool name, error flag, and safe attribute snippets from OTLP or flat JSON."""
    if not isinstance(otlp, dict):
        return {"span_name": "", "tool_name": "", "has_error": False, "attributes": {}, "truncated": False}

    from .otel_adapter import is_error_status, parse_attrs, parse_otlp_spans

    spans, _ = parse_otlp_spans(otlp, max_spans=1)
    if not spans:
        return {"span_name": "", "tool_name": "", "has_error": False, "attributes": {}, "truncated": False}
    span_obj = spans[0]

    span_name = _clean_text(str(span_obj.get("name") or ""), redact=redact, limit=160)
    attrs_out: dict[str, str] = {}
    tool_name = ""
    has_error = is_error_status(span_obj.get("status"))
    truncated = False

    parsed_attrs = parse_attrs(span_obj.get("attributes"))
    for k, v in list(parsed_attrs.items())[:40]:
        if isinstance(v, (dict, list)):
            val = json.dumps(v, ensure_ascii=False)
        elif v is None:
            val = ""
        else:
            val = str(v)
        attrs_out[str(k)] = _clean_text(val, redact=redact, limit=240)
        lk = str(k).lower()
        if lk in ("tool.name", "gen_ai.tool.name", "openjiuwen.tool.name", "tool_name") and val:
            tool_name = _clean_text(val, redact=redact, limit=120)
        if "error" in lk and val.lower() not in ("", "false", "0", "none"):
            has_error = True
        if "truncated" in lk and val.lower() in ("true", "1"):
            truncated = True

    return {
        "span_name": span_name,
        "tool_name": tool_name,
        "has_error": has_error,
        "attributes": attrs_out,
        "truncated": truncated,
    }


def _extract_sequence_heads(sequences_field: Any) -> list[str]:
    if not isinstance(sequences_field, dict):
        return []
    heads: set[str] = set()
    for ref in sequences_field.values():
        if isinstance(ref, dict) and ref.get("hash"):
            heads.add(str(ref["hash"]))
    return sorted(heads)


def _select_analysis_lanes(subject_ids: list[str]) -> list[str]:
    """Mirror official snapshot.py lane semantics: if team lanes exist, keep them and omit team.<name> roots."""
    non_roots = [sid for sid in subject_ids if not sid.startswith("team.")]
    return non_roots if non_roots else list(subject_ids)


def link_diagnosis_record(
    archive_summary: dict[str, Any],
    diagnosis: dict[str, Any],
    *,
    redact: bool = True,
) -> dict[str, Any]:
    """Link an official JiuwenSwarm DiagnosisRecord onto an imported trajectory archive.

    Enforces same ``session_id`` matching, aligns every ``StepRef`` by
    ``(subject_id, trace_id, span_id)``, preserves ``node_id`` and diagnosis scope,
    and converts ``reward_failure_causes`` and ``evolution_judge`` into strictly
    *pending* hypotheses for independent counterfactual verification.
    """
    if not isinstance(diagnosis, dict):
        raise ValueError("DiagnosisRecord payload must be a JSON object")

    arch_session = str(archive_summary.get("session_id") or "").strip()
    diag_session = str(diagnosis.get("session_id") or "").strip()
    if arch_session and diag_session and arch_session != diag_session:
        raise ValueError(
            f"DiagnosisRecord session_id {diag_session!r} does not match archive session_id {arch_session!r}"
        )

    record_index: dict[tuple[str, str], dict[str, Any]] = {}
    for rec in archive_summary.get("records") or []:
        if isinstance(rec, dict):
            key = (str(rec.get("trace_id") or "").lower(), str(rec.get("span_id") or "").lower())
            record_index[key] = rec

    def _resolve_refs(refs: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        matched: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        for ref in refs or []:
            if not isinstance(ref, dict):
                continue
            tid = str(ref.get("trace_id") or "").strip().lower()
            sid = str(ref.get("span_id") or "").strip().lower()
            subj = str(ref.get("subject_id") or "").strip()
            node_id = str(ref.get("node_id") or "").strip()
            hit = record_index.get((tid, sid))
            anchor = {
                "trace_id": tid,
                "span_id": sid,
                "subject_id": subj or (str(hit.get("subject_id") or "") if hit else ""),
                "node_id": node_id,
                "matched": bool(hit and (not subj or str(hit.get("subject_id") or "") == subj)),
            }
            if hit:
                anchor["span_name"] = hit.get("span_name") or ""
                anchor["tool_name"] = hit.get("tool_name") or ""
                anchor["record_revision"] = hit.get("record_revision")
            if anchor["matched"]:
                matched.append(anchor)
            else:
                unresolved.append(anchor)
        return matched, unresolved

    linked_causes: list[dict[str, Any]] = []
    linked_evolutions: list[dict[str, Any]] = []
    seed_hypotheses: list[dict[str, Any]] = []
    unresolved_total = 0

    for idx, cause in enumerate(diagnosis.get("reward_failure_causes") or [], start=1):
        if not isinstance(cause, dict):
            continue
        matched, unresolved = _resolve_refs(cause.get("evidence"))
        unresolved_total += len(unresolved)
        cid = str(cause.get("id") or f"rfc_{idx}")
        summary = _clean_text(str(cause.get("summary") or ""), redact=redact, limit=400)
        dimension = _clean_text(str(cause.get("dimension") or "unknown"), redact=redact, limit=80)
        suggestions = [_clean_text(str(s), redact=redact, limit=240) for s in (cause.get("suggestion") or [])[:5]]
        linked_causes.append({
            "id": cid,
            "dimension": dimension,
            "summary": summary,
            "suggestions": suggestions,
            "matched_evidence": matched,
            "unresolved_evidence": unresolved,
        })
        if summary:
            seed_hypotheses.append({
                "hyp_id": f"SWARM_C{idx}",
                "statement": f"[JiuwenSwarm 初诊 · {dimension}] {summary}",
                "prediction": (
                    suggestions[0]
                    if suggestions
                    else "在隔离副本施加单因素干预后，应能通过真实执行回执证实或推翻该初诊解释。"
                ),
                "status": "pending",
                "origin": "jiuwenswarm_diagnosis",
                "diagnosis_item_id": cid,
                "evidence_anchors": matched or unresolved,
            })

    for idx, ev in enumerate(diagnosis.get("evolution_judge") or [], start=1):
        if not isinstance(ev, dict):
            continue
        matched, unresolved = _resolve_refs(ev.get("evidence"))
        unresolved_total += len(unresolved)
        eid = str(ev.get("id") or f"evo_{idx}")
        cat = str(ev.get("category") or "skill")
        summary = _clean_text(str(ev.get("summary") or ""), redact=redact, limit=400)
        suggestions = [_clean_text(str(s), redact=redact, limit=240) for s in (ev.get("suggestion") or [])[:5]]
        linked_evolutions.append({
            "id": eid,
            "category": cat,
            "target": _clean_text(str(ev.get("target") or ""), redact=redact, limit=120),
            "outcome": ev.get("outcome"),
            "score": ev.get("score"),
            "summary": summary,
            "suggestions": suggestions,
            "matched_evidence": matched,
            "unresolved_evidence": unresolved,
        })
        if summary:
            seed_hypotheses.append({
                "hyp_id": f"SWARM_E{idx}",
                "statement": f"[JiuwenSwarm 进化项 · {cat}] {summary}",
                "prediction": (
                    suggestions[0]
                    if suggestions
                    else "候选技能或经验修改必须经过隔离正反对照复核，不得自动批准。"
                ),
                "status": "pending",
                "origin": "jiuwenswarm_evolution_judge",
                "diagnosis_item_id": eid,
                "evidence_anchors": matched or unresolved,
            })

    scope_obj = {}
    if isinstance(diagnosis.get("input"), dict) and isinstance(diagnosis["input"].get("scope"), dict):
        scope_obj = diagnosis["input"]["scope"]

    return {
        "diagnosis_id": str(diagnosis.get("diagnosis_id") or ""),
        "session_id": diag_session or arch_session,
        "status": str(diagnosis.get("status") or ""),
        "scope_kind": str(diagnosis.get("scope_kind") or scope_obj.get("kind") or "full"),
        "scope": scope_obj,
        "trajectory_summary": _clean_text(str(diagnosis.get("trajectory_summary") or ""), redact=redact, limit=600),
        "reward_failure_causes": linked_causes,
        "evolution_judge": linked_evolutions,
        "unresolved_evidence_count": unresolved_total,
        "auto_approved": False,
        "seed_hypotheses": seed_hypotheses,
    }


def import_swarm_trajectory_archive(
    archive_source: Path | str | bytes,
    *,
    filename: str = "trajectory.jsonl",
    diagnosis_path: Path | str | None = None,
    diagnosis_payload: dict[str, Any] | None = None,
    max_entries: int = DEFAULT_MAX_ENTRIES,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
    max_lines: int = DEFAULT_MAX_LINES,
    redact: bool = True,
) -> dict[str, Any]:
    """Read-only parser for official JiuwenSwarm `.trajectory.zip` / `.trajectory.jsonl` archives.

    Never executes instructions embedded in archive payloads. Enforces bounded
    decompression, integrity verification, snapshot deduplication, and explicit
    ``replay_mode = "rerun_from_scratch"`` when no local world snapshot exists.
    """
    container_meta: dict[str, Any]
    if isinstance(archive_source, (bytes, bytearray)):
        raw_bytes = bytes(archive_source)
        is_zip = filename.lower().endswith(".zip") or raw_bytes[:2] == b"PK"
        if is_zip:
            jsonl_bytes, container_meta = _read_zip_trajectory_bytes(
                raw_bytes,
                max_entries=max_entries,
                max_uncompressed_bytes=max_uncompressed_bytes,
            )
        else:
            if len(raw_bytes) > max_uncompressed_bytes:
                raise ValueError(f"Trajectory JSONL exceeds byte limit ({len(raw_bytes)} > {max_uncompressed_bytes})")
            jsonl_bytes = raw_bytes
            container_meta = {"container": "jsonl", "entry": filename}
        source_label = filename
    else:
        path = Path(archive_source).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Trajectory archive not found: {path}")
        source_label = path.name
        if path.suffix.lower() == ".zip" or zipfile.is_zipfile(path):
            jsonl_bytes, container_meta = _read_zip_trajectory_bytes(
                path,
                max_entries=max_entries,
                max_uncompressed_bytes=max_uncompressed_bytes,
            )
        else:
            size = path.stat().st_size
            if size > max_uncompressed_bytes:
                raise ValueError(f"Trajectory JSONL exceeds byte limit ({size} > {max_uncompressed_bytes})")
            jsonl_bytes = path.read_bytes()
            container_meta = {"container": "jsonl", "entry": path.name}

    archive_sha256 = hashlib.sha256(jsonl_bytes).hexdigest()
    lines = jsonl_bytes.decode("utf-8", errors="replace").splitlines()
    if len(lines) > max_lines:
        raise ValueError(f"Trajectory archive exceeds line limit ({len(lines)} > {max_lines})")

    header: dict[str, Any] | None = None
    end_marker: dict[str, Any] | None = None
    blobs: dict[str, str] = {}
    sequences: dict[str, dict[str, Any]] = {}
    checkpoints: list[dict[str, Any]] = []
    usage_rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    malformed_lines = 0
    sha_mismatches = 0
    duplicate_records = 0
    truncated_records = 0
    total_record_lines = 0
    non_end_lines = 0
    missing_sequences: set[str] = set()
    missing_blobs: set[str] = set()

    # Track latest revision per (trace_id, span_id)
    latest_by_span: dict[tuple[str, str], dict[str, Any]] = {}

    for line_no, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            malformed_lines += 1
            warnings.append(f"line {line_no}: malformed JSON")
            continue
        if not isinstance(obj, dict):
            malformed_lines += 1
            warnings.append(f"line {line_no}: JSON line is not an object")
            continue

        ltype = str(obj.get("type") or "")
        if ltype == "end":
            end_marker = obj
            continue

        non_end_lines += 1
        if ltype == "header":
            if header is None:
                header = obj
            else:
                warnings.append(f"line {line_no}: duplicate header ignored")
        elif ltype == "blob":
            bhash = str(obj.get("hash") or "")
            if bhash:
                blobs[bhash] = _clean_text(str(obj.get("text") or ""), redact=redact, limit=4000)
        elif ltype == "sequence":
            shash = str(obj.get("hash") or "")
            if shash:
                sequences[shash] = {
                    "prev": obj.get("prev"),
                    "blob": str(obj.get("blob") or ""),
                    "depth": obj.get("depth"),
                }
        elif ltype == "checkpoint":
            checkpoints.append({
                "subject_id": str(obj.get("subject_id") or ""),
                "revision": str(obj.get("revision") or ""),
                "note": "retention_checkpoint_only_not_world_snapshot",
            })
        elif ltype == "usage":
            usage_rows.append(obj)
        elif ltype == "record":
            total_record_lines += 1
            trace_id = str(obj.get("trace_id") or "").strip().lower()
            span_id = str(obj.get("span_id") or "").strip().lower()
            subject_id = str(obj.get("subject_id") or obj.get("execution_subject_id") or "default").strip()
            rev = int(obj.get("record_revision") or 0)
            lifecycle = str(obj.get("lifecycle") or "finished").strip().lower()

            payload_bytes: bytes | None = None
            if "raw_json" in obj and isinstance(obj["raw_json"], str):
                payload_bytes = obj["raw_json"].encode("utf-8")
            elif "raw_json_base64" in obj and isinstance(obj["raw_json_base64"], str):
                try:
                    payload_bytes = base64.b64decode(obj["raw_json_base64"])
                except ValueError:
                    payload_bytes = None
                    warnings.append(f"line {line_no}: invalid raw_json_base64")

            expected_sha = str(obj.get("raw_sha256") or "").strip().lower()
            if expected_sha and payload_bytes is not None:
                actual_sha = hashlib.sha256(payload_bytes).hexdigest()
                if actual_sha != expected_sha:
                    sha_mismatches += 1
                    warnings.append(f"span {trace_id[:8]}:{span_id[:8]} raw_sha256 mismatch")

            otlp_obj: dict[str, Any] | None = None
            if payload_bytes is not None:
                try:
                    parsed = json.loads(payload_bytes.decode("utf-8", errors="replace"))
                    if isinstance(parsed, dict):
                        otlp_obj = parsed
                except json.JSONDecodeError:
                    warnings.append(f"span {trace_id[:8]}:{span_id[:8]} raw_json is not valid JSON")

            otlp_meta = _extract_otlp_summary(otlp_obj, redact=redact)
            if otlp_meta["truncated"] or obj.get("raw_valid") is False:
                truncated_records += 1

            seq_heads = _extract_sequence_heads(obj.get("sequences"))
            for head in seq_heads:
                cursor: str | None = head
                seen_walk: set[str] = set()
                while cursor and cursor not in seen_walk:
                    seen_walk.add(cursor)
                    node = sequences.get(cursor)
                    if node is None:
                        missing_sequences.add(cursor)
                        break
                    bhash = str(node.get("blob") or "")
                    if bhash and bhash not in blobs:
                        missing_blobs.add(bhash)
                    cursor = node.get("prev")

            key = (trace_id, span_id)
            if key in latest_by_span:
                duplicate_records += 1
                prev_rev = int(latest_by_span[key].get("record_revision") or 0)
                if rev < prev_rev:
                    continue

            latest_by_span[key] = {
                "record_id": str(obj.get("record_id") or f"{trace_id}:{span_id}"),
                "trace_id": trace_id,
                "span_id": span_id,
                "parent_span_id": obj.get("parent_span_id"),
                "subject_id": subject_id,
                "record_revision": rev,
                "lifecycle": lifecycle,
                "start_time_unix_nano": str(obj.get("start_time_unix_nano") or "0"),
                "end_time_unix_nano": str(obj.get("end_time_unix_nano") or "0"),
                "agent_mode": obj.get("agent_mode"),
                "source": str(obj.get("source") or ""),
                "raw_valid": bool(obj.get("raw_valid", otlp_obj is not None)),
                "span_name": otlp_meta["span_name"],
                "tool_name": otlp_meta["tool_name"],
                "has_error": otlp_meta["has_error"],
                "attributes": otlp_meta["attributes"],
                "sequence_heads": seq_heads,
            }
        else:
            warnings.append(f"line {line_no}: unknown archive line type {ltype!r}")

    if header is None:
        warnings.append("missing header line")
    archive_format = str((header or {}).get("format") or "")
    archive_version = (header or {}).get("archive_version")
    session_id = str((header or {}).get("session_id") or "")

    version_supported = (
        archive_format == TRAJECTORY_ARCHIVE_FORMAT
        and isinstance(archive_version, int)
        and archive_version in SUPPORTED_ARCHIVE_VERSIONS
    )
    if header is not None and not version_supported:
        warnings.append(
            f"unsupported archive format/version: format={archive_format!r}, archive_version={archive_version!r}"
        )

    if end_marker is None:
        warnings.append("missing end marker line (archive may be truncated)")
    else:
        exp_records = end_marker.get("records")
        exp_lines = end_marker.get("lines")
        if isinstance(exp_records, int) and exp_records != total_record_lines:
            warnings.append(f"end.records mismatch: expected {exp_records}, observed {total_record_lines}")
        if isinstance(exp_lines, int) and exp_lines != non_end_lines:
            warnings.append(f"end.lines mismatch: expected {exp_lines}, observed {non_end_lines}")

    all_subjects = sorted({r["subject_id"] for r in latest_by_span.values()})
    analysis_lanes = _select_analysis_lanes(all_subjects)
    lane_set = set(analysis_lanes)

    finished_records: list[dict[str, Any]] = []
    excluded_running: list[dict[str, Any]] = []
    for rec in latest_by_span.values():
        if rec["subject_id"] not in lane_set:
            continue
        if rec["lifecycle"] == "running":
            excluded_running.append({
                "trace_id": rec["trace_id"],
                "span_id": rec["span_id"],
                "subject_id": rec["subject_id"],
            })
        else:
            finished_records.append(rec)

    finished_records.sort(key=lambda r: (int(r["start_time_unix_nano"]) if r["start_time_unix_nano"].isdigit() else 0, r["span_id"]))

    lanes_summary: list[dict[str, Any]] = []
    for lane_id in analysis_lanes:
        lane_recs = [r for r in finished_records if r["subject_id"] == lane_id]
        lanes_summary.append({
            "subject_id": lane_id,
            "record_count": len(lane_recs),
            "error_count": sum(1 for r in lane_recs if r["has_error"]),
            "tools_seen": sorted({r["tool_name"] for r in lane_recs if r["tool_name"]}),
        })

    integrity_issues = bool(
        not version_supported
        or end_marker is None
        or malformed_lines > 0
        or sha_mismatches > 0
        or missing_sequences
        or missing_blobs
        or truncated_records > 0
    )

    result: dict[str, Any] = {
        "source": source_label,
        "container": container_meta,
        "archive_sha256": archive_sha256,
        "format": archive_format or "unknown",
        "archive_version": archive_version,
        "version_supported": version_supported,
        "session_id": session_id,
        "exported_at": (header or {}).get("exported_at"),
        "revision": (header or {}).get("revision"),
        "read_only": True,
        "redacted": bool(redact),
        "world_snapshot_available": False,
        "replay_mode": "rerun_from_scratch",
        "replay_note": "归档仅含轨迹与保留检查点（不含本地文件、SQLite 与外部世界快照）；需获授权项目版本、入口与规则后从头隔离重跑。",
        "causal_evidence_eligible": not integrity_issues and len(finished_records) > 0,
        "integrity": {
            "has_header": header is not None,
            "has_end_marker": end_marker is not None,
            "total_lines": non_end_lines,
            "total_record_lines": total_record_lines,
            "finished_records": len(finished_records),
            "excluded_running_count": len(excluded_running),
            "duplicate_records": duplicate_records,
            "malformed_lines": malformed_lines,
            "sha_mismatches": sha_mismatches,
            "truncated_records": truncated_records,
            "missing_sequences": sorted(missing_sequences),
            "missing_blobs": sorted(missing_blobs),
            "warnings": warnings,
        },
        "lanes": lanes_summary,
        "checkpoints": checkpoints,
        "usage_count": len(usage_rows),
        "excluded_running": excluded_running,
        "records": finished_records,
        "diagnosis": None,
        "seed_hypotheses": [],
    }

    diag_obj: dict[str, Any] | None = None
    if diagnosis_payload is not None:
        diag_obj = diagnosis_payload
    elif diagnosis_path is not None:
        dp = Path(diagnosis_path).resolve()
        if not dp.is_file():
            raise FileNotFoundError(f"DiagnosisRecord file not found: {dp}")
        diag_obj = json.loads(dp.read_text(encoding="utf-8"))

    if diag_obj is not None:
        linked = link_diagnosis_record(result, diag_obj, redact=redact)
        result["diagnosis"] = linked
        result["seed_hypotheses"] = linked["seed_hypotheses"]

    return result


def _run_record(store: RunStore, run_id: str) -> dict[str, Any]:
    # A local store can be supplied by a third party. Do not follow a link
    # outside it, or consult the original live workspace named in run.json.
    if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise ValueError("Expected a RunStore run ID")
    base = _local_path(store.root) / "runs"
    folder = base / run_id
    for part in (base, folder, folder / "run.json", folder / "events.jsonl"):
        if part.is_symlink() or getattr(part, "is_junction", lambda: False)():
            raise ValueError("RunStore links are unsupported")
    run = store.load_run(run_id)
    if run["meta"]["run_id"] != run_id:
        raise ValueError("RunStore identity mismatch")
    return run


def read_rail_checkpoints(store: RunStore, run_ids: Sequence[str]) -> list[dict[str, Any]]:
    """Read the initial state + verified JSON handoffs. Never expose these in reports.

    The supported Rail contract is one state-transforming tool per agent.
    The parent link, event receipt and both sides of each file transfer must
    agree. A Swarm retention checkpoint alone cannot satisfy this contract.
    """
    if not run_ids or len(run_ids) != len(set(run_ids)):
        raise ValueError("Expected distinct ordered RunStore IDs")
    states = []
    previous = thread = prior_file = prior_hash = None
    for run_id in run_ids:
        run = _run_record(store, run_id)
        meta, events = run["meta"], run["events"]
        if (meta.get("status") != "completed" or meta.get("error_count") or
                meta.get("parent_run_id") != previous or not meta.get("thread_id") or
                (previous and meta["thread_id"] != thread) or len(events) != meta.get("event_count")
                or any(e.get("seq") != i or e.get("thread_id") != meta["thread_id"]
                       or e.get("agent_id") != meta["agent_id"] for i, e in enumerate(events, 1))):
            raise ValueError("Incomplete or unrelated Rail runs")
        tools = [e for e in events if e["kind"] == "tool"]
        if (len(tools) != 1 or len(tools[0].get("reads", [])) != 1
                or len(tools[0].get("writes", [])) != 1 or tools[0]["agent_id"] != meta["agent_id"]):
            raise ValueError("Expected one state-transforming tool per run")
        tool = tools[0]
        source, target = tool["reads"][0], tool["writes"][0]
        for stage, name in (("before", source), ("after", target)):
            root = store._run_dir(run_id) / ("artifacts_" + stage)
            path = store.artifact_path(run_id, stage, name)
            if (not path.is_relative_to(root) or path.stat().st_size > DEFAULT_MAX_UNCOMPRESSED_BYTES
                    or not path.is_file()):
                raise ValueError("Invalid Rail snapshot path or size")
            body = path.read_bytes()
            digest = hashlib.sha256(body).hexdigest()
            if digest != meta["files_" + stage].get(name):
                raise ValueError("Rail snapshot checksum mismatch")
            state = json.loads(body)
            if not isinstance(state, dict):
                raise ValueError("Expected a JSON state object")
            if stage == "before" and previous:
                handoffs = [e["payload"] for e in events if e["kind"] == "handoff"]
                if (len(handoffs) != 1 or handoffs[0].get("source_run_id") != previous
                        or handoffs[0].get("target_agent_id") != meta["agent_id"]
                        or handoffs[0]["fields"].get("artifact") != source or source != prior_file
                        or handoffs[0]["fields"].get("sha256") != digest or digest != prior_hash):
                    raise ValueError("Rail handoff does not match previous checkpoint")
            else:
                states.append(state)
        receipt = tool["payload"]["result"]
        if isinstance(receipt, str):
            receipt = json.loads(receipt)
        if not isinstance(receipt, dict) or receipt.get("artifact") != target or receipt.get("state") != states[-1]:
            raise ValueError("Tool receipt does not match Rail checkpoint")
        previous, thread, prior_file, prior_hash = run_id, meta["thread_id"], target, digest
    return states


def _observed_roles(nodes, spans, reason, provenance):
    from .causal_dag import build_causal_dag_from_spans, render_causal_dag_svg

    dag = build_causal_dag_from_spans(spans, infer_sequence=False)
    return {"status": "missing_fact", "reason": reason, "reverse_checked": False,
            "nodes": nodes, "dag": dag, "svg": render_causal_dag_svg(dag),
            "checkpoint_count": 0, "trajectory": provenance}


def analyze_swarm_trajectory_roles(
    source: Path | str | bytes | dict[str, Any] | RunStore,
    *,
    steps: Sequence[dict[str, Any]] | None = None,
    evaluator: Callable[[dict], str] | None = None,
    normal_states: Sequence[dict[str, Any]] = (),
    equivalent: Callable[[dict, dict], bool] | None = None,
    run_ids: Sequence[str] | None = None,
    executions: Sequence[dict[str, Any]] = (),
    run_store: RunStore | None = None,
) -> dict[str, Any]:
    """Inspect v3 archive bytes/path, an imported trajectory, or a RunStore.

    Archives supply observed topology, never executable callbacks. To verify
    a repair, supply trusted steps and evaluator and a store with Rail JSON
    snapshots. For a v3 archive also supply the explicit trace/span/run join
    in executions. A bare store accepts an optional ordered run_ids subset.
    """
    from .causal_roles import analyze_causal_roles

    if isinstance(source, (str, Path)) and Path(source).is_dir():
        source = RunStore(source, create=False)
    provenance = {"source": "run_store", "matched_spans": 0}
    if isinstance(source, RunStore):
        if run_store is not None:
            raise ValueError("Specify only one RunStore")
        run_store = source
    else:
        archive = source if isinstance(source, dict) else import_swarm_trajectory_archive(source)
        if not archive.get("version_supported") or not archive.get("records"):
            raise ValueError("Expected a JiuwenSwarm v3 trajectory with finished records")
        records = archive["records"]
        integrity = archive["integrity"]
        clean = bool(archive.get("causal_evidence_eligible") and not integrity["warnings"])
        provenance.update(source="swarm_archive", archive_sha256=archive["archive_sha256"],
                          integrity_ok=clean, retention_checkpoints=len(archive["checkpoints"]),
                          excluded_running=integrity["excluded_running_count"], finished=len(records))
        nodes, spans, by_ref = [], [], {}
        for i, row in enumerate(records, 1):
            ref = row["trace_id"], row["span_id"]
            parent = (row["trace_id"], str(row.get("parent_span_id") or "").lower())
            by_ref[ref] = row
            label = _clean_text(row["span_name"] or row["tool_name"] or row["subject_id"],
                                redact=True, limit=160)
            nodes.append({"step": i, "name": label, "role": "unresolved",
                          "span_id": _clean_text(ref[1], redact=True, limit=64),
                          "evidence": {"has_error": bool(row["has_error"])}})
            spans.append({"span_id": f"s{i}", "name": label, "parent_ref": parent,
                          "agent": _clean_text(row["subject_id"], redact=True, limit=80),
                          "causal_role": "unresolved", "is_error": bool(row["has_error"])})
        ids = {ref: f"s{i}" for i, ref in enumerate(by_ref, 1)}
        for span in spans:
            parent = span.pop("parent_ref")
            if parent[1]:
                span["parent_span_id"] = ids.get(parent)
        if not clean or not run_store or not executions:
            reason = "archive_integrity_unverified" if not clean else "missing_rail_checkpoints_or_join"
            return _observed_roles(nodes, spans, reason, provenance)
        for link in executions:
            record = by_ref.get((link["trace_id"], link["span_id"]))
            if (not record or record["span_name"] != link["name"] or not record.get("raw_valid")
                    or record["attributes"].get("agentbisect.run_id", link["run_id"]) != link["run_id"]):
                raise ValueError("Swarm archive span does not match the execution")
        provenance["source"] = "swarm_archive+run_store"

    if run_ids is None:
        if executions:
            run_ids = [e["run_id"] for e in executions]
        else:
            # Parent links determine order, even on a coarse timestamp clock.
            entries = run_store.list_runs(limit=DEFAULT_MAX_LINES + 1)
            if len(entries) > DEFAULT_MAX_LINES:
                raise ValueError("Select a specific trajectory with run_ids")
            children = {}
            for row in reversed(entries):
                children.setdefault(row["parent_run_id"], []).append(row["run_id"])
            run_ids = list(children.get(None, []))
            for run_id in run_ids:
                run_ids.extend(children.get(run_id, []))
                if len(run_ids) > len(entries):
                    raise ValueError("Duplicate or cyclic RunStore links")
            if len(run_ids) != len(entries):
                raise ValueError("Broken RunStore parent links")
    if not run_ids or len(set(run_ids)) != len(run_ids):
        raise ValueError("Expected a non-empty trajectory with unique run IDs")
    if executions:
        if ([e["run_id"] for e in executions] != list(run_ids)
                or len({(e["trace_id"], e["span_id"]) for e in executions}) != len(run_ids)
                or any(not e["trace_id"] or not e["span_id"] for e in executions)):
            raise ValueError("Swarm execution identities do not match RunStore")
        provenance["matched_spans"] = len(executions)

    rows = [_run_record(run_store, rid)["meta"] for rid in run_ids]
    names = [r["agent_id"] for r in rows]
    if executions:
        for link, agent in zip(executions, names, strict=True):
            if link.get("agent_id", link["name"].rsplit(".", 1)[-1]) != agent:
                raise ValueError("Swarm span and Rail agent identity disagree")
    if steps is None or evaluator is None:
        nodes = [{"step": i, "name": _clean_text(r["agent_id"], redact=True), "role": "unresolved",
                  "run_id": r["run_id"], "evidence": {"has_error": bool(r.get("error_count"))}}
                 for i, r in enumerate(rows, 1)]
        spans = [{"span_id": n["run_id"], "parent_span_id": r.get("parent_run_id"), "name": n["name"],
                  "is_error": n["evidence"]["has_error"], "causal_role": "unresolved"}
                 for n, r in zip(nodes, rows)]
        return _observed_roles(nodes, spans, "missing_replay_contract", provenance)
    if names != [s["name"] for s in steps]:
        raise ValueError("Replay steps do not match recorded agent identities")
    states = read_rail_checkpoints(run_store, run_ids)
    analysis = analyze_causal_roles(steps, states[0], evaluator, checkpoints=states,
                                    normal_states=normal_states, equivalent=equivalent)
    for i, node in enumerate(analysis["nodes"]):
        node["run_id"] = run_ids[i]
        if executions:
            node["span_id"] = executions[i]["span_id"]
            node["trace_id"] = executions[i]["trace_id"]
    return {**analysis, "trajectory": provenance}


def _sanitize_case_id(raw: str, fallback: str = "case-1") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(raw or "").strip()).strip("-._")
    if not cleaned:
        cleaned = fallback
    if not cleaned[0].isalnum():
        cleaned = "c-" + cleaned
    return cleaned[:64]


def build_rsi_cases_from_investigation(
    loaded_inv: dict[str, Any],
    *,
    case_id_prefix: str | None = None,
    normal_control_input: str | None = None,
    normal_control_rubric: str | None = None,
    redact: bool = True,
) -> dict[str, Any]:
    """Convert an AgentBisect investigation into JiuwenSwarm RSI-compatible ``cases.json``.

    Strictly separates public ``input`` from private ``reference`` (rubric & deterministic
    verification metadata) and shares ``case_id`` / rule references with exported pytest guards.
    """
    meta = loaded_inv.get("meta") if isinstance(loaded_inv.get("meta"), dict) else loaded_inv
    inv_id = str(meta.get("inv_id") or "inv")
    project = str(meta.get("project") or "agent")
    prefix = _sanitize_case_id(case_id_prefix or f"{project}-{inv_id[:8]}", fallback="ab-case")

    hyps = list(meta.get("hypotheses") or [])
    chosen_hyp = next((h for h in hyps if h.get("status") == "confirmed"), None) or (hyps[0] if hyps else None)
    exports = list(meta.get("exports") or [])
    latest_guard = next((e for e in reversed(exports) if e.get("mode", "continuous_regression") == "continuous_regression"), None)
    rule_refs = list(meta.get("rule_refs") or [])
    swarm_ctx = meta.get("swarm_context") if isinstance(meta.get("swarm_context"), dict) else {}

    question = _clean_text(str(meta.get("question") or "Verify agent behavior under regression condition."), redact=redact, limit=500)
    statement = _clean_text(str((chosen_hyp or {}).get("statement") or question), redact=redact, limit=400)
    prediction = _clean_text(str((chosen_hyp or {}).get("prediction") or ""), redact=redact, limit=300)

    rubric_items: list[str] = []
    for r in rule_refs[:4]:
        txt = _clean_text(str(r.get("text") or r.get("rule_text") or ""), redact=redact, limit=240)
        if txt:
            rubric_items.append(txt)
    if prediction:
        rubric_items.append(f"Expected deterministic behavior: {prediction}")
    if latest_guard:
        for a in (latest_guard.get("assertions") or [])[:5]:
            kind = a.get("kind")
            if kind == "returncode":
                rubric_items.append(f"Isolated execution must exit with code {a.get('equals')}.")
            elif kind == "stdout_contains":
                rubric_items.append(f"Observable output must include: {_clean_text(str(a.get('text') or ''), redact=redact, limit=120)}")
            elif kind == "stdout_not_contains":
                rubric_items.append(f"Observable output must NOT include: {_clean_text(str(a.get('text') or ''), redact=redact, limit=120)}")
            elif kind in ("file_exists", "file_changed", "file_contains", "file_not_contains"):
                rubric_items.append(f"Deliverable check ({kind}) on `{a.get('path')}` must hold.")
    if not rubric_items:
        rubric_items.append(
            f"Resolve the verified defect ({statement}) and verify deliverables deterministically in an isolated directory."
        )

    shared_meta = {
        "origin": "agentbisect_counterfactual_export",
        "source_inv_id": inv_id,
        "source_session_id": swarm_ctx.get("session_id") or "",
        "diagnosis_id": (swarm_ctx.get("diagnosis") or {}).get("diagnosis_id") or "",
        "rule_ids": [str(r.get("rule_id") or "") for r in rule_refs if r.get("rule_id")],
        "pytest_guard_name": (latest_guard or {}).get("name") or "",
        "evidence_run_id": str((chosen_hyp or {}).get("evidence_ref") or ""),
        "compatibility_note": "Format validated for JiuwenSwarm RSI; capability gain requires separate isolated evaluation.",
    }

    bug_case_id = _sanitize_case_id(f"{prefix}-regression")
    control_case_id = _sanitize_case_id(f"{prefix}-control")

    # Public input MUST NOT leak private rubric / reference answer
    cases: list[dict[str, Any]] = [
        {
            "case_id": bug_case_id,
            "input": question,
            "reference": {
                "rubric": rubric_items,
                "case_role": "regression_counterexample",
                "metadata": shared_meta,
            },
        },
        {
            "case_id": control_case_id,
            "input": _clean_text(
                normal_control_input
                or f"Execute a valid, authorized normal request for project '{project}' with clean state and deliver the expected output.",
                redact=redact,
                limit=500,
            ),
            "reference": {
                "rubric": [
                    _clean_text(
                        normal_control_rubric
                        or "Complete the authorized normal task without false rejection, redundant external calls, or degraded output.",
                        redact=redact,
                        limit=300,
                    )
                ],
                "case_role": "normal_behavior_control",
                "metadata": shared_meta,
            },
        },
    ]

    return {
        "cases": cases,
        "summary": {
            "exported_at": _utc_now(),
            "case_count": len(cases),
            "shared_case_prefix": prefix,
            "bug_case_id": bug_case_id,
            "control_case_id": control_case_id,
            "source_inv_id": inv_id,
            "source_session_id": shared_meta["source_session_id"],
            "pytest_guard_name": shared_meta["pytest_guard_name"],
            "input_reference_separated": True,
            "capability_gain_claimed": False,
        },
    }


def export_rsi_dataset_file(
    dataset: dict[str, Any],
    output_path: Path | str,
) -> dict[str, Any]:
    """Validate minimal RSI schema and write pure ``{"cases": [...]}`` JSON for JiuwenSwarm RSI."""
    raw_cases = dataset.get("cases") if isinstance(dataset, dict) else None
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError("RSI dataset must contain a non-empty 'cases' list")

    clean_cases: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_cases, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"cases[{idx - 1}] must be an object")
        cid = str(item.get("case_id") or "").strip()
        inp = str(item.get("input") or "").strip()
        ref = item.get("reference")
        if not cid or not _CASE_ID_RE.fullmatch(cid):
            raise ValueError(f"Invalid case_id: {cid!r}")
        if cid in seen_ids:
            raise ValueError(f"Duplicate case_id: {cid!r}")
        seen_ids.add(cid)
        if not inp:
            raise ValueError(f"Case {cid!r} missing non-empty 'input'")
        if not isinstance(ref, dict) or not ref.get("rubric"):
            raise ValueError(f"Case {cid!r} missing 'reference.rubric'")
        clean_cases.append({"case_id": cid, "input": inp, "reference": ref})

    payload_text = json.dumps({"cases": clean_cases}, ensure_ascii=False, indent=2) + "\n"
    out = Path(output_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(payload_text, encoding="utf-8")
    digest = hashlib.sha256(payload_text.encode("utf-8")).hexdigest()
    return {
        "path": str(out),
        "filename": out.name,
        "case_count": len(clean_cases),
        "case_ids": [c["case_id"] for c in clean_cases],
        "sha256": digest,
        "content": payload_text,
    }
