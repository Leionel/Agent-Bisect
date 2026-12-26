"""RecorderAuditMcpTool: zero-execution MCP tool poisoning & rug-pull auditor."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Sequence

from openjiuwen.core.foundation.tool import Tool, ToolCard

_INSTALL_HINT = '缺少可选依赖 agentbisect，请先执行: pip install "agentbisect[openjiuwen]"'


def _get(inputs: Any, key: str, default: Any = None) -> Any:
    if isinstance(inputs, dict):
        return inputs.get(key, default)
    return getattr(inputs, key, default)


def _init_allow_roots(allow_roots: Sequence[str | Path] | None) -> list[Path]:
    if allow_roots is not None:
        return [Path(r).expanduser().resolve() for r in allow_roots]
    env_roots = os.environ.get("AGENTBISECT_ALLOW_ROOTS", "").strip()
    if env_roots:
        return [Path(p.strip()).expanduser().resolve() for p in env_roots.split(os.pathsep) if p.strip()]
    return [Path.cwd().resolve(), Path(tempfile.gettempdir()).resolve()]


class RecorderAuditMcpTool(Tool):
    """Audit exported MCP tools/list metadata for poisoning and rug-pull drift without calling tools."""

    def __init__(self, allow_roots: Sequence[str | Path] | None = None) -> None:
        self._allow_roots = _init_allow_roots(allow_roots)
        super().__init__(
            ToolCard(
                id="recorder_audit_mcp",
                name="recorder_audit_mcp",
                description="零执行审计导出的 MCP tools/list JSON：检测隐藏提示词投毒、零宽字符、跨工具劫持与 Rug-Pull 指纹变化。",
                input_params={
                    "type": "object",
                    "properties": {
                        "tools_json_path": {"type": "string", "description": "导出的 tools/list JSON 文件路径"},
                        "baseline_path": {"type": "string", "description": "可选基线指纹 JSON 文件路径"},
                        "update_baseline": {"type": "boolean", "description": "是否用当前指纹更新基线"},
                    },
                    "required": ["tools_json_path"],
                },
            )
        )

    async def invoke(self, inputs: Any, **kwargs: Any) -> dict[str, Any]:
        manifest_raw = str(_get(inputs, "tools_json_path", "")).strip()
        baseline_raw = str(_get(inputs, "baseline_path", "")).strip()
        update_baseline = bool(_get(inputs, "update_baseline", False))
        if not manifest_raw:
            return {"success": False, "error": "缺少必填参数 tools_json_path"}
        try:
            from agentbisect.mcp_audit import audit_mcp_tools
            from agentbisect.security_utils import resolve_safe_path
        except ImportError:
            return {"success": False, "error": _INSTALL_HINT}
        try:
            manifest_file = resolve_safe_path(
                manifest_raw,
                self._allow_roots,
                expect_dir=False,
                must_exist=True,
                allowed_suffixes=(".json",),
            )
            raw = json.loads(manifest_file.read_text(encoding="utf-8"))
            tools = raw.get("tools", []) if isinstance(raw, dict) else raw
            if not isinstance(tools, list):
                return {"success": False, "error": "tools_json_path 必须为工具列表或包含 tools 字段的 JSON 对象"}
            baseline_path = (
                resolve_safe_path(
                    baseline_raw,
                    self._allow_roots,
                    expect_dir=False,
                    must_exist=False,
                    allowed_suffixes=(".json",),
                )
                if baseline_raw
                else None
            )
            report = audit_mcp_tools(tools, baseline_path=baseline_path, update_baseline=update_baseline)
            return {"success": True, **report}
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            return {"success": False, "error": str(exc)}

    async def stream(self, inputs: Any, **kwargs: Any):
        yield await self.invoke(inputs, **kwargs)
