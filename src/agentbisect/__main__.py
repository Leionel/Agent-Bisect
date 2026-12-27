import argparse
import asyncio
import json
import secrets
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(prog="agentbisect")
    commands = parser.add_subparsers(dest="command", required=True)
    web = commands.add_parser("web", help="Run the local investigation workbench")
    web.add_argument("--output", type=Path, default=Path("runs/workbench"))
    web.add_argument("--port", type=int, default=8765)
    web.add_argument("--evidence", type=Path, action="append", help="Read-only workbench archive (repeatable)")
    web.add_argument("--manifests-root", type=Path, help="Trusted directory containing project directories")
    web.add_argument("--run", type=Path, help="Trusted archived office run")
    web.add_argument("--case", type=Path, help="Trusted competition case JSON")
    web.add_argument("--worktree", type=Path, action="append", help="Trusted local candidate (twice)")
    stage_cmd = commands.add_parser("stage", help="Generate and compare a pending synthetic ticket experience")
    stage_cmd.add_argument("--output", type=Path, required=True)
    stage_cmd.add_argument("--env-file", type=Path, default=Path(".env"))
    stage_cmd.add_argument("--provider", choices=("scnet", "openai"))
    hand = commands.add_parser("handoff", help="Run isolated handoff checks and export regressions")
    hand.add_argument("--output", type=Path, required=True)
    hand.add_argument("--budget", type=int, default=12, help="Maximum scenarios per adapter")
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
    investigate_cmd = commands.add_parser("investigate", help="Test ID substitutions and trace a workbook disclosure")
    investigate_cmd.add_argument("--run", type=Path, required=True)
    investigate_cmd.add_argument("--output", type=Path, required=True)
    investigate_cmd.add_argument("--pairs", type=int, default=3, help="Paired controls per cell, 1–10")
    compare_cmd = commands.add_parser("compete", help="Review two committed office policies")
    compare_cmd.add_argument("--case", type=Path, required=True)
    compare_cmd.add_argument("--worktree", type=Path, action="append", required=True)
    compare_cmd.add_argument("--output", type=Path)
    compare_cmd.add_argument("--seed", type=int)
    compare_cmd.add_argument("--excel", action="store_true", help="Recalculate numeric formulas in desktop Excel")
    edit = commands.add_parser("rerun", help="Change one archived office parameter and verify a local replay")
    edit.add_argument("--run", type=Path, required=True)
    edit.add_argument("--output", type=Path, required=True)
    edit.add_argument("--set", dest="change", required=True, help="For example chart.route=rebuild")
    edit.add_argument("--checkpoint", help="Require a specific turn-one checkpoint for a turn-two edit")
    audit = commands.add_parser("inspect", help="Locate a marker in an OOXML delivery")
    audit.add_argument("file", type=Path)
    audit.add_argument("--marker", required=True)
    diff = commands.add_parser("parts-diff", help="Compare nested parts, ignoring package timestamps")
    diff.add_argument("left", type=Path)
    diff.add_argument("right", type=Path)
    runs = commands.add_parser("runs", help="List, inspect or compare SDK runs")
    runs.add_argument("ids", nargs="*")
    runs.add_argument("--project")
    diag = commands.add_parser("diagnose", help="Probe a trusted local manifest")
    diag.add_argument("manifest", type=Path)
    diag.add_argument("--mode", choices=("stub", "live"), default="stub")
    diag.add_argument("--budget", type=int, default=6)
    diag.add_argument("--env-file", type=Path, default=Path(".env"))
    diag.add_argument("--provider", choices=("scnet", "openai"))
    for sub in (runs, diag):
        sub.add_argument("--store", type=Path, default=Path("runs/workbench/sdk_store"))
    scan_cmd = commands.add_parser("scan", help="Statically inspect a local repository (no execution)")
    scan_cmd.add_argument("repo", type=Path)
    scan_cmd.add_argument("--draft-yaml", action="store_true", help="Print reviewable agentbisect.yaml draft")
    trace_cmd = commands.add_parser("trace", help="Run a trusted script in an isolated copy with AgentBisectRail")
    trace_cmd.add_argument("repo", type=Path)
    trace_cmd.add_argument("script")
    trace_cmd.add_argument("--output", type=Path, required=True)
    trace_cmd.add_argument("--project")
    trace_cmd.add_argument("--interventions", help="JSON object matching Interventions fields")
    trace_cmd.add_argument("--offline", action="store_true")
    trace_cmd.add_argument("--timeout", type=int, default=120)
    trace_cmd.add_argument("--replay-from", help="Prior run ID for ReplayLLMProxy time-travel prefix reuse")
    trace_cmd.add_argument("--diverge-at", type=int, help="1-based iteration where replay diverges onto live branch")
    trace_cmd.add_argument("script_args", nargs=argparse.REMAINDER)

    bisect_cmd = commands.add_parser("bisect", help="O(log N) Git commit bisect on an isolated repository copy")
    bisect_cmd.add_argument("repo", type=Path)
    bisect_cmd.add_argument("--good", required=True, help="Known-good commit ref")
    bisect_cmd.add_argument("--bad", default="HEAD", help="Known-bad commit ref")
    bisect_cmd.add_argument("--pytest", dest="pytest_file", type=Path, required=True, help="Standalone pytest file")

    sb_cmd = commands.add_parser("step-bisect", help="O(log K) trajectory step bisect on stateful pipeline steps")
    sb_cmd.add_argument("--steps", type=int, default=8, help="Number of trajectory steps (default: 8)")
    sb_cmd.add_argument("--culprit-demo", type=int, default=5, help="1-based culprit step for deterministic demo run")
    sb_cmd.add_argument("--spec", type=Path, help="Optional JSON spec with step_labels, culprit_step, or steps")
    sb_cmd.add_argument("--no-stability", action="store_true", help="Skip boundary stability confirmation")

    pc_cmd = commands.add_parser("patch-compete", help="Run L4 4-gate patch competition with optional pass^k repeat")
    pc_cmd.add_argument("repo", type=Path)
    pc_cmd.add_argument("--spec", type=Path, required=True, help="JSON spec with script_rel, candidates, and cases")
    pc_cmd.add_argument("--repeat", type=int, default=1, help="Repeats per (candidate, case) for pass^k stability")
    pc_cmd.add_argument("--export-mode", choices=["historical_repro", "continuous_regression"], default="continuous_regression")
    pc_cmd.add_argument("--export-pytest", type=Path, help="Optional directory to export standalone winner pytest")
    pc_cmd.add_argument("--json", action="store_true", help="Output full JSON report")

    mem_cmd = commands.add_parser("memory", help="Inspect or recall cross-version behavioral memory rules")
    mem_cmd.add_argument("action", choices=("list", "recall"))
    mem_cmd.add_argument("--store", "--root", dest="store", type=Path, default=Path("runs/workbench"))
    mem_cmd.add_argument("--changed", nargs="*", default=[])
    mem_cmd.add_argument("--query", default="")
    mem_cmd.add_argument("--include-superseded", action="store_true")

    gate_cmd = commands.add_parser("ci-gate", help="Run Fail-Closed AgentBisect CI Gate (SARIF 2.1.0 + PR Markdown)")
    gate_cmd.add_argument("repo", type=Path)
    advise_cmd = commands.add_parser("advise", help="Read release risks without executing project code")
    advise_cmd.add_argument("repo", type=Path)
    for cmd in (gate_cmd, advise_cmd):
        cmd.add_argument("--memory-root", type=Path)
        cmd.add_argument("--store-root", type=Path, help="Workbench root with tracking and guard history")
        cmd.add_argument("--project")
        cmd.add_argument("--source-id")
        cmd.add_argument("--changed", nargs="*")
    gate_cmd.add_argument("--require-regression", action="store_true", help="Hold when no business regression was supplied")
    gate_cmd.add_argument("--repro", type=Path, action="append", default=[])
    gate_cmd.add_argument("--sarif", type=Path)
    gate_cmd.add_argument("--markdown", "--pr-md", dest="markdown", type=Path)
    gate_cmd.add_argument("--junit-out", type=Path)
    gate_cmd.add_argument("--summary-out", type=Path)
    gate_cmd.add_argument("--receipt-out", type=Path)
    gate_cmd.add_argument("--model-id", default="")
    gate_cmd.add_argument("--tool-pin-sha256", default="")

    bundle_cmd = commands.add_parser("bundle", help="Export a self-contained offline HTML incident bundle")
    bundle_cmd.add_argument("source", type=Path, help="JSON payload file (e.g. investigation meta)")
    bundle_cmd.add_argument("--output", "--out", dest="output", type=Path, required=True)
    bundle_cmd.add_argument("--title", default="AgentBisect Incident Bundle")
    bundle_cmd.add_argument("--no-sanitize", action="store_true")

    san_cmd = commands.add_parser("sanitize", help="Redact secrets, emails, and host paths with an audit receipt")
    san_cmd.add_argument("target", type=Path)
    san_cmd.add_argument("--output", "--out", dest="output", type=Path)
    san_cmd.add_argument("--in-place", action="store_true")
    san_cmd.add_argument("--receipt", type=Path)

    doc_cmd = commands.add_parser("doctor", help="Check local Python/Git/optional dependencies without reading secrets")
    doc_cmd.add_argument("--port", type=int, default=8765)

    qs_cmd = commands.add_parser("quickstart", help="Run a 30-second offline walkthrough and generate an HTML bundle")
    qs_cmd.add_argument("--output", type=Path)

    scrub_cmd = commands.add_parser("scrub", help="Scrub comments, hidden sheets, embeddings, secrets, and zero-width chars")
    scrub_cmd.add_argument("file", type=Path)
    scrub_cmd.add_argument("--output", "--out", dest="output", type=Path, required=True)
    scrub_cmd.add_argument("--keep-embeddings", action="store_true")

    snap_cmd = commands.add_parser("snapshot", help="Create, list, or restore safe local folder snapshots")
    snap_cmd.add_argument("action", choices=("create", "list", "restore"))
    snap_cmd.add_argument("target", type=Path)
    snap_cmd.add_argument("--store", type=Path, default=Path("runs/workbench"))
    snap_cmd.add_argument("--source-id", default="cli_default")
    snap_cmd.add_argument("--id", dest="snap_id", help="Snapshot ID for restore")
    snap_cmd.add_argument("--label", default="")

    cd_cmd = commands.add_parser("contract-diff", help="Detect BREAKING tool/effect escalations and BEHAVIORAL rule shifts across Git refs")
    cd_cmd.add_argument("repo", type=Path)
    cd_cmd.add_argument("--base", default="HEAD~1")
    cd_cmd.add_argument("--head", default="HEAD")

    ci_init_cmd = commands.add_parser("ci-init", help="Generate ready-to-use GitHub Actions, GitCode CI, or pre-commit hook template")
    ci_init_cmd.add_argument("--target", choices=("github", "gitcode", "pre-commit"), default="github")
    ci_init_cmd.add_argument("--write", type=Path, help="Optional repo root to write template file into")

    chaos_cmd = commands.add_parser("chaos", help="Run 3-shot isolated chaos/fault-injection probes")
    chaos_cmd.add_argument("repo", type=Path, nargs="?")
    chaos_cmd.add_argument("script", nargs="?")
    chaos_cmd.add_argument("--demo", action="store_true")
    chaos_cmd.add_argument("--output", type=Path, default=Path("runs/chaos"))
    chaos_cmd.add_argument("--json", action="store_true")

    suite_cmd = commands.add_parser("suite", help="Run all discovered standalone exported pytest suites and track pass-rate history")
    suite_cmd.add_argument("--store", type=Path, default=Path("runs/workbench"))

    pm_cmd = commands.add_parser("postmortem", help="Generate a sanitized Markdown incident postmortem with recurrence fingerprint")
    pm_cmd.add_argument("source", type=Path)
    pm_cmd.add_argument("--output", "--out", dest="output", type=Path)

    sw_cmd = commands.add_parser("swarm-import", help="Read-only import of JiuwenSwarm .trajectory.zip/.jsonl archive and optional DiagnosisRecord")
    sw_cmd.add_argument("archive", type=Path)
    sw_cmd.add_argument("--diagnosis", type=Path, help="Optional official DiagnosisRecord JSON file (same session_id)")
    sw_cmd.add_argument("--output", "--out", dest="output", type=Path, help="Optional JSON output path")
    sw_cmd.add_argument("--no-redact", action="store_true")

    rsi_cmd = commands.add_parser("export-rsi", help="Export an AgentBisect investigation meta.json to JiuwenSwarm RSI cases.json")
    rsi_cmd.add_argument("source", type=Path, help="Path to investigation meta.json or investigation directory")
    rsi_cmd.add_argument("--output", "--out", dest="output", type=Path, required=True, help="Output cases.json path")
    rsi_cmd.add_argument("--prefix", help="Optional shared case_id prefix")
    rsi_cmd.add_argument("--control-input", help="Optional normal-behavior control prompt")
    rsi_cmd.add_argument("--control-rubric", help="Optional normal-behavior control rubric")

    proxy_cmd = commands.add_parser("proxy", help="Transparent JSON-RPC 2.0 stdio MCP proxy (record/shadow/chaos)")
    proxy_cmd.add_argument("--record", type=Path, help="JSONL flight-record output path")
    proxy_cmd.add_argument("--workspace", type=Path, help="Optional workspace dir for per-call SHA-256 diffing")
    proxy_cmd.add_argument("--shadow", action="store_true", help="Intercept write tools before upstream (0 external sends)")
    proxy_cmd.add_argument("--shadow-tool", action="append", help="Extra tool name/regex to intercept in shadow mode")
    proxy_cmd.add_argument("--chaos-tool", help="Target tool name for deterministic fault injection")
    proxy_cmd.add_argument("--chaos-mode", choices=("error", "drop_field", "delay"), default="error")
    proxy_cmd.add_argument("--chaos-delay-ms", type=int, default=0)
    proxy_cmd.add_argument("--firewall", action="store_true", help="Enable inline MCP firewall (Pinning + Quarantine + DLP)")
    proxy_cmd.add_argument("--pin-file", type=Path, help="Persist/verify SHA-256 tool fingerprints against rug-pulls")
    proxy_cmd.add_argument("--quarantine", action="store_true", help="Strip poisoned or rug-pulled tools from tools/list")
    proxy_cmd.add_argument("--dlp", action="store_true", help="Block sensitive arguments and redact secret responses")
    proxy_cmd.add_argument("target_cmd", nargs=argparse.REMAINDER)

    mcptox_cmd = commands.add_parser("mcptox-bench", help="Run offline Mini-MCPTox 25-sample firewall benchmark")
    mcptox_cmd.add_argument("--out", type=Path, help="Optional JSON output path")

    dna_cmd = commands.add_parser("dna-scan", help="Scan a repository statically with AST Incident DNA vaccines")
    dna_cmd.add_argument("repo", type=Path)
    dna_cmd.add_argument("--custom-dna", type=Path, help="Optional JSON store of distilled custom DNA rules")

    mem_bench_cmd = commands.add_parser("memory-guard-bench", help="Run offline 4-scenario MemSecBench-Mini benchmark")
    mem_bench_cmd.add_argument("--out", type=Path, help="Optional JSON output path")

    ww_cmd = commands.add_parser("whowhen-bench", help="Run offline 6-scenario Who&When + CRS attribution benchmark")
    ww_cmd.add_argument("--out", type=Path, help="Optional JSON output path")

    otel_in = commands.add_parser("otel-import", help="Import an OpenTelemetry GenAI (gen_ai.*) OTLP JSON trace")
    otel_in.add_argument("trace_json", type=Path)
    otel_in.add_argument("--store", type=Path, required=True)
    otel_in.add_argument("--project", default="otel-import")

    otel_out = commands.add_parser("otel-export", help="Export a RunStore run as OTel GenAI (gen_ai.*) OTLP JSON")
    otel_out.add_argument("run_id")
    otel_out.add_argument("--store", type=Path, required=True)
    otel_out.add_argument("--out", type=Path)

    mig_cmd = commands.add_parser("migrate-check", help="Run Model/Prompt Migration Radar from a JSON spec")
    mig_cmd.add_argument("spec_json", type=Path)
    mig_cmd.add_argument("--out", type=Path)

    pm_card_cmd = commands.add_parser("postmortem-card", help="Generate Markdown/HTML Forensic Postmortem Card from investigation meta JSON")
    pm_card_cmd.add_argument("inv_meta_json", type=Path)
    pm_card_cmd.add_argument("--md", type=Path)
    pm_card_cmd.add_argument("--html", type=Path)

    audit_mcp_cmd = commands.add_parser("audit-mcp", help="Zero-execution MCP tool poisoning and rug-pull auditor")
    audit_mcp_cmd.add_argument("--tools-json", type=Path, help="Audit exported tools/list JSON without spawning a server")
    audit_mcp_cmd.add_argument("--baseline", type=Path, help="Baseline fingerprint JSON path for rug-pull detection")
    audit_mcp_cmd.add_argument("--update-baseline", action="store_true", help="Overwrite baseline with current fingerprints")
    audit_mcp_cmd.add_argument("--timeout", type=float, default=15.0)
    audit_mcp_cmd.add_argument("target_cmd", nargs=argparse.REMAINDER)

    harness_cmd = commands.add_parser("auto-harness", help="Synthesize a runnable isolated probe scaffold from L1 AST intake")
    harness_cmd.add_argument("repo", type=Path)
    harness_cmd.add_argument("--output", "--out", dest="output", type=Path)
    harness_cmd.add_argument("--run", action="store_true", help="Execute the synthesized scaffold in a temp file")

    a2a_cmd = commands.add_parser("audit-a2a", help="Zero-network static security auditor for A2A Agent Card JSON")
    a2a_cmd.add_argument("card_json", type=Path)
    a2a_cmd.add_argument("--baseline", type=Path)
    a2a_cmd.add_argument("--update-baseline", action="store_true")
    a2a_cmd.add_argument("--allow-localhost", action="store_true")

    vr_cmd = commands.add_parser("verify-receipt", help="Verify an in-toto Statement/v1 evaluation receipt")
    vr_cmd.add_argument("receipt_json", type=Path)
    vr_cmd.add_argument("--report", type=Path)
    vr_cmd.add_argument("--repro-test", type=Path, action="append", default=[])
    vr_cmd.add_argument("--expected-tool-pin")

    ag_cmd = commands.add_parser("anti-gaming", help="Audit an exported test file for anti-gaming violations")
    ag_cmd.add_argument("test_file", type=Path)
    ag_cmd.add_argument("--buggy-repo", type=Path)
    ag_cmd.add_argument("--fixed-repo", type=Path)

    ff_cmd = commands.add_parser("full-forensics", help="Run end-to-end v0.9.0 forensics orchestration pipeline")
    ff_cmd.add_argument("--project", default="forensics-run")
    ff_cmd.add_argument("--repo", type=Path)
    ff_cmd.add_argument("--otel-trace", type=Path)
    ff_cmd.add_argument("--mcp-manifest", type=Path)
    ff_cmd.add_argument("--a2a-card", type=Path)
    ff_cmd.add_argument("--memory-ledger", type=Path)
    ff_cmd.add_argument("--out-dir", type=Path)
    ff_cmd.add_argument("--model-id", default="")

    wwe_cmd = commands.add_parser("whowhen-eval", help="Evaluate an external Who&When JSON/JSONL dataset offline")
    wwe_cmd.add_argument("dataset", type=Path)
    wwe_cmd.add_argument("--max-samples", type=int, default=50)
    wwe_cmd.add_argument("--step-index-base", type=int, default=0)
    wwe_cmd.add_argument("--out", type=Path)
    wwe_cmd.add_argument("--strategy", choices=("signal", "upstream"), default="signal")

    dis_cmd = commands.add_parser("disagree", help="Analyze multi-locator disagreement on a single trajectory JSON")
    dis_cmd.add_argument("trace_json", type=Path)
    dis_cmd.add_argument("--out", type=Path)
    dis_cmd.add_argument("--step-index-base", type=int, default=0, choices=(0, 1))

    min_cmd = commands.add_parser(
        "minimize",
        help="Minimize text, JSON steps, or a read-only workspace check",
    )
    min_cmd.add_argument("--kind", choices=("text", "steps", "workspace_files"), default="text")
    min_cmd.add_argument("--input", type=Path, required=True, help="Text, JSON step list, or workspace directory")
    min_cmd.add_argument("--entry", help="Read-only Python check (relative path, always kept)")
    min_cmd.add_argument("--candidate", action="append", help="Relative candidate file (repeatable)")
    min_cmd.add_argument("--keep-file", action="append", help="Additional fixed input (repeatable)")
    min_cmd.add_argument("--expected-exit", type=int, help="Failure exit code 1-125, clean control must exit 0")
    min_cmd.add_argument("--assertion", help="Exact AssertionError message (requires --expected-exit 1)")
    min_cmd.add_argument(
        "--needle",
        action="append",
        help="Failure-trigger substring (repeat for conjunctive AND matching)",
    )
    min_cmd.add_argument("--granularity", choices=("paragraph", "line", "turn"), default="paragraph")
    min_cmd.add_argument("--max-trials", type=int, default=64)
    min_cmd.add_argument("--out-dir", type=Path, default=None)
    min_cmd.add_argument("--title", default="Minimal Repro")

    from .swarm_incident import arguments as swarm_arguments
    swarm_arguments(commands.add_parser("causal-roles", help="Analyze a Swarm archive or run the offline incident"))

    args = parser.parse_args()
    if args.command == "causal-roles":
        from .swarm_incident import run_command
        return run_command(args)
    if args.command == "minimize":
        from .minimizer import (
            export_minimal_repro_bundle,
            minimize_exit_check,
            minimize_step_sequence,
            minimize_text_context,
        )
        from .minimizer_replay import matches_assertion
        from .sanitize import sanitize_payload, sanitize_text

        try:
            needles = list(args.needle or [])
            workspace = args.kind == "workspace_files"
            if workspace and (needles or not args.entry or not args.candidate or args.expected_exit is None):
                raise ValueError("workspace_files requires --entry --candidate --expected-exit, without --needle")
            if not workspace and any(x is not None for x in (
                    args.entry, args.candidate, args.keep_file, args.expected_exit, args.assertion)):
                raise ValueError("The Python exit check only applies to workspace_files")
            if not workspace and (not needles or not all(needles)):
                raise ValueError("Each --needle must be a non-empty string")
            if args.max_trials < 1:
                raise ValueError("--max-trials must be >= 1")
            if not workspace and not args.input.is_file():
                raise ValueError(f"Input file does not exist: {args.input}")
            if not workspace and args.input.stat().st_size > 10_000_000:
                raise ValueError("Input file exceeds 10 MB safety limit")

            spec = {"type": "contains_all", "needles": needles}
            if workspace:
                if args.out_dir is not None and args.out_dir.resolve().is_relative_to(args.input.resolve()):
                    raise ValueError("Choose an --out-dir outside the source workspace")
                res = minimize_exit_check(
                    args.input, args.candidate, args.entry, args.expected_exit,
                    keep_files=args.keep_file, assertion=args.assertion or "", max_trials=args.max_trials,
                )
                spec = res["replay_oracle"]
            elif args.kind == "text":
                res = minimize_text_context(
                    args.input.read_text(encoding="utf-8"),
                    lambda candidate: matches_assertion(candidate, spec),
                    granularity=args.granularity,
                    max_trials=args.max_trials,
                    verify_minimality=True,
                )
            else:
                parsed = json.loads(args.input.read_text(encoding="utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("steps"), list):
                    raw_steps = parsed["steps"]
                elif isinstance(parsed, list):
                    raw_steps = parsed
                else:
                    raise ValueError("Steps JSON input must be a list of objects or an object with a 'steps' list")

                res = minimize_step_sequence(
                    raw_steps,
                    lambda candidate: matches_assertion(candidate, spec),
                    max_trials=args.max_trials,
                    verify_minimality=True,
                )

            clean_result, sanitize_receipt = sanitize_payload(res)
            output: dict = {
                **clean_result,
                "sanitize_receipt": sanitize_receipt,
            }
            if args.out_dir is not None and res.get("status") == "found":
                bundle = export_minimal_repro_bundle(
                    args.out_dir,
                    title=args.title,
                    minimized_result=res,
                    source_root=args.input if workspace else None,
                    replay_oracle=spec,
                    include_zip=True,
                )
                bundle_info, _ = sanitize_payload(
                    {
                        "bundle_dir": bundle["bundle_dir"],
                        "summary_path": bundle["summary_path"],
                        "readme_path": bundle["readme_path"],
                        "verify_script_path": bundle["verify_script_path"],
                        "provenance_receipt_path": bundle["provenance_receipt_path"],
                        "zip_path": bundle["zip_path"],
                        "zip_sha256": bundle["zip_sha256"],
                        "artifact_files": bundle["artifact_files"],
                        "verification": bundle["summary"]["verification"],
                    }
                )
                output["bundle"] = bundle_info

            print(json.dumps(output, ensure_ascii=False, indent=2))
            return 0 if res.get("status") == "found" else 1
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            msg, _ = sanitize_text(str(exc))
            print(msg, file=sys.stderr)
            return 1
    if args.command == "proxy":
        from .mcp_proxy import MCPStdioProxy
        try:
            cmd = list(args.target_cmd or [])
            if cmd and cmd[0] == "--":
                cmd = cmd[1:]
            if not cmd:
                raise ValueError("Usage: agentbisect proxy [options] -- <server command...>")
            proxy = MCPStdioProxy(
                cmd,
                record_path=args.record,
                workspace=args.workspace,
                shadow=args.shadow,
                shadow_tools=args.shadow_tool,
                chaos_tool=args.chaos_tool,
                chaos_mode=args.chaos_mode,
                chaos_delay_ms=args.chaos_delay_ms,
                firewall=args.firewall,
                pin_file=args.pin_file,
                quarantine=args.quarantine,
                dlp=args.dlp,
            )
            return proxy.run()
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "mcptox-bench":
        from .mcptox_bench import run_mini_mcptox_benchmark
        res = run_mini_mcptox_benchmark()
        payload = json.dumps(res, ensure_ascii=False, indent=2)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(payload, encoding="utf-8")
        print(payload)
        return 0 if res["attack_intercept_rate"] == 1.0 and res["benign_false_positive_rate"] == 0.0 else 2
    if args.command == "dna-scan":
        from .incident_dna import scan_repo_with_dna
        try:
            res = scan_repo_with_dna(args.repo, custom_dna_path=args.custom_dna)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "memory-guard-bench":
        from .memory_guard import run_memsec_mini_benchmark
        res = run_memsec_mini_benchmark()
        payload = json.dumps(res, ensure_ascii=False, indent=2)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(payload, encoding="utf-8")
        print(payload)
        return 0 if res["all_passed"] else 2
    if args.command == "whowhen-bench":
        from .step_bisect import run_whowhen_attribution_benchmark
        res = run_whowhen_attribution_benchmark()
        payload = json.dumps(res, ensure_ascii=False, indent=2)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(payload, encoding="utf-8")
        print(payload)
        ab = res["agentbisect_active_intervention"]
        return 0 if ab["acc_agent"] == 1.0 and ab["acc_step"] == 1.0 else 2
    if args.command == "whowhen-eval":
        from .security_utils import atomic_write_text
        from .whowhen_adapter import evaluate_whowhen_dataset, load_whowhen_dataset
        try:
            records = load_whowhen_dataset(
                args.dataset,
                max_samples=args.max_samples,
                step_index_base=args.step_index_base,
            )
            if args.strategy == "upstream":
                from .upstream import predict_upstream_attribution
                res = evaluate_whowhen_dataset(records, predictor=predict_upstream_attribution,
                                                evaluation_mode="offline_upstream_v1")
            else:
                res = evaluate_whowhen_dataset(records)
            payload = json.dumps(res, ensure_ascii=False, indent=2) + "\n"
            if args.out:
                atomic_write_text(args.out, payload)
            print(payload.rstrip("\n"))
            return 0
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "disagree":
        from .disagreement import analyze_locator_disagreement
        from .security_utils import atomic_write_text
        from .whowhen_adapter import normalize_whowhen_record
        try:
            trace_path: Path = args.trace_json
            if not trace_path.is_file():
                raise FileNotFoundError(f"Trace JSON file not found: {trace_path}")
            raw = json.loads(trace_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("Trace JSON must be a JSON object representing a single trajectory")
            steps = raw.get("steps")
            is_normalized = (
                isinstance(steps, list)
                and "step_index_base" in raw
                and "redaction_count" in raw
                and all(
                    isinstance(s, dict)
                    and isinstance(s.get("step_index"), int)
                    and "actor" in s
                    and "content" in s
                    for s in steps
                )
            )
            record = raw if is_normalized else normalize_whowhen_record(
                raw, index=0, step_index_base=args.step_index_base
            )
            res = analyze_locator_disagreement(record)
            payload = json.dumps(res, ensure_ascii=False, indent=2) + "\n"
            if args.out:
                atomic_write_text(args.out, payload)
            print(payload.rstrip("\n"))
            return 0
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "full-forensics":
        from .pipeline import run_full_forensics_pipeline
        try:
            res = run_full_forensics_pipeline(
                project=args.project,
                repo_root=args.repo,
                otel_trace=args.otel_trace,
                mcp_tools=args.mcp_manifest,
                a2a_card=args.a2a_card,
                memory_ledger_dir=args.memory_ledger,
                out_dir=args.out_dir,
                model_id=args.model_id,
            )
            output = {
                "summary": res["summary"],
                "artifacts": res["artifacts"],
            }
            print(json.dumps(output, ensure_ascii=False, indent=2))
            return 0
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "otel-import":
        from .otel_adapter import import_otel_genai_trace
        from .runs import RunStore
        res = import_otel_genai_trace(args.trace_json, RunStore(args.store), project=args.project)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "otel-export":
        from .otel_adapter import export_run_to_otel_genai
        from .runs import RunStore
        otlp = export_run_to_otel_genai(RunStore(args.store), args.run_id, out_path=args.out)
        print(json.dumps(otlp, ensure_ascii=False, indent=2))
        return 0
    if args.command == "migrate-check":
        from .migration_radar import compare_migration_radar
        spec = json.loads(args.spec_json.read_text(encoding="utf-8"))
        res = compare_migration_radar(
            str(spec.get("baseline_label") or "baseline"),
            str(spec.get("candidate_label") or "candidate"),
            list(spec.get("baseline_cases") or []),
            list(spec.get("candidate_cases") or []),
            k=int(spec.get("k") or 2),
        )
        payload = json.dumps(res, ensure_ascii=False, indent=2)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(payload, encoding="utf-8")
        print(payload)
        return 0 if res["verdict"] == "safe_to_migrate" else 2
    if args.command == "postmortem-card":
        from .postmortem import build_postmortem_payload, render_postmortem_html, render_postmortem_markdown
        inv_meta = json.loads(args.inv_meta_json.read_text(encoding="utf-8"))
        pm = build_postmortem_payload(inv_meta)
        md = render_postmortem_markdown(pm)
        if args.md:
            args.md.parent.mkdir(parents=True, exist_ok=True)
            args.md.write_text(md, encoding="utf-8")
        if args.html:
            args.html.parent.mkdir(parents=True, exist_ok=True)
            args.html.write_text(render_postmortem_html(pm), encoding="utf-8")
        print(md)
        return 0
    if args.command == "audit-mcp":
        from .mcp_audit import audit_mcp_tools, audit_stdio_mcp_server
        try:
            if args.tools_json:
                raw = json.loads(args.tools_json.read_text(encoding="utf-8"))
                tools = raw.get("tools", []) if isinstance(raw, dict) else raw
                if not isinstance(tools, list):
                    raise ValueError("--tools-json must contain a list or {'tools': [...]}")
                res = audit_mcp_tools(
                    tools,
                    baseline_path=args.baseline,
                    update_baseline=args.update_baseline,
                )
            else:
                cmd = list(args.target_cmd or [])
                if cmd and cmd[0] == "--":
                    cmd = cmd[1:]
                if not cmd:
                    raise ValueError("Specify --tools-json <file> or -- <stdio MCP command...>")
                res = audit_stdio_mcp_server(
                    cmd,
                    baseline_path=args.baseline,
                    update_baseline=args.update_baseline,
                    timeout=args.timeout,
                )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 2 if res.get("light") == "red" else 0
        except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "auto-harness":
        import subprocess as _sp
        import tempfile as _tf
        from .auto_harness import synthesize_probe_harness
        try:
            res = synthesize_probe_harness(args.repo)
            if args.output and res.get("script"):
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(res["script"], encoding="utf-8")
                res["written_to"] = str(args.output.resolve())
            if args.run and res.get("status") == "ready" and res.get("script"):
                with _tf.NamedTemporaryFile("w", suffix=".py", encoding="utf-8", delete=False) as tf:
                    tf.write(res["script"])
                    probe_path = Path(tf.name)
                try:
                    proc = _sp.run(
                        [sys.executable, str(probe_path)],
                        capture_output=True,
                        text=True,
                        stdin=_sp.DEVNULL,
                        timeout=30,
                    )
                    res["execution"] = {
                        "returncode": proc.returncode,
                        "stdout": proc.stdout.strip()[:2000],
                        "stderr": proc.stderr.strip()[:500],
                    }
                finally:
                    probe_path.unlink(missing_ok=True)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("status") == "ready" else 1
        except (OSError, ValueError, _sp.TimeoutExpired) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "scrub":
        from .artifacts import scrub_container_artifact
        from .sanitize import sanitize_text, strip_zero_width
        try:
            src = args.file.resolve()
            dst = args.output.resolve()
            if src == dst:
                raise ValueError("Output path must differ from source file (original is never modified)")
            ext = src.suffix.lower()
            if ext in {".pptx", ".xlsx", ".docx", ".zip"}:
                res = scrub_container_artifact(src, strip_embeddings=not args.keep_embeddings)
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(res["cleaned_bytes"])
                out = {
                    "mode": "container",
                    "output": str(dst),
                    "removed_parts": res["removed_parts"],
                    "removed_hidden_sheets": res["removed_hidden_sheets"],
                    "verified_clean": res["verified_clean"],
                }
            else:
                raw = src.read_text(encoding="utf-8", errors="replace")
                stripped, zw_n = strip_zero_width(raw)
                cleaned, counts = sanitize_text(stripped)
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(cleaned, encoding="utf-8")
                out = {
                    "mode": "text",
                    "output": str(dst),
                    "zero_width_removed": zw_n,
                    "redactions": sum(counts.values()) + zw_n,
                    "verified_clean": True,
                }
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0 if out["verified_clean"] else 2
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "snapshot":
        from .folder_snapshots import FolderSnapshotStore
        try:
            st = FolderSnapshotStore(args.store)
            if args.action == "create":
                print(json.dumps(st.create(args.source_id, args.target, label=args.label), ensure_ascii=False, indent=2))
            elif args.action == "list":
                print(json.dumps(st.list(args.source_id), ensure_ascii=False, indent=2))
            else:
                if not args.snap_id:
                    raise ValueError("--id is required for snapshot restore")
                print(json.dumps(st.restore(args.source_id, args.target, args.snap_id), ensure_ascii=False, indent=2))
            return 0
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "contract-diff":
        from .contract_diff import diff_git_contracts
        try:
            res = diff_git_contracts(args.repo, base_ref=args.base, head_ref=args.head)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 1 if res.get("has_breaking") else 0
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "ci-init":
        from .ci_gate import render_ci_template
        try:
            tpl = render_ci_template(args.target)
            if args.write:
                dest = args.write.resolve() / tpl["filename"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(tpl["content"], encoding="utf-8")
                tpl["written_to"] = str(dest)
            print(json.dumps(tpl, ensure_ascii=False, indent=2))
            return 0
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "chaos":
        from .chaos import run_chaos_suite, run_demo_chaos_suite
        try:
            if args.demo:
                res = run_demo_chaos_suite(args.output)
            else:
                if not args.repo or not args.script:
                    raise ValueError("Specify <repo> <script> or pass --demo")
                res = run_chaos_suite(args.repo, args.script, output_dir=args.output)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res["breached_count"] == 0 else 2
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "suite":
        from .regression_suite import RegressionSuiteRunner
        try:
            runner = RegressionSuiteRunner(args.store)
            res = runner.run_suite()
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res["current"]["failed"] == 0 else 1
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "postmortem":
        from .postmortem import build_unified_postmortem
        try:
            payload = json.loads(args.source.read_text(encoding="utf-8"))
            pm = build_unified_postmortem(payload)
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(pm["markdown"], encoding="utf-8")
                print(json.dumps({"output": str(args.output.resolve()), "fingerprint": pm["fingerprint"]}, ensure_ascii=False, indent=2))
            else:
                print(pm["markdown"])
            return 0
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "swarm-import":
        from .swarm_bridge import import_swarm_trajectory_archive
        try:
            res = import_swarm_trajectory_archive(
                args.archive,
                diagnosis_path=args.diagnosis,
                redact=not args.no_redact,
            )
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "export-rsi":
        from .swarm_bridge import build_rsi_cases_from_investigation, export_rsi_dataset_file
        try:
            src = args.source.resolve()
            meta_file = (src / "meta.json") if src.is_dir() else src
            payload = json.loads(meta_file.read_text(encoding="utf-8"))
            dataset = build_rsi_cases_from_investigation(
                payload,
                case_id_prefix=args.prefix,
                normal_control_input=args.control_input,
                normal_control_rubric=args.control_rubric,
            )
            written = export_rsi_dataset_file(dataset, args.output)
            print(json.dumps({
                "path": written["path"],
                "case_count": written["case_count"],
                "case_ids": written["case_ids"],
                "sha256": written["sha256"],
                "summary": dataset["summary"],
            }, ensure_ascii=False, indent=2))
            return 0
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "patch-compete":
        from .patch_compete import GateCase, PatchCandidate, compete_patches
        try:
            spec = json.loads(args.spec.read_text(encoding="utf-8"))
            if not isinstance(spec, dict):
                raise ValueError("Spec file must contain a JSON object")
            cands = [PatchCandidate(**c) for c in spec.get("candidates") or []]
            cases = [GateCase(**g) for g in spec.get("cases") or []]
            res = compete_patches(
                args.repo,
                str(spec["script_rel"]),
                cands,
                cases,
                repeat=args.repeat,
                export_dir=args.export_pytest, export_mode=args.export_mode,
                run_self_check=bool(args.export_pytest),
            )
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                summary = {
                    "winner": res["winner"],
                    "repeat": res["repeat"],
                    "has_flaky": res["has_flaky"],
                    "ranking": res["ranking"],
                    "candidates": [
                        {
                            "name": c["name"],
                            "kind": c["kind"],
                            "gates": c["gates"],
                            "stability": c["stability"],
                            "pass_pow_k": c["pass_pow_k"],
                            "elapsed_ms": c["elapsed_ms"],
                            "rejection_reason": c["rejection_reason"],
                        }
                        for c in res["candidates"]
                    ],
                    "export": res["export"],
                }
                print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0 if (res["winner"] is not None and not res["has_flaky"]) else 2
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "doctor":
        from .ci_gate import run_doctor
        print(json.dumps(run_doctor(port=args.port), ensure_ascii=False, indent=2))
        return 0
    if args.command == "quickstart":
        from .ci_gate import run_quickstart
        print(json.dumps(run_quickstart(args.output), ensure_ascii=False, indent=2))
        return 0
    if args.command == "sanitize":
        from .sanitize import sanitize_path
        try:
            rec = sanitize_path(
                args.target,
                output_dir=args.output,
                in_place=args.in_place,
                receipt_path=args.receipt,
            )
            print(json.dumps(rec, ensure_ascii=False, indent=2))
            return 0 if rec["clean_verified"] else 1
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "bundle":
        from .bundle import export_html_bundle
        try:
            payload = json.loads(args.source.read_text(encoding="utf-8"))
            info = export_html_bundle(
                payload,
                args.output,
                title=args.title,
                sanitize=not args.no_sanitize,
            )
            print(json.dumps(info, ensure_ascii=False, indent=2))
            return 0
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "memory":
        from .behavior_memory import BehaviorMemoryStore
        store = BehaviorMemoryStore(args.store)
        if args.action == "list":
            rows = store.list_rules(include_superseded=args.include_superseded)
        else:
            rows = store.recall(
                changed_files=args.changed,
                query=args.query,
                include_superseded=args.include_superseded,
            )
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if args.command == "audit-a2a":
        from .a2a_audit import audit_a2a_card_file
        try:
            res = audit_a2a_card_file(
                args.card_json,
                baseline_path=args.baseline,
                update_baseline=args.update_baseline,
                allow_localhost=args.allow_localhost,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 2 if res.get("light") == "red" else 0
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "verify-receipt":
        from .provenance import verify_provenance_receipt
        try:
            report_payload = None
            if args.report is not None:
                loaded = json.loads(args.report.read_text(encoding="utf-8"))
                if not isinstance(loaded, dict):
                    raise ValueError("--report must contain a JSON object")
                report_payload = {
                    k: v for k, v in loaded.items() if k not in {"receipt_path", "receipt_digest"}
                }
            res = verify_provenance_receipt(
                args.receipt_json,
                report_payload=report_payload,
                repro_test_files=args.repro_test or None,
                expected_tool_pin_sha256=args.expected_tool_pin,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("valid") else 2
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "anti-gaming":
        from .anti_gaming import audit_repro_test_source, verify_guard_fix_semantics
        try:
            if args.buggy_repo is not None:
                res = verify_guard_fix_semantics(
                    args.test_file,
                    args.buggy_repo,
                    fixed_repo=args.fixed_repo,
                )
            else:
                if not args.test_file.is_file():
                    raise ValueError(f"Test file does not exist: {args.test_file}")
                source = args.test_file.read_text(encoding="utf-8", errors="replace")
                res = audit_repro_test_source(source, filename=args.test_file.name)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("passed") else 2
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "advise":
        from .ci_gate import release_advice
        try:
            report = release_advice(args.repo, args.changed, memory_root=args.memory_root,
                                    store_root=args.store_root, project=args.project, source_id=args.source_id)
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return int(report["release"] == "block")
    if args.command == "ci-gate":
        import os as _os
        from .ci_gate import render_github_step_summary, run_ci_gate
        try:
            res = run_ci_gate(
                args.repo,
                memory_root=args.memory_root, store_root=args.store_root,
                project=args.project, source_id=args.source_id,
                changed_files=args.changed,
                repro_tests=args.repro,
                require_regression=args.require_regression,
                sarif_out=args.sarif,
                md_out=args.markdown,
                junit_out=args.junit_out,
                summary_out=args.summary_out,
                receipt_out=args.receipt_out,
                model_id=args.model_id,
                tool_pin_sha256=args.tool_pin_sha256,
            )
            output_json = json.dumps(res, ensure_ascii=False, indent=2)
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        gh_summary = _os.environ.get("GITHUB_STEP_SUMMARY")
        if not args.summary_out and gh_summary:
            summary_path = Path(gh_summary)
            summary_path.parent.mkdir(parents=True, exist_ok=True)
            summary_text = render_github_step_summary(res) if res.get("receipt_digest") else res["step_summary"]
            if not summary_text.endswith("\n"):
                summary_text += "\n"
            with summary_path.open("a", encoding="utf-8") as sf:
                sf.write(summary_text)
        print(output_json)
        return int(res["exit_code"])
    if args.command == "bisect":
        from .bisect_git import bisect_commits, make_pytest_predicate
        try:
            pred = make_pytest_predicate(args.pytest_file)
            res = bisect_commits(args.repo, args.good, args.bad, pred)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("status") == "found" else 2
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "step-bisect":
        from .step_bisect import bisect_steps
        try:
            labels = None
            total_steps = max(2, int(args.steps))
            culprit_step = max(1, min(total_steps, int(args.culprit_demo)))
            if args.spec:
                spec = json.loads(args.spec.read_text(encoding="utf-8"))
                if not isinstance(spec, dict):
                    raise ValueError("Spec file must contain a JSON object")
                raw_labels = spec.get("step_labels")
                if isinstance(raw_labels, list) and raw_labels:
                    labels = [str(x) for x in raw_labels]
                    total_steps = len(labels)
                elif "total_steps" in spec:
                    total_steps = max(2, int(spec["total_steps"]))
                culprit_step = max(1, min(total_steps, int(spec.get("culprit_step", culprit_step))))

            def _run_from_step(diverge_after: int, apply_fix: bool) -> dict:
                contaminated = (not apply_fix) or (diverge_after >= culprit_step)
                return {
                    "passed": not contaminated,
                    "detail": (
                        f"fork_after={diverge_after} apply_fix={apply_fix} -> "
                        + ("contaminated" if contaminated else "clean")
                    ),
                }

            res = bisect_steps(
                total_steps,
                _run_from_step,
                step_labels=labels,
                verify_stability=not args.no_stability,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("status") == "found" else 2
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "scan":
        from .intake import draft_manifest, scan_repo
        try:
            profile = scan_repo(args.repo)
            print(draft_manifest(profile) if args.draft_yaml else json.dumps(profile, ensure_ascii=False, indent=2))
            return 0
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "trace":
        from .trace import trace_script
        try:
            iv = json.loads(args.interventions) if args.interventions else None
            extra = list(args.script_args or [])
            if extra and extra[0] == "--":
                extra = extra[1:]
            result = trace_script(
                args.repo,
                args.script,
                output_dir=args.output,
                script_args=extra,
                project=args.project,
                interventions=iv,
                timeout=args.timeout,
                offline=args.offline,
                replay_from=args.replay_from,
                diverge_at=args.diverge_at,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["returncode"] == 0 else 1
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command in ("runs", "diagnose"):
        from .runs import RunStore, diff_runs
        store = RunStore(args.store)
        try:
            if args.command == "diagnose":
                from contextlib import redirect_stdout
                with redirect_stdout(sys.stderr):
                    from .diagnose import investigate_manifest
                    result = asyncio.run(investigate_manifest(
                        args.manifest, store, mode=args.mode, budget=args.budget,
                        env_file=args.env_file, provider=args.provider))
            elif not args.ids:
                result = store.list_runs(project=args.project)
            elif len(args.ids) == 1:
                result = store.load_run(args.ids[0])
            elif len(args.ids) == 2:
                result = diff_runs(store, *args.ids)
            else:
                parser.error("Supply at most two run IDs")
            print(json.dumps(result, ensure_ascii=False, indent=2))
        except (ValueError, OSError, RuntimeError) as exc:
            parser.error(str(exc))
        return 0
    if args.command == "web":
        try:
            import uvicorn
            from .workbench import create_app
        except ModuleNotFoundError as exc:
            print(f'缺少可选依赖 {exc.name}。请运行：pip install "agentbisect[web]" 或 "agentbisect[all]"', file=sys.stderr)
            return 1
        uvicorn.run(create_app(args.output, archive=args.run, case=args.case, worktrees=args.worktree,
                               evidence=args.evidence, manifests_root=args.manifests_root), host="127.0.0.1", port=args.port)
        return 0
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
    try:
        from .checkpoint import Mismatch, Store
        from .demo import selfcheck
    except ModuleNotFoundError as exc:
        print(f'缺少可选依赖 {exc.name}。请运行：pip install "agentbisect[all]"', file=sys.stderr)
        return 1
    try:
        if args.command == "stage":
            from .agent import configured_model
            from .staging import stage
            model, info = configured_model(args.env_file, args.provider)
            print(json.dumps(asyncio.run(stage(model, info, args.output))))
        elif args.command == "handoff":
            from .handoff import handoff
            verdicts = asyncio.run(handoff(args.output, args.budget))
            print(json.dumps(verdicts))
        elif args.command == "selfcheck":
            report = asyncio.run(selfcheck(args.output, args.sample))
            print(json.dumps(dict(report=str(args.output / "report.json"),
                                  continuous=report["continuous"]["outcome"],
                                  rebuilt=report["rebuilt"]["outcome"],
                                  differences=report["rebuilt"]["differences"])))
        elif args.command == "investigate":
            from .investigate import investigate
            result = asyncio.run(investigate(args.run, args.output, args.pairs))
            print(json.dumps(dict(status=result["watcher"]["status"],
                                  candidates=result["trace"]["candidates"],
                                  decision=(result["matrix"] or {}).get("decision"),
                                  report=str(args.output / "report.html"))))
        elif args.command == "compete":
            from .compete import compete
            output = args.output or Path("runs") / ("review-" + secrets.token_hex(4))
            result = asyncio.run(compete(args.case, args.worktree, output, seed=args.seed, excel=args.excel))
            print(json.dumps(dict(calibrated=result["calibration"]["passed"],
                                  verdicts={k: v["verdict"] for k, v in result["outcomes"].items()},
                                  report=str(output / "report.html"))))
            if not result["calibration"]["passed"]:
                return 2
        elif args.command == "rerun":
            from .replay import rerun
            result = asyncio.run(rerun(args.run, args.output, args.change,
                                       expected_checkpoint=args.checkpoint))
            print(json.dumps(dict(selected=result["selected"], before=result["before"]["partner_hits"],
                                  after=result["after"]["partner_hits"], outcome=result["after"]["outcome"],
                                  report=str(args.output / "report.json"))))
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
