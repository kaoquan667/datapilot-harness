#!/usr/bin/env python3
"""DataPilot Web 服务：FastAPI + 单页前端。

前端要展示的不是「一个答案」，而是**答案是怎么被一步步查出来的**：
每一轮模型想了什么、调了哪个工具、传了什么参数、花了多久、上下文多大。
这正是 harness 相对「一次 prompt」的价值所在。
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from datapilot.config import settings
from datapilot.loop import AgentHarness

app = FastAPI(title="DataPilot · 数据分析 Agent Harness", version="1.0.0")
harness = AgentHarness()


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)


@app.get("/api/meta")
def meta() -> dict:
    return {
        "tables": [{"name": t, "rows": n} for t, n in harness.db.tables.items()],
        "tools": [
            {
                "name": s.name,
                "description": s.description,
                "side_effect": s.side_effect,
                "params": list(s.input_schema.get("properties", {})),
            }
            for s in harness.registry.specs()
        ],
        "mode": "llm" if settings.llm_available else "rule",
        "limits": {
            "max_rounds": settings.max_rounds,
            "tool_result_char_limit": settings.tool_result_char_limit,
            "context_token_budget": settings.context_token_budget,
            "sql_row_limit": settings.sql_row_limit,
        },
    }


@app.post("/api/ask")
def ask(req: AskRequest) -> dict:
    try:
        result = harness.run(req.question)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}") from exc
    return result.model_dump()


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return PAGE


PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>DataPilot · 数据分析 Agent Harness</title>
<style>
:root{
  --bg:#f6f7f9; --panel:#ffffff; --ink:#1a1d21; --muted:#6b7280; --line:#e3e6ea;
  --brand:#2f6df6; --brand-soft:#eaf1ff; --ok:#1a7f47; --ok-soft:#e7f6ee;
  --warn:#a15c00; --warn-soft:#fff4e0; --err:#b42318; --err-soft:#fdeceb;
  --code:#f2f4f7; --mono:ui-monospace,SFMono-Regular,"Cascadia Code",Consolas,monospace;
}
@media (prefers-color-scheme:dark){
  :root{
    --bg:#14171c; --panel:#1b1f26; --ink:#e6e9ee; --muted:#9aa4b2; --line:#2a3038;
    --brand:#6a9bff; --brand-soft:#1e2b45; --ok:#4ade80; --ok-soft:#16311f;
    --warn:#f5b74a; --warn-soft:#33260f; --err:#ff8a80; --err-soft:#3a1c1a; --code:#232830;
  }
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;font-size:14px;line-height:1.6}
header{padding:22px 28px 14px;border-bottom:1px solid var(--line);background:var(--panel)}
h1{margin:0;font-size:19px;letter-spacing:.2px}
h1 span{color:var(--brand)}
.sub{margin-top:4px;color:var(--muted);font-size:12.5px}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
.chip{background:var(--brand-soft);color:var(--brand);border-radius:999px;padding:3px 11px;font-size:12px;
  font-family:var(--mono)}
.chip.gray{background:var(--code);color:var(--muted)}
.wrap{display:grid;grid-template-columns:1fr 300px;gap:18px;padding:20px 28px 40px;max-width:1400px}
@media (max-width:1000px){.wrap{grid-template-columns:1fr}}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px}
.askbar{display:flex;gap:10px}
input[type=text]{flex:1;padding:11px 13px;border:1px solid var(--line);border-radius:9px;
  background:var(--bg);color:var(--ink);font-size:14px;outline:none}
input[type=text]:focus{border-color:var(--brand);box-shadow:0 0 0 3px var(--brand-soft)}
button{padding:11px 18px;border:0;border-radius:9px;background:var(--brand);color:#fff;
  font-size:14px;font-weight:600;cursor:pointer}
button:disabled{opacity:.55;cursor:default}
button.ghost{background:var(--code);color:var(--muted);font-weight:500;padding:6px 11px;font-size:12.5px}
.samples{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.answer{margin-top:16px;white-space:pre-wrap;font-size:14.5px;line-height:1.75}
.answer ul{margin:6px 0 6px 4px;padding-left:20px}
.stats{display:flex;gap:16px;flex-wrap:wrap;margin-top:12px;padding-top:12px;border-top:1px dashed var(--line);
  color:var(--muted);font-size:12.5px;font-family:var(--mono)}
.stats b{color:var(--ink);font-weight:600}
h2{font-size:13px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);
  margin:22px 0 12px;font-weight:600}
.round{border-left:2px solid var(--line);padding:0 0 14px 16px;position:relative}
.round::before{content:"";position:absolute;left:-6px;top:5px;width:10px;height:10px;border-radius:50%;
  background:var(--brand);box-shadow:0 0 0 3px var(--brand-soft)}
.round.compressed::before{background:var(--warn);box-shadow:0 0 0 3px var(--warn-soft)}
.round-head{display:flex;align-items:center;gap:10px;font-size:12.5px;color:var(--muted);font-family:var(--mono)}
.round-head b{color:var(--ink)}
.thought{margin:6px 0 8px;color:var(--muted);font-size:13px;font-style:italic}
.call{border:1px solid var(--line);border-radius:8px;margin-top:8px;overflow:hidden}
.call-head{display:flex;align-items:center;gap:9px;padding:8px 11px;background:var(--code);
  font-family:var(--mono);font-size:12.5px;cursor:pointer}
.call-head .name{font-weight:600;color:var(--ink)}
.call-head .ms{margin-left:auto;color:var(--muted)}
.badge{font-size:11px;padding:1px 7px;border-radius:5px;font-weight:600}
.badge.ok{background:var(--ok-soft);color:var(--ok)}
.badge.err{background:var(--err-soft);color:var(--err)}
.badge.warn{background:var(--warn-soft);color:var(--warn)}
pre{margin:0;padding:11px;background:var(--bg);border-top:1px solid var(--line);
  font-family:var(--mono);font-size:12px;white-space:pre-wrap;word-break:break-word;
  max-height:280px;overflow:auto;color:var(--ink)}
.collapsed pre{display:none}
.subagent{border:1px solid var(--line);border-left:3px solid var(--brand);border-radius:8px;
  padding:11px 13px;margin-top:10px;background:var(--brand-soft)}
.subagent .t{font-size:12.5px;font-weight:600;color:var(--brand);font-family:var(--mono)}
.subagent .s{margin-top:5px;font-size:13px;color:var(--ink)}
.side h3{font-size:12px;text-transform:uppercase;letter-spacing:.07em;color:var(--muted);margin:0 0 9px}
.side ul{list-style:none;margin:0;padding:0}
.side li{padding:7px 0;border-bottom:1px solid var(--line);font-size:13px}
.side li:last-child{border:0}
.side .mono{font-family:var(--mono);font-size:12px;color:var(--muted)}
.side code{background:var(--code);padding:1px 5px;border-radius:4px;font-family:var(--mono);font-size:12px}
.warnbox{margin-top:12px;background:var(--warn-soft);border-radius:8px;padding:10px 12px;font-size:12.5px;color:var(--warn)}
.spinner{display:inline-block;width:14px;height:14px;border:2px solid var(--brand-soft);
  border-top-color:var(--brand);border-radius:50%;animation:sp .7s linear infinite;vertical-align:-2px}
@keyframes sp{to{transform:rotate(360deg)}}
.hide{display:none}
</style>
</head>
<body>
<header>
  <h1>Data<span>Pilot</span> · 数据分析 Agent Harness</h1>
  <div class="sub">工具调用循环 · 上下文压缩 · 子代理隔离 · 全链路 trace —— 答案是怎么查出来的，比答案本身更值得看</div>
  <div class="chips" id="chips"></div>
</header>

<div class="wrap">
  <div>
    <div class="panel">
      <div class="askbar">
        <input type="text" id="q" placeholder="用一句业务化的问法提问，例如：2026 年各区域的净销售额和毛利率是多少？">
        <button id="go">分析</button>
      </div>
      <div class="samples" id="samples"></div>
      <div id="status" class="sub hide"></div>
      <div id="result" class="hide">
        <h2>结论</h2>
        <div class="answer" id="answer"></div>
        <div class="stats" id="stats"></div>
        <h2>执行轨迹</h2>
        <div id="steps"></div>
        <div id="subs"></div>
        <div id="warns"></div>
      </div>
    </div>
  </div>

  <div class="side">
    <div class="panel">
      <h3>数据表</h3>
      <ul id="tables"></ul>
    </div>
    <div class="panel" style="margin-top:14px">
      <h3>工具清单</h3>
      <ul id="tools"></ul>
    </div>
    <div class="panel" style="margin-top:14px">
      <h3>运行约束</h3>
      <ul id="limits"></ul>
    </div>
  </div>
</div>

<script>
const $ = (id) => document.getElementById(id);
const SAMPLES = [
  "2026 年各区域的净销售额和毛利率是多少？",
  "销售额最高的 5 家门店是哪几家？",
  "哪个品类贡献的毛利最多？",
  "各渠道的销售占比和平均折扣率是多少？",
  "每月的销售趋势如何，哪个月环比下滑最明显？"
];

function esc(s){return String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));}

function renderAnswer(text){
  const lines = String(text).split("\\n");
  let html = "", inList = false;
  for (const raw of lines){
    const line = raw.trim();
    if (line.startsWith("- ")){
      if (!inList){ html += "<ul>"; inList = true; }
      html += "<li>" + esc(line.slice(2)) + "</li>";
    } else {
      if (inList){ html += "</ul>"; inList = false; }
      if (line) html += esc(line) + "<br>";
    }
  }
  if (inList) html += "</ul>";
  return html;
}

function initMeta(){
  fetch("/api/meta").then(r=>r.json()).then(m=>{
    $("chips").innerHTML =
      '<span class="chip">' + (m.mode === "llm" ? "真实模型" : "离线规则规划器") + '</span>' +
      m.tables.map(t=>'<span class="chip gray">'+esc(t.name)+' · '+t.rows+' 行</span>').join("");
    $("tables").innerHTML = m.tables.map(t=>'<li><b>'+esc(t.name)+'</b><br><span class="mono">'+t.rows.toLocaleString()+' 行</span></li>').join("");
    $("tools").innerHTML = m.tools.map(t=>
      '<li><code>'+esc(t.name)+'</code>'+(t.side_effect?' <span class="badge warn">写</span>':'')+
      '<div class="mono">'+esc(t.description.slice(0,58))+'…</div></li>').join("");
    $("limits").innerHTML =
      '<li>最大轮次 <code>'+m.limits.max_rounds+'</code></li>'+
      '<li>单工具输出上限 <code>'+m.limits.tool_result_char_limit+'</code> 字符</li>'+
      '<li>上下文预算 <code>'+m.limits.context_token_budget+'</code> tok</li>'+
      '<li>单次查询最多 <code>'+m.limits.sql_row_limit+'</code> 行</li>';
  });
}

function render(r){
  $("result").classList.remove("hide");
  $("answer").innerHTML = renderAnswer(r.answer);
  $("stats").innerHTML =
    '模式 <b>'+(r.mode==="llm"?"真实模型":"离线规划器")+'</b>' +
    ' · 轮次 <b>'+r.total_rounds+'</b>' +
    ' · 工具调用 <b>'+r.total_tool_calls+'</b>' +
    ' · 耗时 <b>'+Math.round(r.elapsed_ms)+'ms</b>';

  let html = "";
  for (const s of r.steps){
    html += '<div class="round'+(s.compressed?' compressed':'')+'">';
    html += '<div class="round-head"><b>第 '+s.round_index+' 轮</b>';
    html += '<span>ctx≈'+s.context_tokens+' tok</span><span>'+Math.round(s.elapsed_ms)+'ms</span>';
    if (s.compressed) html += '<span class="badge warn">上下文已压缩</span>';
    html += '</div>';
    if (s.thought) html += '<div class="thought">'+esc(s.thought)+'</div>';

    for (let i=0;i<s.tool_calls.length;i++){
      const c = s.tool_calls[i], t = s.tool_results[i];
      const ok = t.ok;
      html += '<div class="call"><div class="call-head" data-fold="1">';
      html += '<span class="badge '+(ok?'ok':'err')+'">'+(ok?'成功':'失败')+'</span>';
      html += '<span class="name">'+esc(c.name)+'</span>';
      html += '<span class="ms">'+Math.round(t.elapsed_ms)+'ms</span></div>';
      const args = Object.entries(c.arguments).map(([k,v])=>k+"="+(typeof v==="string"?v:JSON.stringify(v))).join("\\n");
      let body = "参数：\\n"+args+"\\n\\n";
      body += ok ? ("结果：\\n"+t.content) : ("错误：\\n"+t.error);
      html += '<pre>'+esc(body)+'</pre></div>';
    }
    html += '</div>';
  }
  $("steps").innerHTML = html;
  document.querySelectorAll("#steps .call-head").forEach(function(el){
    el.onclick = function(){ el.parentNode.classList.toggle("collapsed"); };
  });

  $("subs").innerHTML = (r.subagent_runs||[]).map(s=>
    '<div class="subagent"><div class="t">子代理 · '+s.rounds+' 轮 / '+s.tools_used.length+' 次工具 / '+Math.round(s.elapsed_ms)+'ms</div>'+
    '<div class="s"><b>目标：</b>'+esc(s.goal)+'<br><b>摘要：</b>'+esc(s.summary)+'</div></div>').join("");

  $("warns").innerHTML = (r.warnings||[]).length
    ? '<div class="warnbox">'+r.warnings.map(w=>esc(w)).join("<br>")+'</div>' : "";
}

function ask(){
  const q = $("q").value.trim();
  if (!q) return;
  $("go").disabled = true;
  $("result").classList.add("hide");
  $("status").classList.remove("hide");
  $("status").innerHTML = '<span class="spinner"></span> 正在跑 agent 循环…';
  fetch("/api/ask", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({question:q})})
    .then(async res=>{ const d = await res.json(); if(!res.ok) throw new Error(d.detail||"请求失败"); return d; })
    .then(r=>{ $("status").classList.add("hide"); render(r); })
    .catch(e=>{ $("status").innerHTML = '<span style="color:var(--err)">出错：'+esc(e.message)+'</span>'; })
    .finally(()=>{ $("go").disabled = false; });
}

$("go").onclick = ask;
$("q").addEventListener("keydown", e=>{ if(e.key==="Enter") ask(); });
$("samples").innerHTML = SAMPLES.map(s=>'<button class="ghost" data-q="'+esc(s)+'">'+esc(s)+'</button>').join("");
$("samples").addEventListener("click", e=>{
  const b = e.target.closest("button[data-q]");
  if (b){ $("q").value = b.dataset.q; ask(); }
});
initMeta();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8200)
