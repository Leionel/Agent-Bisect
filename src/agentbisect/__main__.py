import argparse
import asyncio
import json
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
    args = parser.parse_args()
    from .checkpoint import Mismatch, Store
    from .demo import selfcheck
    try:
        if args.command == "selfcheck":
            report = asyncio.run(selfcheck(args.output, args.sample))
            print(json.dumps(dict(report=str(args.output / "report.json"),
                                  continuous=report["continuous"]["outcome"],
                                  rebuilt=report["rebuilt"]["outcome"],
                                  differences=report["rebuilt"]["differences"])))
        else:
            branch = asyncio.run(Store(args.store).fork(args.checkpoint))
            print(json.dumps(dict(branch=str(branch.root), session=branch.runtime.sid)))
    except Mismatch as exc:
        print(json.dumps(dict(status="blocked", differences=exc.paths)), file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
