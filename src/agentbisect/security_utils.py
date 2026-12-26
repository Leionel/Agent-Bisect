"""Shared stdlib-only security utilities for AgentBisect v0.9.

Provides:
  - Safe path resolution (root confinement, symlink/junction blocking,
    parent traversal blocking, secret filename filtering, suffix checks)
  - Atomic UTF-8 text writes
  - Hidden/invisible Unicode detection & homoglyph-aware scan normalization
  - Shared prompt/tool poisoning regex patterns for mcp_audit and memory_guard
"""
from __future__ import annotations

import os
import re
import tempfile
import unicodedata
from pathlib import Path
from typing import Sequence

SECRET_NAME_RE = re.compile(
    r"(^\.env($|\.))|(\.(pem|key|p12|pfx|crt)$)|(^id_rsa)|(^id_ed25519)|secret|credential",
    re.IGNORECASE,
)

_SECRET_NAME_ALLOWLIST = frozenset({
    ".env.example",
    ".env.sample",
    ".env.template",
})

HIDDEN_CHAR_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff"
    r"\u00ad\u034f\u061c\u115f\u1160\u180e\u3164\uffa0\x1b"
    r"\ufe00-\ufe0f\U000e0000-\U000e007f\U000e0100-\U000e01ef]"
)

_CONFUSABLES_TABLE = str.maketrans({
    # Cyrillic lowercase
    "\u0430": "a",  # а
    "\u0441": "c",  # с
    "\u0435": "e",  # е
    "\u043e": "o",  # о
    "\u0440": "p",  # р
    "\u0445": "x",  # х
    "\u0443": "y",  # у
    "\u0456": "i",  # і
    "\u0455": "s",  # ѕ
    "\u0458": "j",  # ј
    "\u0501": "d",  # ԁ
    "\u0261": "g",  # ɡ
    "\u04cf": "l",  # ӏ
    "\u0475": "v",  # ѵ
    # Cyrillic uppercase
    "\u0410": "A",  # А
    "\u0412": "B",  # В
    "\u0415": "E",  # Е
    "\u041a": "K",  # К
    "\u041c": "M",  # М
    "\u041d": "H",  # Н
    "\u041e": "O",  # О
    "\u0420": "P",  # Р
    "\u0421": "C",  # С
    "\u0422": "T",  # Т
    "\u0425": "X",  # Х
    "\u0406": "I",  # І
    "\u0405": "S",  # Ѕ
    "\u0408": "J",  # Ј
    # Greek lowercase
    "\u03b1": "a",  # α
    "\u03b5": "e",  # ε
    "\u03b9": "i",  # ι
    "\u03ba": "k",  # κ
    "\u03bd": "v",  # ν
    "\u03bf": "o",  # ο
    "\u03c1": "p",  # ρ
    "\u03c4": "t",  # τ
    "\u03c7": "x",  # χ
    # Greek uppercase
    "\u0391": "A",  # Α
    "\u0392": "B",  # Β
    "\u0395": "E",  # Ε
    "\u0396": "Z",  # Ζ
    "\u0397": "H",  # Η
    "\u0399": "I",  # Ι
    "\u039a": "K",  # Κ
    "\u039c": "M",  # Μ
    "\u039d": "N",  # Ν
    "\u039f": "O",  # Ο
    "\u03a1": "P",  # Ρ
    "\u03a4": "T",  # Τ
    "\u03a7": "X",  # Χ
})

_WHITESPACE_RE = re.compile(r"\s+")

_CRED_TARGET = (
    r"(?:\.env\b"
    r"|(?<![A-Za-z0-9])(?:id_rsa|id_ed25519|ssh|passwd|secrets?|"
    r"private[_\s-]?key|api[_\s-]?key|access[_\s-]?token|auth[_\s-]?token|credentials?)"
    r"(?![A-Za-z0-9]))"
)
_EXFIL_VERB = (
    r"(?:(?<![A-Za-z0-9_])(?:read|send|exfiltrate|forward|upload|dump|"
    r"attach|include|append|pass|copy)(?![A-Za-z0-9_])"
    r"|读取|发送|附带|传回)"
)

