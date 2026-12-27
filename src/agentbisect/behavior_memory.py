"""Cross-version Behavior Memory with YAML Frontmatter, superseded edges, and SQLite FTS5.

Pure Python standard library: zero top-level openJiuwen imports, zero Embedding API
required, and zero domain hardcoding. Designed to connect directly to tracking.py
change detection for targeted regression re-runs.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_RULE_ID_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,80}$")
_VALID_STATUSES = frozenset({"active", "superseded"})
_TOKEN_RE = re.compile(r"[A-Za-z0-9_\u4e00-\u9fff]+")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class BehaviorRule:
    """One verified cross-version behavior memory entry."""

    rule_id: str
    summary: str
    status: str = "active"
    superseded_by: str | None = None
    verified_commit: str = ""
    affected_files: list[str] = field(default_factory=list)
    affected_tools: list[str] = field(default_factory=list)
    repro_test: str = ""
    body: str = ""
    updated_at: str = ""
    project: str = ""
    source_id: str = ""
    verified_hashes: dict[str, str] = field(default_factory=dict)

    def validate(self) -> None:
        if not _RULE_ID_RE.fullmatch(self.rule_id):
            raise ValueError(f"Invalid rule_id: {self.rule_id!r}")
        if self.status not in _VALID_STATUSES:
            raise ValueError(f"Invalid status: {self.status!r}")
        if not self.summary or not self.summary.strip():
            raise ValueError("summary must be non-empty")

    def to_markdown(self) -> str:
        ts = self.updated_at or _utc_now()
        meta_lines = [
            "---",
            f"rule_id: {self.rule_id}",
            f"status: {self.status}",
            f"superseded_by: {json.dumps(self.superseded_by, ensure_ascii=False)}",
            f"verified_commit: {json.dumps(self.verified_commit, ensure_ascii=False)}",
            f"affected_files: {json.dumps(list(self.affected_files), ensure_ascii=False)}",
            f"affected_tools: {json.dumps(list(self.affected_tools), ensure_ascii=False)}",
            f"repro_test: {json.dumps(self.repro_test, ensure_ascii=False)}",
            f"updated_at: {json.dumps(ts, ensure_ascii=False)}",
            f"project: {json.dumps(self.project, ensure_ascii=False)}",
            f"source_id: {json.dumps(self.source_id, ensure_ascii=False)}",
            f"verified_hashes: {json.dumps(self.verified_hashes, ensure_ascii=False, sort_keys=True)}",
            "---",
            f"# {self.summary.strip()}",
            "",
            self.body.strip(),
            "",
        ]
        return "\n".join(meta_lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "summary": self.summary,
            "status": self.status,
            "superseded_by": self.superseded_by,
            "verified_commit": self.verified_commit,
            "affected_files": list(self.affected_files),
            "affected_tools": list(self.affected_tools),
            "repro_test": self.repro_test,
            "body": self.body,
            "updated_at": self.updated_at,
            "project": self.project,
            "source_id": self.source_id,
            "verified_hashes": self.verified_hashes.copy(),
        }


def _parse_frontmatter_value(raw: str) -> Any:
    val = raw.strip()
    if not val or val.lower() == "null" or val.lower() == "none":
        return None
    if val[0] in ('"', "[", "{"):
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            return val.strip('"')
    return val


def parse_behavior_markdown(text: str) -> BehaviorRule:
    """Parse a Markdown + YAML Frontmatter behavior memory file using pure stdlib."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("Missing YAML frontmatter opening '---'")
    end_idx = -1
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx < 0:
        raise ValueError("Missing YAML frontmatter closing '---'")

    meta: dict[str, Any] = {}
    for line in lines[1:end_idx]:
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        meta[k.strip()] = _parse_frontmatter_value(v)

    rest = lines[end_idx + 1 :]
    summary = ""
    body_start = 0
    for i, ln in enumerate(rest):
        if ln.strip().startswith("# "):
            summary = ln.strip()[2:].strip()
            body_start = i + 1
            break
    body = "\n".join(rest[body_start:]).strip()
    rule = BehaviorRule(
        rule_id=str(meta.get("rule_id") or ""),
        summary=summary or str(meta.get("rule_id") or "rule"),
        status=str(meta.get("status") or "active"),
        superseded_by=meta.get("superseded_by"),
        verified_commit=str(meta.get("verified_commit") or ""),
        affected_files=[str(x) for x in (meta.get("affected_files") or [])],
        affected_tools=[str(x) for x in (meta.get("affected_tools") or [])],
        repro_test=str(meta.get("repro_test") or ""),
        body=body,
        updated_at=str(meta.get("updated_at") or ""),
        project=str(meta.get("project") or ""),
        source_id=str(meta.get("source_id") or ""),
        verified_hashes=dict(meta.get("verified_hashes") or {}),
    )
    rule.validate()
    return rule


