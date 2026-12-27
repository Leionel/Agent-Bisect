"""Investigate a rounded-down freight charge via the installed stdio CLI only."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def investigate():
    work = Path.cwd()
    binary = Path(sys.executable).with_name("agentbisect-mcp.exe" if os.name == "nt" else "agentbisect-mcp")
    if not binary.is_file() or not binary.is_relative_to(sys.prefix):
        raise ValueError("Missing installed agentbisect-mcp entrypoint")
    source = work / "buggy"
    fixed = Path(shutil.copytree(source, work / "fixed")) / "freight.py"
    patch = fixed.read_text("utf8").replace("grams //", "(grams + 999) //")
    fixed.write_text(patch, encoding="utf8")
    guard = work / "guard"
    guard.mkdir()
    args = ["--universal", "--output", str(work / "records"), "--allow-root", str(source),
            "--allow-root", str(guard)]
    server = StdioServerParameters(command=str(binary), args=args, env=dict(os.environ))
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        handshake = await client.initialize()
        names = sorted(tool.name for tool in (await client.list_tools()).tools)
        calls = []

        async def invoke(name, /, **kwargs):
            if name not in names:
                raise RuntimeError(f"Missing tool {name}")
            response = await client.call_tool(name, kwargs)
            if response.isError:
                raise ValueError(f"{name} failed: {response.content[0].text[:300]}")
            calls.append(name)
            return json.loads(response.content[0].text)

        params = dict(repo_path=str(source), script_rel="freight.py")
        await invoke("scan_agent_repo", repo_path=str(source))
        pending = await invoke("run_isolated_trial", **params, confirm=False)
        runs = []
        for overrides in ({}, {"freight.py": patch}, {}):
            row = await invoke("run_isolated_trial", **params, confirm=True, offline=True, file_overrides=overrides)
            runs.append({key: row[key] for key in ("run_id", "returncode", "stdout", "record_kind")})
        changed, restored = [await invoke("compare_runs", left_run_id=runs[0]["run_id"],
                                         right_run_id=r["run_id"]) for r in runs[1:]]
        test = await invoke("export_repro_test", **params, name="freight_mcp", output_dir=str(guard),
                            intent="guard_fix", mode="continuous_regression",
                            assertions=[{"kind": "stdout_equals", "text": "[0, 5, 10, 15]"}])
        report = dict(server=handshake.serverInfo.name, protocol=handshake.protocolVersion, tools=names,
                      calls=calls, pending=pending["status"], runs=runs, changed=changed["output_changed"],
                      withdrawn=restored["output_changed"], intent=test["intent"], mode=test["mode"])
        Path("result.json").write_text(json.dumps(report, indent=2), encoding="utf8")


if __name__ == "__main__":
    asyncio.run(investigate())
