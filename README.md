# DataPilot · 数据分析 Agent Harness

用自然语言对本地业务数据取数、聚合、出结论的 **Agent 执行框架（agent harness）**。
不是「调一次模型拿一段文字」，而是让模型在**工具调用循环**里真的去查库、看报错、自己改 SQL、最后给出带口径的结论。

> **harness（执行框架）** 这个词指的是「套在模型外面、让它能持续干活的架子」：
> 工具怎么注册、循环怎么转、上下文怎么压缩、出错怎么恢复、过程怎么回放。
> 模型只是这个架子里最容易替换的那个零件。

---

## 一、它到底做了什么

问一句 `各渠道的销售占比和平均折扣率是多少？`，它会自己走完这几步（这是真实运行日志，不是示意图）：

```
第 1 轮  ctx≈640 tok    list_tables()            1ms   ✓ 列出 orders(7029 行) / products / stores
第 2 轮  ctx≈767 tok    describe_table(orders)   0ms   ✓ 确认字段名，避免猜错列
第 3 轮  ctx≈1149 tok   sql_query(...)           4ms   ✓ 按 channel 聚合，算出占比与平均折扣率
第 4 轮  ctx≈1328 tok   sql_query(...)           3ms   ✓ 补一条分渠道折扣率解释查询
第 5 轮  ctx≈1463 tok   finish(answer=...)       0ms   ✓ 提交结论
```

结论里带真实数字与口径：

```
渠道 到店，订单数 3246，净销售额 289870.7，占比百分比 33.97
渠道 企业团购，订单数 323，净销售额 257773.1，占比百分比 30.21
口径说明：净销售额 = 订单金额 ×(1 - 折扣率)；毛利 = 净销售额 - 成本；金额单位为元
```

而 Web 页面会把**每一轮**的思考、工具名、参数、耗时、上下文大小都摊开给你看。

---

## 二、快速开始

### 1. 建环境

```powershell
cd C:\Users\Administrator\WorkBuddy\2026-12-06-14-12-01\datapilot-harness

python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
```

> 如果提示「无法加载文件，因为在此系统上禁止运行脚本」，先执行一次：
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

### 2. 跑命令行（不需要任何 API Key）

```powershell
python cli.py --demo
```

你会看到三个样例问题的完整执行轨迹。想自己提问：

```powershell
python cli.py "销售额最高的 5 家门店是哪几家？"
python cli.py            # 进入交互模式，输入 q 退出
```

### 3. 跑网页

```powershell
python app.py
```

浏览器打开 <http://127.0.0.1:8200>，点示例问题或自己输入。

### 4.（可选）接真实大模型

不配也能完整跑，配了之后「决策」就从规则规划器换成真实模型：

```powershell
copy .env.example .env
notepad .env
```

```ini
LLM_BASE_URL=https://api.deepseek.com
LLM_API_KEY=sk-你的key
LLM_MODEL=deepseek-chat
```

再跑 `python cli.py --demo`，头部会显示「模型：已配置」。

---

## 三、业务流程

```
用户提问
   │
   ▼
┌──────────────────────────────────────────────┐
│ Agent 主循环（最多 12 轮）                    │
│                                              │
│  ① 上下文整理                                 │
│     · microcompact：把 3 轮以前的工具输出换占位 │
│     · 超预算（6000 tok）→ 摘要压缩             │
│                                              │
│  ② 问模型：这一轮要说话，还是要调工具？        │
│                                              │
│  ③ 要调工具 → 校验参数 → 执行 → 结果回灌       │
│     出错不崩：错误本身作为结果返回给模型自纠     │
│                                              │
│  ④ 没调工具 / 调了 finish → 收工              │
└──────────────────────────────────────────────┘
   │
   ▼
每轮写一行 JSONL trace → 前端 / CLI 回放
```

工具有 7 个，分三类：

| 类别 | 工具 | 为什么要它 |
|---|---|---|
| 看数据 | `list_tables`、`describe_table`、`sql_query` | 先看清结构再写 SQL，比让模型一次性猜列名可靠得多 |
| 隔离 | `delegate_probe` | 把「摸清表关系」这类噪声大的活丢给子代理，只回一段摘要 |
| 收尾 | `write_report`、`compact_context`、`finish` | 落地成文件、主动压缩、明确结束 |

---

## 四、底层原理（白话版）

### 1. Agent 循环：为什么必须是个 while

模型一次调用只能返回「一段文字」或「一次工具请求」。它没法在一次调用里既查库又看结果。
所以必须：**调用 → 看到工具结果 → 再调用**。这个来回就是 agent loop。

判断循环是否继续的唯一依据是 `stop_reason`（停止原因）：
- 返回 `tool_use`（要调工具）→ 执行完继续下一轮
- 返回 `end_turn`（说完了）→ 退出

这是**唯一**的退出条件，不要用「回答里有没有某句话」来判断，那不可靠。

### 2. 工具出错为什么不能让进程崩

模型写 SQL 一定会写错。如果工具报错就抛异常，整条任务直接死掉，用户得重来。
正确做法是**把错误当成一种正常的工具结果**回灌：

```
模型：SELECT region, SUM(net) FROM orders GROUP BY 1   ← 列名写错了
工具：错误：no such column: net
模型：懂了，是 net_amount                                ← 下一轮自己改对
```

这个设计让「自纠错」变成默认能力，而不是靠 prompt 里写「请小心」。

