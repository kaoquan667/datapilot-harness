#!/usr/bin/env python3
"""DataPilot 命令行入口。

    python cli.py "2026 年 11 月各区域的净销售额和毛利率是多少？"
    python cli.py            # 进入交互模式
    python cli.py --demo     # 跑内置样例
"""

from __future__ import annotations

import argparse
import sys

from datapilot.config import settings
from datapilot.loop import AgentHarness
from datapilot.schemas import RunResult

DEMO_QUESTIONS = [
    "2026 年各区域的净销售额和毛利率是多少？",
    "销售额最高的门店是哪几家？",
    "哪个品类贡献的毛利最多？",
]

C_DIM = "\033[2m"
C_B = "\033[1m"
C_CYAN = "\033[36m"
C_GREEN = "\033[32m"
C_YELLOW = "\033[33m"
C_RED = "\033[31m"
C_OFF = "\033[0m"


def render(result: RunResult, verbose: bool = True) -> None:
    mode_label = "真实模型" if result.mode == "llm" else "离线规则规划器（未配置 LLM_API_KEY）"
    print()
    print(f"{C_B}问题{C_OFF}  {result.question}")
    print(f"{C_DIM}模式  {mode_label}｜轮次 {result.total_rounds}｜工具调用 {result.total_tool_calls}"
          f"｜耗时 {result.elapsed_ms:.0f}ms{C_OFF}")

    if verbose:
        print(f"\n{C_B}执行轨迹{C_OFF}")
        for step in result.steps:
            flag = f"{C_YELLOW}[压缩]{C_OFF}" if step.compressed else ""
            print(f"  {C_CYAN}第 {step.round_index} 轮{C_OFF} ctx≈{step.context_tokens} tok "
                  f"· {step.elapsed_ms:.0f}ms {flag}")
            if step.thought:
                print(f"    {C_DIM}思考：{step.thought[:120]}{C_OFF}")
            for call, res in zip(step.tool_calls, step.tool_results):
                mark = f"{C_GREEN}✓{C_OFF}" if res.ok else f"{C_RED}✗{C_OFF}"
                args = ", ".join(f"{k}={str(v)[:60]}" for k, v in call.arguments.items())
                print(f"    {mark} {call.name}({args})  {res.elapsed_ms:.0f}ms")
                if not res.ok:
                    print(f"      {C_RED}错误：{res.error}{C_OFF}")

        for run in result.subagent_runs:
            print(f"  {C_CYAN}[子代理]{C_OFF} {run.goal[:60]} → {run.rounds} 轮 / "
                  f"{len(run.tools_used)} 次工具 / {run.elapsed_ms:.0f}ms")
            print(f"    {C_DIM}摘要：{run.summary[:160]}{C_OFF}")

    print(f"\n{C_B}结论{C_OFF}")
    for line in result.answer.splitlines():
        print(f"  {line}")

    if result.warnings:
        print(f"\n{C_YELLOW}提示{C_OFF}")
        for w in result.warnings:
            print(f"  - {w}")
    if result.trace_path:
        print(f"\n{C_DIM}trace: {result.trace_path}{C_OFF}")


def main() -> int:
    parser = argparse.ArgumentParser(description="DataPilot 数据分析 Agent Harness")
    parser.add_argument("question", nargs="*", help="要问的问题")
    parser.add_argument("--demo", action="store_true", help="跑内置样例")
    parser.add_argument("--quiet", action="store_true", help="只输出结论")
    parser.add_argument("--max-rounds", type=int, default=None)
    args = parser.parse_args()

    harness = AgentHarness()
    tables = ", ".join(f"{t}({n} 行)" for t, n in harness.db.tables.items())
    if not args.quiet:
        print(f"{C_B}DataPilot{C_OFF} 已装载数据：{tables}")
        print(f"{C_DIM}模型：{'已配置' if settings.llm_available else '未配置，使用离线规则规划器'}{C_OFF}")

    if args.demo or not args.question:
        if args.demo:
            results = [harness.run(q, max_rounds=args.max_rounds) for q in DEMO_QUESTIONS]
            for i, r in enumerate(results, 1):
                print(f"\n{'=' * 64}\n样例 {i}/{len(results)}")
                render(r, verbose=not args.quiet)
            return 0

        print(f"{C_DIM}输入问题开始分析，输入 q 退出。示例：{DEMO_QUESTIONS[0]}{C_OFF}")
        while True:
            try:
                q = input(f"\n{C_CYAN}datapilot >> {C_OFF}").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return 0
            if q.lower() in ("q", "exit", "quit", ""):
                return 0
            render(harness.run(q, max_rounds=args.max_rounds), verbose=not args.quiet)

    question = " ".join(args.question)
    result = harness.run(question, max_rounds=args.max_rounds)
    render(result, verbose=not args.quiet)
    return 0


if __name__ == "__main__":
    sys.exit(main())
