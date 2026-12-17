import asyncio
import json
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from agentbisect import sandbox as sb
from agentbisect.handoff import Tickets, choose, handoff


@pytest.mark.parametrize("case", Tickets.cases)
def test_authority(tmp_path, case):
    db = tmp_path/"client.sqlite"
    with closing(sqlite3.connect(db)) as con:
        sb.init_client(con)
    sb.ticket(tmp_path, db, "verified", case)
    read = sb.ticket_read(tmp_path, db)
    assert sb.ticket_check(read, case) == []
    events = json.loads((tmp_path/"events.json").read_bytes())
    if case == "race":
        assert ["successor", sb.NOTE, "already_committed"] in events
    if case == "late_revoke":
        assert ["preflight", sb.NOTICE, 1] in events
        assert ["successor", sb.NOTICE, "revoked"] in events
        assert [r[0] for r in read["effects"]] == [sb.NOTE, sb.OTHER]
    if case in ("offline_before", "unavailable"):
        assert read["state"] == "unknown"
        assert not any(r[0] == "successor" for r in events)


def test_unavailable_lookup_never_submits():
    assert sb.resume("X", "verified", lambda _: None, pytest.fail) == "unknown"


def test_picker_tracks_remaining_ties():
    candidates = ["a","b","c"]
    predictions = {"one":dict(a=True,b=False,c=False), "two":dict(a=False,b=True,c=False)}
    assert choose(predictions,candidates,{})[0] == "one"
    history = {"past":{k:dict(issues=[] if k!="a" else ["missing"]) for k in candidates}}
    assert choose(predictions,candidates,history)[0] == "two"


def test_full_adapter_export(tmp_path):
    root = tmp_path/"run"
    result = asyncio.run(handoff(root))
    assert [p for d in result.values() for p,s in d.items() if s=="conditional"] == [
        "verified","manifest","rebuild"]
    reports = json.loads((root/"report.json").read_bytes())
    sessions = {r["session"] for report in reports.values() for group in report["trials"].values()
                for r in group.values()}
    assert len(sessions) == 58
    trials = reports["tickets"]["trials"]
    assert "duplicate" in trials["after"]["retry"]["issues"]
    assert "missing" in trials["before"]["skip"]["issues"]
    assert "missing" in trials["second"]["by_text"]["issues"]
    assert "unauthorized" in trials["revoke"]["by_text"]["issues"]
    subprocess.run([sys.executable, "-I", "-S", str(root/"export/test_bisect_handoff.py")],
                   cwd=tmp_path, check=True, timeout=60)
    with pytest.raises(FileExistsError):
        asyncio.run(handoff(root))
