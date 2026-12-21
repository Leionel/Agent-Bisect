"""Isolated before/after verifier for openJiuwen #3282 patch.

Does NOT modify site-packages. Runs original openjiuwen 0.1.22 in one subprocess
and loads patched copies of models.py + delta.py in another subprocess.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

DEFAULT_OUTPUT = Path(__file__).resolve().parents[3] / "runs" / "verify_3282.json"

RUNNER_CODE = r"""
import asyncio, importlib.util, json, sys, tempfile
from pathlib import Path

mode = sys.argv[1]
if mode == "patched":
    import openjiuwen.core.session.vcs as vcs_pkg
    vcs_dir = Path(vcs_pkg.__file__).resolve().parent
    # Patch models.py in memory / temp copy without touching site-packages
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        models_src = (vcs_dir / "models.py").read_text(encoding="utf-8")
        new_models = models_src.replace(
            'kind: Literal["append", "reset"]',
            'kind: Literal["append", "reset", "delete"]',
        )
        assert new_models != models_src, "models.py patch anchor missing"
        (tmp / "models.py").write_text(new_models, encoding="utf-8")

        delta_src = (vcs_dir / "delta.py").read_text(encoding="utf-8")
        anchor_diff = (
            '            deltas.append(\n'
            '                MessageDelta(context_id=cid, kind="reset", messages=new_msgs, offload_messages=new_offload),\n'
            '            )\n'
            '    return deltas'
        )
        repl_diff = (
            '            deltas.append(\n'
            '                MessageDelta(context_id=cid, kind="reset", messages=new_msgs, offload_messages=new_offload),\n'
            '            )\n'
            '    for cid in old:\n'
            '        if cid not in new:\n'
            '            deltas.append(MessageDelta(context_id=cid, kind="delete"))\n'
            '    return deltas'
        )
        assert anchor_diff in delta_src, "delta.py diff_context anchor missing"
        new_delta = delta_src.replace(anchor_diff, repl_diff, 1)

        anchor_apply = (
            '            result[delta.context_id] = {\n'
            '                "messages": list(delta.messages),\n'
            '                "offload_messages": delta.offload_messages or {},\n'
            '            }\n'
            '        else:'
        )
        repl_apply = (
            '            result[delta.context_id] = {\n'
            '                "messages": list(delta.messages),\n'
            '                "offload_messages": delta.offload_messages or {},\n'
            '            }\n'
            '        elif delta.kind == "delete":\n'
            '            result.pop(delta.context_id, None)\n'
            '        else:'
        )
        assert anchor_apply in new_delta, "delta.py apply_context anchor missing"
        new_delta = new_delta.replace(anchor_apply, repl_apply, 1)
        (tmp / "delta.py").write_text(new_delta, encoding="utf-8")

        # Install patched modules into sys.modules before importing manager/for_session
        m_spec = importlib.util.spec_from_file_location("openjiuwen.core.session.vcs.models", tmp / "models.py")
        m_mod = importlib.util.module_from_spec(m_spec)
        sys.modules["openjiuwen.core.session.vcs.models"] = m_mod
        m_spec.loader.exec_module(m_mod)

        d_spec = importlib.util.spec_from_file_location("openjiuwen.core.session.vcs.delta", tmp / "delta.py")
        d_mod = importlib.util.module_from_spec(d_spec)
        sys.modules["openjiuwen.core.session.vcs.delta"] = d_mod
        d_spec.loader.exec_module(d_mod)

        # Reload all sibling vcs submodules so they bind patched MessageDelta/diff_context/apply_context
        for mod_name in list(sys.modules.keys()):
            if mod_name == "openjiuwen.core.session.vcs" or (
                mod_name.startswith("openjiuwen.core.session.vcs.")
                and mod_name not in ("openjiuwen.core.session.vcs.models", "openjiuwen.core.session.vcs.delta")
            ):
                sys.modules.pop(mod_name, None)

from importlib.metadata import version
from openjiuwen.core.context_engine import ContextEngine
from openjiuwen.core.foundation.llm import UserMessage
from openjiuwen.core.session.agent import create_agent_session
from openjiuwen.core.session.vcs import JsonlBackend, VersioningConfig, for_session

async def trial(root, rebuild, append, noop):
    sid = "demo"
    session = create_agent_session(session_id=sid)
    engine = ContextEngine()

    def manager():
        return for_session(session, engine, config=VersioningConfig(snapshot_every=2),
                           backend_factory=lambda name: JsonlBackend(name, root))

    vc = manager()
    private = await engine.create_context("job", session)
    public = await engine.create_context("public", session)
    await private.add_messages(UserMessage(content="DRAFT"))
    await public.add_messages(UserMessage(content="KEEP"))
    commits = [await vc.commit("before")]
    before_commit = commits[0]
    if noop:
        commits.append(await vc.commit("no change"))
    if rebuild:
        vc = manager()
    await engine.clear_context(context_id="job", session_id=sid)
    if append:
        await public.add_messages(UserMessage(content="NEW"))
    commits.append(await vc.commit("after"))
    after_commit = commits[-1]

    restored_before = await manager().restore(before_commit)
    restored_after = await manager().restore(after_commit)
    forked_mgr = manager()
    fork_res = await forked_mgr.fork(at=after_commit)
    fork_sid = fork_res.session.get_session_id()
    fork_ctx = sorted(engine.list_context_ids(fork_sid))

    snapshot = await JsonlBackend(sid, root).latest_snapshot()
    return {
        "rebuild": rebuild,
        "append": append,
        "noop": noop,
        "unique_commits": len(set(commits)),
        "event": vc.current_head().event_id,
        "snapshot_at": snapshot.event_id_high if snapshot else None,
        "live": sorted(engine.list_context_ids(sid)),
        "restored_before": sorted(restored_before["context"]),
        "restored_after": sorted(restored_after["context"]),
        "forked_after": fork_ctx,
    }

async def main():
    with tempfile.TemporaryDirectory() as folder:
        rows = []
        for idx, args in enumerate([(False, True, False), (True, True, False), (False, True, True), (False, False, False)]):
            rows.append(await trial(Path(folder) / str(idx), *args))
        print("__JSON__" + json.dumps({"mode": mode, "openjiuwen": version("openjiuwen"), "cases": rows}))

asyncio.run(main())
"""


def run_mode(mode: str) -> dict:
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", RUNNER_CODE, mode],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"{mode} failed (rc={proc.returncode}): {proc.stderr[-1000:]}")
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith("__JSON__"):
            return json.loads(line[len("__JSON__") :])
    raise RuntimeError(f"{mode} produced no JSON output: {proc.stdout[-500:]}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    output = parser.parse_args().output
    before = run_mode("unpatched")
    after = run_mode("patched")
    before_failures = [c for c in before["cases"] if c["restored_after"] != ["public"]]
    after_failures = [
        c for c in after["cases"]
        if c["restored_before"] != ["job", "public"]
        or c["restored_after"] != ["public"]
        or c["forked_after"] != ["public"]
    ]
    report = {
        "before_unpatched": before,
        "after_patched": after,
        "before_reproduced_count": len(before_failures),
        "after_failure_count": len(after_failures),
        "verified": len(before_failures) >= 1 and len(after_failures) == 0,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
