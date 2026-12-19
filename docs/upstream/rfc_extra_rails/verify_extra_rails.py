"""Isolated verification for the proposed OPENJIUWEN_EXTRA_RAILS helper.

Does NOT modify openjiuwen inside .venv. Executes the helper against a real
openjiuwen.core.single_agent.rail.base.AgentRail subclass and verifies:
1. Comma-separated pkg.mod:factory loading
2. Deduplication by rail class
3. Invalid factory warning/degradation without crash
4. Backward compatibility when OPENJIUWEN_EXTRA_RAILS is unset (and USE_RL_ONLINE_RAIL path untouched)
"""
from __future__ import annotations

import json
import logging
import os
import sys
import types
from pathlib import Path
from typing import Any

OUT_DEFAULT = Path(__file__).resolve().parents[4] / "evidence" / "V5-1222" / "verify_extra_rails.json"


def _append_env_extra_rails(rails: list[Any], logger: logging.Logger) -> list[Any]:
    from openjiuwen.core.single_agent.rail.base import AgentRail
    from openjiuwen.harness.manifest.introspect import resolve_factory

    raw = os.getenv("OPENJIUWEN_EXTRA_RAILS", "").strip()
    if not raw:
        return rails
    result = list(rails)
    seen_types = {type(r) for r in result}
    for spec in (part.strip() for part in raw.split(",")):
        if not spec:
            continue
        try:
            factory = resolve_factory(spec)
            rail = factory()
        except Exception as exc:
            logger.warning("Failed to load extra rail '%s': %s", spec, exc)
            continue
        if rail is None:
            continue
        if not isinstance(rail, AgentRail):
            logger.warning("Extra rail factory '%s' returned %s (expected AgentRail)", spec, type(rail).__name__)
            continue
        if type(rail) in seen_types:
            continue
        seen_types.add(type(rail))
        result.append(rail)
    return result


def verify(out_path: Path = OUT_DEFAULT) -> dict[str, Any]:
    from openjiuwen.core.single_agent.rail.base import AgentRail
    from openjiuwen.harness.factory import _append_env_online_training_rail

    class DummyRailA(AgentRail):
        pass

    class DummyRailB(AgentRail):
        pass

    fake_mod_name = "_ab_verify_extra_rails_mod"
    mod = types.ModuleType(fake_mod_name)
    mod.make_a = lambda: DummyRailA()
    mod.make_b = lambda: DummyRailB()
    mod.make_bad = lambda: "not-a-rail"
    mod.make_none = lambda: None
    sys.modules[fake_mod_name] = mod

    warnings: list[str] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            warnings.append(record.getMessage())

    log = logging.getLogger("verify_extra_rails")
    log.setLevel(logging.WARNING)
    handler = _CaptureHandler()
    log.addHandler(handler)

    prev = os.environ.get("OPENJIUWEN_EXTRA_RAILS")
    prev_rl = os.environ.get("USE_RL_ONLINE_RAIL")
    try:
        # 1. Unset -> zero side effect
        os.environ.pop("OPENJIUWEN_EXTRA_RAILS", None)
        base = [DummyRailA()]
        unset_res = _append_env_extra_rails(base, log)
        check_unset = len(unset_res) == 1 and isinstance(unset_res[0], DummyRailA)

        # 2. Comma-separated load + class deduplication + None skip + invalid specs degrade cleanly
        os.environ["OPENJIUWEN_EXTRA_RAILS"] = (
            f"{fake_mod_name}:make_a, "
            f"{fake_mod_name}:make_b, "
            f"{fake_mod_name}:make_none, "
            f"{fake_mod_name}:make_bad, "
            "nonexistent.module.xyz:build"
        )
        loaded = _append_env_extra_rails(base, log)
        type_names = [type(r).__name__ for r in loaded]
        check_load_dedup = type_names == ["DummyRailA", "DummyRailB"]
        check_warn_degrade = len(warnings) >= 2 and any("not-a-rail" in w or "str" in w for w in warnings)

        # 3. Existing USE_RL_ONLINE_RAIL path remains unchanged when unset
        os.environ.pop("USE_RL_ONLINE_RAIL", None)
        rl_res = _append_env_online_training_rail(loaded, None)
        check_rl_compat = [type(r).__name__ for r in rl_res] == ["DummyRailA", "DummyRailB"]
    finally:
        if prev is None:
            os.environ.pop("OPENJIUWEN_EXTRA_RAILS", None)
        else:
            os.environ["OPENJIUWEN_EXTRA_RAILS"] = prev
        if prev_rl is None:
            os.environ.pop("USE_RL_ONLINE_RAIL", None)
        else:
            os.environ["USE_RL_ONLINE_RAIL"] = prev_rl
        sys.modules.pop(fake_mod_name, None)
        log.removeHandler(handler)

    verified = bool(check_unset and check_load_dedup and check_warn_degrade and check_rl_compat)
    report = {
        "schema": 1,
        "rfc": "OPENJIUWEN_EXTRA_RAILS",
        "status": "local_verified_pending_manual_pr",
        "checks": {
            "unset_noop": check_unset,
            "comma_load_and_dedup": check_load_dedup,
            "invalid_warning_degrade": check_warn_degrade,
            "existing_rl_env_compatible": check_rl_compat,
        },
        "loaded_types": type_names,
        "warnings_captured": warnings,
        "verified": verified,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    res = verify()
    print(json.dumps(res, ensure_ascii=False))
    sys.exit(0 if res["verified"] else 1)