### 3. 上下文为什么会爆，怎么治

每轮都会新增「工具调用 + 工具结果」。查 10 次数据，光结果就可能几万 token。
两级处理：

- **microcompact（微压缩）**：不调模型、零成本。把 3 轮以前的工具结果换成占位符，
  但**保留调用记录**（谁在什么时候调了什么）。需要细节时重查一次，比一直背着划算。
- **摘要压缩（compress）**：超预算时调一次模型，把旧轮次压成「已确认的事实」，
  再拼上最近 3 轮原文。

为什么不直接截断最老的对话？因为早期轮次往往包含**任务定义和口径约定**，
整段丢掉模型会反复问同一件事。所以压成摘要，而不是删掉。

### 4. 子代理解决的是什么问题

主代理自己探索数据，会产生大量「查一下、不对、再查」的中间结果，这些全留在它自己的上下文里。
子代理有**独立的消息列表**，探索完只交回一段摘要。主代理的上下文只多这一小段文字。

这就是「上下文隔离」——比任何压缩算法都更根本的省上下文方式。

### 5. 为什么工具要先校验参数再执行

模型经常漏必填参数、把 `limit: 100` 写成 `limit: "100"`。
如果直接执行，会在工具内部抛出一堆看不懂的异常。
注册表在执行前先按 JSON Schema 校验，把「缺什么、要什么类型」写清楚回灌，
模型下一轮基本都能改对。

### 6. 没有 API Key 为什么还能跑

`llm.py` 里有两个实现，接口完全一样：

- `RemoteLLM`：走 OpenAI 兼容的 `/chat/completions`
- `RulePlanner`：**离线确定性规划器**，把问题映射成固定查询计划

它不是「假模型」，而是一套规则引擎。这样 harness 的其余部分（循环、上下文、
子代理、trace）与具体模型彻底解耦 —— 换模型只改一个工厂函数。

---

## 五、目录结构

```
datapilot-harness/
├── cli.py                    # 命令行入口（--demo / 交互 / 单次提问）
├── app.py                    # FastAPI + 单页前端（端口 8200）
├── requirements.txt
├── .env.example
├── data/                     # 样本数据（合成，3 张表，7029 条订单）
│   ├── orders.csv  stores.csv  products.csv
├── datapilot/
│   ├── config.py             # 所有可调参数集中在这里
│   ├── schemas.py            # 数据契约：ToolSpec / Step / ToolResult / RunResult
│   ├── llm.py                # 模型适配：RemoteLLM + RulePlanner
│   ├── loop.py               # ★ Agent 主循环
│   ├── context.py            # ★ 微压缩 + 摘要压缩
│   ├── subagent.py           # ★ 子代理（上下文隔离）
│   ├── trace.py              # JSONL 轨迹记录
│   ├── data/loader.py        # CSV → 内存 SQLite（含类型推断）
│   └── tools/
│       ├── registry.py       # ★ 工具注册表 + Schema 校验 + 超时兜底
│       ├── sql.py            # 数据工具 + 子代理工具 + 收尾工具
│       └── report.py         # 写报告（唯一有副作用的工具）
├── tests/test_harness.py     # 15 个用例
├── traces/                   # 每次运行的轨迹（运行时生成）
└── outputs/                  # 生成的报告（运行时生成）
```

带 ★ 的四个文件是 harness 的核心，面试时按这个顺序讲。

---

## 六、测试

```powershell
python -m pytest -q
```

15 个用例，覆盖的是**设计主张**而不是函数覆盖率：

- 缺参数 / 类型错 → 返回错误结果而不是抛异常
- `DELETE`、多条语句 → 被拒绝
- 结果超 200 行 → 截断并提示改用聚合
- 微压缩后 token 确实下降，且最近结果保留原文
- 正常问题在轮次内收敛，结论里一定有数字
- 轮次上限生效
- 报告只能写进 `outputs/`
- 子代理拿不到写工具、不能再派子代理

---

## 七、改造来源（如实说明）

本项目基于 GitHub 开源项目 **[shareAI-lab/learn-claude-code](https://github.com/shareAI-lab/learn-claude-code)**（MIT License）的架构改造而来。

保留的是**骨架**：
- agent loop 的「模型 ↔ 工具」往返结构
- 工具注册与派发、子代理、上下文压缩、trace 的整体分层

重写的是**全部内容**：
- 领域从「编码助手」换成「数据分析」，工具集完全重做（SQL 沙箱、子代理探查、报告产出）
- 新增参数 Schema 校验层、单工具超时兜底、SQL 读写白名单、结果集上限
- 新增 `RulePlanner` 离线规划器（上游依赖 Anthropic API，无 Key 跑不起来）
- 新增 FastAPI Web 层与前端轨迹可视化
- 数据装载（CSV → SQLite）、trace 格式、配置体系全部重写
- 15 个 pytest 用例为新增

---

## 八、已知限制

- 样本数据是**合成的**（`_tmp/gen_data.py` 生成），不对应真实业务。
- `RulePlanner` 只覆盖常见问法（区域/门店/品类/渠道/月度/折扣/概览），更复杂的问题请配真实模型。
- SQL 沙箱靠「首关键字白名单 + 单语句」限制，不是严格权限系统；生产环境应换成只读账号 + 查询超时。
- 内存 SQLite 适合几万行以内的数据，再大应换 DuckDB 或真实数仓。
