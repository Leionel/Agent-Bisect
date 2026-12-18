"""Integration tests for explicit model sends and read-only project tracking."""
import json
import os
import subprocess
import sys
import time

import httpx
import pytest
from starlette.testclient import TestClient

from agentbisect.workbench import create_app

PROJECT = "research-analyst"


def client(root, **kw):
    return TestClient(create_app(root, **kw), base_url="http://localhost",
                      headers={"X-AgentBisect": "workbench"})


def track(c, action, **kw):
    return c.post("/api/tracking", json={"project": PROJECT, "action": action, **kw})


def test_compare_recover_and_forget(tmp_path):
    src, root = tmp_path / "src", tmp_path / "out"
    src.mkdir()
    (src / "data.csv").write_text("1000")
    (src / "old.py").touch()
    (src / ".env").write_text("secret")
    with client(root) as c:
        data = track(c, "add", kind="sync", target=str(src)).json()
        uid = data["id"]
        assert data["files"] == 2 and not data["changes"]
        assert track(c, "add", kind="local", target=str(src)).status_code == 400
        assert track(c, "scan", id=uid, project="trip-helper").status_code == 400
    (src / "data.csv").write_text("2000")
    (src / "old.py").unlink()
    (src / "new.py").write_text("NEVER_UPLOAD")
    with client(root) as c:
        diff = track(c, "scan", id=uid).json()
        assert diff["counts"] == {"added": 1, "modified": 1, "deleted": 1}
        assert "NEVER_UPLOAD" not in json.dumps(diff)
        assert ".env" not in json.dumps(diff)
        assert str(src) not in c.get("/api/workspace").text
        assert c.get("/api/workspace").json()["projects"][PROJECT]["tracking"]["changed"] == 1
        src.rename(tmp_path / "away")
        stale = track(c, "scan", id=uid).json()
        assert stale["error"] and stale["changes"] == diff["changes"]
        assert track(c, "accept", id=uid, revision=diff["revision"]).status_code == 400
        (tmp_path / "away").rename(src)
        (src / "other.py").touch()
        now = track(c, "scan", id=uid).json()
        assert not now["error"]
        assert track(c, "accept", id=uid, revision=diff["revision"]).status_code == 400
        done = track(c, "accept", id=uid, revision=now["revision"]).json()
        assert not done["changes"] and done["history"][-1]["counts"]["added"] == 2
        assert track(c, "remove", id=uid).is_success
        assert (src / "new.py").read_text() == "NEVER_UPLOAD"
        assert track(c, "list").json() == []


def test_guard_archive_and_restricted_paths(tmp_path):
    prior = tmp_path / "prior"
    prior.mkdir()
    with client(tmp_path / "root", evidence=[prior]) as c:
        prefix = c.get("/api/workspace").json()["sources"][1]["prefix"]
        for path in ["/api/tracking", "/api/assistant", "/api/folder"]:
            assert c.get(path).status_code in (404, 405)
            assert c.post(path, json={}, headers={"origin": "https://other.test"}).status_code == 403
            assert c.post(prefix + path, json={}).status_code in (404, 405)
        for target in [".", str(tmp_path.anchor), str(tmp_path / "root"), r"\\server\share\src"]:
            assert track(c, "add", kind="local", target=target).status_code == 400
        for target in ["file:///tmp/src", "https://github.com@evil.org/o/p", "https://localhost/a/b",
                       "https://github.com/o/p?access_token=x", "https://github.com/o/.."]:
            assert track(c, "add", kind="git", target=target).status_code == 400


def test_model_consent_history_and_action_filter(tmp_path, monkeypatch):
    for k, v in dict(AGENTBISECT_PROVIDER="openai", OPENAI_BASE_URL="https://example.test/v1",
                     OPENAI_MODEL="demo", OPENAI_API_KEY="FAKE_PRIVATE").items():
        monkeypatch.setenv(k, v)
    calls = []

    async def ask(self, url, **kw):
        calls.append((url, kw["json"]))
        msg = dict(answer="先对照两次输出", action="sdk" if len(calls) == 1 else "relay")
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(msg)}}]})

    monkeypatch.setattr(httpx.AsyncClient, "post", ask)
    with client(tmp_path) as c:
        meta = c.get("/api/workspace")
        assert meta.json()["assistant"]["ready"] and "FAKE_PRIVATE" not in meta.text
        body = dict(project=PROJECT, question="这个变化会影响报告吗", summary="新增一项")
        assert c.post("/api/assistant", json=body).status_code == 400 and not calls
        body["consent"] = True
        first = c.post("/api/assistant", json=body).json()
        assert first["action"] == "sdk"
        body.update(history=[[body["question"], first["answer"]]], question="为什么")
        assert c.post("/api/assistant", json=body).json()["action"] is None
        assert len(calls) == 2 and calls[0][0] == "https://example.test/v1/chat/completions"
        prompts = calls[1][1]["messages"]
        assert [x["role"] for x in prompts] == ["system", "user", "assistant", "user"]
        assert "新增一项" in prompts[-1]["content"] and "先对照" in prompts[-2]["content"]
        assert "FAKE_PRIVATE" not in str(prompts) and str(tmp_path) not in str(prompts)
        assert c.post("/api/assistant", json={**body, "history": [{"role": "system"}]}).status_code == 400
        assert len(calls) == 2


