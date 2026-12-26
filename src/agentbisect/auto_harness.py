"""Experimental deterministic Auto-Harness synthesizer from L1 AST intake (exp/v08-eval).

Bridges L1 static repo intake (`intake.scan_repo`) to a runnable isolated probe
scaffold so an investigator agent does not burn budget guessing imports, boolean
toggle switches, or temp fixtures. Explicitly flags missing imports and leaves
domain assertions for user/agent.
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from .intake import scan_repo


def _extract_func_signals(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    qualname: str,
    rel_path: str = "",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    args = node.args
    pos_names = [a.arg for a in args.args]
    pos_defaults = list(args.defaults)
    offset = len(pos_names) - len(pos_defaults)
    params: list[str] = []
    toggles: list[dict[str, Any]] = []
    for idx, pname in enumerate(pos_names):
        if idx >= offset:
            dnode = pos_defaults[idx - offset]
            if isinstance(dnode, ast.Constant) and isinstance(dnode.value, bool):
                toggles.append({"func": qualname, "param": pname, "default": dnode.value})
                params.append(f"{pname}={dnode.value!r}")
            else:
                params.append(f"{pname}=...")
        else:
            params.append(pname)
    for kw_arg, kw_def in zip(args.kwonlyargs, args.kw_defaults):
        if isinstance(kw_def, ast.Constant) and isinstance(kw_def.value, bool):
            toggles.append({"func": qualname, "param": kw_arg.arg, "default": kw_def.value})
            params.append(f"{kw_arg.arg}={kw_def.value!r}")
        else:
            params.append(f"{kw_arg.arg}=..." if kw_def is not None else kw_arg.arg)
    sig: dict[str, Any] = {"name": qualname, "params": params}
    if rel_path:
        sig["file"] = rel_path
    return sig, toggles


def _extract_public_ast_signals(
    py_file: Path,
    *,
    rel_path: str = "",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract public function/class-method signatures & boolean defaults via AST (no execution)."""
    signatures: list[dict[str, Any]] = []
    boolean_toggles: list[dict[str, Any]] = []
    try:
        tree = ast.parse(py_file.read_text(encoding="utf-8", errors="replace"), filename=str(py_file))
    except (OSError, SyntaxError):
        return signatures, boolean_toggles

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("_"):
                continue
            sig, toggles = _extract_func_signals(node, node.name, rel_path=rel_path)
            signatures.append(sig)
            boolean_toggles.extend(toggles)
        elif isinstance(node, ast.ClassDef):
            if node.name.startswith("_"):
                continue
            for item in node.body:
                if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if item.name.startswith("_") and item.name != "__init__":
                    continue
                sig, toggles = _extract_func_signals(item, f"{node.name}.{item.name}", rel_path=rel_path)
                signatures.append(sig)
                boolean_toggles.extend(toggles)

    return signatures, boolean_toggles


def _select_target_candidates(root: Path, info: dict[str, Any]) -> list[str]:
    """Pick candidate Python modules: drift suspects -> entrypoints -> remaining non-test modules."""
    candidates: list[str] = []
    seen: set[str] = set()

    def _add_if_valid(raw: str, *, allow_tests: bool = False) -> None:
        rel = str(raw or "").strip().replace("\\", "/")
        if not rel or not rel.endswith(".py") or rel in seen:
            return
        if not allow_tests and ("tests" in Path(rel).parts or Path(rel).name.startswith("test_")):
            return
        if (root / rel).is_file():
            seen.add(rel)
            candidates.append(rel)

    for s in info.get("drift_suspects") or []:
        if isinstance(s, dict):
            _add_if_valid(str(s.get("file") or ""))
    for ep in info.get("entrypoints") or []:
        ep_path = str(ep.get("path") if isinstance(ep, dict) else ep)
        _add_if_valid(ep_path, allow_tests=True)

    py_non_setup = sorted(
        p.relative_to(root).as_posix()
        for p in root.rglob("*.py")
        if ".venv" not in p.parts
        and "tests" not in p.parts
        and p.name not in ("__init__.py", "setup.py")
    )
    for rel in py_non_setup:
        _add_if_valid(rel)

    if not candidates:
        py_setup = sorted(
            p.relative_to(root).as_posix()
            for p in root.rglob("setup.py")
            if ".venv" not in p.parts and "tests" not in p.parts
        )
        for rel in py_setup:
            _add_if_valid(rel)

    return candidates


