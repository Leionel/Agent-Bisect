"""Execute only server-selected, fingerprinted guards against a frozen local snapshot."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from xml.etree import ElementTree

from .advisor import _local_file
from .anti_gaming import audit_repro_test_source

STALE = "文件或检查清单已变化，请点「立即检查」后重试。"


def _snapshot(row, dest):
    repo = Path(row["target"])
    dest.mkdir()
    for rel, digest in row["latest"]["hashes"].items():
        path = repo / rel
        if not _local_file(repo, path) or path.stat().st_size > 16 * 1024 * 1024:
            raise ValueError(STALE)
        data = path.read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError(STALE)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def _execute(test, repo, work):
    """Run generated pytest only. Never persist raw stdout, file contents or host paths."""
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "PATH") if k in os.environ}
    env.update(HOME=str(work), USERPROFILE=str(work), TEMP=str(work), TMP=str(work),
               PYTHONPATH=str(Path(__file__).resolve().parent / "inject"),
               PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
               AGENTBISECT_OFFLINE="1", AGENTBISECT_TARGET_REPO=str(repo))
    config = work / "pytest.ini"
    config.write_text("[pytest]\n", encoding="utf-8")
    report = work / "cases.xml"
    try:
        proc = subprocess.run(
            [sys.executable, "-P", "-B", "-m", "pytest", "-q", "-c", str(config), "--noconftest",
             "-p", "no:cacheprovider", "--junitxml", str(report), str(test)],
            cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=150, check=False,
        )
        cases = ElementTree.parse(report).findall(".//testcase")
    except subprocess.TimeoutExpired:
        return None, "运行超时，未判断是否复发。"
    except (OSError, ElementTree.ParseError):
        return None, "未取得检查结果，请确认本机已安装 pytest 及项目依赖。"
    if not cases or any(c.find("error") is not None or c.find("skipped") is not None for c in cases):
        return None, "测试未完整运行，请检查环境。"
    failed = [f for case in cases if (f := case.find("failure")) is not None]
    if not failed and proc.returncode == 0:
        return True, f"{len(cases)} 个用例全部通过。"
    # The traceback body includes unexecuted source lines (including the
    # override guard). Only the JUnit failure message describes this failure.
    if any(marker in f.get("message", "") for f in failed for marker in
           ("ModuleNotFoundError:", "ImportError:", "TimeoutExpired:", "Offline mode blocked",
            "FileNotFoundError:", "PermissionError:", "continuous_regression refuses")):
        return None, "入口、依赖或离线环境不可用，请检查后再试。"
    if proc.returncode == 1 and failed and all(
        f.get("message", "").startswith(("AssertionError", "assert ")) for f in failed
    ):
        gates = {"regression": "正常对照", "repro": "原事故", "anti_lazy": "防偷懒", "mutation": "变体"}
        labels = [label for key, label in gates.items() if any(
            f"[{key}::" in c.get("name", "") and c.find("failure") is not None for c in cases)]
        return False, f"{len(failed)}/{len(cases)} 个用例失败" + (" · " + "、".join(labels) if labels else "")
    return None, "用例执行异常，请检查依赖和脚本入口。"


def run_checks(row, summary, paths, ids, output, read):
    available = {item["id"]: item for item in summary["recommended_checks"]}
    if any(uid not in available for uid in ids) or read(row) != row["latest"]:
        raise ValueError(STALE)
    results = []
    with TemporaryDirectory(prefix="ab_recommended_") as tmp:
        repo = Path(tmp) / "current"
        _snapshot(row, repo)
        staged = []
        for uid in ids:
            info, path = available[uid], paths[uid]
            source = path.read_bytes()
            if sha256(source).hexdigest() != info["digest"]:
                raise ValueError(STALE)
            if not audit_repro_test_source(source.decode("utf-8"), filename=path.name)["passed"]:
                raise ValueError("检查未通过回归语义审核，请重新导出。")
            work = Path(tmp) / uid
            work.mkdir()
            test = work / path.name
            test.write_bytes(source)
            staged.append((info, test))
        for info, test in staged:
            start = monotonic()
            passed, detail = _execute(test, repo, test.parent)
            results.append(dict(id=info["id"], name=info["name"], passed=passed, detail=detail,
                                elapsed_ms=round((monotonic() - start) * 1000, 1),
                                reemerged=passed is False and info["ever_passed"],
                                recovered=passed is True and info["previous_passed"] is False))
        if read(row) != row["latest"]:
            raise ValueError(STALE)
    report = dict(scope=row["id"], revision=row["revision"], tested_commit=row["latest"]["commit"] or None,
                  run_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), llm_calls_required=0,
                  tests=results, total=len(results), passed=sum(r["passed"] is True for r in results),
                  failed=sum(r["passed"] is False for r in results), errors=sum(r["passed"] is None for r in results),
                  reemerged=[r["id"] for r in results if r["reemerged"]])
    ledger = output / "advisor_runs.jsonl"
    if ledger.is_symlink() or ledger.is_junction():
        raise ValueError("回归记录目录不可用。")
    with ledger.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(report, ensure_ascii=False) + "\n")
    return report
