"""Business readback used by both the four gates and the standalone guard."""
import json
import sys

from business import run_pipeline


def receipt(case):
    state = run_pipeline(case)
    return [state["order_id"], state["revision"], state["total"], state["delivered_total"],
            state["delivery"], state["approved"]]


if __name__ == "__main__":
    print(json.dumps([receipt(case) for case in sys.argv[1:]], separators=(",", ":")))
