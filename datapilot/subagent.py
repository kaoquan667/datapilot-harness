"""子代理 —— harness 里最重要的「上下文隔离」手段。

主代理每查一次数据，工具结果都会留在自己的对话里。如果让主代理自己去
摸清「三张表怎么关联、哪些字段有空值、哪个指标口径对」，这些探索过程的
噪声会一直占着上下文，等真正开始分析时窗口已经很紧张了。

所以把探索交给子代理：它有自己的消息列表、自己的轮次预算、只读工具集，
结束时只把**一段摘要**交回主代理。主代理的上下文里只多出这一小段文字，
而不是几十条查询记录。这就是 Claude Code 里 task / subagent 的核心价值。
"""

from __future__ import annotations

import time

from .config import Settings
from .data.loader import Database
from .llm import build_llm
from .schemas import SubagentRun, ToolCall
from .tools.registry import ToolRegistry
from .tools.sql import register_data_tools

SUBAGENT_MAX_ROUNDS = 4
SUBAGENT_RESULT_LIMIT = 1200


class SubagentRunner:
    def __init__(self, conf: Settings, db: Database) -> None:
        self.conf = conf
        self.db = db

    def _readonly_registry(self) -> ToolRegistry:
        """子代理只拿得到只读工具：不能写文件、不能再派子代理。"""
        registry = ToolRegistry(self.conf)
        register_data_tools(registry, self.db, self.conf)
        return registry

    def run(self, goal: str) -> SubagentRun:
        started = time.perf_counter()
        registry = self._readonly_registry()
        llm = build_llm(self.conf, question=goal)
        messages: list[dict] = [
            {
                "role": "system",
                "content": (
                    "你是数据探查子代理。只用只读工具查清楚事实，最后用一段中文总结结论。"
                    "不要输出大段表格，主代理只需要你的结论和关键数字。"
                ),
            },
            {"role": "user", "content": goal},
        ]
        tools_used: list[str] = []
        rounds = 0
        summary = ""

        for _ in range(SUBAGENT_MAX_ROUNDS):
            rounds += 1
            try:
                reply = llm.chat(messages, tools=registry.openai_tools())
            except Exception as exc:  # noqa: BLE001
                summary = f"子代理调用模型失败：{exc}"
                break

            messages.append(reply)
            calls = reply.get("tool_calls") or []
            if not calls:
                summary = reply.get("content") or ""
                break

            for raw in calls:
                call = ToolCall(
                    id=raw["id"],
                    name=raw["function"]["name"],
                    arguments=_parse_args(raw["function"].get("arguments")),
                )
                result = registry.execute(call)
                tools_used.append(call.name)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": result.content if result.ok else f"错误：{result.error}",
                    }
                )
        else:
            summary = "子代理达到轮次上限，未能得出结论。"

        if len(summary) > SUBAGENT_RESULT_LIMIT:
            summary = summary[:SUBAGENT_RESULT_LIMIT] + "…"
        return SubagentRun(
            goal=goal,
            summary=summary.strip() or "（子代理未返回内容）",
            rounds=rounds,
            tools_used=tools_used,
            elapsed_ms=(time.perf_counter() - started) * 1000,
        )


def _parse_args(raw) -> dict:
    import json

    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
