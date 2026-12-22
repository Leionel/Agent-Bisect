"""RecorderCheckDeliveryTool: inspect nested OOXML/ZIP artifacts before delivery."""
from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
import zipfile
import zlib
from typing import Any

from openjiuwen.core.foundation.tool import Tool, ToolCard

_logger = logging.getLogger(__name__)
_INSTALL_HINT = '缺少可选依赖 agentbisect，请先执行: pip install "agentbisect[openjiuwen]"'
_MAX_PATTERNS = 16
_MAX_PATTERN_LEN = 128


def _get(inputs: Any, key: str, default: Any = None) -> Any:
    if isinstance(inputs, dict):
        return inputs.get(key, default)
    return getattr(inputs, key, default)


class RecorderCheckDeliveryTool(Tool):
    """Inspect .pptx/.xlsx/.docx/.zip for hidden sheets, comments, embeddings, and patterns."""

    def __init__(self) -> None:
        super().__init__(
            ToolCard(
                id="recorder_check_delivery",
                name="recorder_check_delivery",
                description="外发前检查 .pptx/.xlsx/.docx/.zip 内部批注、隐藏表、嵌套附件及自定义敏感模式，可选对比双版本。",
                input_params={
                    "type": "object",
                    "properties": {
                        "file_path": {"type": "string", "description": "待检查文件路径"},
                        "other_path": {"type": "string", "description": "可选对照文件路径"},
                        "forbidden_patterns": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "可选敏感词或正则列表（最多 16 条）",
                        },
                    },
                    "required": ["file_path"],
                },
            )
        )

    async def invoke(self, inputs: Any, **kwargs: Any) -> dict[str, Any]:
        file_path = str(_get(inputs, "file_path", "")).strip()
        other_path = str(_get(inputs, "other_path", "") or "").strip()
        patterns = _get(inputs, "forbidden_patterns")
        if not file_path:
            return {"success": False, "error": "缺少必填参数 file_path"}
        normalized_patterns: list[str] | None = None
        if patterns is not None:
            if not isinstance(patterns, (list, tuple)):
                return {"success": False, "error": "forbidden_patterns 必须是字符串列表"}
            if len(patterns) > _MAX_PATTERNS:
                return {"success": False, "error": f"forbidden_patterns 最多支持 {_MAX_PATTERNS} 条"}
            for item in patterns:
                if not isinstance(item, str) or not (1 <= len(item) <= _MAX_PATTERN_LEN):
                    return {
                        "success": False,
                        "error": f"forbidden_patterns 每项必须是 1-{_MAX_PATTERN_LEN} 字符的非空字符串",
                    }
            normalized_patterns = list(patterns)
        try:
            from agentbisect.artifacts import compare_containers, inspect_container
        except ImportError:
            return {"success": False, "error": _INSTALL_HINT}
        try:
            result = inspect_container(file_path, forbidden_patterns=normalized_patterns)
            if other_path:
                result["comparison"] = compare_containers(file_path, other_path)
            return {"success": True, **result}
        except (OSError, ValueError, TypeError, KeyError, zipfile.BadZipFile, ET.ParseError, zlib.error) as exc:
            return {"success": False, "error": str(exc)}
        except Exception as exc:
            _logger.warning("RecorderCheckDeliveryTool failed for %s: %s", file_path, exc)
            return {"success": False, "error": str(exc)}

    async def stream(self, inputs: Any, **kwargs: Any):
        yield await self.invoke(inputs, **kwargs)
