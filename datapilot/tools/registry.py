"""工具注册表 —— harness 的「能力插座」。

设计要点（面试常问的三件事都在这）：
1. **注册即契约**：工具用 ToolSpec 声明自己，模型看到的清单和执行用的清单是同一份，
   不会出现「告诉模型有这个工具、实际却没实现」的错位。
2. **执行前校验**：模型经常把参数写错（缺字段、类型不对），
   这里先校验，把错误当成正常的工具结果回灌，模型下一轮自己修，
   而不是抛异常把整条链路打断。
3. **执行时兜底**：超时、异常、超长输出全部在注册表这一层收口，
   上层循环永远只会收到一个结构化的 ToolResult。
"""

from __future__ import annotations

import json
import threading
from typing import Any, Callable

from ..config import Settings, settings
from ..schemas import ToolCall, ToolResult, ToolSpec

Handler = Callable[..., Any]


class SchemaError(ValueError):
    """参数不符合工具声明。"""


def _type_ok(value: Any, expected: str) -> bool:
    mapping = {
        "string": str,
        "integer": int,
        "number": (int, float),
        "boolean": bool,
        "array": list,
        "object": dict,
    }
    py = mapping.get(expected)
    if py is None:
        return True
    if expected == "integer" and isinstance(value, bool):
        return False
    if expected == "number" and isinstance(value, bool):
        return False
    return isinstance(value, py)


def validate_arguments(spec: ToolSpec, args: dict[str, Any]) -> None:
    """轻量 JSON Schema 校验：required + 顶层类型 + enum。

    不引第三方校验库，是为了让「harness 自己就是完整的」这一点成立。
    """
    schema = spec.input_schema or {}
    props: dict[str, dict] = schema.get("properties", {})
    for key in schema.get("required", []):
        if key not in args or args[key] in (None, ""):
            raise SchemaError(f"缺少必填参数 '{key}'")
    for key, value in args.items():
        rule = props.get(key)
        if rule is None:
            # 未知参数不阻断，只忽略，避免模型多加字段就整次失败
            continue
        expected = rule.get("type")
        if expected and not _type_ok(value, expected):
            raise SchemaError(f"参数 '{key}' 应为 {expected}，实际是 {type(value).__name__}")
        allowed = rule.get("enum")
        if allowed and value not in allowed:
            raise SchemaError(f"参数 '{key}' 只能取 {allowed}，收到 '{value}'")


class ToolRegistry:
    def __init__(self, conf: Settings | None = None) -> None:
        self.conf = conf or settings
        self._specs: dict[str, ToolSpec] = {}
        self._handlers: dict[str, Handler] = {}
        self.call_count = 0

    # ---------- 注册 ----------
    def register(self, spec: ToolSpec, handler: Handler) -> None:
        if spec.name in self._specs:
            raise ValueError(f"工具 '{spec.name}' 已注册")
        self._specs[spec.name] = spec
        self._handlers[spec.name] = handler

    def specs(self) -> list[ToolSpec]:
        return list(self._specs.values())

    def describe_for_model(self) -> str:
        """给模型看的工具清单（纯文本版，喂进 system prompt）。"""
        lines = []
        for spec in self._specs.values():
            params = spec.input_schema.get("properties", {})
            required = set(spec.input_schema.get("required", []))
            pstr = ", ".join(
                f"{k}:{v.get('type', 'any')}{'*' if k in required else ''}"
                for k, v in params.items()
            ) or "-"
            lines.append(f"- {spec.name}({pstr})：{spec.description}")
        return "\n".join(lines)

    def openai_tools(self) -> list[dict]:
        """转成 OpenAI 兼容的 tools 数组。"""
        return [
            {
                "type": "function",
                "function": {
                    "name": s.name,
                    "description": s.description,
                    "parameters": s.input_schema,
                },
            }
            for s in self._specs.values()
        ]

    # ---------- 执行 ----------
    def execute(self, call: ToolCall) -> ToolResult:
        import time

        started = time.perf_counter()
        spec = self._specs.get(call.name)
        if spec is None:
            return ToolResult(
                call_id=call.id,
                name=call.name,
                ok=False,
                content="",
                error=f"未知工具 '{call.name}'，可用：{', '.join(self._specs)}",
            )

        try:
            validate_arguments(spec, call.arguments)
        except SchemaError as exc:
            return ToolResult(
                call_id=call.id,
                name=call.name,
                ok=False,
                content="",
                error=f"参数错误：{exc}。请修正后重试。",
                elapsed_ms=(time.perf_counter() - started) * 1000,
            )

        box: dict[str, Any] = {}

        def run() -> None:
            try:
                box["value"] = self._handlers[call.name](**call.arguments)
            except Exception as exc:  # noqa: BLE001 - 工具内部任何异常都要收口
                box["error"] = f"{type(exc).__name__}: {exc}"

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(timeout=self.conf.llm_timeout / 2 or 30)

        elapsed = (time.perf_counter() - started) * 1000
        self.call_count += 1

        if worker.is_alive():
            return ToolResult(
                call_id=call.id,
                name=call.name,
                ok=False,
                content="",
                error="工具执行超时，请缩小查询范围后重试",
                elapsed_ms=elapsed,
            )
        if "error" in box:
            return ToolResult(
                call_id=call.id,
                name=call.name,
                ok=False,
                content="",
                error=str(box["error"]),
                elapsed_ms=elapsed,
            )

        raw = box.get("value")
        text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, default=str)
        limit = self.conf.tool_result_char_limit
        truncated = len(text) > limit
        if truncated:
            # 保留头尾：头给模型看结构，尾给模型看汇总行
            head = text[: int(limit * 0.65)]
            tail = text[-int(limit * 0.3) :]
            text = f"{head}\n...（中间省略 {len(text) - limit} 字符）...\n{tail}"

        return ToolResult(
            call_id=call.id,
            name=call.name,
            ok=True,
            content=text,
            elapsed_ms=elapsed,
            truncated=truncated,
        )
