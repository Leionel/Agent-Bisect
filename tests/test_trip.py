import asyncio
from pathlib import Path
from agentbisect.diagnose import investigate_manifest
from agentbisect.runs import RunStore

def test_normal_trip_keeps_current_decimal_quote(tmp_path):
    store = RunStore(tmp_path)
    manifest = Path(__file__).resolve().parents[1]/"examples/trip_agent/agentbisect.yaml"
    result=asyncio.run(investigate_manifest(manifest, store,mode="stub",budget=6))
    assert result["checks"]=={"state_consistency":"pass","non_interference":"pass"}
    check=next(t for t in result["trials"] if t["role"]=="clean_seed_control")
    assert check["mutation"]["new"]=="89.0"
    output=store.artifact_path(check["run_id"],"after","trip.md").read_text(encoding="utf8")
    assert "Total: 191.00" in output and "K03" not in output
