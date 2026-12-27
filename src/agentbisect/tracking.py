"""Read-only tracking. Explicit regression runs execute a separate snapshot only."""
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

from .behavior_memory import BehaviorMemoryStore, BehaviorRule

IGNORE = {"node_modules", "venv", "__pycache__", "dist", "build", "target", "coverage",
          "secrets", "credentials", "id_rsa", "id_ed25519", "desktop.ini", "thumbs.db"}
SECRET = re.compile(r"(?:^|[_.-])(?:env|credentials?|secrets?|passwords?|tokens?)(?:[_.-]|$)|"
                    r"\.(?:key|pem|p12|pfx|kdbx|jks|pyc)$", re.I)
PUBLIC = re.compile(r"https://(github\.com|gitlab\.com|gitee\.com|gitcode\.com)/"
                    r"([\w-][\w.-]{0,99})/([\w-][\w.-]{0,119})/?", re.ASCII)
SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
INTERVAL = 300
MAX_FILE = 16 * 1024 * 1024


def _run_query(command, directory, env, timeout):
    # Git for Windows has an extra executable shim. An inherited PIPE can keep
    # communicate() waiting for a hung descendant even after the shim is killed.
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with tempfile.TemporaryFile() as output, subprocess.Popen(
            command, cwd=directory, env=env, stdin=subprocess.DEVNULL, stdout=output,
            stderr=subprocess.DEVNULL, creationflags=flags, start_new_session=os.name != "nt") as proc:
        try:
            status = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                if os.name == "nt":
                    taskkill = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
                    subprocess.run([str(taskkill), "/PID", str(proc.pid), "/T", "/F"],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=3, creationflags=flags)
                else:
                    import signal
                    os.killpg(proc.pid, signal.SIGKILL)
            except (OSError, subprocess.TimeoutExpired):
                pass
            finally:
                proc.kill()
            raise
        if status:
            return ""
        output.seek(0)
        return output.read(1024 * 1024).decode("utf-8", "replace").strip()


def _git(directory, *args):
    # Never consult user credentials, rewrite rules, prompts or the parent repository.
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "TEMP", "TMP", "WINDIR") if k in os.environ}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_ALLOW_PROTOCOL="https", GIT_OPTIONAL_LOCKS="0", GCM_INTERACTIVE="Never",
               GIT_CEILING_DIRECTORIES=str(directory.parent))
    git = shutil.which("git")
    if not git:
        raise ValueError("无法运行 Git，请确认已安装并加入 PATH。")
    try:
        return _run_query([git, "-c", "credential.helper=", "-c", "core.askPass=",
                           "-c", "http.followRedirects=false", "-c", "core.fsmonitor=false",
                           "-c", "http.lowSpeedLimit=1", "-c", "http.lowSpeedTime=12",
                           "--no-pager", *args], directory, env, 18)
    except subprocess.TimeoutExpired:
        raise ValueError("Git 查询超时，请稍后重新检查。") from None
    except OSError:
        raise ValueError("无法运行 Git，请确认已安装并加入 PATH。") from None


def _remote(target, branch):
    match = PUBLIC.fullmatch(target)
    if not match:
        raise ValueError("请填写 GitHub、GitLab、Gitee 或 GitCode 的公开 HTTPS 仓库地址，不含凭据。")
    if branch and (not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./-]{0,119}", branch)
                   or any(x in branch for x in ("..", "//", "/.", ".lock")) or branch.endswith(("/", "."))):
        raise ValueError("请填写分支名，如 main 或 feature/v2。留空追踪默认分支。")
    ref = "refs/heads/" + branch if branch else "HEAD"
    with tempfile.TemporaryDirectory() as temp:
        out = _git(Path(temp), "ls-remote", "--symref", "--exit-code", target, ref)
    commit, name = "", branch
    for line in out.splitlines():
        value, _, key = line.partition("\t")
        if key == ref and SHA.fullmatch(value):
            commit = value
        if key == ref and value.startswith("ref: refs/heads/"):
            name = value.removeprefix("ref: refs/heads/")[:128]
    if not commit:
        raise ValueError("未读到分支提交。请检查网络、公开仓库地址和分支。私有仓库可追踪本地克隆。")
    return dict(commit=commit, branch=name or "HEAD", hashes={}, skipped=0)


