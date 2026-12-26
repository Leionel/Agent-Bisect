"""Run the same fixed offline example as the causal-roles CLI."""
import argparse

from agentbisect.swarm_incident import arguments, run_command


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    arguments(parser)
    raise SystemExit(run_command(parser.parse_args()))
