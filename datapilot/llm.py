"""模型适配层：同一套 chat() 接口，两个实现。

- RemoteLLM：走 OpenAI 兼容的 /chat/completions，用于真实使用。
- RulePlanner：**离线确定性规划器**。它不是「假装有模型」，而是一套
  问题 → 查询计划 的规则引擎，用来在没有 API Key、没有网络的环境下
  依然完整跑通「工具调用 → 结果回灌 → 继续决策」的循环骨架。

为什么值得单独做一个 RulePlanner，而不是让框架在没 Key 时直接报错：
演示与答辩现场经常断网；评测循环也必须可复现。
把「决策源」抽象成一个接口，harness 的其余部分（循环、上下文、trace、
子代理）就与具体模型解耦了 —— 这本身就是 harness 该有的设计。
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

import httpx

from .config import Settings


def _new_id() -> str:
    return f"call_{uuid.uuid4().hex[:10]}"


class LLMError(RuntimeError):
    pass


class RemoteLLM:
    """OpenAI 兼容协议的客户端。DeepSeek / GLM / Kimi / Qwen 都能直接用。"""

    mode = "llm"

    def __init__(self, conf: Settings) -> None:
        self.conf = conf
        self.client = httpx.Client(
            base_url=conf.llm_base_url,
            timeout=conf.llm_timeout,
            headers={
                "Authorization": f"Bearer {conf.llm_api_key}",
                "Content-Type": "application/json",
            },
        )

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        payload: dict[str, Any] = {
            "model": self.conf.llm_model,
            "messages": messages,
            "temperature": 0.1,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        try:
            resp = self.client.post("/chat/completions", json=payload)
        except httpx.HTTPError as exc:
            raise LLMError(f"请求模型失败：{exc}") from exc
        if resp.status_code >= 400:
            raise LLMError(f"模型返回 {resp.status_code}：{resp.text[:300]}")
        data = resp.json()
        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError) as exc:
            raise LLMError(f"模型响应结构异常：{data}") from exc

        out: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
        calls = msg.get("tool_calls") or []
        if calls:
            out["tool_calls"] = [
                {
                    "id": c.get("id") or _new_id(),
                    "type": "function",
                    "function": {
                        "name": c["function"]["name"],
                        "arguments": c["function"].get("arguments") or "{}",
                    },
                }
                for c in calls
            ]
        return out

    def summarize(self, text: str) -> str:
        resp = self.chat(
            [
                {
                    "role": "system",
                    "content": "把下面这段 agent 历史压缩成要点，保留已确认的数字、口径和结论。不要臆造。",
                },
                {"role": "user", "content": text},
            ]
        )
        return resp.get("content") or ""


# --------------------------------------------------------------------------
# 离线规划器
# --------------------------------------------------------------------------

TABLE_HINT = "orders 表：order_id, order_date, store_id, sku, quantity, unit_price, discount_rate, channel, gross_amount, net_amount, cost_amount"


def _has(q: str, *words: str) -> bool:
    return any(w in q for w in words)


class RulePlanner:
    """把问题映射成一串固定的工具调用，再根据最后一条结果组织回答。

    它只做一件事：让 harness 的循环在没有模型时仍然真实运转。
    计划分解的思路和真人分析师一致 —— 先看有哪些表，再确认字段，
    然后取数，最后下结论。
    """

    mode = "rule"

    def __init__(self, conf: Settings, question: str = "") -> None:
        self.conf = conf
        self.question = question
        self.main_call_id: str | None = None
        self._retried: set[str] = set()
        self.steps = self._build_steps(question)
        self.cursor = 0

    # ---------- 计划构建 ----------
    def _build_steps(self, q: str) -> list[list[dict]]:
        steps: list[list[dict]] = []
        steps.append([self._call("list_tables", {})])
        steps.append([self._call("describe_table", {"table": "orders"})])

        main_sql, extra_sql = self._queries_for(q)
        main_call = self._call("sql_query", {"sql": main_sql})
        self.main_call_id = main_call["id"]
        steps.append([main_call])
        if extra_sql:
            steps.append([self._call("sql_query", {"sql": extra_sql})])
        steps.append([self._call("finish", {"answer": "__AUTO__"})])
        return steps

    def _queries_for(self, q: str) -> tuple[str, str | None]:
        """按问题里的维度词选主查询，再补一条解释性查询。"""
        joins = (
            "FROM orders o JOIN stores s ON o.store_id = s.store_id "
            "JOIN products p ON o.sku = p.sku "
        )
        if _has(q, "区域", "大区", "地区", "region"):
            main = (
                "SELECT s.region AS 区域, ROUND(SUM(o.net_amount), 2) AS 净销售额, "
                "ROUND(SUM(o.net_amount - o.cost_amount), 2) AS 毛利, "
                "ROUND(SUM(o.net_amount - o.cost_amount) * 1.0 / SUM(o.net_amount) * 100, 2) AS 毛利率百分比 "
                + joins
                + "GROUP BY s.region ORDER BY 净销售额 DESC"
            )
            extra = (
                "SELECT s.region AS 区域, COUNT(*) AS 订单数 "
                + joins
                + "GROUP BY s.region ORDER BY 订单数 DESC"
            )
            return main, extra

        if _has(q, "门店", "店铺", "排名", "top", "TOP", "哪几家"):
            main = (
                "SELECT s.store_name AS 门店, s.city AS 城市, "
                "ROUND(SUM(o.net_amount), 2) AS 净销售额, "
                "ROUND(SUM(o.net_amount - o.cost_amount), 2) AS 毛利 "
                + joins
                + "GROUP BY s.store_id ORDER BY 净销售额 DESC LIMIT 10"
            )
            extra = (
                "SELECT ROUND(AVG(o.net_amount), 2) AS 单均金额, COUNT(*) AS 订单数 FROM orders o"
            )
            return main, extra

        if _has(q, "品类", "类目", "商品", "sku", "SKU", "卖得最好", "爆款"):
            main = (
                "SELECT p.category AS 品类, ROUND(SUM(o.net_amount), 2) AS 净销售额, "
                "ROUND(SUM(o.net_amount - o.cost_amount), 2) AS 毛利, SUM(o.quantity) AS 销量 "
                + joins
                + "GROUP BY p.category ORDER BY 毛利 DESC"
            )
            extra = (
                "SELECT p.product_name AS 商品, SUM(o.quantity) AS 销量, "
                "ROUND(SUM(o.net_amount), 2) AS 净销售额 "
                + joins
                + "GROUP BY o.sku ORDER BY 销量 DESC LIMIT 5"
            )
            return main, extra

        if _has(q, "渠道", "来源", "到店", "外卖", "小程序"):
            main = (
                "SELECT o.channel AS 渠道, COUNT(*) AS 订单数, "
                "ROUND(SUM(o.net_amount), 2) AS 净销售额, "
                "ROUND(SUM(o.net_amount) * 100.0 / (SELECT SUM(net_amount) FROM orders), 2) AS 占比百分比 "
                "FROM orders o GROUP BY o.channel ORDER BY 净销售额 DESC"
            )
            extra = (
                "SELECT o.channel AS 渠道, ROUND(AVG(o.discount_rate), 3) AS 平均折扣率 "
                "FROM orders o GROUP BY o.channel ORDER BY 平均折扣率 DESC"
            )
            return main, extra

        if _has(q, "月", "趋势", "环比", "增长", "下滑"):
            main = (
                "SELECT substr(o.order_date, 1, 7) AS 月份, "
                "ROUND(SUM(o.net_amount), 2) AS 净销售额, "
                "COUNT(*) AS 订单数, ROUND(AVG(o.net_amount), 2) AS 单均金额 "
                "FROM orders o GROUP BY 月份 ORDER BY 月份"
            )
            extra = (
                "SELECT substr(o.order_date, 1, 7) AS 月份, "
                "ROUND(SUM(o.gross_amount - o.net_amount), 2) AS 让利金额 "
                "FROM orders o GROUP BY 月份 ORDER BY 月份"
            )
            return main, extra

        if _has(q, "折扣", "促销", "让利", "优惠"):
            main = (
                "SELECT o.discount_rate AS 折扣率, COUNT(*) AS 订单数, "
                "ROUND(SUM(o.gross_amount - o.net_amount), 2) AS 让利金额, "
                "ROUND(AVG(o.net_amount - o.cost_amount), 2) AS 单均毛利 "
                "FROM orders o GROUP BY o.discount_rate ORDER BY o.discount_rate"
            )
            extra = (
                "SELECT ROUND(SUM(gross_amount - net_amount), 2) AS 总让利, "
                "ROUND(SUM(net_amount), 2) AS 总净销售 FROM orders"
            )
            return main, extra

        # 兜底：整体概览，保证任何问题都能拿到一份可用的数据
        main = (
            "SELECT COUNT(*) AS 订单数, ROUND(SUM(net_amount), 2) AS 净销售额, "
            "ROUND(SUM(net_amount - cost_amount), 2) AS 毛利, "
            "ROUND(SUM(gross_amount - net_amount), 2) AS 让利金额, "
            "ROUND(AVG(net_amount), 2) AS 单均金额 FROM orders"
        )
        return main, None

    @staticmethod
    def _call(name: str, args: dict) -> dict:
        return {
            "id": _new_id(),
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
        }

    # ---------- 决策 ----------
    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        # 上一步 SQL 出错时，就地纠错一次：把错误当输入，换一个更稳的查询。
        # 注意：纠错**不推进计划游标**，否则后续步骤会整体错位。
        last_tool = self._last_tool_message(messages)
        if last_tool is not None:
            call_id = last_tool.get("tool_call_id") or ""
            body = last_tool.get("content") or ""
            if body.startswith("错误") and call_id not in self._retried:
                self._retried.add(call_id)
                name = self._name_of(call_id, messages)
                if name == "sql_query":
                    return {
                        "role": "assistant",
                        "content": "上一条 SQL 报错了，读一下错误原因，改用更保守的聚合查询重试。",
                        "tool_calls": [
                            self._call(
                                "sql_query",
                                {
                                    "sql": "SELECT COUNT(*) AS 订单数, "
                                           "ROUND(SUM(net_amount), 2) AS 净销售额 FROM orders"
                                },
                            )
                        ],
                    }
                return {
                    "role": "assistant",
                    "content": f"{name} 调用失败，跳过这一步继续。",
                    "tool_calls": [self._call("list_tables", {})],
                }

        if self.cursor >= len(self.steps):
            return {"role": "assistant", "content": self._compose_answer(messages)}

        batch = self.steps[self.cursor]
        self.cursor += 1

        # finish 步骤需要把占位答案替换成基于真实查询结果的结论
        for call in batch:
            if call["function"]["name"] == "finish":
                args = json.loads(call["function"]["arguments"])
                if args.get("answer") == "__AUTO__":
                    args["answer"] = self._compose_answer(messages)
                    call["function"]["arguments"] = json.dumps(args, ensure_ascii=False)

        thought = {
            0: "先确认有哪些表可用。",
            1: "确认 orders 表的字段类型，避免列名写错。",
            2: "按问题维度执行主查询取数。",
        }.get(self.cursor - 1, "补充一条解释性查询，或给出结论。")

        return {"role": "assistant", "content": thought, "tool_calls": batch}

    def _last_tool_message(self, messages: list[dict]) -> dict | None:
        for m in reversed(messages):
            if m.get("role") == "tool":
                return m
            if m.get("role") == "assistant":
                break
        return None

    @staticmethod
    def _name_of(call_id: str, messages: list[dict]) -> str:
        for m in messages:
            if m.get("role") != "assistant":
                continue
            for tc in m.get("tool_calls") or []:
                if tc.get("id") == call_id:
                    return tc.get("function", {}).get("name", "unknown")
        return "unknown"

    def _main_result(self, messages: list[dict]) -> str:
        """取主查询的结果，而不是最后一条。否则结论会答成补充查询的内容。"""
        fallback = ""
        for m in messages:
            if m.get("role") != "tool":
                continue
            content = m.get("content") or ""
            if m.get("tool_call_id") == self.main_call_id:
                return content
            if " | " in content:
                fallback = content
        return fallback

    def _compose_answer(self, messages: list[dict]) -> str:
        content = self._main_result(messages)
        table = [ln for ln in content.splitlines() if " | " in ln]
        if not table:
            return (
                f"针对「{self.question}」的查询没有返回可用结果。"
                "可能是问题超出了当前数据范围，建议换一种问法，或确认 data/ 下的数据是否完整。"
            )
        meta = next((ln for ln in content.splitlines() if ln.startswith("返回")), "")
        header = [c.strip() for c in table[0].split("|")]
        body = table[2:] if len(table) > 2 else table[1:]

        rows = []
        for row in body[:3]:
            vals = [v.strip() for v in row.split("|")]
            if len(vals) == len(header):
                rows.append("，".join(f"{c} {v}" for c, v in zip(header, vals) if v and v != "-"))
        detail = "\n".join(f"- {r}" for r in rows) if rows else "- （结果见上方表格）"

        return (
            f"针对「{self.question}」，按「先确认表结构 → 再按维度聚合」的路径完成取数。\n"
            f"{meta}\n主要结论：\n{detail}\n"
            "口径说明：净销售额 = 订单金额 ×(1 - 折扣率)；毛利 = 净销售额 - 成本；"
            "金额单位为元；数据为 2026-01-01 至 2026-11-30 的订单明细。"
        )

    def _fallback_answer(self, messages: list[dict]) -> str:
        return self._compose_answer(messages)

    def summarize(self, text: str) -> str:
        # 离线摘要：保留出现过数字的片段，够用且不臆造
        chunks = [seg.strip() for seg in re.split(r"[\n。；]", text) if any(c.isdigit() for c in seg)]
        return "；".join(chunks[-8:]) or "（历史对话已压缩）"


def build_llm(conf: Settings, question: str = ""):
    """有配置就走真实模型，没有就退到离线规划器。"""
    if conf.llm_available:
        return RemoteLLM(conf)
    return RulePlanner(conf, question)
