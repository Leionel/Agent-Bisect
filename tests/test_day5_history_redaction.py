"""The model history contains JSON inside a tool call, not a Windows path."""
import ast
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from day5_common import clean  # noqa: E402


@pytest.mark.parametrize("source", [
    "try:\n    pass\nexcept Exception as e:\n    pass\n",
    "if x:\n    print('ok')\n",
    "for z in y:\r\n\tpass\r\n",
])
def test_round_trip_tool_arguments(source):
    args = json.dumps({"candidate_overrides": {"demo.py": source}}, separators=(",", ":"))
    msg = {"tool_calls": [{"function": {"arguments": args}}]}
    wire = clean({"messages": [msg]})
    serialized = wire["messages"][0]["tool_calls"][0]["function"]["arguments"]
    code = json.loads(serialized)["candidate_overrides"]["demo.py"]
    assert code == source
    ast.parse(code)
    assert serialized == args
    assert clean(wire) == wire


def test_nested_tool_results_keep_code_but_mask_sensitive_fields():
    args = {"probe_code": "if x:\n    pass\n", "paths": [r"Q:\notes\keepout", "/tmp/private-item"],
            "api_key": "example-credential", "message": "password='example-password'"}
    text = json.dumps([{"content": json.dumps(args)}])
    result = clean(text)
    decoded = json.loads(json.loads(result)[0]["content"])
    assert decoded["probe_code"] == args["probe_code"]
    assert decoded["paths"] == ["<LOCAL_PATH>", "<LOCAL_PATH>"]
    assert "example-credential" not in result and "example-password" not in result
    assert clean(result) == result


def test_paths_still_filtered_outside_json():
    assert clean(r"Q:\notes\example.py") == "<LOCAL_PATH>"
    assert clean("source=/tmp/example.py") == "source=<LOCAL_PATH>"
    assert "keepout" not in clean('{"path": "Q:\\\\notes\\\\keepout"')
