"""Agent 主循环 —— 整个 harness 的心脏。

一句话概括：**让模型在「想」和「做」之间来回，直到它自己说完成。**

    while 没结束 and 没超轮次:
        压缩上下文（微压缩 → 超预算则摘要压缩）
        调模型，拿到「说一句话」或「要调工具」
        要调工具 → 逐个执行 → 把结果按 call_id 回灌
        没调工具 → 模型认为结束，收工

工程上真正难的不是这个循环，而是循环周围的四件事：
1. 工具出错不能让进程崩 —— 错误也是一种 tool_result，回灌给模型自纠；
2. 上下文不能无限长 —— 微压缩 + 摘要压缩；
3. 执行不能无限久 —— 轮次上限 + 单工具超时；
4. 过程必须可解释 —— 每轮落 trace，前端能一步步看。
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from .config import Settings, settings
from .context import compress, estimate_tokens, microcompact
from .data.loader import Database
from .llm import LLMError, build_llm
from .schemas import RunResult, Step, StopReason, ToolCall
from .subagent import SubagentRunner
from .tools.registry import ToolRegistry
from .tools.report import register_report_tools
from .tools.sql import register_data_tools, register_meta_tools, register_subagent_tool
from .trace import Tracer

SYSTEM_PROMPT = """你是 DataPilot，一个面向业务方的数据分析代理。你可以通过工具查询只读数据库。

工作方式要求：
1. 先 list_tables 或 describe_table 确认表与字段，**不要凭猜测写列名**；
2. 取数只用 sql_query，一次一条 SELECT，优先聚合而不是拉明细；
3. 遇到查询报错，读懂报错原因再改 SQL，不要重复同样的错误；
4. 中间过程不必向用户汇报，最终用 finish 提交结论；
5. 结论里必须包含具体数字，并说明口径（金额单位、时间范围、计算方式）；
6. 如果数据不足以回答，直接说明缺什么，**不要编造数字**。

