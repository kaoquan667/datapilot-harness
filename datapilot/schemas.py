"""贯穿整个 harness 的数据契约。

这些模型不是装饰品：工具调用的参数、每一轮循环的产出、最终回答，
全部走同一套结构，才能在 API 层、trace 层、前端层复用同一份数据。
"""

from __future__ import annotations

import time
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class StopReason(str, Enum):
    """一次 LLM 调用为什么停下来。这是 agent loop 的唯一分支依据。"""

    END_TURN = "end_turn"      # 模型认为任务完成
    TOOL_USE = "tool_use"      # 模型要求执行工具
    MAX_ROUNDS = "max_rounds"  # 达到轮次上限，强制收尾
    ERROR = "error"


class ToolCall(BaseModel):
    """模型发出的一次工具调用请求。id 用于把结果精确回灌到对应调用。"""

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    """工具执行结果。ok=False 时 error 会原样回灌给模型，让它自行修正。"""

    call_id: str
    name: str
    ok: bool
    content: str
    error: str | None = None
    elapsed_ms: float = 0.0
    truncated: bool = False


class ToolSpec(BaseModel):
    """工具的对外契约：名字、说明、参数 JSON Schema。

    注册表拿它做两件事：一是喂给模型当「能力清单」，
    二是执行前用它校验参数（模型也会把参数写错）。
    """

    name: str
    description: str
    input_schema: dict[str, Any]
    side_effect: bool = False  # 是否产生副作用（写文件等），用于展示与审计


class Step(BaseModel):
    """agent loop 的一轮。每一轮 = 一次模型决策 + 至多 N 次工具执行。"""

    round_index: int
    stop_reason: StopReason
    thought: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_results: list[ToolResult] = Field(default_factory=list)
    context_tokens: int = 0
    compressed: bool = False
    elapsed_ms: float = 0.0


class SubagentRun(BaseModel):
    """一次子代理运行的摘要记录（主循环只看到这个，看不到过程）。"""

    goal: str
    summary: str
    rounds: int
    tools_used: list[str] = Field(default_factory=list)
    elapsed_ms: float = 0.0


class RunResult(BaseModel):
    """一次完整任务的产出。前端和 CLI 都消费这个结构。"""

    question: str
    answer: str
    mode: Literal["llm", "rule"] = "rule"
    steps: list[Step] = Field(default_factory=list)
    subagent_runs: list[SubagentRun] = Field(default_factory=list)
    total_rounds: int = 0
    total_tool_calls: int = 0
    elapsed_ms: float = 0.0
    trace_path: str | None = None
    warnings: list[str] = Field(default_factory=list)
    started_at: float = Field(default_factory=time.time)


class TraceEvent(BaseModel):
    """JSONL trace 的一行。append-only，出问题可以完整回放。"""

    ts: float
    event: str
    payload: dict[str, Any] = Field(default_factory=dict)
