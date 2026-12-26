"""Build local Hub archives, test the advertised stdio command and validate Swarm Skill."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

import yaml

from day5_common import ROOT, save
from agentbisect.artifacts import inspect_container
from agentbisect.mcp_audit import probe_stdio_mcp_tools
from agentbisect.sanitize import scan_for_secrets


def package(folder, files, out):
    path = out / f"{folder.name}-0.9.0.zip"
    with ZipFile(path, "w") as z:
        for name in files:
            data = (folder / name).read_bytes()
            if not name.endswith(".png") and scan_for_secrets(data.decode()):
                raise ValueError(f"redaction required in {name}")
            z.writestr(
                ZipInfo(folder.name + "/" + name), data, compress_type=ZIP_DEFLATED
            )
    with ZipFile(path) as z:
        if z.testzip() or any(
            z.read(folder.name + "/" + f) != (folder / f).read_bytes() for f in files
        ):
            raise ValueError("archive mismatch")
    audit = inspect_container(
        path, forbidden_patterns=[r"(?i)[a-z]:[\\/]Users[\\/]", r"/home/"]
    )
    if audit["pattern_hits"] or audit["uninspected"]:
        raise ValueError("archive has uninspected or private content")
    return {"archive": path.name, "sha256": audit["sha256"], "members": list(files)}


def verify(out, validator):
    out.mkdir(parents=True, exist_ok=True)
    skill = ROOT / "src/agentbisect/skills"
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-X",
            "utf8",
            str(validator.resolve()),
            str(skill / "counterfactual-bug-hunt"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    if "[PASS] 0 warning(s), 0 error(s)." not in proc.stdout + proc.stderr:
        raise ValueError("unexpected validator result")
    evidence = {
        "validator": validator.name,
        "validator_sha256": hashlib.sha256(validator.read_bytes()).hexdigest(),
        "stdout": proc.stdout,
        "stderr": proc.stderr,
        "exit": proc.returncode,
        "skills": [],
    }
    for name in ("dreaming-memory-guard", "mcp-supply-chain-guard"):
        text = (skill / name / "SKILL.md").read_text(encoding="utf-8")
        meta = yaml.safe_load(text.split("---", 2)[1])
        if (
            meta["name"] != name
            or meta["version"] != "0.9.0"
            or not meta["description"].strip()
        ):
            raise ValueError("invalid Skill metadata")
        evidence["skills"].append(package(skill / name, ["SKILL.md"], out))
    hub = ROOT / "hub/agentbisect"
    result = package(hub, ["manifest.json", "mcp.json", "icon.png", "README.md"], out)
    with ZipFile(out / result["archive"]) as z:
        manifest = json.loads(z.read("agentbisect/manifest.json"))
        server = json.loads(z.read("agentbisect/mcp.json"))["mcpServers"]["agentbisect"]
    if (
        manifest["version"],
        manifest["package_type"],
        server["command"],
        server["args"],
    ) != ("0.9.0", "mcp", "agentbisect-mcp", ["--universal"]):
        raise ValueError("unexpected Hub metadata")
    exe = Path(sys.executable).with_name(
        server["command"] + Path(sys.executable).suffix
    )
    with tempfile.TemporaryDirectory() as tmp:
        tools = probe_stdio_mcp_tools([str(exe), *server["args"]], cwd=tmp, timeout=90)[
            "tools"
        ]
    names = sorted(t["name"] for t in tools)
    if len(names) != 12 or len(set(names)) != 12:
        raise ValueError("expected 12 unique tools")
    evidence["mcp"] = {
        **result,
        "tools": names,
        "scope": "installed local command, initialize and tools/list",
    }
    save(out / "assets.json", evidence)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--validator", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    verify(args.out, args.validator)