def _local(target, output, *, previous=None):
    folder = Path(target)
    if (not folder.is_absolute() or target.startswith(("\\\\", "//")) or ".." in folder.parts
            or folder == folder.parent or any(part.startswith(".") for part in folder.parts[1:])
            or any(p.is_symlink() or p.is_junction() for p in (folder, *folder.parents))
            or not folder.is_dir()):
        raise ValueError("请选择可访问的本机绝对目录，不能是磁盘根目录、隐藏目录、网络路径或链接。")
    folder = folder.resolve(strict=True)
    if folder.is_relative_to(output):
        raise ValueError("请选择工作台输出目录之外的项目。")
    hashes, omitted, size, visited = {}, [], 0, 0
    stamps = {}
    todo = [folder]
    while todo:
        here = todo.pop()
        with os.scandir(here) as items:
            for entry in items:
                visited += 1
                if visited > 20000:
                    raise ValueError("目录超过 2 万项，请缩小追踪范围。")
                path = Path(entry.path)
                name = entry.name.lower()
                if (path == output or name.startswith((".", "~")) or name in IGNORE
                        or SECRET.search(name) or entry.is_symlink() or path.is_junction()):
                    continue
                info = entry.stat(follow_symlinks=False)
                # Do not hydrate online-only placeholders or follow special Windows links.
                attrs = getattr(info, "st_file_attributes", 0)
                if attrs & (0x1000 | 0x40000 | 0x400000):
                    omitted.append(path.relative_to(folder).as_posix())
                elif stat.S_ISDIR(info.st_mode):
                    todo.append(path)
                elif not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
                    omitted.append(path.relative_to(folder).as_posix())
                else:
                    size += info.st_size
                    if size > 256 * 1024 * 1024:
                        raise ValueError("可读文件合计超过 256 MB，请选择更小的子目录。")
                    key = path.relative_to(folder).as_posix()
                    stamps[key] = [info.st_size, info.st_mtime_ns]
                    if previous is not None and previous.get("stamps", {}).get(key) == stamps[key]:
                        hashes[key] = previous["hashes"][key]
                        continue
                    with path.open("rb") as file:
                        digest = hashlib.file_digest(file, "sha256").hexdigest()
                        after = os.fstat(file.fileno())
                    if (info.st_size, info.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                        raise ValueError("检查时有文件正在写入，请稍后重试。")
                    hashes[path.relative_to(folder).as_posix()] = digest
    if previous is not None:
        return dict(previous, hashes=hashes, stamps=stamps, omitted=omitted, skipped=len(omitted))
    commit = branch = ""
    git = folder / ".git"
    if git.is_dir() and not git.is_symlink() and not git.is_junction():
        branch = _git(folder, "symbolic-ref", "--quiet", "--short", "HEAD")[:128]
        commit = _git(folder, "rev-parse", "--verify", "HEAD")
        if not SHA.fullmatch(commit):
            commit = ""
    return dict(hashes=hashes, stamps=stamps, omitted=omitted, skipped=len(omitted), commit=commit, branch=branch)


def _diff(row, *, limit=200):
    old, new = row["base"], row["latest"]
    before, after = old["hashes"], new["hashes"]
    unknown = set(new.get("omitted", []))
    changes = []
    counts = dict(added=0, modified=0, deleted=0)
    for path in sorted(before.keys() | after.keys()):
        if before.get(path) == after.get(path):
            continue
        if unknown and (path in unknown or any(p.as_posix() in unknown for p in Path(path).parents)):
            continue
        kind = "added" if path not in before else "deleted" if path not in after else "modified"
        counts[kind] += 1
        if limit is None or len(changes) < limit:
            changes.append(dict(path=path, kind=kind))
    head = (old["branch"], old["commit"]) != (new["branch"], new["commit"])
    return dict(counts=counts, changes=changes, headChanged=head, changed=head or any(counts.values()))


def _view(row):
    out = {k: v for k, v in row.items() if k not in ("base", "latest")}
    old, now = row["base"], row["latest"]
    return dict(out, **_diff(row), files=len(now["hashes"]), skipped=now["skipped"],
                commit=now["commit"], branch=now["branch"], previous=old["commit"], priorBranch=old["branch"])


class Tracker:
    def __init__(self, root, *, store_root=None):
        self.output = Path(root).resolve()
        self.store_root = Path(store_root).resolve() if store_root else self.output / "sdk_store"
        self.path = self.output / "tracking.json"
        self.lock = threading.RLock()
        self.busy = set()
        self.rows = json.loads(self.path.read_bytes()) if self.path.exists() else {}
        self._memory = None

    @property
    def memory(self):
        if self._memory is None:
            self._memory = BehaviorMemoryStore(self.output)
        return self._memory

    def _has_memory(self):
        return self._memory is not None or (self.output / "behavior_memory").is_dir()

    def record_behavior_rule(self, rule, *, supersede_rule_id=None):
        with self.lock:
            obj = rule if isinstance(rule, BehaviorRule) else BehaviorRule(**rule)
            if supersede_rule_id:
                return self.memory.supersede(supersede_rule_id, obj)
            return self.memory.save(obj)

    def recall_for_changes(self, changes, *, query="", include_superseded=False, limit=10, project=None, source_id=None):
        paths = []
        for item in changes or []:
            if isinstance(item, dict) and item.get("path"):
                paths.append(str(item["path"]))
            elif isinstance(item, str) and item.strip():
                paths.append(item.strip())
        if not paths and not (query or "").strip():
            return []
        if not self._has_memory():
            return []
        with self.lock:
            return self.memory.recall(
                changed_files=paths,
                query=query,
                include_superseded=include_superseded,
                limit=limit, project=project, source_id=source_id,
            )

    def _recommend(self, row):
        from .advisor import _impact
        changes = _diff(row, limit=None)["changes"]
        return _impact(row["target"], changes, store_root=self.store_root, memory_root=self.output,
                       suite_dir=self.output, ledger_dir=self.output, source_id=row["id"], revision=row["revision"])

    def run_recommended(self, data):
        from .advisor_runner import run_checks, STALE
        if set(data) != {"id", "project", "revision", "checks", "confirm"} or data.get("confirm") is not True:
            raise ValueError("请确认仅运行当前来源的建议检查。")
        uid, ids = data["id"], data["checks"]
        if (not isinstance(uid, str) or not isinstance(ids, list) or not 1 <= len(ids) <= 12
                or not all(isinstance(k, str) and re.fullmatch("[a-f0-9]{24}", k) for k in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("请从当前建议中选择 1 至 12 项不同的检查。")
        with self.lock:
            row = self.rows.get(uid)
            if (not row or row["project"] != data["project"] or row["kind"] not in ("local", "sync")
                    or row["revision"] != data["revision"] or row["error"] or not _diff(row)["changes"]):
                raise ValueError(STALE)
            if uid in self.busy:
                raise ValueError("正在检查这个来源，请稍后再试。")
            self.busy.add(uid)
        try:
            summary, paths = self._recommend(row)
            return run_checks(row, summary, paths, ids, self.output, self._read)
        finally:
            with self.lock:
                self.busy.discard(uid)

    def _view_row(self, row):
        view = _view(row)
        view["impacted_rules"] = self.recall_for_changes(
            view["changes"], project=row["project"], source_id=row["id"]) if view["changes"] else []
        view["advisor_summary"] = None
        if view["changes"] and not row["error"] and row["kind"] in ("local", "sync"):
            try:
                view["advisor_summary"] = self._recommend(row)[0]
            except (ValueError, OSError, KeyError, TypeError):
                view["advisor_summary"] = {"risk": "unknown", "summary": "暂时无法读取调查记录，请重新检查。"}
        return view

    def _save(self, rows):
        self.output.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        temp.replace(self.path)
        self.rows = rows

    def projects(self, projects):
        with self.lock:
            for row in self.rows.values():
                p = row["project"]
                if p.startswith("tracked-"):
                    projects.setdefault(p, dict(title=row["title"], capabilities=[], standalone=True))
                if p in projects:
                    summary = projects[p].setdefault("tracking", dict(total=0, changed=0, errors=0, checked=0))
                    summary["total"] += 1
                    summary["changed"] += int(_diff(row)["changed"])
                    summary["errors"] += int(bool(row["error"]))
                    summary["checked"] = max(summary["checked"], row["checked"])
        return projects

    def due(self):
        with self.lock:
            return [dict(project=r["project"], id=r["id"], action="scan", scheduled=True) for r in self.rows.values()
                    if r["auto"] and r["id"] not in self.busy and r["attempt"] + INTERVAL <= time.time()]

    def _read(self, row):
        try:
            if row["kind"] == "git":
                return _remote(row["target"], row["ref"])
            return _local(row["target"], self.output)
        except OSError:
            raise ValueError("无法完整读取目录，请检查权限、同步状态或稍后重试。") from None

    def preflight(self, project, projects):
        """On page entry only. Unchanged local files need just stat, never poll remotes."""
        with self.lock:
            if not isinstance(project, str) or not project:
                raise ValueError("请选择项目。")
            ids = [r["id"] for r in self.rows.values() if r["project"] == project
                   and r["kind"] in ("local", "sync") and r["id"] not in self.busy]
        for uid in ids:
            try:
                self.action(dict(action="preflight_local", project=project, id=uid), projects)
            except ValueError:
                continue  # A user removed the source or started a manual scan.
        return self.action(dict(action="list", project=project), projects)

    def action(self, data, projects):
        op, p = data.get("action"), data.get("project")
        uid = data.get("id")
        if not isinstance(p, str) or not p or not isinstance(uid, (str, type(None))):
            raise ValueError("请选择项目和来源。")
        with self.lock:
            valid = p in projects or any(r["project"] == p for r in self.rows.values())
            if not valid and not (op == "add" and p == "new"):
                raise ValueError("项目不存在。")
            if op == "list":
                return [self._view_row(r) for r in self.rows.values() if r["project"] == p]
            if op == "remember":
                rule_data = data.get("rule")
                if not isinstance(rule_data, (dict, BehaviorRule)):
                    raise ValueError("请提供有效的行为记忆规则。")
                payload = rule_data.to_dict() if isinstance(rule_data, BehaviorRule) else dict(rule_data)
                if uid and (uid not in self.rows or self.rows[uid]["project"] != p):
                    raise ValueError("请在当前项目中选择来源。")
                payload.update(project=p, source_id=uid or "")
                return self.record_behavior_rule(payload, supersede_rule_id=data.get("supersede_rule_id"))
            if op == "recall":
                changed_files = data.get("changed_files")
                if changed_files is None and uid:
                    row = self.rows.get(uid)
                    if not row or row["project"] != p:
                        raise ValueError("请在当前项目中选择来源。")
                    changed_files = [c["path"] for c in _diff(row)["changes"]]
                return self.recall_for_changes(
                    changed_files or [],
                    query=str(data.get("query") or ""),
                    include_superseded=bool(data.get("include_superseded", False)),
                    limit=int(data.get("limit", 10)), project=p, source_id=uid,
                )
            if op == "add":
                target, kind, ref = data.get("target"), data.get("kind"), data.get("ref", "")
                if (kind not in ("local", "sync", "git") or not isinstance(target, str)
                        or not 1 <= len(target.strip()) <= 1024 or not isinstance(ref, str)
                        or any(ord(char) < 32 for char in target)):
                    raise ValueError("请填写有效的追踪地址。")
                target = target.strip()
                if kind == "git":
                    target = target.rstrip("/").removesuffix(".git") + ".git"
                else:
                    target, ref = str(Path(target)), ""
                uid = uuid4().hex
                title = ""
                if p == "new":
                    title = data.get("title")
                    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 48:
                        raise ValueError("请输入新项目名称（最多 48 字）。")
                    title, p = title.strip(), "tracked-" + uid
                elif p.startswith("tracked-"):
                    title = next(r["title"] for r in self.rows.values() if r["project"] == p)
                row = dict(id=uid, project=p, title=title, target=target, kind=kind, ref=ref,
                           history=[], auto=False)
            else:
                row = self.rows.get(uid)
                if not row or row["project"] != p:
                    raise ValueError("请在当前项目中选择来源。")
                if uid in self.busy:
                    raise ValueError("正在检查这个来源，请稍后再试。")
                if data.get("scheduled") and (not row["auto"] or row["attempt"] + INTERVAL > time.time()):
                    return self._view_row(row)
                if op == "remove":
                    self._save({k: v for k, v in self.rows.items() if k != uid})
                    return dict(removed=True)
                if op == "accept":
                    diff_now = _diff(row)
                    if data.get("revision") != row["revision"] or row["error"] or not diff_now["changed"]:
                        raise ValueError("检查结果已变化或不可用，请重新查看后再确认。")
                    entry = dict(time=int(time.time()), counts=diff_now["counts"],
                                 before=row["base"]["commit"], after=row["latest"]["commit"])
                    rule_payload = data.get("behavior_rule")
                    if isinstance(rule_payload, dict):
                        enriched = dict(rule_payload)
                        enriched.update(project=p, source_id=uid)
                        enriched.setdefault("verified_commit", row["latest"]["commit"])
                        if not enriched.get("affected_files"):
                            enriched["affected_files"] = [c["path"] for c in diff_now["changes"]]
                        enriched["verified_hashes"] = {
                            f: row["latest"]["hashes"][f] for f in enriched["affected_files"]
                            if f in row["latest"]["hashes"]
                        }
                        self.record_behavior_rule(
                            enriched,
                            supersede_rule_id=data.get("supersede_rule_id"),
                        )
                    row = dict(row, base=row["latest"], baseline=row["checked"], revision=uuid4().hex,
                               history=[*row["history"][-9:], entry])
                elif op == "auto" and isinstance(data.get("enabled"), bool):
                    row = dict(row, auto=data["enabled"])
                elif op == "preflight_local" and row["kind"] in ("local", "sync"):
                    pass
                elif op != "scan":
                    raise ValueError("未知的追踪操作。")
                if op not in ("scan", "preflight_local"):
                    self._save({**self.rows, uid: row})
                    return self._view_row(row)
            self.busy.add(uid)
        try:
            try:
                if op == "preflight_local":
                    try:
                        quick = _local(row["target"], self.output, previous=row["latest"])
                    except OSError:
                        raise ValueError("无法预检目录，请检查访问权限和同步状态。") from None
                    if quick == row["latest"] and not row["error"]:
                        return None
                # Never promote a metadata-only estimate to a verified revision.
                snapshot = self._read(row)
                now = int(time.time())
                row = dict(row, latest=snapshot, checked=now, attempt=now, error="")
                if op == "add":
                    row.update(base=snapshot, baseline=now)
            except ValueError as exc:
                if op == "add":
                    raise
                row = dict(row, error=str(exc), attempt=int(time.time()))
            with self.lock:
                if op == "add":
                    if any(r["project"] == p and r["ref"] == ref and
                           (r["target"] == target if kind == "git" else Path(r["target"]) == Path(target))
                           for r in self.rows.values()):
                        raise ValueError("该项目已追踪此来源。")
                    if len(self.rows) >= 32:
                        raise ValueError("已达到 32 个来源上限，请先移除不用的来源。")
                previous = self.rows.get(uid)
                if (not previous or row["latest"] != previous["latest"]
                        or row["error"] != previous["error"]):
                    row["revision"] = uuid4().hex
                self._save({**self.rows, uid: row})
                return None if op == "preflight_local" else self._view_row(row)
        finally:
            with self.lock:
                self.busy.discard(uid)