def test_local_git_and_auto_scan(tmp_path, monkeypatch):
    from agentbisect.tracking import Tracker, INTERVAL
    root, repo = tmp_path / "work", tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", "-c", "user.name=Tester", "-c", "user.email=local@example.invalid",
                        "-c", "commit.gpgsign=false", *args], cwd=repo, check=True, capture_output=True)

    git("init", "-b", "main")
    (repo / "check.py").write_text("print(1)")
    git("add", "check.py")
    git("commit", "-m", "baseline")
    tracker = Tracker(root)
    r = tracker.action(dict(project="new", action="add", title="本地演练", target=str(repo), kind="local"), {})
    assert r["commit"] and r["branch"] == "main" and r["files"] == 1
    project = r["project"]
    assert tracker.projects({})[project]["standalone"]
    args = dict(project=project, id=r["id"])
    assert not tracker.due()
    tracker.action(dict(args, action="auto", enabled=True), {})
    monkeypatch.setattr("agentbisect.tracking.time.time", lambda: r["attempt"] + INTERVAL + 1)
    git("commit", "--allow-empty", "-m", "head only")
    change = tracker.action(tracker.due()[0], {})
    assert change["headChanged"] and change["changed"] and not change["changes"]
    assert not tracker.due()
    tracker.action(dict(args, action="remove"), {})
    assert not tracker.projects({})


def test_git_query_and_bad_refs(tmp_path, monkeypatch):
    from agentbisect import tracking
    calls = []

    def fake(path, *args):
        calls.append(args)
        return "ref: refs/heads/main\tHEAD\n" + ("a" if len(calls) == 1 else "b")*40 + "\tHEAD\n"

    monkeypatch.setattr(tracking, "_git", fake)
    with client(tmp_path) as c:
        kwargs = dict(target="https://github.com/org/demo", kind="git")
        for branch in ("-x", "../other", "*", "main:main"):
            assert track(c, "add", ref=branch, **kwargs).status_code == 400
        assert not calls
        item = track(c, "add", **kwargs).json()
        assert item["branch"] == "main" and item["commit"] == "a"*40
        diff = track(c, "scan", id=item["id"]).json()
        assert diff["previous"] == "a"*40 and diff["commit"] == "b"*40
        assert diff["headChanged"] and len(calls) == 2


def test_model_no_automatic_retry_or_error_echo(tmp_path, monkeypatch):
    for k, v in dict(AGENTBISECT_PROVIDER="openai", OPENAI_BASE_URL="https://example.test/v1",
                     OPENAI_MODEL="demo", OPENAI_API_KEY="FAKE_PRIVATE").items():
        monkeypatch.setenv(k, v)
    calls = []

    async def fail(*args, **kw):
        calls.append(1)
        return httpx.Response(429, text="FAKE_PRIVATE")

    monkeypatch.setattr(httpx.AsyncClient, "post", fail)
    with client(tmp_path) as c:
        body = dict(project=PROJECT, question="是否适合重试", consent=True)
        result = c.post("/api/assistant", json=body)
        assert result.status_code == 502 and "FAKE_PRIVATE" not in result.text and len(calls) == 1
        monkeypatch.setenv("OPENAI_BASE_URL", "http://example.org")
        assert not c.get("/api/workspace").json()["assistant"]["ready"]
        assert c.post("/api/assistant", json=body).status_code == 400 and len(calls) == 1


def test_online_only_is_not_deletion(tmp_path, monkeypatch):
    from agentbisect import tracking
    src = tmp_path / "sync"
    src.mkdir()
    data = src / "input.csv"
    data.write_text("a")
    with client(tmp_path / "out") as c:
        uid = track(c, "add", kind="sync", target=str(src)).json()["id"]
        monkeypatch.setattr(tracking, "MAX_FILE", 1)
        data.write_text("bb")
        item = track(c, "scan", id=uid).json()
        assert item["skipped"] == 1 and not item["changed"]
        data.write_text("b")
        assert track(c, "scan", id=uid).json()["counts"]["modified"] == 1
    old = dict(hashes={"dir/input.csv": "1"}, commit="", branch="")
    new = dict(hashes={}, omitted=["dir"], commit="", branch="")
    assert not tracking._diff(dict(base=old, latest=new))["changed"]


def test_picker_only_fills_path_and_can_cancel(tmp_path, monkeypatch):
    from agentbisect import workbench
    folder = str(tmp_path / "合成例子")
    responses = iter([folder, ""])
    monkeypatch.setattr(workbench, "pick_folder", lambda: next(responses))
    with client(tmp_path / "work") as c:
        assert c.post("/api/folder", json={"path": "C:/"}).status_code == 400
        for expected in (folder, ""):
            assert c.post("/api/folder", json={"action": "pick"}).json() == {"path": expected}
            assert track(c, "list").json() == []


def test_query_timeout_includes_child_with_inherited_output(tmp_path):
    from agentbisect.tracking import _run_query
    child = "import time;time.sleep(9)"
    parent = f"import subprocess,sys;subprocess.run([sys.executable,'-I','-S','-c',{child!r}])"
    start = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        _run_query([sys.executable, "-I", "-S", "-c", parent], tmp_path, os.environ.copy(), 0.7)
    assert time.monotonic() - start < 6
