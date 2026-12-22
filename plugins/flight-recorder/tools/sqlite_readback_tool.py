"""RecorderSqliteReadbackTool: read-only SQLite verification before retrying writes."""
from __future__ import annotations

import sqlite3
from typing import Any

from openjiuwen.core.foundation.tool import Tool, ToolCard

_INSTALL_HINT = '缺少可选依赖 agentbisect，请先执行: pip install "agentbisect[openjiuwen]"'


def _get(inputs: Any, key: str, default: Any = None) -> Any:
    if isinstance(inputs, dict):
        return inputs.get(key, default)
    return getattr(inputs, key, default)


class RecorderSqliteReadbackTool(Tool):
    """Inspect a SQLite database read-only to confirm whether prior writes landed."""

    def __init__(self) -> None:
        super().__init__(
            ToolCard(
                id="recorder_sqlite_readback",
                name="recorder_sqlite_readback",
                description="在写入工具超时准备重试前，以只读连接核对本地 SQLite 文件的表行数与内容摘要。",
                input_params={
                    "type": "object",
                    "properties": {
                        "db_path": {"type": "string", "description": "本地 SQLite 数据库文件路径"},
                    },
                    "required": ["db_path"],
                },
            )
        )

    async def invoke(self, inputs: Any, **kwargs: Any) -> dict[str, Any]:
        db_path = str(_get(inputs, "db_path", "")).strip()
        if not db_path:
            return {"success": False, "error": "缺少必填参数 db_path"}
        try:
            from agentbisect.runs import snapshot_sqlite
        except ImportError:
            return {"success": False, "error": _INSTALL_HINT}
        try:
            return {"success": True, **snapshot_sqlite(db_path)}
        except (OSError, ValueError, sqlite3.Error) as exc:
            return {"success": False, "error": str(exc)}

    async def stream(self, inputs: Any, **kwargs: Any):
        yield await self.invoke(inputs, **kwargs)
