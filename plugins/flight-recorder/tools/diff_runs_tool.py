"""RecorderDiffRunsTool: compare two recorded RunStore executions."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from openjiuwen.core.foundation.tool import Tool, ToolCard

_INSTALL_HINT = '缺少可选依赖 agentbisect，请先执行: pip install "agentbisect[openjiuwen]"'


def _get(inputs: Any, key: str, default: Any = None) -> Any:
    if isinstance(inputs, dict):
        return inputs.get(key, default)
    return getattr(inputs, key, default)


class RecorderDiffRunsTool(Tool):
    """Compare two recorded runs and return first divergence plus file diffs."""

    def __init__(self, default_store_dir: Path | str | None = None) -> None:
        self._default_store_dir = Path(
            default_store_dir
            or os.environ.get("FLIGHT_RECORDER_DIR")
            or (Path.home() / ".agentbisect" / "flight-recorder")
        )
        super().__init__(
            ToolCard(
                id="recorder_diff_runs",
                name="recorder_diff_runs",
                description="对比两次 RunStore 运行记录，返回首次行为分叉点、工具调用差异与输出文件差异。",
                input_params={
                    "type": "object",
                    "properties": {
                        "left_run_id": {"type": "string", "description": "左侧 32 位 hex 运行编号"},
                        "right_run_id": {"type": "string", "description": "右侧 32 位 hex 运行编号"},
                        "store_dir": {"type": "string", "description": "可选 RunStore 目录路径"},
                    },
                    "required": ["left_run_id", "right_run_id"],
                },
            )
        )

    async def invoke(self, inputs: Any, **kwargs: Any) -> dict[str, Any]:
        left_id = str(_get(inputs, "left_run_id", "")).strip()
        right_id = str(_get(inputs, "right_run_id", "")).strip()
        store_raw = _get(inputs, "store_dir")
        if not left_id or not right_id:
            return {"success": False, "error": "缺少必填参数 left_run_id 或 right_run_id"}
        try:
            from agentbisect.runs import RunStore, diff_runs
        except ImportError:
            return {"success": False, "error": _INSTALL_HINT}
        store_dir = Path(str(store_raw)) if store_raw else self._default_store_dir
        try:
            return {"success": True, **diff_runs(RunStore(store_dir), left_id, right_id)}
        except (OSError, ValueError, KeyError) as exc:
            return {"success": False, "error": str(exc)}

    async def stream(self, inputs: Any, **kwargs: Any):
        yield await self.invoke(inputs, **kwargs)
