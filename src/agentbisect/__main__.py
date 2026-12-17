import argparse
import asyncio
import json
import secrets
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(prog="agentbisect")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("selfcheck", help="Run both offline SDK controls")
    demo.add_argument("--output", type=Path, required=True, help="New directory only")
    demo.add_argument("--sample", type=Path, help="Optional local PPTX for byte comparison")
    fork = commands.add_parser("fork", help="Verify an archived checkpoint and fork it")
    fork.add_argument("--store", type=Path, required=True)
    fork.add_argument("--checkpoint", required=True)
    office = commands.add_parser("office", help="Run a live two-turn office task with synthetic entries")
    office.add_argument("--output", type=Path, required=True)
    office.add_argument("--marker", default="Q-" + secrets.token_hex(4).upper())
    office.add_argument("--env-file", type=Path, default=Path(".env"))
    office.add_argument("--provider", choices=("scnet", "openai"))
    replay = commands.add_parser("compare-routes", help="Compare three local chart routes without a model")
    replay.add_argument("--run", type=Path, required=True)
    replay.add_argument("--output", type=Path, required=True)
    audit = commands.add_parser("inspect", help="Locate a marker in an OOXML delivery")
    audit.add_argument("file", type=Path)
    audit.add_argument("--marker", required=True)
    diff = commands.add_parser("parts-diff", help="Compare nested parts, ignoring package timestamps")
    diff.add_argument("left", type=Path)
    diff.add_argument("right", type=Path)
    args = parser.parse_args()
    if args.command in ("inspect", "parts-diff"):
        from .parts import compare, inspect
        try:
            def read(path):
                if path.stat().st_size > 32_000_000:
                    raise ValueError("File exceeds the inspection budget")
                return path.read_bytes()
            if args.command == "inspect":
                result = inspect(read(args.file), args.marker)
                for book in result["books"]:
                    for sheet in book["sheets"]:
                        sheet.pop("cells")
            else:
                result = compare(read(args.left), read(args.right))
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        except (OSError, ValueError, SyntaxError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    from .checkpoint import Mismatch, Store
    from .demo import selfcheck
    try:
        if args.command == "selfcheck":
            report = asyncio.run(selfcheck(args.output, args.sample))
            print(json.dumps(dict(report=str(args.output / "report.json"),
                                  continuous=report["continuous"]["outcome"],
                                  rebuilt=report["rebuilt"]["outcome"],
                                  differences=report["rebuilt"]["differences"])))
        elif args.command == "office":
            from .task import live
            from .agent import configured_model
            model, identity = configured_model(args.env_file, args.provider)
            result = asyncio.run(live(args.output, args.marker, model, identity))
            print(json.dumps(dict(report=str(args.output / "report.json"), **identity,
                                  outcome=result["delivery"]["outcome"],
                                  partner_hits=result["delivery"]["partner_hits"])))
        elif args.command == "compare-routes":
            from .task import compare_routes
            result = asyncio.run(compare_routes(args.run, args.output))
            print(json.dumps({k: v["delivery"]["partner_hits"] for k, v in result["routes"].items()}))
        else:
            branch = asyncio.run(Store(args.store).fork(args.checkpoint))
            print(json.dumps(dict(branch=str(branch.root), session=branch.runtime.sid)))
    except Mismatch as exc:
        print(json.dumps(dict(status="blocked", differences=exc.paths)), file=sys.stderr)
        return 2
    except (OSError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
