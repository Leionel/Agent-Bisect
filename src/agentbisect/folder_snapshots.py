"""Local folder pre-operation snapshots and one-click rollback ("后悔药").

Pure Python standard library (zero openJiuwen import).
Strictly scoped to regular, non-secret files under an explicitly tracked directory,
with hard file-count / byte-size caps, retention pruning, and mandatory
auto-pre-restore backup before any restore operation.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

MAX_SNAPSHOT_FILES = 5000
MAX_SINGLE_FILE_BYTES = 16 * 1024 * 1024
MAX_SNAPSHOT_TOTAL_BYTES = 64 * 1024 * 1024
MAX_SNAPSHOTS_PER_SOURCE = 5

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SKIP_DIRS = frozenset({
    ".git",
    ".venv",
    "__pycache__",
    "node_modules",
    ".pytest_cache",
    "dist",
    "build",
    ".mypy_cache",
    ".ruff_cache",
})
_SECRET_NAMES = frozenset({".env", "id_rsa", "id_ed25519", "credentials.json"})
_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    if hasattr(path, "is_junction") and path.is_junction():
        return True
    return False


def _is_secret_name(name: str) -> bool:
    low = name.lower()
    if low in _SECRET_NAMES or low.startswith(".env."):
        return True
    return low.endswith(_SECRET_SUFFIXES)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _validate_id(value: str, field_name: str) -> str:
    cleaned = str(value or "").strip()
    if not _ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid {field_name}: {value!r}")
    return cleaned


def _scan_safe_files(target_dir: Path) -> tuple[dict[str, str], dict[str, Path], int]:
    """Return (manifest {rel_posix: sha256}, paths {rel_posix: abs_path}, total_bytes)."""
    root = target_dir.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Directory not found: {target_dir}")
    manifest: dict[str, str] = {}
    paths: dict[str, Path] = {}
    total_bytes = 0

    for item in sorted(root.rglob("*")):
        rel_parts = item.relative_to(root).parts
        if any(part in _SKIP_DIRS for part in rel_parts):
            continue
        if _is_link(item):
            continue
        if not item.is_file():
            continue
        if _is_secret_name(item.name):
            continue
        size = item.stat().st_size
        if size > MAX_SINGLE_FILE_BYTES:
            raise ValueError(
                f"File exceeds single-file snapshot limit ({MAX_SINGLE_FILE_BYTES} bytes): {item.relative_to(root).as_posix()}"
            )
        if len(manifest) >= MAX_SNAPSHOT_FILES:
            raise ValueError(f"Directory exceeds snapshot file count limit ({MAX_SNAPSHOT_FILES})")
        total_bytes += size
        if total_bytes > MAX_SNAPSHOT_TOTAL_BYTES:
            raise ValueError(f"Directory exceeds total snapshot size limit ({MAX_SNAPSHOT_TOTAL_BYTES} bytes)")
        rel_posix = item.relative_to(root).as_posix()
        manifest[rel_posix] = _sha256_file(item)
        paths[rel_posix] = item
    return manifest, paths, total_bytes


class FolderSnapshotStore:
    """Stores bounded, rollback-safe snapshots for explicitly tracked local directories."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()
        self.base = self.root / "folder_snapshots"

    def _source_dir(self, source_id: str) -> Path:
        sid = _validate_id(source_id, "source_id")
        return self.base / sid

    def _snap_dir(self, source_id: str, snap_id: str) -> Path:
        sn = _validate_id(snap_id, "snap_id")
        return self._source_dir(source_id) / sn

    def _load_meta(self, source_id: str, snap_id: str) -> dict[str, Any]:
        sdir = self._snap_dir(source_id, snap_id)
        meta_path = sdir / "meta.json"
        if not meta_path.is_file():
            raise FileNotFoundError(f"Snapshot not found: {snap_id}")
        return json.loads(meta_path.read_text(encoding="utf-8"))

    def _prune(self, source_id: str) -> None:
        sroot = self._source_dir(source_id)
        if not sroot.is_dir():
            return
        snaps: list[tuple[str, Path]] = []
        for child in sroot.iterdir():
            mp = child / "meta.json"
            if not child.is_dir() or not mp.is_file():
                continue
            try:
                meta = json.loads(mp.read_text(encoding="utf-8"))
                snaps.append((str(meta.get("created_at") or ""), child))
            except (OSError, ValueError):
                continue
        snaps.sort(key=lambda pair: (pair[0], pair[1].name), reverse=True)
        for _ts, old_dir in snaps[MAX_SNAPSHOTS_PER_SOURCE:]:
            shutil.rmtree(old_dir, ignore_errors=True)

    def create(self, source_id: str, target_dir: Path | str, *, label: str = "") -> dict[str, Any]:
        sid = _validate_id(source_id, "source_id")
        target = Path(target_dir).resolve()
        manifest, file_paths, total_bytes = _scan_safe_files(target)

        snap_id = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + "-" + uuid4().hex[:6]
        sdir = self._snap_dir(sid, snap_id)
        files_root = sdir / "files"
        files_root.mkdir(parents=True, exist_ok=True)
        for rel, src in file_paths.items():
            dst = files_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

        meta = {
            "snap_id": snap_id,
            "source_id": sid,
            "label": str(label or "手动快照").strip()[:120],
            "created_at": _utc_now(),
            "file_count": len(manifest),
            "total_bytes": total_bytes,
            "manifest": manifest,
        }
        (sdir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        self._prune(sid)
        return {k: v for k, v in meta.items() if k != "manifest"}

    def list(self, source_id: str) -> list[dict[str, Any]]:
        """Read-only list of snapshots newest first. Never creates directories on disk."""
        sroot = self._source_dir(source_id)
        if not sroot.is_dir():
            return []
        rows: list[dict[str, Any]] = []
        for child in sroot.iterdir():
            mp = child / "meta.json"
            if not child.is_dir() or not mp.is_file():
                continue
            try:
                meta = json.loads(mp.read_text(encoding="utf-8"))
                rows.append({k: v for k, v in meta.items() if k != "manifest"})
            except (OSError, ValueError):
                continue
        rows.sort(key=lambda r: (str(r.get("created_at") or ""), str(r.get("snap_id") or "")), reverse=True)
        return rows

    def preview_restore(self, source_id: str, target_dir: Path | str, snap_id: str) -> dict[str, Any]:
        meta = self._load_meta(source_id, snap_id)
        snap_manifest: dict[str, str] = meta.get("manifest") or {}
        curr_manifest, _paths, _bytes = _scan_safe_files(Path(target_dir))

        will_restore_modified = sorted(
            rel for rel, h in snap_manifest.items() if rel in curr_manifest and curr_manifest[rel] != h
        )
        will_restore_deleted = sorted(rel for rel in snap_manifest if rel not in curr_manifest)
        will_remove_added = sorted(rel for rel in curr_manifest if rel not in snap_manifest)
        unchanged_count = sum(
            1 for rel, h in snap_manifest.items() if curr_manifest.get(rel) == h
        )
        return {
            "snap_id": meta["snap_id"],
            "label": meta.get("label", ""),
            "created_at": meta.get("created_at", ""),
            "will_restore_modified": will_restore_modified,
            "will_restore_deleted": will_restore_deleted,
            "will_remove_added": will_remove_added,
            "unchanged_count": unchanged_count,
        }

    def restore(self, source_id: str, target_dir: Path | str, snap_id: str) -> dict[str, Any]:
        target = Path(target_dir).resolve()
        meta = self._load_meta(source_id, snap_id)
        sdir = self._snap_dir(source_id, snap_id)
        files_root = sdir / "files"
        if not files_root.is_dir():
            raise FileNotFoundError(f"Snapshot files missing: {snap_id}")

        preview = self.preview_restore(source_id, target, snap_id)
        backup = self.create(source_id, target, label=f"auto-pre-restore-{snap_id[:6]}")

        restored_files: list[str] = []
        for rel in preview["will_restore_modified"] + preview["will_restore_deleted"]:
            src = files_root / rel
            dst = (target / rel).resolve()
            if not dst.is_relative_to(target):
                raise ValueError(f"Refusing path outside target directory: {rel}")
            if not src.is_file():
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            restored_files.append(rel)

        removed_added_files: list[str] = []
        for rel in preview["will_remove_added"]:
            dst = (target / rel).resolve()
            if not dst.is_relative_to(target):
                continue
            if dst.is_file() and not _is_link(dst):
                dst.unlink()
                removed_added_files.append(rel)

        return {
            "restored_snap_id": meta["snap_id"],
            "backup_snap_id": backup["snap_id"],
            "restored_files": sorted(restored_files),
            "removed_added_files": sorted(removed_added_files),
        }

    def delete(self, source_id: str, snap_id: str) -> dict[str, Any]:
        sdir = self._snap_dir(source_id, snap_id)
        if not sdir.is_dir():
            raise FileNotFoundError(f"Snapshot not found: {snap_id}")
        shutil.rmtree(sdir)
        return {"deleted": snap_id, "source_id": _validate_id(source_id, "source_id")}
