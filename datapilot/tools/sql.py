"""数据类工具：把「看数据」这件事拆成四步，避免模型一上来就瞎写 SQL。"""

from __future__ import annotations

import json
from typing import Any

from ..config import Settings
from ..data.loader import Database
from ..schemas import ToolSpec
from .registry import ToolRegistry


def _fmt_table(columns: list[str], rows: list[list[Any]], max_rows: int = 30) -> str:
    """把结果渲染成对齐的文本表 —— 模型读表格比读 JSON 更准，也更省 token。"""
    if not columns:
        return "(空结果)"
    shown = rows[:max_rows]
    widths = [max(len(str(c)), *(len(str(r[i])) for r in shown)) if shown else len(str(c)) for i, c in enumerate(columns)]
    sep = " | ".join("-" * w for w in widths)
    lines = [" | ".join(str(c).ljust(widths[i]) for i, c in enumerate(columns)), sep]
    for r in shown:
        lines.append(" | ".join(str("" if v is None else v).ljust(widths[i]) for i, v in enumerate(r)))
    if len(rows) > max_rows:
        lines.append(f"... 仅显示前 {max_rows} 行，共 {len(rows)} 行")
    return "\n".join(lines)


def register_data_tools(
    registry: ToolRegistry,
    db: Database,
    conf: Settings,
) -> None:
    def list_tables() -> str:
        items = [
            {
                "table": t,
                "rows": db.tables[t],
                "columns": [c["name"] for c in db.describe(t)["columns"]],
            }
            for t in db.table_names()
        ]
        lines = [f"{i['table']}（{i['rows']} 行）: {', '.join(i['columns'])}" for i in items]
        return "\n".join(lines)

    def describe_table(table: str, include_sample: bool = True) -> str:
        info = db.describe(table)
        head = f"表 {info['table']}：{info['row_count']} 行\n字段："
        head += ", ".join(f"{c['name']}({c['type']})" for c in info["columns"])
        if include_sample and info["sample_rows"]:
            cols = list(info["sample_rows"][0].keys())
            rows = [list(r.values()) for r in info["sample_rows"]]
            head += "\n样本：\n" + _fmt_table(cols, rows)
        return head

    def sql_query(sql: str) -> str:
        result = db.query(sql, limit=conf.sql_row_limit)
        body = _fmt_table(result["columns"], result["rows"])
        meta = f"返回 {result['row_count']} 行"
        if result["truncated"]:
            meta += f"（已达上限 {conf.sql_row_limit}，结果被截断，建议加聚合或 LIMIT）"
        return f"{meta}\n{body}"

    registry.register(
        ToolSpec(
            name="list_tables",
            description="列出数据库里所有表、行数和字段名。不确定有哪些数据时先调它。",
            input_schema={"type": "object", "properties": {}},
        ),
        list_tables,
    )

    registry.register(
        ToolSpec(
            name="describe_table",
            description="查看某张表的字段类型和前 3 行样本。写 SQL 前用它确认字段名，避免猜错列名。",
            input_schema={
                "type": "object",
                "properties": {
                    "table": {"type": "string", "description": "表名"},
                    "include_sample": {"type": "boolean", "description": "是否返回样本行，默认 true"},
                },
                "required": ["table"],
            },
        ),
        describe_table,
    )

    registry.register(
        ToolSpec(
            name="sql_query",
            description=(
                "执行一条只读 SQL（仅 SELECT / WITH）。支持 JOIN、GROUP BY、窗口函数、CTE。"
                "返回结果最多 200 行，需要更多请用聚合。金额字段均为元。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "sql": {"type": "string", "description": "单条 SELECT 语句，不要带分号结尾"},
                },
                "required": ["sql"],
            },
        ),
        sql_query,
    )


def register_subagent_tool(registry: ToolRegistry, runner: Any) -> None:
    def delegate(goal: str) -> str:
        run = runner(goal)
        return json.dumps(
            {
                "goal": run.goal,
                "summary": run.summary,
                "rounds": run.rounds,
                "tools_used": run.tools_used,
            },
            ensure_ascii=False,
        )

    registry.register(
        ToolSpec(
            name="delegate_probe",
            description=(
                "把「探查数据」这类会产生大量中间输出的子任务交给子代理，只拿回一段摘要。"
                "适合：摸清多张表关系、排查某个指标异常的可能原因、验证一条复杂 SQL 是否可用。"
                "主对话不会被子代理的中间过程污染。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "goal": {"type": "string", "description": "交给子代理的具体目标，要写清要查什么、要回答什么"},
                },
                "required": ["goal"],
            },
        ),
        delegate,
    )


def register_meta_tools(registry: ToolRegistry, compact_fn: Any, finish_fn: Any) -> None:
    registry.register(
        ToolSpec(
            name="compact_context",
            description="主动压缩当前对话历史，保留最近几轮和一份摘要。上下文快满时使用。",
            input_schema={"type": "object", "properties": {}},
        ),
        compact_fn,
    )

    registry.register(
        ToolSpec(
            name="finish",
            description=(
                "提交最终回答并结束任务。answer 里必须包含关键数字，并说明数字来自哪张表/哪条查询。"
                "只要还能查到更有用的信息，就不要急着调用它。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "answer": {"type": "string", "description": "面向业务方的完整中文回答"},
                },
                "required": ["answer"],
            },
            side_effect=False,
        ),
        finish_fn,
    )
