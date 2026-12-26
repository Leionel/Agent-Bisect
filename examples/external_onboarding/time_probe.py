"""Stdlib stdio client for a Time Server installed separately from the verifier."""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import threading


def server(project):
    return [os.environ["MCP_SERVER_PYTHON"], "-I", "-B", "-c",
            "import sys; sys.path.insert(0,sys.argv.pop(1));from mcp_server_time import main; main()",
            str(project / "src"), "--local-timezone", (project / "timezone.txt").read_text("utf8").strip()]


def probe(command):
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                          encoding="utf8") as child:
        timer = threading.Timer(60, child.kill)
        timer.start()

        def rpc(method, params, ident=None):
            request = {"jsonrpc": "2.0", "method": method, "params": params}
            if ident is not None:
                request["id"] = ident
            child.stdin.write(json.dumps(request) + "\n")
            child.stdin.flush()
            if ident is not None:
                for line in child.stdout:
                    reply = json.loads(line)
                    if reply.get("id") == ident:
                        return reply
                raise RuntimeError("Time Server closed before replying")

        try:
            rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                               "clientInfo": {"name": "clock", "version": "1"}}, 1)["result"]
            rpc("notifications/initialized", {})
            tools = rpc("tools/list", {}, 2)["result"]["tools"]
            response = rpc("tools/call", {"name": "convert_time", "arguments": {
                "source_timezone": "UTC", "time": "09:20", "target_timezone": "Asia/Tokyo"}}, 3)
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                raise
            finally:
                timer.cancel()
        if child.returncode:
            raise RuntimeError(f"Server exited with {child.returncode}")

    if response.get("error"):
        return {"tools": sorted(t["name"] for t in tools), "error": response["error"]["code"]}
    result = json.loads(response["result"]["content"][0]["text"])
    defaults = {}
    for tool in tools:
        props = tool["inputSchema"]["properties"]
        descriptions = [p.get("description", "") for k, p in props.items() if "timezone" in k]
        defaults[tool["name"]] = bool(descriptions) and all("Use 'UTC' as local timezone" in x for x in descriptions)
    return {"utc_defaults": defaults, "tokyo": datetime.fromisoformat(result["target"]["datetime"]).strftime("%H:%M")}


if __name__ == "__main__":
    print(json.dumps(probe([*sys.argv[1:], *server(Path.cwd())]), sort_keys=True))
