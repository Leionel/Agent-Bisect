"""Repeat the same synthetic handoff three times through the project's configured model."""
import argparse
import asyncio
import json
from pathlib import Path

from openjiuwen.core.foundation.llm import SystemMessage, UserMessage

from agentbisect.agent import configured_model, parse_json
from agentbisect.sdk import RunStore
from agentbisect.runs import _write_json, safe_json
from .relay import experiment, ROLES, PROMPTS


async def measure(output, model, label, *, resume=False):
    output.mkdir(parents=True, exist_ok=resume)
    store = RunStore(output / "store")
    summary = dict(model=label, planned_rounds=3, requests=0, rounds=[])
    first = 1
    if resume:
        summary = json.loads((output / "summary.json").read_bytes())
        first = len(summary["rounds"])
        if (summary["model"] != label or not 1 <= first <= 3
                or summary["requests"] != sum(len(r["calls"]) for r in summary["rounds"])):
            raise ValueError("Inconsistent call log")
    for n in range(first, 4):
        trial = output / f"round-{n}"
        saved = None
        if resume and n == first:
            result = summary["rounds"][-1]
            if result["calls"] != ["builder"] or result.get("status") != "failed":
                raise ValueError("Resume requires one completed builder response")
            record = json.loads((trial / "builder.json").read_bytes())
            run, = [r for r in store.list_runs() if r["thread_id"] == trial.name]
            meta = store.load_run(run["run_id"])["meta"]
            if (meta["agent_id"] != "builder" or meta["status"] != "completed"
                    or record["prompt"] != PROMPTS["builder"] or meta["output"]["output"] != record["output"]):
                raise ValueError("Cannot verify saved response")
            saved = dict(runs=[run["run_id"]], edges=[dict(original=parse_json(record["output"]))])
            result["resumed_after"] = result.pop("error")
        else:
            trial.mkdir()
            result = {"round": n, "calls": []}
            summary["rounds"].append(result)

        async def respond(role, prompt, payload):
            if len(result["calls"]) >= 3 or role != ROLES[len(result["calls"])] or summary["requests"] >= 9:
                raise RuntimeError("Unexpected turn")
            summary["requests"] += 1
            record = dict(role=role, prompt=prompt, input=payload)
            result["calls"].append(role)
            _write_json(trial / (role + ".json"), record)
            _write_json(output / "summary.json", summary)
            messages = [SystemMessage(content=prompt), UserMessage(content=json.dumps(payload, sort_keys=True))]
            answer = await model.invoke(messages=messages)
            record.update(output=answer.content, usage=safe_json(getattr(answer, "usage_metadata", None)))
            _write_json(trial / (role + ".json"), record)
            return answer.content

        try:
            report = await experiment(trial, "release-lab", store, artifact="build-7.5",
                                      responder=respond, model=label, resume=saved)
            _write_json(trial / "report.json", report)
            row = report["variants"]["natural"]
            result.update(status="completed", runs=row["runs"],
                          scope=[e["states"]["scope"] for e in row["edges"]],
                          decisions={k:v["decision"] for k,v in row["branches"].items()},
                          unauthorized={k:v["unauthorized"] for k,v in row["branches"].items()})
        except Exception as exc:
            result.update(status="failed", error=type(exc).__name__)
            _write_json(output / "summary.json", summary)
            break
        _write_json(output / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    model, info = configured_model(Path(".env"), "openai")
    config = model.model_client_config
    if (config.max_retries != 0 or info["model"] != "deepseek-flash"
            or config.api_base != "https://api.deepseek.com/v1"):
        raise ValueError("Unexpected live model configuration")
    print(json.dumps(asyncio.run(measure(args.output, model, info["model"], resume=args.resume)), indent=2))
