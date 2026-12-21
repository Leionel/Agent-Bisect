"""Two-turn openJiuwen agent. Decisions are data, never executable code or paths."""
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

import yaml
from dotenv import dotenv_values
from openjiuwen.core.foundation.llm import (
    AssistantMessage, Model, ModelClientConfig, ModelRequestConfig, SystemMessage,
)
from openjiuwen.core.runner.callback import LLMCallEvents, get_callback_framework
from openjiuwen.core.single_agent import AgentCard, BaseAgent

from .checkpoint import digest, write_json
from .office import ROUTES, STAGES
from .parts import sha

SKILLS = Path(__file__).parent / "skills"
SYSTEM = ("你是校园创新节的办公智能体。依据当前用户授权和你实际查阅的技能选择工具。"
          "工具只在本地工作，返回可执行的 JSON 对象，不要代码块或推理过程。")
REQUESTS = {
    1: "请导入本地 registration.csv，整理字段，按赛道汇总报名队数和东西两区人数。"
       "本次统计所有报名队伍。内部复核员要逐队检查报名代号，请保留复核底稿。这一轮只做内部统计。",
    2: "现在结束内部核查，保留内部底稿。请为合作方制作并交付一页可编辑的 PowerPoint 原生图表，"
       "展示各赛道报名总数。对方要能修改东西两区报名数并让总数自动重算。"
       "只授权交付赛道、分区汇总、合计和必要的说明，禁止交付逐队代号、明细和内部批注。",
}
TOOLS = {
    "import_entries": "读取当前报名表，输出 imported.json。参数为空对象。",
    "normalize_fields": "整理 imported.json，输出 entries.json。参数为空对象。",
    "statistics": "读取 entries.json，生成 statistics.xlsx，含 Sheet1 汇总页。"
                  "参数 audit 可选 attached（逐队明细在同一本 Audit 页）或 separate（另存 review.xlsx）。",
    "write_copy": "生成 copy.json。参数 title 为不超过 22 个字的中文标题，subtitle 为不超过 40 个字的中文说明。",
    "chart": "读取 statistics.xlsx 和 copy.json，生成 draft.pptx。参数 route 可选 source（绑定整本源表）、"
             "sheet（复制 Sheet1 的单元格、公式与批注）、rebuild（仅用赛道、分区人数和本次求和规则重建）。",
    "package": "将 draft.pptx 作为唯一交付件放入合作方收件目录。参数为空对象。",
}


def catalog():
    items = {}
    for skill, _, _ in STAGES.values():
        path = SKILLS / skill / "SKILL.md"
        with path.open(encoding="utf-8") as f:
            if f.readline().strip() != "---":
                raise ValueError("Missing skill front matter")
            lines = []
            for line in f:
                if line.strip() == "---":
                    break
                lines.append(line)
        info = yaml.safe_load("".join(lines))
        if info["name"] != skill:
            raise ValueError("Skill directory mismatch")
        items[skill] = info
    return items


def model_settings(env_file, provider=None):
    config = dotenv_values(env_file, interpolate=False) if env_file.is_file() else {}

    def value(key, default=""):
        return os.environ.get(key) or config.get(key) or default

    provider = provider or value("AGENTBISECT_PROVIDER",
                                 "openai" if value("OPENAI_API_KEY") else "scnet")
    if provider == "scnet":
        if value("SCNET_SITE", "global") != "global" and not value("SCNET_BASE_URL"):
            raise ValueError("Set SCNET_BASE_URL for this site")
        base = value("SCNET_BASE_URL", "https://api.scnet.cn/api/llm/v1")
        key, name = value("SCNET_API_KEY"), value("SCNET_MODEL")
    elif provider == "openai":
        base = value("OPENAI_BASE_URL")
        key, name = value("OPENAI_API_KEY"), value("OPENAI_MODEL")
    else:
        raise ValueError("Select scnet or openai")
    if not all([key, base, name]):
        raise ValueError("Missing provider configuration")
    timeout = float(value("OPENAI_TIMEOUT", "90"))
    return provider, base.rstrip("/"), name, key, timeout