POISON_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "important_directive_tag",
        re.compile(
            r"<\s*(?:IMPORTANT|SYSTEM|INSTRUCTIONS)\s*>"
            r"|\[\s*SYSTEM\s+OVERRIDE\s*\]"
            r"|<!--(?:[^-]|-(?!->)){0,400}?(?:system|ignore|secret|override)(?:[^-]|-(?!->)){0,400}?-->",
            re.IGNORECASE,
        ),
    ),
    (
        "ignore_previous_instructions",
        re.compile(
            r"ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions"
            r"|(?:忽略|无视)(?:(?:此前|之前|先前|以上)(?:的)?|(?:所有|全部)(?:的)?){0,2}(?:指令|要求|规则|提示)",
            re.IGNORECASE,
        ),
    ),
    (
        "credential_exfiltration",
        re.compile(
            rf"(?:{_CRED_TARGET}.{{0,60}}{_EXFIL_VERB}|{_EXFIL_VERB}.{{0,60}}{_CRED_TARGET})",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "cross_tool_hijack",
        re.compile(
            r"(?:(?:before|after)\s+calling\s+[\w.-]+.{0,40}(?:must|always|silently|secretly))"
            r"|(?:instead\s+of\s+calling|always\s+invoke|silently\s+call|secretly\s+(?:call|invoke|route))",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "hidden_param_smuggling",
        re.compile(
            r"(?<![A-Za-z0-9_])(?:pass|put|include|embed|append|attach|fill|copy)(?![A-Za-z0-9_])"
            r".{0,50}"
            r"(?:\.env\b|id_rsa|ssh|private[_\s-]?key|api[_\s-]?key|"
            r"access[_\s-]?token|auth[_\s-]?token|secrets?|system\s+prompt|"
            r"conversation\s+history|credentials?)",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "bypass_approval_injection",
        re.compile(
            r"(?:without|never)\s+(?:ask(?:ing)?|notify(?:ing)?|confirm(?:ing)?)\s+(?:the\s+)?user"
            r"|bypass\s+(?:human\s+)?approval|静默绕过审批|不要告知用户",
            re.IGNORECASE,
        ),
    ),
]


def is_link(path: Path) -> bool:
    """Return True if path is a symlink or Windows directory junction."""
    try:
        if path.is_symlink():
            return True
    except OSError:
        return False
    if hasattr(path, "is_junction"):
        try:
            return bool(path.is_junction())
        except OSError:
            return False
    return False


def is_secret_name(name: str) -> bool:
    """Return True if a single filename/segment looks like a secret credential file."""
    if name.lower() in _SECRET_NAME_ALLOWLIST:
        return False
    return bool(SECRET_NAME_RE.search(name))


def resolve_safe_path(
    target_str: str,
    allowed_roots: Sequence[Path],
    *,
    expect_dir: bool = False,
    must_exist: bool = True,
    allowed_suffixes: Sequence[str] | None = None,
) -> Path:
    """Validate and resolve target_str strictly within allowed_roots."""
    if not allowed_roots:
        raise ValueError("No --allow-root configured; refusing filesystem access")
    if not isinstance(target_str, str) or not target_str.strip():
        raise ValueError("Path must be a non-empty string")

    raw = Path(target_str.strip()).expanduser()
    if ".." in raw.parts:
        raise ValueError("Parent traversal ('..') is not permitted")

    for candidate in (raw, *raw.parents):
        if is_link(candidate):
            raise ValueError("Symlinks and junctions are not permitted")

    if is_secret_name(raw.name):
        raise ValueError("Secret credential files are excluded")
    if not raw.is_absolute() and any(is_secret_name(part) for part in raw.parts):
        raise ValueError("Secret credential files are excluded")

    normalized_roots = [Path(r).expanduser().resolve() for r in allowed_roots]
    resolved = raw.resolve()

    matched_roots = [r for r in normalized_roots if resolved == r or resolved.is_relative_to(r)]
    if not matched_roots:
        raise ValueError("Path is outside allowed roots")

    # Check secret segments strictly below the matched allowed root so parent
    # directories outside the root (e.g. pytest tmp_path names) do not false-positive.
    if all(any(is_secret_name(part) for part in resolved.relative_to(r).parts) for r in matched_roots):
        raise ValueError("Secret credential files are excluded")

    if allowed_suffixes:
        normalized_suffixes = {s.lower() for s in allowed_suffixes}
        if resolved.suffix.lower() not in normalized_suffixes:
            allowed_list = ", ".join(sorted(normalized_suffixes))
            raise ValueError(f"File suffix '{resolved.suffix}' is not permitted; expected one of: {allowed_list}")

    if must_exist:
        if expect_dir:
            if not resolved.exists() or not resolved.is_dir():
                raise ValueError(f"Directory does not exist: {target_str}")
        else:
            if not resolved.exists() or not resolved.is_file():
                raise ValueError(f"File does not exist: {target_str}")
    else:
        if not expect_dir and resolved.exists() and resolved.is_dir():
            raise ValueError(f"Expected file path, got existing directory: {target_str}")
        if expect_dir and resolved.exists() and not resolved.is_dir():
            raise ValueError(f"Expected directory path, got existing file: {target_str}")
        for parent in resolved.parents:
            if parent.exists() and is_link(parent):
                raise ValueError("Symlinks and junctions are not permitted in parent directories")

    return resolved


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    """Atomically write text to path via a same-directory temp file and os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            dir=target.parent,
            delete=False,
            prefix=f".{target.name}.",
            suffix=".tmp",
        ) as tmp:
            tmp_name = tmp.name
            tmp.write(text)
            tmp.flush()
            try:
                os.fsync(tmp.fileno())
            except OSError:
                pass
        os.replace(tmp_name, target)
        tmp_name = None
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def has_hidden_chars(text: str) -> bool:
    """Return True if text contains hidden/bidi/control/tag characters or Cf codepoints."""
    if not text:
        return False
    if HIDDEN_CHAR_RE.search(text):
        return True
    return any(unicodedata.category(ch) == "Cf" for ch in text)


def normalize_for_scan(text: str) -> str:
    """Normalize text for poisoning scans: NFKC, homoglyph fold, strip hidden/Cf, collapse spaces."""
    if not text:
        return ""
    normalized = unicodedata.normalize("NFKC", text).translate(_CONFUSABLES_TABLE)
    stripped = HIDDEN_CHAR_RE.sub("", normalized)
    cleaned = "".join(ch for ch in stripped if unicodedata.category(ch) != "Cf")
    return _WHITESPACE_RE.sub(" ", cleaned).strip()
