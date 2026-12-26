"""Offline, follow-up engineering study. Never writes to the upstream checkout."""
from __future__ import annotations

import argparse
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import platform
import shutil
import sqlite3
import subprocess
import tempfile
import time

from agentbisect.ablation import ARMS, canonical, review_ablation
from agentbisect.ci_gate import run_ci_gate
from agentbisect.repro_export import export_repro_test_package
from agentbisect.sanitize import sanitize_payload
from agentbisect.trace import trace_script

HEAD = "6f7c7f069e7d44991ab205ea3fad221f746d2dd5"
TREE = "3d3e78f91290ca8942da900c75fdd78cc74d05bd"
TARGET = Path("src/mcp_server_sqlite/server.py")
PROBE = Path(__file__).with_name("sqlite_contract_probe.py")
ENTRY = "_ab_probe.py"
LABELS = ["原版", "只改结果集判断", "只改计数", "联合修复", "撤销修复"]


def git(directory, *args):
    return subprocess.check_output(
        ["git", "-C", str(directory), "-c", "user.email=offline@example.invalid",
         "-c", "user.name=Offline trial", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", *args],
        text=True, encoding="utf-8",
    ).strip()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def oracle():
    # Independent contract, not mined from the output of a passing implementation.
    base = [[1, 10], [2, 20]]
    one = base + [[3, 30]]
    cases = {
        "plain": (1, one), "comment": (1, one), "many": (2, one + [[4, 40]]),
        "zero": (0, base), "delete": (1, base[:1]), "update": (1, [[1, 10], [2, 21]]),
        "cte_delete": (1, base[1:]), "none": (0, base),
    }
    return {key: {"reply": [{"affected_rows": n}], "durable": rows,
                  "read": [{"id": i, "v": v} for i, v in rows]} for key, (n, rows) in cases.items()}


def intervene(source, arm):
    """Change only the two named decisions on a pinned, disposable copy."""
    lines = source.splitlines(keepends=True)
    for enabled, prefix, replacement in (
        (arm in {"a_only", "combined"}, b"if query.strip().upper().startswith((",
         b"if cursor.description is None:"),
        (arm in {"b_only", "combined"}, b"affected = cursor.rowcount",
         b'if cursor.rowcount < 0:\n    affected = conn.execute("SELECT changes()").fetchone()[0]'),
    ):
        if not enabled:
            continue
        index, = (i for i, line in enumerate(lines) if line.lstrip().startswith(prefix))
        old = lines[index]
        indent = old[:len(old) - len(old.lstrip())]
        newline = b"\r\n" if old.endswith(b"\r\n") else b"\n"
        extra = indent + replacement.replace(b"\n", newline + indent) + newline
        lines[index] = (old if prefix.startswith(b"affected") else b"") + extra
    return b"".join(lines)


def export(repo, out, probe, expected, historical=False):
    return export_repro_test_package(
        name="write_receipts", repo_path=repo, script_rel=ENTRY,
        assertions=[{"kind": "returncode", "equals": 0},
                    {"kind": "stdout_equals", "text": canonical(expected)}],
        file_overrides={ENTRY: probe}, output_dir=out, run_self_check=historical,
        mode="historical_repro" if historical else "continuous_regression",
        intent="reproduce_bug" if historical else "guard_fix",
    )


def check_source(path):
    if (git(path, "rev-parse", "HEAD") != HEAD or git(path, "rev-parse", "HEAD:src/sqlite") != TREE
            or git(path, "rev-parse", "--show-prefix") != "src/sqlite/"
            or git(path, "status", "--porcelain", "--untracked-files=all", "--", ".")):
        raise ValueError("Use a clean src/sqlite checkout at the documented revision")
    return (path / TARGET).read_bytes()


def package(out):
    """Collect the two exports, receipt data and only the recorded process outputs."""
    import zipfile

    data = json.loads((out / "ablation.json").read_bytes())
    if not review_ablation(data)["ci_verified"] or not data["historical_check"]:
        raise ValueError("Incomplete verification")
    files = ["ablation.json", "candidate.patch", "guard/test_write_receipts.py",
             "history/test_write_receipts.py", "history/fixture/LICENSE",
             "history/fixture/src/mcp_server_sqlite/__init__.py", "history/fixture/" + TARGET.as_posix()]
    files.extend(f"{phase}.{ext}" for phase in ("original", "combined", "withdrawn")
                 for ext in ("md", "sarif"))
    content = {name: (out / name).read_bytes() for name in files}
    content["recheck_sqlite_case.py"] = Path(__file__).with_name("recheck_sqlite_case.py").read_bytes()
    content["LICENSE-AgentBisect"] = (Path(__file__).resolve().parents[1] / "LICENSE").read_bytes()
    content["README.md"] = (
        "# SQLite MCP 写入契约复验\n\n"
        "解压后，在包含 Git、Python 3.12、mcp 1.30.0、pytest 9.2.0 的环境运行 "
        "\x60python -I -B recheck_sqlite_case.py\x60。无需安装 AgentBisect，无需模型密钥。\n\n"
        "历史契约为重现当时输出，期望退出 0。当前回归用同一份测试检查原版、联合修改、"
        "撤销后的原版，期望退出 1、0、1。修改只应用于临时副本。脚本自身全部符合时退出 0。\n\n"
        "接入你自己的项目时，将 AGENTBISECT_TARGET_REPO 设为包含 src/mcp_server_sqlite 的目录，"
        "单独运行 python -m pytest -q guard/test_write_receipts.py。请勿用 history 作为发布门禁。\n\n"
        "ablation.json 可在工作台的因果调试中导入。五轮逐项数据来自原始试跑，"
        "此脚本只复验历史包与三个回归状态。CI 提交号属于隔离仓库。候选补丁仅覆盖八项无 RETURNING 的写入场景。\n\n"
        "上游 https://gitee.com/mirrors_docker/mcp-servers.git 固定于 " + HEAD +
        "。上游源码和补丁所含上下文遵循 history/fixture/LICENSE 的 MIT 许可。"
        "AgentBisect 复验代码遵循 LICENSE-AgentBisect。\n"
    ).encode()
    for trial in data["trials"]:
        log = out / "runs/runs_store/runs" / trial["run_id"] / "events.jsonl"
        event = json.loads(log.read_bytes())
        payload = event["payload"]
        if (event["name"] != "process_exit" or payload["returncode"] != 0
                or json.loads(payload["stdout"]) != trial["observed"]):
            raise ValueError("RunStore output and record disagree")
        content["stdout/" + trial["arm"] + ".json"] = payload["stdout"].encode()
    for name, raw in content.items():
        if name.endswith((".json", ".md", ".sarif")) and sanitize_payload(raw.decode())[1]["total_redactions"]:
            raise ValueError(f"Redaction required: {name}")
    content["SHA256SUMS"] = "".join(f"{digest(raw)}  {k}\n" for k, raw in sorted(content.items())).encode()
    with zipfile.ZipFile(out / "SQLite-MCP-recheck.zip", "x", zipfile.ZIP_DEFLATED) as z:
        for name, raw in content.items():
            z.writestr(name, raw)


def run(source, out, temp):
    original = check_source(source)
    if out.is_relative_to(source.parents[1]):
        raise ValueError("Choose an output folder outside the upstream repository")
    out.mkdir(parents=True, exist_ok=False)
    repo = temp / "target"
    repo.mkdir()
    # Use only tracked source, never ignored local files or an installed server.
    for filename in git(source, "ls-files", "src").splitlines():
        (repo / filename).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / filename, repo / filename)
    shutil.copyfile(source.parents[1] / "LICENSE", repo / "LICENSE")
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Isolated project snapshot")
    initial = git(repo, "rev-parse", "HEAD")
    probe = PROBE.read_text(encoding="utf-8")
    expected = oracle()
    guard = Path(export(repo, out / "guard", probe, expected)["test_file"])
    data = {"schema": "agentbisect.ablation.v1", "title": "SQLite 写入回执与实际落库",
            "hypothesis": "一条写入没有回执，究竟是没有提交，还是只漏了受影响行数？",
            "source": {"url": "https://gitee.com/mirrors_docker/mcp-servers.git", "license": "MIT",
                       "path": "src/sqlite", "head": HEAD, "tree": TREE},
            "environment": {"python": platform.python_version(), "mcp": version("mcp"),
                            "sqlite": sqlite3.sqlite_version, "os": platform.system()},
            "expected": expected, "trials": [], "model_calls": 0, "guard_sha256": digest(guard.read_bytes()),
            "fields": {"reply": "写入回执", "read": "MCP 回读", "durable": "独立连接验库"},
            "scenarios": {"plain": "普通插入", "comment": "块注释后插入", "many": "WITH 批量插入",
                          "zero": "WITH 更新零行", "delete": "行注释后删除", "update": "普通更新",
                          "cte_delete": "WITH 删除", "none": "普通删除零行"}}
    for arm, label in zip(ARMS, LABELS):
        print("Starting", arm, flush=True)
        start = time.monotonic()
        if arm == "withdrawn":
            git(repo, "checkout", "-q", "--detach", initial)
        else:
            (repo / TARGET).write_bytes(intervene(original, arm))
        if arm == "combined":
            patch = subprocess.check_output(["git", "-C", str(repo), "diff", "--", TARGET.as_posix()])
            (out / "candidate.patch").write_bytes(patch)
            git(repo, "commit", "-qam", "Candidate for non-returning writes")
        stage = temp / arm
        shutil.copytree(repo, stage, ignore=shutil.ignore_patterns(".git"))
        (stage / ENTRY).write_text(probe, encoding="utf-8", newline="\n")
        result = trace_script(stage, ENTRY, output_dir=out / "runs", project="write-contract",
                              attach_rail=False, offline=True, timeout=90)
        if result["returncode"]:
            raise RuntimeError(result["stderr"][-1400:])
        seen = json.loads(result["stdout"])
        if canonical(seen) != result["stdout"].strip():
            raise RuntimeError("Unexpected probe output")
        trial = {"arm": arm, "label": label, "run_id": result["run_id"], "observed": seen,
                 "source_sha256": digest((stage / TARGET).read_bytes()),
                 "input_sha256": digest((stage / ENTRY).read_bytes()), "returncode": result["returncode"]}
        if arm == "original":
            history = export(repo, out / "history", probe, seen, historical=True)
            data["historical_check"] = history["self_check"]["passed"]
            if not data["historical_check"]:
                raise RuntimeError(history["self_check"]["output"])
        if arm in ("original", "combined", "withdrawn"):
            report = run_ci_gate(repo, repro_tests=[guard], require_regression=True,
                                 md_out=out / f"{arm}.md", sarif_out=out / f"{arm}.sarif")
            test, = report["repro_results"]
            trial["gate"] = {**{k: report[k] for k in ("tested_commit", "dirty", "exit_code")},
                             "release": report["verdict"]["release"], "pytest_code": test["returncode"]}
            print(trial["gate"], test["detail"][-200:], flush=True)
        trial["elapsed_s"] = round(time.monotonic() - start, 3)
        data["trials"].append(trial)
        (out / "progress.json").write_text(canonical(data), encoding="utf-8")
    if check_source(source) != original or digest(guard.read_bytes()) != data["guard_sha256"]:
        raise RuntimeError("Source or guard changed during experiment")
    data["review"] = review_ablation(data)
    clean, receipt = sanitize_payload(data)
    if receipt["total_redactions"] or clean != data or not data["review"]["ci_verified"]:
        raise RuntimeError((receipt, data["review"]))
    (out / "ablation.json").write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    package(out)
    print(canonical(data["review"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ab-case-") as temp:
        run(args.source.resolve(), args.output.resolve(), Path(temp))