def synthesize_probe_harness(
    repo_root: str | Path,
    *,
    scan_result: dict[str, Any] | None = None,
    portable: bool = False,
) -> dict[str, Any]:
    """Deterministically generate a runnable isolated probe scaffold from L1 intake."""
    root = Path(repo_root).resolve()
    info = scan_result if scan_result is not None else scan_repo(root)

    missing = list(info.get("missing_imports") or [])
    entrypoints = list(info.get("entrypoints") or [])
    tools = list(info.get("tools") or [])
    state_files = list(info.get("state_files") or [])

    candidates = _select_target_candidates(root, info)
    target_rel = candidates[0] if candidates else ""
    tool_names = [str(t.get("name") or "") for t in tools if isinstance(t, dict) and t.get("name")]
    has_sqlite = any(str(sf).endswith((".db", ".sqlite", ".sqlite3")) for sf in state_files)
    signatures: list[dict[str, Any]] = []
    boolean_toggles: list[dict[str, Any]] = []
    for rel in candidates[:3]:
        fp = root / rel
        if not fp.is_file():
            continue
        file_sigs, file_toggles = _extract_public_ast_signals(fp, rel_path=rel)
        signatures.extend(file_sigs)
        boolean_toggles.extend(file_toggles)
    signatures = signatures[:20]
    boolean_toggles = boolean_toggles[:20]

    if missing:
        return {
            "status": "missing_tool",
            "reason": "missing_third_party_imports",
            "missing_imports": missing,
            "target_rel": target_rel,
            "has_sqlite_state": has_sqlite,
            "script": "",
            "entrypoints": entrypoints,
            "tools_detected": tool_names,
            "public_signatures": signatures,
            "boolean_toggles": boolean_toggles,
        }

    lines = [
        '"""Auto-synthesized isolated probe scaffold (generated by AgentBisect L1 Auto-Harness)."""',
        "from __future__ import annotations",
        "import importlib.util",
        "import json",
        "import sqlite3" if has_sqlite else "import tempfile",
        "from pathlib import Path",
        "",
        f"BOOLEAN_TOGGLES = {boolean_toggles!r}",
        f"PUBLIC_SIGNATURES = {signatures[:20]!r}",
        "",
        "def load_target_module(repo_dir: Path, rel_path: str):",
        "    mod_path = (repo_dir / rel_path).resolve()",
        "    spec = importlib.util.spec_from_file_location('target_under_test', mod_path)",
        "    if spec is None or spec.loader is None:",
        "        raise RuntimeError(f'Cannot load {mod_path}')",
        "    mod = importlib.util.module_from_spec(spec)",
        "    spec.loader.exec_module(mod)",
        "    return mod",
        "",
        "def main() -> None:",
        "    repo_dir = Path(__file__).resolve().parent" if portable else f"    repo_dir = Path({str(root)!r})",
        f"    target_rel = {target_rel!r}",
        "    if not target_rel:",
        "        print(json.dumps({'status': 'no_python_entrypoint'}))",
        "        return",
        "    mod = load_target_module(repo_dir, target_rel)",
        "    callables = sorted(k for k, v in vars(mod).items() if callable(v) and not k.startswith('_'))",
        "    print(json.dumps({",
        "        'status': 'harness_ready',",
        "        'target': target_rel,",
        "        'callables': callables[:20],",
        "        'boolean_toggles': BOOLEAN_TOGGLES,",
        "        'public_signatures': PUBLIC_SIGNATURES,",
        "    }, ensure_ascii=False))",
        "    # DOMAIN_ASSERTION_SLOT: plug counterfactual input perturbation & non-LLM check here",
        "",
        "if __name__ == '__main__':",
        "    main()",
    ]

    return {
        "status": "ready" if target_rel else "missing_fact",
        "target_rel": target_rel,
        "tools_detected": tool_names,
        "has_sqlite_state": has_sqlite,
        "missing_imports": [],
        "boolean_toggles": boolean_toggles,
        "public_signatures": signatures,
        "script": "\n".join(lines) + "\n",
    }
