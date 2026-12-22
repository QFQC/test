"""V1.3.0 terminal shell; the workbench stock universe is API-backed."""
from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse


TERMINAL_HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stock Terminal · V1.3.0</title>
<style>
:root{color-scheme:dark;--bg:#080d16;--panel:#101827;--line:#243247;--muted:#8291a8;--text:#e8eef7;--cyan:#55d6d0;--blue:#62a8ff;--amber:#eab96a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 Inter,system-ui,"Microsoft YaHei",sans-serif}
header{height:58px;display:flex;align-items:center;padding:0 20px;border-bottom:1px solid var(--line);background:#0b111d;position:sticky;top:0;z-index:2}
.brand{font-weight:800;letter-spacing:.12em}.brand b{color:var(--cyan)}.meta{margin-left:auto;color:var(--muted);font-size:12px}
.layout{display:grid;grid-template-columns:220px minmax(0,1fr);min-height:calc(100vh - 58px)}
aside{padding:16px 10px;border-right:1px solid var(--line);background:#0b111d}
.group{padding:14px 10px 6px;color:#62728a;font-size:10px;letter-spacing:.16em}
nav button{width:100%;border:0;background:transparent;color:#9baac0;text-align:left;padding:10px;border-radius:7px;margin:2px 0;cursor:pointer}
nav button.active,nav button:hover{background:#17263a;color:#fff}
main{padding:24px;min-width:0;max-width:1600px;width:100%;margin:auto}
h1{font-size:24px;margin:4px 0}.eyebrow{color:var(--cyan);font-size:10px;letter-spacing:.16em}
.muted{color:var(--muted);font-size:12px}.card{background:linear-gradient(145deg,#121d2c,#0f1826);border:1px solid var(--line);border-radius:12px;padding:16px;margin-top:16px}
.toolbar{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}.field,button.action{background:#0c1522;border:1px solid #2a3a50;color:var(--text);border-radius:7px;padding:9px 11px}
.toolbar input{min-width:220px;flex:1}.toolbar button{cursor:pointer}
table{width:100%;border-collapse:collapse;min-width:850px;font-size:12px}th{text-align:left;color:var(--muted);font-weight:500}
th,td{padding:11px 8px;border-bottom:1px solid #1c293b}td.num,th.num{text-align:right}
tbody tr{cursor:pointer}tbody tr:hover{background:#172438}
.tag{display:inline-block;padding:3px 7px;border-radius:5px;background:#1a2c40;color:#9fc8f4;font-size:10px}
.tag.warn{background:#302719;color:var(--amber)}.empty{padding:30px;text-align:center;color:var(--muted)}
.pager{display:flex;align-items:center;justify-content:flex-end;gap:10px;margin-top:12px;color:var(--muted);font-size:12px}
button:disabled{opacity:.4;cursor:not-allowed}.notice{padding:12px;border:1px solid #28516a;background:#142b3a;border-radius:8px;color:#a9cde9}
@media(max-width:760px){.layout{display:block}aside{border-right:0;border-bottom:1px solid var(--line);overflow:auto}nav{display:flex;min-width:max-content}nav button{width:auto}main{padding:14px}.meta{display:none}}
</style></head><body>
<header><div class="brand">STOCK <b>TERMINAL</b></div><div class="meta">V1.3.0 · 研究工作空间 · 真实数据接口</div></header>
<div class="layout"><aside><div class="group">WORKSPACE</div><nav id="nav">
<button class="active" data-page="workspace">研究工作台</button><button data-page="charts">专业图表</button><button data-page="screener">智能选股</button><button data-page="watchlist">自选股</button>
<div class="group">RESEARCH</div><button data-page="research">个股研究</button><button data-page="strategies">策略实验室</button><button data-page="backtests">策略回测</button><button data-page="assistant">AI 研究助手</button>
<div class="group">PORTFOLIO & AI</div><button data-page="trading">模拟交易</button><button data-page="models">模型管理中心</button><button data-page="alerts">智能预警</button>
<div class="group">SYSTEM</div><button data-page="data">数据中心</button><button data-page="settings">系统设置</button></nav></aside>
<main><section id="workspace"><div class="eyebrow">MARKET OVERVIEW / 01</div><h1>研究工作台</h1><div class="muted">股票范围仅展示系统股票主数据；行情只展示存在明确质量通过记录的最新未复权日线。缺失行情不会用演示值填充。</div>
<div class="card"><strong>全市场股票总览</strong><div class="toolbar">
<input id="q" class="field" placeholder="股票代码或简称"><select id="market" class="field"><option value="">全部市场</option><option value="sh">沪市</option><option value="sz">深市</option><option value="bj">北交所</option></select>
<input id="industry" class="field" placeholder="行业包含"><select id="trading" class="field"><option value="">全部交易状态</option><option value="trading">交易中</option><option value="suspended">停牌</option><option value="unknown">未知/缺失</option></select>
<select id="sort" class="field"><option value="code:asc">代码升序</option><option value="name:asc">名称升序</option><option value="price:desc">价格降序</option><option value="pct_chg:desc">涨跌幅降序</option><option value="amount:desc">成交额降序</option><option value="trade_date:desc">行情日期降序</option></select>
<button class="action" id="search">查询</button><button class="action" id="reset">清空</button></div>
<div class="muted" id="summary" aria-live="polite">正在加载股票范围…</div><div style="overflow:auto;margin-top:8px"><table><thead><tr><th>代码</th><th>股票简称</th><th>市场</th><th>行业</th><th class="num">最新价</th><th class="num">涨跌幅</th><th class="num">成交额</th><th>交易状态</th><th>行情日期 / 质量</th></tr></thead><tbody id="rows"></tbody></table></div>
<div class="pager"><span id="pageInfo">—</span><button class="action" id="prev">上一页</button><button class="action" id="next">下一页</button></div>
</div></section><section id="charts" hidden><div class="eyebrow">MARKET FLOW / 02</div><h1>专业图表 · 资金流分析</h1><p class="muted">数据源：Tushare Pro moneyflow。买卖分档及金额单位遵循供应商定义，不将成交量或成交额推算为资金流。未采集时如实显示空状态。</p><div class="card"><div class="toolbar"><input id="flowCode" class="field" placeholder="股票代码，例如 sh600000"><input id="flowStart" class="field" type="date"><input id="flowEnd" class="field" type="date"><button class="action" id="flowSearch">查询资金流</button></div><div id="flowSummary" class="muted">请输入股票代码和日期范围查询已采集数据。</div><div style="overflow:auto"><table><thead><tr><th>交易日</th><th class="num">超大单净额</th><th class="num">大单净额</th><th class="num">中单净额</th><th class="num">小单净额</th><th class="num">总净额</th><th class="num">净额/分档总额</th></tr></thead><tbody id="flowRows"><tr><td colspan="7" class="empty">尚未查询</td></tr></tbody></table></div></div></section><section id="watchlist" hidden><div class="eyebrow">PERSONAL RESEARCH / 04</div><h1>自选股</h1><p class="muted">自选列表按当前登录用户隔离。添加证券必须存在于系统股票主数据中。</p><div class="card"><div class="toolbar"><select id="watchlistSelect" class="field"></select><input id="watchlistName" class="field" placeholder="新自选列表名称"><button class="action" id="watchlistCreate">创建列表</button><button class="action" id="watchlistRefresh">刷新</button></div><div class="toolbar"><input id="watchlistCode" class="field" placeholder="股票代码，例如 sh600000"><button class="action" id="watchlistAdd">添加股票</button></div><div id="watchlistMessage" class="muted" aria-live="polite"></div><div style="overflow:auto"><table><thead><tr><th>股票代码</th><th>股票简称</th><th>添加时间</th><th>操作</th></tr></thead><tbody id="watchlistRows"><tr><td colspan="4" class="empty">正在加载自选列表…</td></tr></tbody></table></div></div></section><section id="placeholder" hidden><div class="eyebrow">V1.3.0 WORKSPACE</div><h1 id="placeholderTitle"></h1><div class="notice">该模块已纳入正式版本范围，正在按冻结需求基线开发。此处不会展示虚构行情、模拟绩效或伪造的已完成状态。</div></section>
</main></div>
<script>
const $=id=>document.getElementById(id);let page=1,total=0,pageSize=50;
const fmt=v=>v===null||v===undefined?"—":Number(v).toLocaleString("zh-CN",{maximumFractionDigits:3});
const esc=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
async function load(){
 const [sort_by,sort_order]=$("sort").value.split(":");
 const params=new URLSearchParams({page:String(page),page_size:String(pageSize),sort_by,sort_order});
 for(const [key,id] of [["q","q"],["market","market"],["industry","industry"],["trading_status","trading"]])if($(id).value.trim())params.set(key,$(id).value.trim());
 $("summary").textContent="正在读取真实股票主数据与质量通过的行情…";
 try{
  const response=await fetch("/api/v1/research/universe?"+params.toString(),{credentials:"same-origin"});
  const data=await response.json();if(!response.ok)throw new Error(data.detail||"查询失败");
  total=data.total;$("summary").textContent="共 "+total.toLocaleString("zh-CN")+" 只股票 · "+data.source+" · "+data.adjust_type+"（未复权）· 仅接纳质量明确通过的行情";
  $("rows").innerHTML=data.items.length?data.items.map(x=>'<tr data-code="'+esc(x.code)+'"><td>'+esc(x.code)+'</td><td><b>'+esc(x.name)+'</b></td><td>'+esc(x.market)+'</td><td>'+esc(x.industry||"—")+'</td><td class="num">'+fmt(x.price)+'</td><td class="num">'+(x.pct_chg==null?"—":fmt(x.pct_chg)+"%")+'</td><td class="num">'+fmt(x.amount)+'</td><td>'+(x.trading_status==="trading"?"交易中":x.trading_status==="suspended"?"停牌":"未知")+'</td><td>'+esc(x.trade_date||"无行情")+' <span class="tag '+(x.quality_status==="passed"?"":"warn")+'">'+(x.quality_status==="passed"?"质量通过":"行情不可用")+'</span></td></tr>').join(""):'<tr><td colspan="9" class="empty">没有符合条件的股票</td></tr>';
  $("pageInfo").textContent="第 "+page+" 页 / "+Math.max(1,data.pages)+" 页";
  $("prev").disabled=page<=1;$("next").disabled=page>=data.pages;
 }catch(error){$("rows").innerHTML='<tr><td colspan="9" class="empty">加载失败：'+esc(error.message)+'</td></tr>';$("summary").textContent="股票总览暂时不可用，请稍后重试。"}
}
$("search").addEventListener("click",()=>{page=1;load()});$("reset").addEventListener("click",()=>{["q","market","industry","trading"].forEach(id=>$(id).value="");$("sort").value="code:asc";page=1;load()});
$("prev").addEventListener("click",()=>{if(page>1){page--;load()}});$("next").addEventListener("click",()=>{page++;load()});
$("q").addEventListener("keydown",e=>{if(e.key==="Enter"){page=1;load()}});
$("rows").addEventListener("click",e=>{const row=e.target.closest("tr[data-code]");if(row)location.href="/research?code="+encodeURIComponent(row.dataset.code)});
$("nav").addEventListener("click",e=>{const button=e.target.closest("button[data-page]");if(!button)return;document.querySelectorAll("nav button").forEach(x=>x.classList.toggle("active",x===button));const active=button.dataset.page==="workspace";const showCharts=button.dataset.page==="charts";const showWatchlist=button.dataset.page==="watchlist";$("workspace").hidden=!active;$("charts").hidden=!showCharts;$("watchlist").hidden=!showWatchlist;$("placeholder").hidden=active||showCharts||showWatchlist;if(!active&&!showCharts&&!showWatchlist)$("placeholderTitle").textContent=button.textContent;if(showWatchlist)loadWatchlists()});
$("flowSearch").addEventListener("click",async()=>{const code=$("flowCode").value.trim();if(!code){$("flowSummary").textContent="请填写股票代码。";return}const params=new URLSearchParams();if($("flowStart").value)params.set("start_date",$("flowStart").value);if($("flowEnd").value)params.set("end_date",$("flowEnd").value);$("flowSummary").textContent="正在读取已采集的供应商资金流数据…";try{const response=await fetch("/api/v1/stocks/"+encodeURIComponent(code)+"/money-flow?"+params.toString(),{credentials:"same-origin"});const data=await response.json();if(!response.ok)throw new Error(data.detail||"查询失败");$("flowSummary").textContent=data.provider+" · "+data.metric_semantics+" · 共 "+data.total+" 条";$("flowRows").innerHTML=data.items.length?data.items.map(x=>{const net=(buy,sell)=>buy==null&&sell==null?"—":fmt((buy||0)-(sell||0));return '<tr><td>'+esc(x.trade_date)+'</td><td class="num">'+net(x.buy_extra_large_amount,x.sell_extra_large_amount)+'</td><td class="num">'+net(x.buy_large_amount,x.sell_large_amount)+'</td><td class="num">'+net(x.buy_medium_amount,x.sell_medium_amount)+'</td><td class="num">'+net(x.buy_small_amount,x.sell_small_amount)+'</td><td class="num">'+fmt(x.net_amount)+'</td><td class="num">'+(x.net_to_gross_ratio==null?"—":fmt(x.net_to_gross_ratio*100)+"%")+'</td></tr>'}).join(""):'<tr><td colspan="7" class="empty">当前日期范围没有已采集的资金流数据。请先配置 TUSHARE_TOKEN 并运行资金流采集任务。</td></tr>'}catch(error){$("flowRows").innerHTML='<tr><td colspan="7" class="empty">'+esc(error.message)+'</td></tr>';$("flowSummary").textContent="资金流查询失败。"}});
async function watchApi(path,options={}){const response=await fetch(path,{credentials:"same-origin",...options,headers:{"Content-Type":"application/json",...(options.headers||{})}});const data=await response.json();if(response.status===401){location.href="/login";throw new Error("请先登录")}if(!response.ok)throw new Error(data.detail||"请求失败");return data}
async function loadWatchlists(selectedId){try{const data=await watchApi("/api/v1/watchlists");const select=$("watchlistSelect");select.replaceChildren();(data.items||[]).forEach(item=>{const option=document.createElement("option");option.value=item.id;option.textContent=item.name+" · "+item.stock_count+" 只";select.append(option)});if(selectedId)select.value=String(selectedId);if(!select.value){$("watchlistRows").innerHTML='<tr><td colspan="4" class="empty">暂无自选列表，请先创建。</td></tr>';return}await loadWatchlistStocks()}catch(error){$("watchlistMessage").textContent=error.message}}
async function loadWatchlistStocks(){const id=$("watchlistSelect").value;if(!id)return;try{const data=await watchApi("/api/v1/watchlists/"+encodeURIComponent(id)+"/stocks");$("watchlistRows").innerHTML=data.items.length?data.items.map(item=>'<tr><td>'+esc(item.code)+'</td><td>'+esc(item.name||"—")+'</td><td>'+esc(item.created_at||"—")+'</td><td><button class="action" data-remove="'+esc(item.code)+'">移除</button></td></tr>').join(""):'<tr><td colspan="4" class="empty">当前列表暂无股票</td></tr>';$("watchlistMessage").textContent="共 "+data.items.length+" 只股票"}catch(error){$("watchlistMessage").textContent=error.message}}
$("watchlistCreate").addEventListener("click",async()=>{const name=$("watchlistName").value.trim();if(!name){$("watchlistMessage").textContent="请输入列表名称。";return}try{const data=await watchApi("/api/v1/watchlists",{method:"POST",body:JSON.stringify({name})});$("watchlistName").value="";await loadWatchlists(data.id)}catch(error){$("watchlistMessage").textContent=error.message}});
$("watchlistRefresh").addEventListener("click",()=>loadWatchlists($("watchlistSelect").value));
$("watchlistSelect").addEventListener("change",loadWatchlistStocks);
$("watchlistAdd").addEventListener("click",async()=>{const code=$("watchlistCode").value.trim(),id=$("watchlistSelect").value;if(!id){$("watchlistMessage").textContent="请先创建或选择自选列表。";return}if(!code){$("watchlistMessage").textContent="请输入股票代码。";return}try{await watchApi("/api/v1/watchlists/"+encodeURIComponent(id)+"/stocks",{method:"POST",body:JSON.stringify({code})});$("watchlistCode").value="";await loadWatchlists(id)}catch(error){$("watchlistMessage").textContent=error.message}});
$("watchlistRows").addEventListener("click",async event=>{const button=event.target.closest("button[data-remove]");if(!button)return;const id=$("watchlistSelect").value,code=button.dataset.remove;if(!confirm("确定从当前自选列表移除 "+code+"？"))return;try{await watchApi("/api/v1/watchlists/"+encodeURIComponent(id)+"/stocks/"+encodeURIComponent(code),{method:"DELETE"});await loadWatchlists(id)}catch(error){$("watchlistMessage").textContent=error.message}});
load();
</script></body></html>"""


def build_router(user_dependency) -> APIRouter:
    router = APIRouter(tags=["v1.3.0-terminal"])

    @router.get("/terminal", response_class=HTMLResponse, include_in_schema=False)
    def terminal(_user=Depends(user_dependency)):
        return HTMLResponse(TERMINAL_HTML)

    return router
