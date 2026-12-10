"""上下文管理 —— harness 里真正决定「能不能连续干十几轮」的部分。

模型有上下文上限，而 agent 每轮都会新增「工具调用 + 工具结果」，
十几轮之后光工具输出就能把窗口撑满。这里做两级处理：

1. **microcompact（微压缩）**：不调模型、零成本。
   把「最近 N 轮之前」的工具结果替换成占位符，保留调用记录（谁调了什么），
   丢掉大段原始输出。模型需要细节时可以重新查一次，比一直背着更划算。
2. **compress（摘要压缩）**：调一次模型（或规则摘要），
   把旧轮次压成一段「已确认的事实」，再拼上最近 N 轮原文。

为什么不是直接截断最老的对话：因为早期轮次往往包含任务定义和已确认的口径，
整段丢掉会让模型反复问同一件事。所以压缩成摘要，而不是删除。
"""

from __future__ import annotations

import json
import re
from typing import Callable

PLACEHOLDER = "[已压缩：此处原始工具输出被省略，如需细节请重新查询]"


def estimate_tokens(messages: list[dict]) -> int:
    """粗略估算 token。中文按字符数、英文按 4 字符 ≈ 1 token 混合估。

    不引 tiktoken：多一个重依赖，而这里只需要「大致判断有没有超预算」。
    """
    total = 0
    for m in messages:
        content = m.get("content")
        text = json.dumps(content, ensure_ascii=False, default=str) if not isinstance(content, str) else content
        cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
        other = max(0, len(text) - cjk)
        total += cjk + other // 4
        for tc in m.get("tool_calls") or []:
            total += len(json.dumps(tc, ensure_ascii=False)) // 3
    return total


def microcompact(messages: list[dict], keep_recent_rounds: int = 3) -> int:
    """把较早的 tool 消息内容替换为占位符。返回被压缩的条数。"""
    tool_indices = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    if len(tool_indices) <= keep_recent_rounds:
        return 0
    saved = 0
    for i in tool_indices[:-keep_recent_rounds]:
        content = messages[i].get("content") or ""
        if isinstance(content, str) and len(content) > 120 and PLACEHOLDER not in content:
            messages[i]["content"] = PLACEHOLDER
            saved += 1
    return saved


def _rule_summary(dropped: list[dict]) -> str:
    """没有可用模型时的兜底摘要：抽出问过什么、查过什么、拿到过什么数字。"""
    facts, queries = [], []
    for m in dropped:
        if m.get("role") == "assistant":
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", {})
                args = fn.get("arguments", "")
                if fn.get("name") == "sql_query":
                    try:
                        queries.append(json.loads(args).get("sql", "")[:160])
                    except (json.JSONDecodeError, TypeError):
                        pass
        elif m.get("role") == "tool":
            content = m.get("content") or ""
            first = content.splitlines()[0] if content else ""
            if any(ch.isdigit() for ch in first):
                facts.append(first[:120])
    parts = ["【已压缩的历史】"]
    if queries:
        parts.append("执行过的查询：\n" + "\n".join(f"- {q}" for q in queries[-6:]))
    if facts:
        parts.append("已确认的结果摘要：\n" + "\n".join(f"- {f}" for f in facts[-8:]))
    if len(parts) == 1:
        parts.append("（早期对话已被压缩）")
    return "\n".join(parts)


def compress(
    messages: list[dict],
    keep_recent_rounds: int,
    summarizer: Callable[[str], str] | None = None,
) -> tuple[list[dict], str]:
    """把旧轮次压成一段摘要 + 保留最近若干轮原文。返回 (新消息列表, 摘要)。"""
    if not messages:
        return messages, ""

    # 找到最近 keep_recent_rounds 轮 assistant 的起点，从那里切开
    assistant_positions = [i for i, m in enumerate(messages) if m.get("role") == "assistant"]
    if len(assistant_positions) <= keep_recent_rounds:
        return messages, ""
    cut = assistant_positions[-keep_recent_rounds]
    dropped, kept = messages[:cut], messages[cut:]

    if summarizer is not None:
        try:
            summary = summarizer(json.dumps(dropped, ensure_ascii=False, default=str)[:12000])
        except Exception:  # noqa: BLE001 - 摘要失败不能阻断主流程
            summary = _rule_summary(dropped)
    else:
        summary = _rule_summary(dropped)

    rebuilt = [{"role": "system", "content": f"以下是此前工作的压缩摘要，细节已丢弃：\n{summary}"}]
    rebuilt.extend(kept)
    return rebuilt, summary
