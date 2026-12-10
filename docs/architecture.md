# DataPilot 架构与设计取舍

这份文档记录的是**为什么这么写**，而不是「有哪些文件」。README 讲怎么用，这里讲怎么想。

---

## 一、整体分层

```
┌─────────────────────────────────────────────────────────┐
│ 入口层    cli.py            app.py (FastAPI + 单页前端)   │
├─────────────────────────────────────────────────────────┤
│ 循环层    loop.py           AgentHarness.run()           │
│            ↕                                            │
│ 上下文层  context.py        microcompact / compress      │
├─────────────────────────────────────────────────────────┤
│ 决策层    llm.py            RemoteLLM | RulePlanner      │
├─────────────────────────────────────────────────────────┤
│ 工具层    tools/registry.py 注册 · 校验 · 超时 · 截断     │
│           tools/sql.py      数据查询 · 子代理 · 收尾      │
│           tools/report.py   文件产出（唯一副作用）        │
│           subagent.py       子代理（独立上下文）          │
├─────────────────────────────────────────────────────────┤
│ 数据层    data/loader.py    CSV → 内存 SQLite            │
├─────────────────────────────────────────────────────────┤
│ 观测层    trace.py          JSONL 轨迹                   │
└─────────────────────────────────────────────────────────┘
```

关键约束：**循环层不直接碰数据库，决策层不直接碰工具**。
它们之间全部通过「工具注册表」和「消息列表」两个抽象交互。
这样换模型、换数据源、加工具，都不用动循环。

---

## 二、六条核心取舍

### 取舍 1：消息用 OpenAI 格式，不用自定义结构

`messages` 里放的是标准的 `role/content/tool_calls/tool_call_id`。

理由：这是当下事实标准，DeepSeek、GLM、Kimi、Qwen 全都兼容。
自定义一套漂亮的结构，最后接真实模型时还要写一层转换，多一处出错点。

代价：`tool` 角色消息不带工具名，需要时得从 `assistant.tool_calls` 反查
（`llm.py` 里的 `_name_of` 就是干这个的）。

### 取舍 2：工具错误 = 正常结果，不是异常

`ToolRegistry.execute()` 永远返回 `ToolResult`，从不抛。

```python
ToolResult(ok=False, error="参数错误：缺少必填参数 'sql'。请修正后重试。")
```

理由：模型写错 SQL 是**常态**，不是意外。异常会让循环崩掉，而错误结果能让模型自纠。
所以工具内部的任何异常都在注册表里被收口成一条 `ok=False` 的结果。

代价：调试时不容易看出「这是 bug 还是模型写错了」——所以 trace 里同时记
`ok`、`error`、`output_preview`，事后能分清。

### 取舍 3：上下文两级压缩，先便宜后贵

| 级别 | 触发 | 成本 | 手段 |
|---|---|---|---|
| microcompact | 每轮都跑 | 0（纯字符串替换） | 3 轮前的 tool 输出换占位符 |
| compress | 估算 token > 6000 | 一次模型调用 | 旧轮次 → 摘要 + 保留最近 3 轮 |

为什么不只用 compress：每次压缩都要调模型，又慢又花钱。
为什么不只用 microcompact：占位符占的 token 虽小，但轮次多了也会累积。

保留「谁调了什么」的调用记录，只丢大段输出 —— 因为**调用的形状**对理解进度更重要，
具体数字需要时可以重查。

### 取舍 4：SQL 沙箱用白名单，不做语法解析

```python
head = statement.lstrip("(").split(None, 1)[0].lower()
if head not in ("select", "with"):
    raise ValueError("只允许 SELECT / WITH 查询")
if ";" in statement:
    raise ValueError("一次只能执行一条语句")
```

没有引入 sqlglot 做 AST 校验，也没有开 SQLite 的只读模式（`mode=ro` 对内存库无效）。

理由：这是演示级沙箱，目标是挡住「模型随手写个 DELETE」这类明显错误，不是防恶意攻击。
真实生产环境应该换成：只读数据库账号 + 查询超时 + 资源限制。README 的「已知限制」里写明了这点。

