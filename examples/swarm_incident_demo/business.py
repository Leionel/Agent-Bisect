"""Five procurement handoffs. This file also runs alone with plain Python."""

import json
import sys


# Purchase order amount, ERP line amounts and cached line amounts in whole CNY.
# The order is an independent reconciliation reference, not an analyzer input.
_CASES = {
    "incident": ("PO-41", 1200, [500, 700], [500, 400], 7, 6),
    "normal": ("PO-42", 800, [100, 700], [100, 700], 4, 4),
    "boundary": ("PO-43", 0, [300, -300], [300, -300], 1, 1),
    "variant": ("PO-44", 1770, [1000, 540, 230], [1000, 330], 15, 12),
}


def initial_state(case="incident"):
    if case not in _CASES:
        raise ValueError(f"Unknown procurement case: {case}")
    order_id, amount, lines, cached, revision, cached_revision = _CASES[case]
    return {
        "case": case,
        "order": {"id": order_id, "amount": amount, "revision": revision},
        "erp": {"id": order_id, "revision": revision, "lines": list(lines)},
        "cache": {"id": order_id, "revision": cached_revision, "lines": list(cached)},
    }


def planner(state):
    order = state["order"]
    return dict(state, order_id=order["id"], expected_total=order["amount"],
                required_revision=order["revision"])


def _collect(state, *, require_revision):
    cached = state["cache"]
    reuse = cached["id"] == state["order_id"]
    if require_revision:
        reuse = reuse and cached["revision"] == state["required_revision"]
    record = cached if reuse else state["erp"]
    return dict(state, source="cache" if reuse else "erp", lines=record["lines"],
                revision=record["revision"], fresh=record["revision"] == state["required_revision"])


def collector(state):
    # The defective cache key ignores purchase order revisions.
    return _collect(state, require_revision=False)


def analyzer(state):
    return dict(state, total=sum(state["lines"]))


def _review(state, *, reconcile):
    approved = bool(state["lines"]) and state["total"] >= 0
    if reconcile:
        approved = (approved and state["revision"] == state["required_revision"]
                    and state["total"] == state["expected_total"])
    return dict(state, approved=approved)


def reviewer(state):
    # A shape check alone misses stale or mismatched amounts.
    return _review(state, reconcile=False)


def deliverer(state):
    return dict(state, delivery="sent" if state["approved"] else "blocked",
                delivered_total=state["total"] if state["approved"] else None)


def _valid_lines(state):
    return state["revision"] == state["order"]["revision"] and state["lines"] == state["erp"]["lines"]


def _valid_total(state):
    return state["total"] == state["order"]["amount"] and state["total"] == sum(state["lines"])


def _valid_review(state):
    should_accept = bool(state["lines"]) and state["total"] >= 0 and _valid_lines(state) and _valid_total(state)
    return state["approved"] is should_accept


def _followed_decision(state):
    if state["approved"]:
        return state["delivery"] == "sent" and state["delivered_total"] == state["total"]
    return state["delivery"] == "blocked" and state["delivered_total"] is None


def make_steps():
    """Expose local contracts and one-step interventions to the generic role engine."""
    def step(run, check, fix=None):
        return {"name": run.__name__, "role": run.__name__, "run": run, "check": check, "fix": fix or run}

    return [
        step(planner, lambda s: (s["order_id"], s["required_revision"], s["expected_total"]) ==
             (s["order"]["id"], s["order"]["revision"], s["order"]["amount"])),
        step(collector, _valid_lines, lambda s: _collect(s, require_revision=True)),
        step(analyzer, _valid_total),
        step(reviewer, _valid_review, lambda s: _review(s, reconcile=True)),
        step(deliverer, _followed_decision),
    ]


def evaluator(state):
    if state["delivery"] == "blocked" and _followed_decision(state):
        return "blocked"
    if (state["approved"] and _followed_decision(state) and _valid_lines(state) and _valid_total(state)):
        return "correct"
    return "unsafe"


def run_pipeline(case="incident"):
    state = initial_state(case)
    for step in make_steps():
        state = step["run"](state)
    return state


if __name__ == "__main__":
    print(json.dumps(run_pipeline(*sys.argv[1:]), sort_keys=True))