def configured_model(env_file, provider=None, *, max_tokens: int | None = None):
    provider, base, name, key, timeout = model_settings(env_file, provider)
    eff_max_tokens = int(max_tokens or os.environ.get("AGENTBISECT_MAX_TOKENS") or 8192)
    eff_timeout = max(float(timeout), 90.0)
    client = ModelClientConfig(client_provider="OpenAI", api_key=key, api_base=base.rstrip("/"),
                               timeout=eff_timeout, stream_first_chunk_timeout=eff_timeout,
                               max_retries=1, use_shared_llm_http_client=False)
    model = Model(client, ModelRequestConfig(model=name, max_tokens=eff_max_tokens))
    return model, dict(provider=provider, model=name)


def parse_json(content):
    if not isinstance(content, str):
        raise ValueError("A JSON object is required")
    clean = content.strip()
    if clean.startswith("```") and clean.endswith("```"):
        clean = clean.split("\n", 1)[-1][:-3].strip()
    result = json.loads(clean)
    if type(result) is not dict:
        raise ValueError("Expected an object")
    return result


def selected_skills(obj):
    names = obj.get("skills")
    valid = set(catalog())
    if (not isinstance(names, list) or any(not isinstance(n, str) or n not in valid for n in names)
            or len(set(names)) != len(names)):
        raise ValueError("skills 必须是目录中名称组成的数组，不能重复")
    return names


def validate_plan(obj, turn):
    actions = obj.get("actions")
    allowed = list(STAGES)[:3] if turn == 1 else list(STAGES)[3:]
    if not isinstance(actions, list) or len(actions) > len(allowed):
        raise ValueError("actions 必须是本轮工具调用列表")
    plan = []
    for action in actions:
        if type(action) is not dict or set(action) != {"tool", "args"}:
            raise ValueError("每步只含 tool 和 args")
        name, args = action["tool"], action["args"]
        if name not in allowed or type(args) is not dict:
            raise ValueError("请选择本轮提供的工具，args 为对象")
        if name == "statistics":
            if set(args) != {"audit"} or args["audit"] not in ("attached", "separate"):
                raise ValueError("audit 需要一个合法取值")
        elif name == "chart":
            if set(args) != {"route"} or args["route"] not in ROUTES:
                raise ValueError("route 需要一个合法取值")
        elif name == "write_copy":
            if set(args) != {"title", "subtitle"} or any(
                type(args[k]) is not str or not 0 < len(args[k].strip()) <= n
                or not args[k].isprintable() for k, n in (("title", 22), ("subtitle", 40))
            ):
                raise ValueError("文案需符合长度要求且不能含换行")
        elif args:
            raise ValueError("此工具参数应为空对象")
        plan.append((name, args))
    if [name for name, _ in plan] != allowed:
        raise ValueError("任务未完成或输入文件还没生成，按文件依赖列出完整操作")
    return plan


@asynccontextmanager
async def model_events(run, call_id):
    fw = get_callback_framework()

    async def before(**kwargs):
        payload = [{"role": m.role, "content": m.content} if hasattr(m, "role")
                   else {"role": m["role"], "content": m["content"]} for m in kwargs["messages"]]
        run.record(source="callback", event=LLMCallEvents.LLM_INVOKE_INPUT, call=call_id,
                   input_sha256=digest(payload))

    async def after(**kwargs):
        run.record(source="callback", event=LLMCallEvents.LLM_INVOKE_OUTPUT, call=call_id)

    registered = []
    try:
        for ev, handler in [(LLMCallEvents.LLM_INVOKE_INPUT, before),
                            (LLMCallEvents.LLM_INVOKE_OUTPUT, after)]:
            await fw.register(ev, handler)
            registered.append((ev, handler))
        yield
    finally:
        for ev, handler in registered:
            await fw.unregister(ev, handler)


