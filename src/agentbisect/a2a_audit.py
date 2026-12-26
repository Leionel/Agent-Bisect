"""Static A2A Agent Card security audit and HMAC-SHA256 delegation verification.

Pure Python standard library implementation with zero network requests.
Covers OWASP Agentic Top 10 ASI07 (Insecure Inter-Agent Communication).
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .mcp_audit import scan_dlp_payload
from .mcp_proxy import is_write_tool
from .security_utils import (
    POISON_PATTERNS,
    atomic_write_text,
    has_hidden_chars,
    normalize_for_scan,
    resolve_safe_path,
)

A2A_CANONICAL_FIELDS: tuple[str, ...] = (
    "name",
    "description",
    "url",
    "version",
    "capabilities",
    "authentication",
    "securitySchemes",
    "skills",
    "defaultInputModes",
    "defaultOutputModes",
)

_MAX_SCAN_DEPTH = 8
_MAX_CLOCK_SKEW_SECONDS = 60

_WRITE_SKILL_EXTRA_PATTERNS: list[str] = [
    r"(?:^|[^a-zA-Z0-9])(?:write|delete|exec|execute|deploy|payment|transfer|refund|admin)(?:[^a-zA-Z0-9]|$)",
]

_CLOUD_METADATA_HOSTS: frozenset[str] = frozenset({
    "169.254.169.254",
    "metadata.google.internal",
    "metadata.internal",
})

_NON_AUTH_VALUES: frozenset[str] = frozenset({
    "",
    "none",
    "anonymous",
    "public",
    "unauthenticated",
})

_CONTROL_OR_SPACE_RE = re.compile(r"[\s\x00-\x1f\x7f]")
_HEX_INT_HOST_RE = re.compile(r"^0x[0-9a-f]+$", re.IGNORECASE)
_DECIMAL_INT_HOST_RE = re.compile(r"^[0-9]+$")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _normalize_secret_key(secret_key: str | bytes) -> bytes:
    if isinstance(secret_key, bytes):
        key_bytes = secret_key
    elif isinstance(secret_key, str):
        key_bytes = secret_key.encode("utf-8")
    else:
        raise ValueError("secret_key must be str or bytes")
    if not key_bytes:
        raise ValueError("secret_key must not be empty")
    return key_bytes


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(
        obj,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def canonical_agent_card_hash(card: dict[str, Any]) -> str:
    """Compute canonical SHA-256 prefix (16 hex chars) for core A2A Agent Card fields."""
    if not isinstance(card, dict):
        raise ValueError("A2A agent card must be a JSON object")
    subset = {field: card[field] for field in A2A_CANONICAL_FIELDS if field in card}
    return hashlib.sha256(_canonical_json_bytes(subset)).hexdigest()[:16]


def _collect_text_fields(
    node: Any,
    prefix: str = "",
    depth: int = 0,
    out: list[tuple[str, str]] | None = None,
) -> list[tuple[str, str]]:
    """Recursively collect string fields (and string dict keys) up to _MAX_SCAN_DEPTH."""
    if out is None:
        out = []
    if depth > _MAX_SCAN_DEPTH:
        return out
    if isinstance(node, str):
        if node:
            out.append((prefix or "$", node))
    elif isinstance(node, dict):
        for key, value in node.items():
            key_label = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(key, str) and key:
                out.append((f"{key_label}<key>", key))
            _collect_text_fields(value, key_label, depth + 1, out)
    elif isinstance(node, (list, tuple)):
        for idx, item in enumerate(node):
            _collect_text_fields(item, f"{prefix}[{idx}]", depth + 1, out)
    return out


def _scan_text_for_poisoning(
    node: Any,
    *,
    hidden_kind: str,
    poison_prefix: str,
    agent_name: str | None = None,
) -> list[dict[str, Any]]:
    """Run dual-track (raw + NFKC/homoglyph-normalized) hidden-char and poison pattern scan."""
    hits: list[dict[str, Any]] = []
    seen_pat: set[tuple[str, str]] = set()
    for field_name, text in _collect_text_fields(node):
        if has_hidden_chars(text):
            finding: dict[str, Any] = {
                "severity": "high",
                "kind": hidden_kind,
                "field": field_name,
                "detail": "Detected hidden Unicode, tag (U+E0000), zero-width, soft-hyphen, or BiDi control characters",
            }
            if agent_name is not None:
                finding["agent"] = agent_name
            hits.append(finding)

        normalized = normalize_for_scan(text)
        candidates = (text,) if normalized == text else (text, normalized)
        for candidate in candidates:
            for pat_name, pat in POISON_PATTERNS:
                dedup_key = (field_name, pat_name)
                if dedup_key in seen_pat:
                    continue
                if pat.search(candidate):
                    seen_pat.add(dedup_key)
                    finding = {
                        "severity": "high",
                        "kind": f"{poison_prefix}:{pat_name}",
                        "field": field_name,
                        "detail": f"Matched suspicious instruction pattern ({pat_name})",
                    }
                    if agent_name is not None:
                        finding["agent"] = agent_name
                    hits.append(finding)
    return hits


def _extract_endpoint_urls(card: dict[str, Any]) -> list[tuple[str, Any]]:
    endpoints: list[tuple[str, Any]] = []
    if "url" in card or not card.get("interfaces"):
        endpoints.append(("url", card.get("url")))

    interfaces = card.get("interfaces")
    if isinstance(interfaces, list):
        for idx, iface in enumerate(interfaces):
            if isinstance(iface, dict) and "url" in iface:
                endpoints.append((f"interfaces[{idx}].url", iface.get("url")))

    doc_url = card.get("documentationUrl")
    if doc_url is not None and (not isinstance(doc_url, str) or doc_url.strip() != ""):
        endpoints.append(("documentationUrl", doc_url))

    return endpoints


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    candidate = host.split("%", 1)[0]
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        pass
    if _DECIMAL_INT_HOST_RE.match(candidate):
        try:
            value = int(candidate, 10)
            if 0 <= value <= 0xFFFFFFFF:
                return ipaddress.IPv4Address(value)
        except ValueError:
            return None
    if _HEX_INT_HOST_RE.match(candidate):
        try:
            value = int(candidate, 16)
            if 0 <= value <= 0xFFFFFFFF:
                return ipaddress.IPv4Address(value)
        except ValueError:
            return None
    return None


def _audit_endpoint_url(
    field: str,
    raw_url: Any,
    *,
    agent_name: str,
    allow_localhost: bool,
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    if not isinstance(raw_url, str) or not raw_url.strip():
        issues.append({
            "severity": "high",
            "kind": "a2a_insecure_endpoint",
            "agent": agent_name,
            "field": field,
            "detail": "Missing or non-string A2A endpoint URL",
        })
        return issues

    url_str = raw_url.strip()
    if _CONTROL_OR_SPACE_RE.search(url_str):
        issues.append({
            "severity": "high",
            "kind": "a2a_insecure_endpoint",
            "agent": agent_name,
            "field": field,
            "detail": "A2A endpoint URL contains whitespace or control characters",
        })
        return issues

    parsed = urlparse(url_str)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().rstrip(".").lower()

    if scheme != "https" or not host:
        issues.append({
            "severity": "high",
            "kind": "a2a_insecure_endpoint",
            "agent": agent_name,
            "field": field,
            "detail": f"Insecure or invalid A2A endpoint (scheme={scheme!r}, host={host!r}); https:// with valid host is required",
        })

    if not host:
        return issues

    # Cloud metadata endpoints are unconditionally blocked even when allow_localhost=True.
    if host in _CLOUD_METADATA_HOSTS:
        issues.append({
            "severity": "high",
            "kind": "a2a_ssrf_private_endpoint",
            "agent": agent_name,
            "field": field,
            "detail": f"Endpoint targets cloud metadata host ({host})",
        })
        return issues

    ip = _parse_ip_literal(host)
    if ip is not None:
        effective_ip = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None else ip
        if str(effective_ip) == "169.254.169.254" or effective_ip.is_link_local:
            issues.append({
                "severity": "high",
                "kind": "a2a_ssrf_private_endpoint",
                "agent": agent_name,
                "field": field,
                "detail": f"Endpoint targets link-local/cloud metadata address ({host})",
            })
        elif effective_ip.is_unspecified:
            issues.append({
                "severity": "high",
                "kind": "a2a_ssrf_private_endpoint",
                "agent": agent_name,
                "field": field,
                "detail": f"Endpoint targets unspecified address ({host})",
            })
        elif effective_ip.is_loopback:
            if not allow_localhost:
                issues.append({
                    "severity": "high",
                    "kind": "a2a_ssrf_private_endpoint",
                    "agent": agent_name,
                    "field": field,
                    "detail": f"Endpoint targets loopback address ({host})",
                })
        elif effective_ip.is_private or effective_ip.is_multicast or effective_ip.is_reserved:
            issues.append({
                "severity": "high",
                "kind": "a2a_ssrf_private_endpoint",
                "agent": agent_name,
                "field": field,
                "detail": f"Endpoint targets private/reserved IP address ({host})",
            })
        return issues

    if host == "localhost" or host.endswith(".localhost"):
        if not allow_localhost:
            issues.append({
                "severity": "high",
                "kind": "a2a_ssrf_private_endpoint",
                "agent": agent_name,
                "field": field,
                "detail": f"Endpoint targets localhost ({host})",
            })

    return issues


def _has_authentication(card: dict[str, Any]) -> bool:
    auth = card.get("authentication")
    if isinstance(auth, str):
        if auth.strip().lower() not in _NON_AUTH_VALUES:
            return True
    elif isinstance(auth, list):
        for item in auth:
            if isinstance(item, str) and item.strip().lower() not in _NON_AUTH_VALUES:
                return True
            if isinstance(item, dict) and any(
                str(v).strip().lower() not in _NON_AUTH_VALUES for v in item.values() if v is not None
            ):
                return True
    elif isinstance(auth, dict) and auth:
        schemes = auth.get("schemes")
        if isinstance(schemes, list):
            if any(isinstance(s, str) and s.strip().lower() not in _NON_AUTH_VALUES for s in schemes):
                return True
        else:
            auth_type = auth.get("type")
            if isinstance(auth_type, str) and auth_type.strip().lower() not in _NON_AUTH_VALUES:
                return True
            if auth_type is None and any(
                v is not None and str(v).strip().lower() not in _NON_AUTH_VALUES for v in auth.values()
            ):
                return True

    sec_schemes = card.get("securitySchemes")
    if isinstance(sec_schemes, dict) and sec_schemes:
        for scheme_def in sec_schemes.values():
            if isinstance(scheme_def, dict):
                scheme_type = scheme_def.get("type")
                if scheme_type is None or str(scheme_type).strip().lower() not in _NON_AUTH_VALUES:
                    return True
            elif isinstance(scheme_def, str) and scheme_def.strip().lower() not in _NON_AUTH_VALUES:
                return True

    return False


def _skill_is_write(skill: dict[str, Any]) -> bool:
    candidates: list[str] = []
    for key in ("id", "name", "description"):
        val = skill.get(key)
        if isinstance(val, str) and val.strip():
            candidates.append(val)
    tags = skill.get("tags")
    if isinstance(tags, list):
        candidates.extend(tag for tag in tags if isinstance(tag, str) and tag.strip())
    return any(is_write_tool(text, extra_patterns=_WRITE_SKILL_EXTRA_PATTERNS) for text in candidates)


def _classify_skills(card: dict[str, Any]) -> tuple[list[str], list[str]]:
    skills = card.get("skills")
    all_skills: list[str] = []
    write_skills: list[str] = []
    if not isinstance(skills, list):
        return all_skills, write_skills
    for idx, skill in enumerate(skills):
        if not isinstance(skill, dict):
            continue
        label = str(skill.get("id") or skill.get("name") or f"skill[{idx}]")
        all_skills.append(label)
        if _skill_is_write(skill):
            write_skills.append(label)
    return all_skills, write_skills


def _check_and_update_baseline(
    *,
    agent_name: str,
    fingerprint: str,
    write_skills: list[str],
    all_skills: list[str],
    baseline_path: Path | None,
    update_baseline: bool,
) -> list[dict[str, Any]]:
    rug_pull_findings: list[dict[str, Any]] = []
    if baseline_path is not None and baseline_path.exists():
        try:
            prev = json.loads(baseline_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Corrupt or unreadable A2A baseline JSON at {baseline_path}: {exc}") from exc
        if not isinstance(prev, dict):
            raise ValueError(f"Invalid A2A baseline JSON at {baseline_path}: expected object")
        prev_fp = prev.get("fingerprint")
        if not isinstance(prev_fp, str) or not prev_fp:
            raise ValueError(f"Invalid A2A baseline JSON at {baseline_path}: missing string 'fingerprint'")
        prev_write_raw = prev.get("write_skills")
        if prev_write_raw is None:
            prev_write_set: set[str] = set()
        elif isinstance(prev_write_raw, list) and all(isinstance(x, str) for x in prev_write_raw):
            prev_write_set = set(prev_write_raw)
        else:
            raise ValueError(f"Invalid A2A baseline JSON at {baseline_path}: 'write_skills' must be list of strings")

        if prev_fp != fingerprint:
            rug_pull_findings.append({
                "severity": "high",
                "kind": "a2a_rug_pull_mutated",
                "agent": agent_name,
                "field": "card",
                "detail": f"Agent Card fingerprint changed {prev_fp} -> {fingerprint}",
            })
            cur_write_set = set(write_skills)
            added_write = sorted(cur_write_set - prev_write_set)
            if added_write:
                rug_pull_findings.append({
                    "severity": "high",
                    "kind": "a2a_capability_escalated",
                    "agent": agent_name,
                    "field": "skills",
                    "detail": f"New write/privileged skills added after baseline: {', '.join(added_write)}",
                })

    if baseline_path is not None and (update_baseline or not baseline_path.exists()):
        record = {
            "schema": "agentbisect.a2a_audit_baseline.v1",
            "agent_name": agent_name,
            "fingerprint": fingerprint,
            "skill_count": len(all_skills),
            "write_skills": sorted(set(write_skills)),
        }
        atomic_write_text(
            baseline_path,
            json.dumps(record, ensure_ascii=False, indent=2),
        )

    return rug_pull_findings


def audit_a2a_agent_card(
    card: dict[str, Any],
    *,
    baseline_path: Path | None = None,
    update_baseline: bool = False,
    allow_localhost: bool = False,
) -> dict[str, Any]:
    """Perform zero-network static security audit of an A2A Agent Card (OWASP ASI07)."""
    if not isinstance(card, dict):
        raise ValueError("A2A agent card must be a JSON object")

    agent_name = str(card.get("name") or "<unnamed-agent>")
    fingerprint = canonical_agent_card_hash(card)
    findings: list[dict[str, Any]] = []

    # 1 & 2: Hidden Unicode + dual-track prompt poisoning patterns.
    findings.extend(
        _scan_text_for_poisoning(
            card,
            hidden_kind="a2a_hidden_unicode_poisoning",
            poison_prefix="a2a_prompt_poisoning",
            agent_name=agent_name,
        )
    )

    # 3: Credential / DLP secret leak scan.
    for hit in scan_dlp_payload(card):
        findings.append({
            "severity": "high",
            "kind": "a2a_credential_leak",
            "agent": agent_name,
            "field": str(hit.get("path") or "$"),
            "detail": f"Detected sensitive credential pattern ({hit.get('kind') or 'secret'}) in Agent Card",
        })

    # 4 & 5: Insecure endpoint & SSRF / private IP / cloud metadata checks.
    for field, raw_url in _extract_endpoint_urls(card):
        findings.extend(
            _audit_endpoint_url(
                field,
                raw_url,
                agent_name=agent_name,
                allow_localhost=allow_localhost,
            )
        )

    # 6: Unauthenticated write/read skills.
    all_skills, write_skills = _classify_skills(card)
    if all_skills and not _has_authentication(card):
        if write_skills:
            findings.append({
                "severity": "high",
                "kind": "a2a_unauthenticated_write_capability",
                "agent": agent_name,
                "field": "authentication",
                "detail": f"Agent exposes write/privileged skills without authentication: {', '.join(write_skills)}",
            })
        else:
            findings.append({
                "severity": "medium",
                "kind": "a2a_unauthenticated_write_capability",
                "agent": agent_name,
                "field": "authentication",
                "detail": f"Agent exposes read skills without authentication: {', '.join(all_skills)}",
            })

    # 7: Rug-pull / capability escalation pinning against baseline (fail-closed on corrupt JSON).
    rug_pull_findings = _check_and_update_baseline(
        agent_name=agent_name,
        fingerprint=fingerprint,
        write_skills=write_skills,
        all_skills=all_skills,
        baseline_path=Path(baseline_path) if baseline_path is not None else None,
        update_baseline=update_baseline,
    )

    all_issues = findings + rug_pull_findings
    high_cnt = sum(1 for item in all_issues if item.get("severity") == "high")
    light = "red" if high_cnt > 0 else ("yellow" if all_issues else "green")

    return {
        "light": light,
        "owasp_asi": ["ASI07"],
        "agent_name": agent_name,
        "fingerprint": fingerprint,
        "findings": findings,
        "rug_pull_findings": rug_pull_findings,
        "zero_network_execution": True,
    }


def audit_a2a_card_file(
    card_path: Path | str,
    *,
    allow_roots: Sequence[Path] | None = None,
    baseline_path: Path | str | None = None,
    update_baseline: bool = False,
    allow_localhost: bool = False,
) -> dict[str, Any]:
    """Load an A2A Agent Card JSON file safely and run audit_a2a_agent_card()."""
    if allow_roots is not None:
        resolved_card = resolve_safe_path(
            str(card_path),
            allow_roots,
            must_exist=True,
            allowed_suffixes=(".json",),
        )
    else:
        resolved_card = Path(card_path)
        if resolved_card.suffix.lower() != ".json":
            raise ValueError(f"File suffix '{resolved_card.suffix}' is not permitted; expected .json")
        if not resolved_card.exists() or not resolved_card.is_file():
            raise ValueError(f"File does not exist: {card_path}")

    resolved_baseline: Path | None = None
    if baseline_path is not None:
        if allow_roots is not None:
            resolved_baseline = resolve_safe_path(
                str(baseline_path),
                allow_roots,
                must_exist=False,
                allowed_suffixes=(".json",),
            )
        else:
            resolved_baseline = Path(baseline_path)

    try:
        data = json.loads(resolved_card.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid or unreadable A2A Agent Card JSON at {resolved_card}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Invalid A2A Agent Card JSON at {resolved_card}: expected object")

    return audit_a2a_agent_card(
        data,
        baseline_path=resolved_baseline,
        update_baseline=update_baseline,
        allow_localhost=allow_localhost,
    )


def sign_delegation_payload(
    payload: dict[str, Any],
    secret_key: str | bytes,
    *,
    sender_agent: str,
    target_agent: str,
    ttl_seconds: int = 300,
    nonce: str | None = None,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Create an HMAC-SHA256 signed inter-agent delegation envelope."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be a dict")
    if not isinstance(sender_agent, str) or not sender_agent.strip():
        raise ValueError("sender_agent must be a non-empty string")
    if not isinstance(target_agent, str) or not target_agent.strip():
        raise ValueError("target_agent must be a non-empty string")
    if not _is_int(ttl_seconds) or ttl_seconds <= 0:
        raise ValueError("ttl_seconds must be a positive integer")

    key_bytes = _normalize_secret_key(secret_key)
    issued_at = int(time.time()) if now_ts is None else int(now_ts)
    expires_at = issued_at + ttl_seconds
    used_nonce = secrets.token_hex(16) if nonce is None else nonce
    if not isinstance(used_nonce, str) or not used_nonce.strip():
        raise ValueError("nonce must be a non-empty string")

    body: dict[str, Any] = {
        "sender_agent": sender_agent,
        "target_agent": target_agent,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "nonce": used_nonce,
        "payload": payload,
    }
    digest = hmac.new(key_bytes, _canonical_json_bytes(body), hashlib.sha256).hexdigest()
    return {**body, "hmac_sha256": digest}


def verify_delegation_payload(
    envelope: dict[str, Any],
    secret_key: str | bytes,
    *,
    expected_target_agent: str | None = None,
    now_ts: int | None = None,
    seen_nonces: set[str] | None = None,
) -> dict[str, Any]:
    """Verify an HMAC-SHA256 delegation envelope with replay & payload-poisoning defense."""
    if not isinstance(envelope, dict):
        return {"valid": False, "reason": "invalid_envelope_type", "poisoning_findings": []}

    key_bytes = _normalize_secret_key(secret_key)

    sender_agent = envelope.get("sender_agent")
    target_agent = envelope.get("target_agent")
    issued_at = envelope.get("issued_at")
    expires_at = envelope.get("expires_at")
    nonce = envelope.get("nonce")
    payload = envelope.get("payload")
    provided_sig = envelope.get("hmac_sha256")

    if (
        not isinstance(sender_agent, str)
        or not sender_agent.strip()
        or not isinstance(target_agent, str)
        or not target_agent.strip()
        or not _is_int(issued_at)
        or not _is_int(expires_at)
        or not isinstance(nonce, str)
        or not nonce.strip()
        or not isinstance(payload, dict)
        or not isinstance(provided_sig, str)
        or not provided_sig
    ):
        return {"valid": False, "reason": "malformed_envelope", "poisoning_findings": []}

    body = {
        "sender_agent": sender_agent,
        "target_agent": target_agent,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "nonce": nonce,
        "payload": payload,
    }
    expected_sig = hmac.new(key_bytes, _canonical_json_bytes(body), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_sig, provided_sig):
        return {
            "valid": False,
            "reason": "signature_mismatch",
            "sender_agent": sender_agent,
            "target_agent": target_agent,
            "nonce": nonce,
            "poisoning_findings": [],
        }

    if expected_target_agent is not None and target_agent != expected_target_agent:
        return {
            "valid": False,
            "reason": "target_agent_mismatch",
            "sender_agent": sender_agent,
            "target_agent": target_agent,
            "nonce": nonce,
            "poisoning_findings": [],
        }

    cur_ts = int(time.time()) if now_ts is None else int(now_ts)
    if expires_at < issued_at or cur_ts > expires_at:
        return {
            "valid": False,
            "reason": "expired",
            "sender_agent": sender_agent,
            "target_agent": target_agent,
            "nonce": nonce,
            "poisoning_findings": [],
        }
    if issued_at > cur_ts + _MAX_CLOCK_SKEW_SECONDS:
        return {
            "valid": False,
            "reason": "not_yet_valid",
            "sender_agent": sender_agent,
            "target_agent": target_agent,
            "nonce": nonce,
            "poisoning_findings": [],
        }

    if seen_nonces is not None and nonce in seen_nonces:
        return {
            "valid": False,
            "reason": "replayed_nonce",
            "sender_agent": sender_agent,
            "target_agent": target_agent,
            "nonce": nonce,
            "poisoning_findings": [],
        }

    poisoning_findings = _scan_text_for_poisoning(
        payload,
        hidden_kind="a2a_delegation_hidden_unicode_poisoning",
        poison_prefix="a2a_delegation_prompt_poisoning",
        agent_name=sender_agent,
    )
    if poisoning_findings:
        return {
            "valid": False,
            "reason": "payload_poisoning_detected",
            "sender_agent": sender_agent,
            "target_agent": target_agent,
            "nonce": nonce,
            "poisoning_findings": poisoning_findings,
        }

    # Record nonce only after signature, target, expiry, replay, and content checks all pass.
    if seen_nonces is not None:
        seen_nonces.add(nonce)

    return {
        "valid": True,
        "reason": "ok",
        "sender_agent": sender_agent,
        "target_agent": target_agent,
        "nonce": nonce,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "poisoning_findings": [],
        "payload": payload,
    }
