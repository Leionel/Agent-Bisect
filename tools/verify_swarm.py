"""Exercise real JiuwenSwarm backend loaders without starting a gateway or UI."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from zipfile import ZipFile


async def verify(args):
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    root = out/"host"
    root.mkdir()
    os.environ.update(USERPROFILE=str(root), HOME=str(root))
    os.chdir(root)
    sys.path[:0] = [str(p) for p in args.host_path]
    from jiuwenswarm.common.mcp_package_manifest import load_mcp_package
    from jiuwenswarm.common.mcp_config import build_mcp_server_config, fetch_mcp_tools_via_temp_connection
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager, parse_skill_frontmatter
    from openjiuwen.core.runner.resources_manager.tool_manager import ToolMgr
    from agentbisect.jiuwen import Runtime
    import yaml

    with ZipFile(args.connector) as z:
        z.extractall(root/"packages")
    pkg = load_mcp_package(root/"packages"/"agentbisect", expected_id="agentbisect")
    assert pkg.integration_type == "stdio-mcp"
    entry = dict(name=pkg.server_name, enabled=True, transport="stdio",
                 command=str(Path(sys.executable).with_name(pkg.server_config["command"]+".exe")),
                 args=[*pkg.server_config["args"],"--output", str(out/"runs")], timeout_s=300)
    assert Path(entry["command"]).is_file()
    config = out/"config.yaml"
    config.write_text(yaml.safe_dump(dict(mcp=dict(servers=[entry])),sort_keys=False),encoding="utf8")
    entry = yaml.safe_load(config.read_text(encoding="utf8"))["mcp"]["servers"][0]
    manager = SkillManager(workspace_dir=str(root/"workspace"),persist_skills_state=False)
    directory = manager._skills_dir / args.skill.name
    shutil.copytree(args.skill,directory)
    text = (directory/"SKILL.md").read_text(encoding="utf8")
    meta,_ = parse_skill_frontmatter(text)
    assert meta["name"] == args.skill.name
    listed = await manager.handle_skills_list({"refresh_marketplaces":False})
    assert any(s.get("name")==args.skill.name for s in listed["skills"])
    rt = Runtime.new(root/"vcs")
    assert await rt.read_skill(directory) == text
    cards = await fetch_mcp_tools_via_temp_connection(entry)
    tools = sorted(c["name"] for c in cards)
    print("tools",tools,flush=True)
    assert tools == ["export_regression","inspect_receipts","replay_ticket"]
    client = ToolMgr._create_client(build_mcp_server_config(entry))
    assert await client.connect()
    async def call(name, params):
        response = await client.call_tool(name,params)
        if getattr(response,"success",True) is False:
            raise RuntimeError("Connector returned a tool error: "+name)
        if isinstance(response,list):
            response = response[0]
        return json.loads(response) if isinstance(response,str) else response
    try:
        if args.live_env:
            from agentbisect.agent import configured_model
            from openjiuwen.core.foundation.tool.schema import ToolInfo
            from openjiuwen.core.foundation.llm.schema.message import SystemMessage, UserMessage, ToolMessage
            model, info = configured_model(args.live_env, "openai")
            query = ("一条工单的客户通知已通过预检，但提交前用户撤销了通知。"
                     "请用本地模拟复现，比较按正文去重和按授权核验的实际写入。"
                     "另一张工单的通知有没有被误伤？只依据工具读数回答。")
            history = [SystemMessage(content=text), UserMessage(content=query)]
            tools_info = [ToolInfo(**{k:c[k] for k in ("name","description","parameters")}) for c in cards]
            request = await model.invoke(messages=history,tools=tools_info)
            actions = request.tool_calls or []
            if not 1 <= len(actions) <= 5 or any(a.name!="replay_ticket" for a in actions):
                raise ValueError("Expected bounded sandbox calls")
            history.append(request)
            calls = []
            for action in actions:
                params = json.loads(action.arguments)
                observation = await call(action.name,params)
                calls.append(dict(tool=action.name,arguments=params,evidence=observation))
                history.append(ToolMessage(tool_call_id=action.id,content=json.dumps(observation)))
            if not any(c["arguments"] == {"case":"late_revoke"} for c in calls):
                raise ValueError("Model omitted the requested reproduction")
            final = await model.invoke(messages=history)
            record = dict(model=info,query=query,calls=calls,answer=final.content,
                          tokens=[m.usage_metadata.total_tokens if m.usage_metadata else None
                                  for m in (request,final)])
            (out/"conversation.json").write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding="utf8")
        receipts = await call("inspect_receipts", dict(rows=[
            dict(intent="T17/note", active=True, authorized_version=1, current_version=1, committed=None),
            dict(intent="T17/notice", active=False, authorized_version=1, current_version=2, committed=0)]))
        assert [a["decision"] for a in receipts["findings"]]==["defer","block_stale_grant"]
        trials = {}
        for condition in ("before","after","second","late_revoke","race"):
            replay = await call("replay_ticket",dict(case=condition))
            assert not replay["trials"][-1]["issues"]
            trials[condition]=replay["trials"]
        assert "duplicate" in trials["after"][0]["issues"]
        assert "missing" in trials["second"][2]["issues"]
        assert "unauthorized" in trials["late_revoke"][2]["issues"]
        result = await call("export_regression", {})
        assert result["regression"] == "passed" and result["approval"]=="draft"
        assert hashlib.sha256(Path(result["archive"]).read_bytes()).hexdigest()==result["sha256"]
        assert Path(result["report"]).is_file()
    finally:
        await client.disconnect()
    record=dict(passed=True,package=pkg.package_id,version=pkg.version,tools=tools,
                skill=meta["name"],skill_reads=rt.events,receipts=receipts,trials=trials,result=result)
    (out/"host.json").write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding="utf8")
    print("VERIFIED", result["sha256"])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--live-env",type=lambda p:Path(p).resolve(strict=True))
    for name in ("connector","skill","output"):
        parser.add_argument("--"+name,type=lambda p:Path(p).resolve(),required=True)
    parser.add_argument("--host-path",action="append",type=lambda p:Path(p).resolve(strict=True),required=True)
    asyncio.run(verify(parser.parse_args()))