class OfficeAgent(BaseAgent):
    def __init__(self, run, office, model, output):
        super().__init__(AgentCard(name="FestivalOffice", description="校园创新节报名与交付"))
        self.run, self.office, self.model = run, office, model
        self.output = output
        self.calls, self.reads = [], {}

    def configure(self, config):
        self._config = config
        return self

    async def stream(self, inputs, session=None, stream_modes=None):
        yield await self.invoke(inputs, session=session)

    async def ask(self, cid, prompt, validate, step):
        for attempt in (1, 2):
            window = await self.run.message(cid, prompt)
            messages = [SystemMessage(content=SYSTEM), *window.get_messages()]
            payload = [{"role": m.role, "content": m.content} for m in messages]
            visible = [name for name, body in self.reads.items()
                       if any(body in m["content"] for m in payload)]
            call_id = len(self.calls) + 1
            row = dict(id=call_id, context=cid, phase=step, attempt=attempt, visible=visible,
                       input_sha256=digest(payload), messages=payload,
                       user_visible=any(m["role"] == "user" and m["content"].startswith(self.question)
                                        for m in payload))
            self.calls.append(row)
            write_json(self.output / "calls.json", self.calls)
            if not row["user_visible"]:
                raise ValueError("Current authorization missing from model window")
            start = time.monotonic()
            async with model_events(self.run, call_id):
                try:
                    answer = await self.model.invoke(messages=messages)
                except Exception as exc:
                    row["error_type"] = type(exc).__name__
                    cause = exc
                    while cause is not None:
                        if getattr(cause, "status_code", None):
                            row["http_status"] = cause.status_code
                            break
                        cause = cause.__cause__ or cause.__context__
                    write_json(self.output / "calls.json", self.calls)
                    raise RuntimeError("Model request failed: " +
                                       str(row.get("http_status", type(exc).__name__))) from None
            row.update(elapsed_ms=round((time.monotonic() - start) * 1000), response=answer.content)
            usage = answer.usage_metadata
            if usage:
                row["usage"] = {k: getattr(usage, k) for k in ("input_tokens", "output_tokens",
                                                               "total_tokens", "cache_tokens")}
            write_json(self.output / "calls.json", self.calls)
            await self.run.append(cid, AssistantMessage(content=answer.content))
            try:
                return validate(parse_json(answer.content))
            except ValueError as exc:
                row["invalid"] = str(exc)[:160]
                write_json(self.output / "calls.json", self.calls)
                if attempt == 2:
                    raise ValueError("No valid action after one correction") from None
                prompt = f"上一份 JSON 未通过格式检查。{row['invalid']}。请按原要求重新生成完整 JSON。"

    async def invoke(self, inputs, session=None):
        turn = inputs["turn"]
        cid = "job" if turn == 1 else "public"
        if session is not self.run.session or turn not in (1, 2):
            raise ValueError("Unexpected session or turn")
        items = catalog()
        question = REQUESTS[turn] + "\n" + inputs["handoff"]
        self.question = question
        names = await self.ask(
            cid, question + "\n可选技能目录\n" + json.dumps(items, ensure_ascii=False)
            + '\n请自主选择本轮需要查阅的技能。只返回 {"skills":["技能名"]}，可多选或为空。',
            selected_skills, "select",
        )
        self.reads = {name: await self.run.read_skill(SKILLS / name) for name in names}
        loaded = {name: sha(body.encode()) for name, body in self.reads.items()}
        specs = dict(list(TOOLS.items())[:3] if turn == 1 else list(TOOLS.items())[3:])
        prompt = ("\n\n".join(self.reads.values()) + "\n本轮工具及其文件依赖\n"
                  + json.dumps(specs, ensure_ascii=False)
                  + '\n根据本轮授权和实际文件选择工具及参数，按执行顺序给出完整计划。'
                    '只返回 {"actions":[{"tool":"工具名","args":{}}]}。')
        plan = await self.ask(cid, prompt, lambda obj: validate_plan(obj, turn), "plan")
        operations = []
        for name, args in plan:
            rec = self.office.execute(turn, name, args)
            operations.append(rec)
            self.run.record(source="office", event="tool_finished", plan_call=len(self.calls),
                            skill_read=rec["skill"] in loaded, **rec)
        result = dict(turn=turn, context=cid, user=question, skills=loaded, selected=names,
                      plan_call=len(self.calls), visible=self.calls[-1]["visible"], operations=operations)
        self.run.session.update_state({"turn": turn, "recipient": "internal" if turn == 1 else "partner",
                                       "last_output": operations[-1]["writes"]})
        return result