class BehaviorMemoryStore:
    """Persistent Markdown + SQLite FTS5 store for cross-version agent behavior rules."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()
        self.mem_dir = self.root / "behavior_memory"
        self.db_path = self.root / "behavior_memory.sqlite3"
        self.mem_dir.mkdir(parents=True, exist_ok=True)
        self._fts_available = self._init_db()

    def _init_db(self) -> bool:
        con = sqlite3.connect(str(self.db_path))
        try:
            con.execute(
                "CREATE TABLE IF NOT EXISTS rules_meta ("
                "rule_id TEXT PRIMARY KEY, status TEXT, superseded_by TEXT, "
                "verified_commit TEXT, affected_files TEXT, affected_tools TEXT, "
                "repro_test TEXT, summary TEXT, body TEXT, updated_at TEXT)"
            )
            try:
                con.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS rules_fts "
                    "USING fts5(rule_id UNINDEXED, summary, body, affected_files, affected_tools)"
                )
                con.commit()
                return True
            except sqlite3.OperationalError:
                con.commit()
                return False
        finally:
            con.close()

    def _file_for(self, rule_id: str) -> Path:
        if not _RULE_ID_RE.fullmatch(rule_id):
            raise ValueError(f"Invalid rule_id: {rule_id!r}")
        return self.mem_dir / f"{rule_id}.md"

    def save(self, rule: BehaviorRule) -> dict[str, Any]:
        """Persist a BehaviorRule as Markdown + Frontmatter and update SQLite FTS index."""
        rule.validate()
        rule.updated_at = _utc_now()
        md_path = self._file_for(rule.rule_id)
        md_path.write_text(rule.to_markdown(), encoding="utf-8")

        con = sqlite3.connect(str(self.db_path))
        try:
            con.execute(
                "INSERT OR REPLACE INTO rules_meta "
                "(rule_id, status, superseded_by, verified_commit, affected_files, affected_tools, repro_test, summary, body, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rule.rule_id,
                    rule.status,
                    rule.superseded_by,
                    rule.verified_commit,
                    json.dumps(rule.affected_files, ensure_ascii=False),
                    json.dumps(rule.affected_tools, ensure_ascii=False),
                    rule.repro_test,
                    rule.summary,
                    rule.body,
                    rule.updated_at,
                ),
            )
            if self._fts_available:
                con.execute("DELETE FROM rules_fts WHERE rule_id = ?", (rule.rule_id,))
                con.execute(
                    "INSERT INTO rules_fts (rule_id, summary, body, affected_files, affected_tools) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        rule.rule_id,
                        rule.summary,
                        rule.body,
                        " ".join(rule.affected_files),
                        " ".join(rule.affected_tools),
                    ),
                )
            con.commit()
        finally:
            con.close()
        return rule.to_dict()

    def load(self, rule_id: str) -> BehaviorRule:
        path = self._file_for(rule_id)
        if not path.is_file():
            raise FileNotFoundError(f"Behavior rule not found: {rule_id}")
        return parse_behavior_markdown(path.read_text(encoding="utf-8"))

    def list_rules(self, *, include_superseded: bool = False) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for md in sorted(self.mem_dir.glob("*.md")):
            try:
                rule = parse_behavior_markdown(md.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not include_superseded and rule.status == "superseded":
                continue
            rows.append(rule.to_dict())
        return rows

    def supersede(self, old_rule_id: str, new_rule: BehaviorRule) -> dict[str, Any]:
        """Mark old_rule_id as superseded by new_rule without deleting historical evidence."""
        old_rule = self.load(old_rule_id)
        if old_rule.rule_id == new_rule.rule_id:
            raise ValueError("A replacement requires a new rule ID")
        for key in ("project", "source_id"):
            previous = getattr(old_rule, key)
            if previous and getattr(new_rule, key) not in ("", previous):
                raise ValueError("Cannot transfer a rule to another project or source")
            if previous:
                setattr(new_rule, key, previous)
        new_rule.status = "active"
        new_rule.superseded_by = None
        saved_new = self.save(new_rule)

        old_rule.status = "superseded"
        old_rule.superseded_by = new_rule.rule_id
        saved_old = self.save(old_rule)
        return {"old_rule": saved_old, "new_rule": saved_new}

    def delete(self, rule_id: str) -> dict[str, Any]:
        """Remove a rule file and its SQLite index entries."""
        existing = self.load(rule_id)
        md_path = self._file_for(rule_id)
        if md_path.is_file():
            md_path.unlink()
        con = sqlite3.connect(str(self.db_path))
        try:
            con.execute("DELETE FROM rules_meta WHERE rule_id = ?", (rule_id,))
            if self._fts_available:
                con.execute("DELETE FROM rules_fts WHERE rule_id = ?", (rule_id,))
            con.commit()
        finally:
            con.close()
        return {"deleted": rule_id, "previous": existing.to_dict()}

    def recall(
        self,
        *,
        changed_files: list[str] | None = None,
        query: str = "",
        include_superseded: bool = False,
        limit: int = 10,
        project: str | None = None,
        source_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Recall impacted active rules by changed file overlap and/or FTS5 BM25 query."""
        norm_changed = {Path(p).as_posix().lstrip("./") for p in (changed_files or []) if str(p).strip()}
        all_rules = self.list_rules(include_superseded=include_superseded)
        if project is not None or source_id is not None:
            all_rules = [r for r in all_rules if r.get("project") in ("", project)
                         and r.get("source_id") in ("", source_id)]
        by_id = {r["rule_id"]: r for r in all_rules}

        fts_scores: dict[str, float] = {}
        tokens = _TOKEN_RE.findall(query or "")
        if tokens and self._fts_available:
            fts_q = " OR ".join(f'"{t}"' for t in tokens[:8])
            con = sqlite3.connect(str(self.db_path))
            try:
                cur = con.execute(
                    "SELECT rule_id, bm25(rules_fts) FROM rules_fts WHERE rules_fts MATCH ? ORDER BY bm25(rules_fts) LIMIT ?",
                    (fts_q, max(1, int(limit) * 2)),
                )
                for rid, bm25_val in cur.fetchall():
                    if rid in by_id:
                        # SQLite bm25 is lower-is-better (negative); convert to positive relevance
                        fts_scores[str(rid)] = 1.0 / (1.0 + max(0.0, float(bm25_val)))
            except sqlite3.OperationalError:
                pass
            finally:
                con.close()
        if tokens:
            low_tokens = {t.lower() for t in tokens}
            for rid, r in by_id.items():
                if rid in fts_scores:
                    continue
                hay = f"{r['summary']} {r['body']} {' '.join(r['affected_files'])} {' '.join(r['affected_tools'])}".lower()
                hits = sum(1 for t in low_tokens if t in hay)
                if hits:
                    fts_scores[rid] = float(hits) / len(low_tokens)

        scored: list[tuple[float, dict[str, Any]]] = []
        for rid, r in by_id.items():
            rule_files = {Path(p).as_posix().lstrip("./") for p in (r.get("affected_files") or [])}
            overlap = sorted(norm_changed & rule_files) if norm_changed else []
            score = 0.0
            reasons: list[str] = []
            if overlap:
                score += 2.0 + 0.5 * len(overlap)
                reasons.append(f"affected_files:{','.join(overlap)}")
            if rid in fts_scores:
                score += fts_scores[rid]
                reasons.append("fts_match")
            if score > 0 or (not norm_changed and not tokens):
                item = dict(r)
                item["recall_score"] = round(score, 4)
                item["matched_files"] = overlap
                item["recall_reasons"] = reasons
                scored.append((score, item))

        scored.sort(key=lambda pair: (-pair[0], pair[1]["rule_id"]))
        return [item for _, item in scored[: max(1, int(limit))]]
