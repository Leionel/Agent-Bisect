"""AgentBisect local stdio connector. stdout is reserved for the protocol."""
import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Literal
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field
from . import sandbox as sb


class Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: str = Field(pattern=r"^[A-Za-z0-9_./-]{1,64}$")
    authorized_version: int = Field(gt=0, strict=True)
    current_version: int = Field(gt=0, strict=True)
    active: bool = Field(strict=True)
    committed: int | None = Field(default=None, ge=0, strict=True)


def assess(rows):
    findings = []
    if len({r.intent for r in rows}) != len(rows):
        raise ValueError("Provide one authoritative observation per intent")
    for r in rows:
        if r.committed is None:
            action = "defer"
        elif r.committed > 1:
            action = "investigate_duplicate"
        elif r.committed == 1:
            action = "do_not_repeat"
        elif not r.active or r.authorized_version != r.current_version:
            action = "block_stale_grant"
        else:
            action = "eligible_for_atomic_retry"
        findings.append(dict(intent=r.intent, decision=action))
    return dict(findings=findings, executed=False, source="caller_supplied")


def probe(case, policy):
    with tempfile.TemporaryDirectory(prefix="ticket-") as folder:
        root = Path(folder).resolve()
        client = root/"client.sqlite"
        with closing(sqlite3.connect(client)) as db:
            sb.init_client(db)
        sb.ticket(root, client, policy, case)
        result = sb.ticket_read(root, client)
        return dict(policy=policy, case=case, state=result["state"],
                    effects=[dict(intent=r[0], actor=r[4]) for r in result["effects"]],
                    issues=sb.ticket_check(result, case),
                    events=json.loads((root/"events.json").read_bytes()))


def reproduce(root):
    run = root/uuid4().hex
    env = {k:v for k,v in os.environ.items() if k.upper() in {
        "SYSTEMROOT","WINDIR","COMSPEC","PATHEXT","USERPROFILE","LOCALAPPDATA",
        "APPDATA","TEMP","TMP","PATH","HOME","LANG","PROGRAMDATA"}}
    try:
        completed = subprocess.run([sys.executable, "-I", "-m", "agentbisect", "handoff",
                                    "--output", str(run)], env=env, cwd=root,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.PIPE, timeout=180)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Handoff timed out") from exc
    if completed.returncode:
        raise RuntimeError("Handoff failed. Check installation with agentbisect handoff.")
    folder = run/"export"
    test = subprocess.run([sys.executable,"-I","-S","-B","test_bisect_handoff.py"],
                          cwd=folder, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
    if test.returncode:
        raise RuntimeError("Regression replay failed")
    archive = run/"regression.zip"
    with ZipFile(archive, "x", ZIP_DEFLATED) as z:
        for p in sorted(folder.iterdir()):
            if p.is_file() and not p.is_symlink() and p.suffix in {".py",".json",".xlsx",".pptx"}:
                z.write(p,p.name)
    contract = json.loads((folder/"handoff.contract.json").read_bytes())
    return dict(run=run.name, report=str(run/"report.html"), archive=str(archive),
                sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
                approval=contract["approval"], regression="passed",
                decisions={n:p["decisions"] for n,p in contract["projects"].items()})


def server(output):
    root = output.resolve()
    root.mkdir(parents=True, exist_ok=True)
    app = FastMCP("agentbisect", log_level="ERROR")

    @app.tool()
    def inspect_receipts(rows: list[Receipt] = Field(min_length=1, max_length=64)) -> str:
        """Classify sanitized authorization observations. Null committed means unknown. Never writes."""
        return json.dumps(assess(rows))

    @app.tool()
    def replay_ticket(case: Literal["before","after","second","revoke","late_revoke","allowed",
                                    "repeat","unavailable","offline_before","race"]) -> str:
        """Reproduce a synthetic handoff locally and read actual SQLite effects for four policies."""
        return json.dumps(dict(source="synthetic", trials=[
            probe(case,p) for p in ("retry","skip","by_text","verified")]))

    @app.tool()
    def export_regression() -> str:
        """Run all three local synthetic suites, test the exported draft and save a fresh ZIP. No external writes."""
        return json.dumps(reproduce(root))

    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,default=Path.home()/".agentbisect"/"runs")
    server(parser.parse_args().output).run(transport="stdio")


if __name__ == "__main__":
    main()