**面试时如果被问「这个沙箱安全吗」，正确答案是「不安全，它是拦误操作的，不是拦攻击的」。**

### 取舍 5：子代理只读，且不能再派子代理

```python
def _readonly_registry(self) -> ToolRegistry:
    registry = ToolRegistry(self.conf)
    register_data_tools(registry, self.db, self.conf)   # 只注册三个只读工具
    return registry
```

理由：
- 只读 —— 子代理的职责是「探查」，让它写文件会污染产出目录
- 不能再派 —— 否则可能出现 A 派 B、B 派 A 的递归爆炸

这是用「能力裁剪」做安全，比在 prompt 里写「不要写文件」可靠得多。

### 取舍 6：离线规划器做成独立实现，不做「假装有模型」

`RulePlanner` 和 `RemoteLLM` 实现同一个 `chat()` 接口，都返回 OpenAI 格式的 assistant 消息。

为什么不做成「mock 一个 API 返回固定 JSON」：
- 固定 JSON 无法对**不同问题**给出不同查询，演示时一眼假
- 规则规划器能真的按问题选维度（区域/门店/品类/渠道/月度/折扣），跑出来的是真实数字
- 而且它可以被测试：给定问题 → 断言生成了哪条 SQL

代价：它只能覆盖预设问法。`_queries_for()` 里没有匹配关键词时走「整体概览」兜底。

---

## 三、一次运行的完整时序

```
cli.py
  │ AgentHarness(conf)
  │   ├─ Database(data_dir)          装载 3 张表
  │   ├─ SubagentRunner
  │   └─ ToolRegistry + 7 个工具
  │
  │ harness.run(question)
  │   ├─ build_llm()                 有 Key → RemoteLLM，否则 RulePlanner
  │   ├─ Tracer(run_id)              建 traces/xxx.jsonl
  │   │
  │   └─ for round in 1..12:
  │        ├─ microcompact() / compress()
  │        ├─ llm.chat(messages, tools)
  │        │    └─ 返回 tool_calls 或 end_turn
  │        ├─ 有 tool_calls:
  │        │    ├─ 截断到最多 6 个
  │        │    ├─ registry.execute(call) → ToolResult
  │        │    ├─ messages.append({"role":"tool", ...})
  │        │    └─ tracer.log("tool_call", ...)
  │        └─ 无 tool_calls 或 finish 被调用 → break
  │
  └─ RunResult(steps, answer, trace_path)
```

每轮结束都会把这一轮的 `context_tokens` 和 `elapsed_ms` 记进 `Step`，
前端就是靠这个画时间线的。

---

## 四、可观测性设计

trace 是 JSONL，一行一个事件：

```json
{"ts":1765..., "event":"run_start", "payload":{"question":"...","mode":"rule","tables":["orders"]}}
{"ts":1765..., "event":"tool_call", "payload":{"round":3,"name":"sql_query","ok":true,"elapsed_ms":4.1}}
{"ts":1765..., "event":"compact_auto","payload":{"tokens_before":7200,"summary_len":320}}
{"ts":1765..., "event":"run_end", "payload":{"reason":"finish_tool","rounds":5}}
```

为什么不只存内存对象：排障时你要的往往就是「上次跑到一半失败那一次」的轨迹，
而内存对象随进程一起没了。JSONL append-only，崩了也有前 N 行。

---

## 五、如果要继续演进

按优先级：

1. **查询超时与资源限制** —— 现在只有工具级超时，没有 SQL 级超时
2. **工具并行执行** —— 同一轮多个独立工具调用目前是串行跑的
3. **对话式追问** —— 现在每次 `run()` 都是新会话，多轮追问需要持久化 messages
4. **评测集** —— 造 20 条「问题 + 期望数值」的用例，跑不同模型/不同轮次上限的通过率
5. **换 DuckDB** —— 内存 SQLite 到十万行就吃力了
