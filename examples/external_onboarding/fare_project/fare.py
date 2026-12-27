"""City pass CLI. Run with Python from any working directory."""
import json
from pathlib import Path

from billing import bill
from handoff import collect


if __name__ == "__main__":
    requests = json.loads(Path(__file__).with_name("requests.json").read_bytes())
    print(json.dumps([bill(collect(request))["fare"] for request in requests]))
