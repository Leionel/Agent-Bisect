"""Tests for v0.9 Day 3 postmortem hardening (SVG XML safety, dual-layer redaction, HTML Section 3,
unified postmortem entry) and SwarmSkill 0.8.0 validator compliance (0 warnings, 0 errors).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from agentbisect.postmortem import (
    build_postmortem_payload,
    build_unified_postmortem,
    compute_incident_fingerprint,
    render_postmortem_html,
    render_postmortem_markdown,
)
from agentbisect.regression_suite import build_postmortem_markdown

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO_ROOT / "src" / "agentbisect" / "skills" / "counterfactual-bug-hunt"
_HOST = Path(os.environ.get("AGENTBISECT_SWARM_ROOT") or REPO_ROOT.parent / "evidence" / "1223")
VALIDATOR_SCRIPT = (
    (_HOST / "swarm" if (_HOST / "swarm").is_dir() else _HOST)
    / "jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin"
    / "references/capabilities/swarmskill-creator/scripts/validate_swarmskill.py"
)


def test_postmortem_svg_truncates_before_escape_and_parses_as_xml() -> None:
    inv_meta = {
        "inv_id": "inv-svg-xml-001",
        "project": "xml-safety-demo",
        "question": "Verify SVG label truncation does not break XML entities.",
        "verdict": {"release": "block"},
    }
    who_when = {
        "mode": "ddmin_conjunctive",
        "who_agents": ["agent<alpha>&\"'"],
        "when_steps": [1],
        "verified_1_minimal": True,
        "task_recovered": True,
        "step_crs": [
            {
                "step": 1,
                "agent": "a<b&c\"'d",
                "label": "check<tag>&\"'very_long_label_tail_1234567890",
                "crs": 0.91,
                "is_culprit": True,
            },
            {
                "step": 2,
                "agent": "ok&\"'<>",
                "label": "x" * 24 + "<>&\"'",
                "crs": 0.25,
                "is_culprit": False,
            },
        ],
    }
    payload = build_postmortem_payload(inv_meta, who_when=who_when)
    html_doc = render_postmortem_html(payload)
    match = re.search(r"(<svg\b.*?</svg>)", html_doc, flags=re.DOTALL)
    assert match is not None, "Expected embedded <svg> block in HTML output"
    root = ET.fromstring(match.group(1))
    assert root.tag.endswith("svg")
    texts = [el.text or "" for el in root.iter() if el.tag.endswith("text")]
    assert any("check<tag>&\"'" in t for t in texts)


def test_postmortem_dual_layer_redaction_and_extended_path_scrubbing() -> None:
    inv_meta = {
        "inv_id": "inv-redact-002",
        "project": "redact-demo",
        "question": (
            "Secret sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890 "
            "UNC \\\\corp-fs\\private-share\\team\\dump.csv "
            "POSIX /tmp/secret_run/out.log /var/log/agent/svc.log /opt/internal/cfg.yaml /private/var/folders/x/y "
            "mail alice@corp-secret.io "
            "win D:\\Secret\\repo\\app.py"
        ),
        "verdict": {"release": "hold"},
    }
    payload = build_postmortem_payload(inv_meta)
    q = payload["question"]
    assert "[REDACTED_BY_AGENTBISECT_DLP]" in q
    assert "sk-proj-ABCDEF" not in q
    assert "corp-fs" not in q and "private-share" not in q
    assert "/tmp/" not in q and "secret_run" not in q
    assert "/var/" not in q and "/opt/" not in q and "/private/" not in q
    assert "alice@corp-secret.io" not in q
    assert "<REDACTED_EMAIL>" in q
    assert "D:\\Secret\\repo" not in q

    md = render_postmortem_markdown(payload)
    html_out = render_postmortem_html(payload)
    for blob in (md, html_out):
        assert "[REDACTED_BY_AGENTBISECT_DLP]" in blob
        assert "corp-fs" not in blob
        assert "/tmp/" not in blob
        assert "/var/" not in blob
        assert "alice@corp-secret.io" not in blob


def test_postmortem_html_section3_and_repro_metadata() -> None:
    inv_meta = {
        "inv_id": "inv-sec3-003",
        "project": "sec3-demo",
        "question": "Check HTML Section 3 alignment with Markdown.",
        "verdict": {"release": "allow", "delivery": "pass", "explanation": "confirmed_minimal"},
        "bisect_result": {"status": "found", "first_bad_commit": "deadbeef1234", "probes": [1, 2]},
        "exports": [{"name": "test_fix", "test_file": "/tmp/export_dir/test_fix.py", "self_check": {"passed": True}}],
    }
    payload = build_postmortem_payload(
        inv_meta,
        compete_result={"winner": "candidate_b", "patch_sha256": "abc123sha"},
        memory_forgetting={"verdict": "pass", "naive_delete_had_forget_deficit": True},
        dna_matches=[{"dna_id": "DNA-42"}, {"dna_id": "DNA-99"}],
        tested_commit="cafebabe5678",
        patch_sha256="patchsha999",
        repro_command="python -m pytest -q test_fix.py",
    )
    md = render_postmortem_markdown(payload)
    html_out = render_postmortem_html(payload)

    assert payload["tested_commit"] == "cafebabe5678"
    assert payload["patch_sha256"] == "patchsha999"
    assert payload["repro_command"] == "python -m pytest -q test_fix.py"
    for expected in ("Patch Compete Winner", "candidate_b", "Memory Forgetting Verdict", "DNA-42", "cafebabe5678", "python -m pytest -q test_fix.py"):
        assert expected in md
        assert expected in html_out

    # Auto-extraction fallback from inv_meta
    auto_payload = build_postmortem_payload(inv_meta)
    assert auto_payload["tested_commit"] == "deadbeef1234"
    assert auto_payload["repro_command"] == "python -m pytest -q test_fix.py"


def test_build_unified_postmortem_and_regression_suite_delegation(tmp_path: Path) -> None:
    inv1 = {
        "inv_id": "1111aaaa2222bbbb3333cccc4444dddd",
        "project": "uni-demo",
        "question": "Leak sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890 at \\\\srv\\share\\f.txt",
        "status": "completed",
        "verdict": {"release": "block"},
        "hypotheses": [
            {
                "hyp_id": "H1",
                "status": "confirmed",
                "statement": "Stale cache entry reused",
                "evidence_ref": "runabcdef1234",
                "reverse_checked": True,
            }
        ],
        "intake_brief": {"drift_suspects": [{"kind": "stale_cache", "file": "cache.py"}]},
        "exports": [{"test_file": str(tmp_path / "test_repro.py"), "self_check": {"passed": True}}],
    }
    inv2 = dict(inv1, inv_id="5555eeee6666ffff7777888899990000")
    loaded = {"meta": inv1, "rules": [{"rule_id": "R1", "text": "Always hash input bytes"}]}

    uni = build_unified_postmortem(loaded, all_investigations=[inv1, inv2], tested_commit="abc1234")
    flat_uni = build_unified_postmortem(inv1, all_investigations=[{"meta": inv1}, {"meta": inv2}])
    delegated = build_postmortem_markdown(loaded, all_investigations=[inv1, inv2])

    expected_keys = {"inv_id", "fingerprint", "recurrence_count", "related_inv_ids", "filename", "markdown", "html", "payload"}
    assert expected_keys.issubset(uni.keys())
    assert expected_keys.issubset(delegated.keys())
    assert uni["fingerprint"] == compute_incident_fingerprint(inv1) == flat_uni["fingerprint"] == delegated["fingerprint"]
    assert uni["recurrence_count"] == 1
    assert flat_uni["recurrence_count"] == 1
    assert "事故复盘单" in uni["markdown"]
    assert "R1" in uni["markdown"]
    assert "abc1234" in uni["markdown"] and "abc1234" in uni["html"]
    assert "[REDACTED_BY_AGENTBISECT_DLP]" in uni["markdown"]
    assert "srv" not in uni["markdown"]

    # CLI postmortem emits unified sanitized markdown
    inv_file = tmp_path / "loaded.json"
    inv_file.write_text(json.dumps(loaded), encoding="utf-8")
    out_md = tmp_path / "pm.md"
    cp = subprocess.run(
        [sys.executable, "-m", "agentbisect", "postmortem", str(inv_file), "--output", str(out_md)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert cp.returncode == 0, cp.stderr
    md_text = out_md.read_text(encoding="utf-8")
    assert uni["fingerprint"] in md_text
    assert "[REDACTED_BY_AGENTBISECT_DLP]" in md_text


def test_swarmskill_080_12_tools_and_official_validator_zero_warnings() -> None:
    sk_text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "9 个通用" not in sk_text
    assert "12 个通用" in sk_text
    assert 'version: "0.8.0"' in sk_text

    assert VALIDATOR_SCRIPT.is_file(), f"Official validator not found: {VALIDATOR_SCRIPT}"
    cp = subprocess.run(
        [sys.executable, str(VALIDATOR_SCRIPT), str(SKILL_DIR)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    combined = cp.stdout + "\n" + cp.stderr
    assert cp.returncode == 0, combined
    assert "[PASS] 0 warning(s), 0 error(s)." in combined
