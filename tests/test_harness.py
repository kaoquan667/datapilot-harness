"""harness 核心机制的测试。

每个用例对应一条「能说清楚的设计主张」：
- 工具参数写错 → 变成可回灌的错误结果，而不是抛异常打断循环
- SQL 只能读 → 写操作被拒
- 结果集有上限 → 超限被截断而不是把上下文撑爆
- 上下文会压缩 → 旧工具输出被替换、总量下降
- 循环会收敛 → 正常问题在有限轮次内结束，并给出带数字的结论
- 轮次有上限 → 死循环也能被强行收尾
- 子代理隔离 → 子代理拿不到写工具
"""

from __future__ import annotations

import pytest

from datapilot.config import Settings
from datapilot.context import estimate_tokens, microcompact
from datapilot.data.loader import Database
from datapilot.loop import AgentHarness
from datapilot.schemas import ToolCall, ToolSpec
from datapilot.subagent import SubagentRunner
from datapilot.tools.registry import SchemaError, ToolRegistry, validate_arguments


@pytest.fixture(scope="module")
def harness() -> AgentHarness:
    conf = Settings(max_rounds=8, tool_result_char_limit=1200, sql_row_limit=50)
    return AgentHarness(conf)


# ---------- 工具注册表 ----------
def test_missing_required_argument_is_reported_not_raised() -> None:
    spec = ToolSpec(
        name="demo",
        description="d",
        input_schema={"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]},
    )
    with pytest.raises(SchemaError, match="缺少必填参数"):
        validate_arguments(spec, {})


def test_wrong_argument_type_is_rejected() -> None:
    spec = ToolSpec(
        name="demo",
        description="d",
        input_schema={"type": "object", "properties": {"limit": {"type": "integer"}}},
    )
    with pytest.raises(SchemaError, match="应为 integer"):
        validate_arguments(spec, {"limit": "abc"})


def test_unknown_tool_returns_error_result(harness: AgentHarness) -> None:
    result = harness.registry.execute(ToolCall(id="c1", name="not_exist", arguments={}))
    assert result.ok is False
    assert "未知工具" in (result.error or "")


def test_bad_arguments_do_not_raise(harness: AgentHarness) -> None:
    result = harness.registry.execute(ToolCall(id="c2", name="sql_query", arguments={}))
    assert result.ok is False
    assert "参数错误" in (result.error or "")


# ---------- SQL 沙箱 ----------
def test_write_statement_is_blocked(harness: AgentHarness) -> None:
    result = harness.registry.execute(
        ToolCall(id="c3", name="sql_query", arguments={"sql": "DELETE FROM orders"})
    )
    assert result.ok is False
    assert "只允许" in (result.error or "")


def test_multiple_statements_blocked(harness: AgentHarness) -> None:
    result = harness.registry.execute(
        ToolCall(id="c4", name="sql_query", arguments={"sql": "SELECT 1; SELECT 2"})
    )
    assert result.ok is False


def test_row_limit_truncates(harness: AgentHarness) -> None:
    result = harness.registry.execute(
        ToolCall(id="c5", name="sql_query", arguments={"sql": "SELECT * FROM orders"})
    )
    assert result.ok is True
    assert "截断" in result.content  # 提示模型结果被截断，应改用聚合


def test_query_returns_real_aggregate(harness: AgentHarness) -> None:
    result = harness.registry.execute(
        ToolCall(
            id="c6",
            name="sql_query",
            arguments={"sql": "SELECT COUNT(*) AS n, ROUND(SUM(net_amount),2) AS sales FROM orders"},
        )
    )
    assert result.ok is True
    assert "7029" in result.content


# ---------- 上下文管理 ----------
def test_estimate_tokens_positive() -> None:
    assert estimate_tokens([{"role": "user", "content": "各区域销售额"}]) > 0


def test_microcompact_clears_old_tool_outputs() -> None:
    messages = [{"role": "user", "content": "开始"}]
    for i in range(6):
        messages.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}"}]})
        messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": "x" * 400})
    before = estimate_tokens(messages)
    saved = microcompact(messages, keep_recent_rounds=2)
    after = estimate_tokens(messages)
    assert saved > 0
    assert after < before
    # 最近的引用必须保留原文
    assert messages[-1]["content"] == "x" * 400


# ---------- 端到端循环 ----------
def test_run_converges_and_gives_number(harness: AgentHarness) -> None:
    result = harness.run("各区域的净销售额是多少？")
    assert result.total_rounds > 0
    assert result.total_rounds <= harness.conf.max_rounds
    assert result.answer
    assert any(ch.isdigit() for ch in result.answer), "结论里必须有具体数字"
    assert result.trace_path


def test_run_records_every_tool_call(harness: AgentHarness) -> None:
    result = harness.run("哪个品类的毛利最高？")
    calls = [c.name for s in result.steps for c in s.tool_calls]
    assert "sql_query" in calls
    assert result.total_tool_calls == len(calls)


def test_max_rounds_is_enforced(harness: AgentHarness) -> None:
    result = harness.run("随便看看数据", max_rounds=1)
    assert result.total_rounds == 1
    assert any("最大轮次" in w for w in result.warnings)


def test_write_report_stays_in_outputs(harness: AgentHarness) -> None:
    result = harness.registry.execute(
        ToolCall(
            id="c7",
            name="write_report",
            arguments={"title": "单元测试报告", "markdown": "# 测试\n内容"},
        )
    )
    assert result.ok is True
    assert harness.conf.output_dir.joinpath("单元测试报告.md").exists()


# ---------- 子代理隔离 ----------
def test_subagent_has_no_write_tools(harness: AgentHarness) -> None:
    runner = SubagentRunner(harness.conf, Database(harness.conf.data_dir))
    registry = runner._readonly_registry()
    names = {s.name for s in registry.specs()}
    assert "sql_query" in names
    assert "write_report" not in names
    assert "delegate_probe" not in names, "子代理不能再派子代理，避免无限递归"
