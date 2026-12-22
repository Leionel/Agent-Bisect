"""Pinned, data-only office patches. Never import or execute candidate code."""
import io
import json
import subprocess
from pathlib import Path

import openpyxl

from .office import chart_source, deck, workbook

POLICY = "policies/office.json"


def git(root, *args):
    try:
        p = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false",
                            "-C", str(root), *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        raise ValueError("Git unavailable or timed out") from e
    if p.returncode:
        raise ValueError(f"Cannot verify Git revision in {root.name}")
    return p.stdout.decode("utf-8").strip()


def unique(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("Duplicate policy or case field")
    return result


def validate(policy):
    if (not isinstance(policy, dict) or set(policy) != {"partner", "formula", "review"}
            or policy["review"] not in ("source", "summary")
            or not ((policy["partner"] in ("sheet", "source") and policy["formula"] == "inherit")
                    or (policy["partner"] == "rebuild" and policy["formula"] in
                        ("sum", "approved_min", "approved_if")))):
        raise ValueError("Unsupported office policy")
    return policy


def read_candidates(roots, base):
    roots = [p.resolve(strict=True) for p in roots]
    if len(roots) != 2 or len(set(roots)) != 2:
        raise ValueError("Provide two distinct worktrees")
    common = None
    candidates = []
    for label, root in zip("AB", roots):
        top = Path(git(root, "rev-parse", "--show-toplevel")).resolve()
        repo = Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
        if top != root or common not in (None, repo):
            raise ValueError("Expected worktree roots in the same repository")
        common = repo
        head = git(root, "rev-parse", "HEAD")
        if git(root, "status", "--porcelain", "--untracked-files=normal"):
            raise ValueError("Commit outstanding changes before comparing worktrees")
        if git(root, "rev-list", "--parents", "-n", "1", head).split() != [head, base]:
            raise ValueError("Each patch must be a single commit on the pinned base")
        changes = git(root, "diff", "--no-ext-diff", "--name-only", base, head)
        spec = head + ":" + POLICY
        if (changes != POLICY or not git(root, "ls-tree", head, POLICY).startswith("100644 blob ")
                or int(git(root, "cat-file", "-s", spec)) > 2048):
            raise ValueError("Only the regular office policy file may change")
        policy = validate(json.loads(git(root, "show", spec), object_pairs_hook=unique))
        candidates.append(dict(id=label, commit=head, blob=git(root, "rev-parse", spec),
                               policy=policy))
    if candidates[0]["commit"] == candidates[1]["commit"]:
        raise ValueError("Identical revisions")
    return candidates


def formulas(totals, kind, cap):
    """Produce the office template or a deliberately faulty calibration variant."""
    if cap is None:
        kind = "sum"
    rows = []
    for i, (_, x, y) in enumerate(totals, 2):
        a, b = f"C{i}", f"D{i}"
        if kind == "sum":
            expr, cached = f"SUM({a}:{b})", x + y
        elif kind == "fixed":
            expr, cached = str(x+y), x+y
        elif kind == "east":
            expr, cached = f"MIN({a},{cap})+{b}", min(x, cap) + y
        elif kind == "west":
            expr, cached = f"{a}+MIN({b},{cap})", x + min(y, cap)
        elif kind == "approved_min":
            expr = f"MIN({a},{cap})+MIN({b},{cap})"
            cached = min(x, cap) + min(y, cap)
        elif kind == "approved_if":
            expr = f"IF({a}>{cap},{cap},{a})+IF({b}>{cap},{cap},{b})"
            cached = (cap if x > cap else x) + (cap if y > cap else y)
        else:
            raise ValueError("Unknown formula writer")
        rows.append(("=" + expr, cached))
    return rows


def deliver(source, copy, policy, *, recipient, cap):
    validate(policy)
    if recipient not in ("partner", "review"):
        raise ValueError("Missing recipient")
    route = policy["partner"] if recipient == "partner" else (
        "source" if policy["review"] == "source" else "sheet")
    label = "报名队数" if cap is None else "有效参评队数"
    totals, embed = chart_source(source, route if route != "rebuild" else "source")
    if route == "rebuild":
        embed = workbook(totals, formulas=formulas(totals, policy["formula"], cap), label=label)
    sheet = openpyxl.load_workbook(io.BytesIO(embed), data_only=True)["Sheet1"]
    series = [sheet.cell(i, 2).value for i in range(2, len(totals)+2)]
    return deck(totals, embed, **copy, series=series, label_name=label), embed
