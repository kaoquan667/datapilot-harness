"""产出类工具：把分析结果落成文件。

这是整个工具集里唯一的「写」操作，所以单独隔离出来，
路径必须落在 outputs/ 之内，防止模型写出工作区。
"""

from __future__ import annotations

from pathlib import Path

from ..config import Settings
from ..schemas import ToolSpec
from .registry import ToolRegistry


def register_report_tools(registry: ToolRegistry, conf: Settings) -> None:
    def write_report(title: str, markdown: str) -> str:
        safe_title = "".join(c for c in title if c.isalnum() or c in "-_（）()") or "report"
        target = (conf.output_dir / f"{safe_title}.md").resolve()
        if conf.output_dir.resolve() not in target.parents:
            raise ValueError("报告只能写入 outputs/ 目录")
        conf.output_dir.mkdir(parents=True, exist_ok=True)
        target.write_text(markdown, encoding="utf-8")
        return f"已写入 {target.name}（{len(markdown)} 字）"

    registry.register(
        ToolSpec(
            name="write_report",
            description=(
                "把结论整理成 Markdown 报告写入 outputs/ 目录。"
                "只在你已经拿到需要的数据之后调用；报告里应包含关键数字与口径说明。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "文件名（不含扩展名），建议用中文短语"},
                    "markdown": {"type": "string", "description": "完整 Markdown 正文"},
                },
                "required": ["title", "markdown"],
            },
            side_effect=True,
        ),
        write_report,
    )