可用工具：
{tools}
"""


class AgentHarness:
    """把工具注册表、上下文管理、子代理、trace 组装成一个可运行的 Agent。"""

    def __init__(self, conf: Settings | None = None) -> None:
        self.conf = conf or settings
        self.conf.ensure_dirs()
        self.db = Database(self.conf.data_dir)
        self.subagent = SubagentRunner(self.conf, self.db)
        self.registry = ToolRegistry(self.conf)
        self._final_answer: str | None = None
        self._force_compact = False
        self._subagent_runs: list[Any] = []
        self._install_tools()

    # ---------- 工具装配 ----------
    def _install_tools(self) -> None:
        register_data_tools(self.registry, self.db, self.conf)
        register_report_tools(self.registry, self.conf)
        register_subagent_tool(self.registry, self._run_subagent)
        register_meta_tools(self.registry, self._compact_context, self._finish)

    def _run_subagent(self, goal: str):
        run = self.subagent.run(goal)
        self._subagent_runs.append(run)
        return run

    def _finish(self, answer: str) -> str:
        self._final_answer = answer
        return "已提交最终回答，任务结束。"

    def _compact_context(self) -> str:
        self._force_compact = True
        return "将在下一轮开始前压缩上下文。"

    # ---------- 主入口 ----------
    def run(self, question: str, max_rounds: int | None = None) -> RunResult:
        started = time.perf_counter()
        run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        tracer = Tracer(self.conf.trace_dir, run_id)

        self._final_answer = None
        self._force_compact = False
        self._subagent_runs = []
        warnings: list[str] = []

        llm = build_llm(self.conf, question=question)
        mode = getattr(llm, "mode", "rule")

        system = SYSTEM_PROMPT.format(tools=self.registry.describe_for_model())
        messages: list[dict] = [
            {"role": "system", "content": system},
            {"role": "user", "content": question},
        ]
        tracer.log("run_start", question=question, mode=mode, tables=list(self.db.tables))

        steps: list[Step] = []
        total_calls = 0
        round_limit = max_rounds or self.conf.max_rounds
        stop = StopReason.MAX_ROUNDS

        for round_index in range(1, round_limit + 1):
            round_started = time.perf_counter()

            # --- 1. 上下文整理：先微压缩，再判断是否超预算 ---
            compacted_now = False
            if self._force_compact:
                messages, summary = compress(messages, self.conf.keep_recent_rounds, llm.summarize)
                self._force_compact = False
                compacted_now = True
                tracer.log("compact_forced", summary_len=len(summary))
            else:
                microcompact(messages, self.conf.keep_recent_rounds)
                tokens_before = estimate_tokens(messages)
                if tokens_before > self.conf.context_token_budget:
                    messages, summary = compress(messages, self.conf.keep_recent_rounds, llm.summarize)
                    compacted_now = True
                    tracer.log("compact_auto", tokens_before=tokens_before, summary_len=len(summary))

            # --- 2. 模型决策 ---
            try:
                reply = llm.chat(messages, tools=self.registry.openai_tools())
            except LLMError as exc:
                warnings.append(str(exc))
                tracer.log("llm_error", error=str(exc))
                stop = StopReason.ERROR
                break

            messages.append(reply)
            raw_calls = reply.get("tool_calls") or []

            # --- 3. 没有工具调用 = 模型认为结束 ---
            if not raw_calls:
                stop = StopReason.END_TURN
                if not self._final_answer:
                    self._final_answer = (reply.get("content") or "").strip()
                steps.append(
                    Step(
                        round_index=round_index,
                        stop_reason=stop,
                        thought=(reply.get("content") or "")[:400],
                        context_tokens=estimate_tokens(messages),
                        compressed=compacted_now,
                        elapsed_ms=(time.perf_counter() - round_started) * 1000,
                    )
                )
                tracer.log("run_end", reason="model_finished", rounds=round_index)
                break

            # --- 4. 执行工具（单轮限制个数，防止模型一次甩出十几个查询）---
            if len(raw_calls) > self.conf.max_tool_calls_per_round:
                warnings.append(
                    f"本轮模型请求了 {len(raw_calls)} 个工具调用，已截断到 {self.conf.max_tool_calls_per_round} 个"
                )
                raw_calls = raw_calls[: self.conf.max_tool_calls_per_round]

            step = Step(
                round_index=round_index,
                stop_reason=StopReason.TOOL_USE,
                thought=(reply.get("content") or "")[:400],
                context_tokens=estimate_tokens(messages),
                compressed=compacted_now,
            )

            for raw in raw_calls:
                call = ToolCall(
                    id=raw.get("id") or f"call_{uuid.uuid4().hex[:8]}",
                    name=raw["function"]["name"],
                    arguments=_parse_arguments(raw["function"].get("arguments")),
                )
                result = self.registry.execute(call)
                total_calls += 1
                step.tool_calls.append(call)
                step.tool_results.append(result)

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": result.content if result.ok else f"错误：{result.error}",
                    }
                )
                tracer.log(
                    "tool_call",
                    round=round_index,
                    name=call.name,
                    arguments=call.arguments,
                    ok=result.ok,
                    elapsed_ms=round(result.elapsed_ms, 1),
                    error=result.error,
                    output_preview=result.content[:200],
                )

            step.elapsed_ms = (time.perf_counter() - round_started) * 1000
            steps.append(step)

            # --- 5. 模型已经 finish 就立刻收工 ---
            if self._final_answer is not None:
                stop = StopReason.END_TURN
                tracer.log("run_end", reason="finish_tool", rounds=round_index)
                break
        else:
            warnings.append(f"达到最大轮次 {round_limit}，已强制收尾")
            tracer.log("run_end", reason="max_rounds", rounds=round_limit)

        answer = self._final_answer or self._fallback_answer(steps)
        tracer.log("result", answer_len=len(answer), tool_calls=total_calls)
        tracer.close()

        return RunResult(
            question=question,
            answer=answer,
            mode=mode,  # type: ignore[arg-type]
            steps=steps,
            subagent_runs=self._subagent_runs,
            total_rounds=len(steps),
            total_tool_calls=total_calls,
            elapsed_ms=(time.perf_counter() - started) * 1000,
            trace_path=str(tracer.path),
            warnings=warnings,
        )

    @staticmethod
    def _fallback_answer(steps: list[Step]) -> str:
        """模型没给出结论时的兜底：把最后一个成功的工具结果当作答案。"""
        for step in reversed(steps):
            for result in reversed(step.tool_results):
                if result.ok and result.content.strip():
                    return "（模型未给出总结，以下是最后一次查询结果）\n" + result.content[:1500]
        return "未能从数据中得到结论。可以换一种问法，或检查 data/ 下的数据是否完整。"


def _parse_arguments(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except json.JSONDecodeError:
        return {"__raw__": str(raw)}
