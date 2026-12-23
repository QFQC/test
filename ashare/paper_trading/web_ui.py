"""Browser-first paper trading dashboard served by the FastAPI application."""
from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse

PAPER_DASHBOARD_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stock1 模拟交易</title>
<style>
:root{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;color:#172033;background:#f4f6fa}
*{box-sizing:border-box}body{margin:0}header{background:#14233b;color:white;padding:18px 5vw;display:flex;justify-content:space-between;align-items:center}
main{max-width:1120px;margin:28px auto;padding:0 18px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:16px}
.card{background:white;border:1px solid #e4e8ef;border-radius:12px;padding:18px;margin-bottom:16px}
h1{font-size:20px;margin:0}h2{font-size:17px;margin:0 0 14px}label{display:block;font-size:13px;color:#596579;margin:8px 0 4px}
input,select,button{font:inherit;padding:10px;border-radius:8px;border:1px solid #cbd3df}input,select{width:100%}button{background:#175cd3;color:white;border:0;cursor:pointer;margin-top:10px}
button.secondary{background:#e9eef7;color:#26364f}table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:9px;border-bottom:1px solid #edf0f4}
.muted{color:#697586;font-size:13px}.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}.row select{max-width:360px}.error{color:#b42318;min-height:20px}
@media(max-width:600px){header{padding:16px}main{margin:16px auto}table{font-size:12px}}
</style></head>
<body>
<header><h1>Stock1 · 模拟交易</h1><div class="row"><a href="/research" style="color:white">研究工作台</a><button id="logout" class="secondary">退出登录</button></div></header>
<main>
<section class="card"><div class="row"><h2>我的模拟账户</h2><select id="accounts" aria-label="选择模拟账户"></select></div><p class="muted">仅模拟撮合，不连接券商，不会产生真实交易。</p><div id="summary" class="row"></div><p id="message" class="error"></p></section>
<div class="grid">
<section class="card"><h2>创建模拟账户</h2><form id="create"><label>账户名称</label><input name="name" maxlength="100" required placeholder="例如：趋势策略账户"><label>初始虚拟资金（元）</label><input name="cash" type="number" min="1" step="0.01" value="100000" required><button>创建账户</button></form></section>
<section class="card"><h2>模拟资金管理</h2><label>金额（元）</label><input id="cashAmount" type="number" min="0.01" step="0.01" value="1000"><div class="row"><button id="deposit" type="button">追加模拟资金</button><button id="withdraw" type="button" class="secondary">提取模拟资金</button></div></section>
<section class="card"><h2>限价模拟委托</h2><form id="trade"><label>股票代码</label><input name="code" required maxlength="20" placeholder="例如 600000"><label>方向</label><select name="side"><option value="buy">买入</option><option value="sell">卖出</option></select><label>数量（股）</label><input name="quantity" type="number" min="100" step="100" value="100" required><label>限价（元）</label><input name="price" type="number" min="0.01" step="0.01" required><button>提交模拟委托</button></form></section>
<section class="card"><h2>账户持仓</h2><div id="positions" class="muted">选择账户查看持仓</div></section>
</div>
<section class="card"><h2>模拟撮合</h2><p class="muted">选择已有交易日行情，对当前模拟账户执行一次撮合。使用免费 Baostock 历史规则与行情快照；成交受涨跌停、成交量参与率、费用及 T+1 规则约束。</p><label>撮合交易日</label><input id="executionDate" type="date"><button id="executeMatching" type="button">执行当日模拟撮合</button></section>
<section class="card"><h2>当前委托</h2><div id="orders" class="muted">选择账户查看委托</div></section>
<section class="card"><h2>最近成交</h2><div id="fills" class="muted">选择账户查看成交</div></section>
<section class="card"><h2>账本对账</h2><div id="reconciliation" class="muted">选择账户查看账本一致性</div></section>
</main>
<script>
const $=id=>document.getElementById(id), state={accounts:[],selected:""};
async function api(path,options={}){const response=await fetch(path,{credentials:"same-origin",...options,headers:{"Content-Type":"application/json",...(options.headers||{})}});let data={};try{data=await response.json()}catch{}if(response.status===401){location.href="/login";throw new Error("请先登录")}if(!response.ok)throw new Error(data.detail||"请求失败");return data}
function esc(value){return String(value??"-").replace(/[&<>"']/g,ch=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]))}
function table(items,columns){if(!items||!items.length)return '<p class="muted">暂无记录</p>';const head=columns.map(c=>'<th>'+c[1]+'</th>').join("");const rows=items.map(item=>"<tr>"+columns.map(c=>"<td>"+esc(item[c[0]]??"-")+"</td>").join("")+"</tr>").join("");return "<table><thead><tr>"+head+"</tr></thead><tbody>"+rows+"</tbody></table>"}
async function loadAccounts(){const data=await api("/api/v1/paper/accounts");state.accounts=data.items||[];$("accounts").replaceChildren();state.accounts.forEach(a=>{const o=document.createElement("option");o.value=a.account_id;o.textContent=a.name+" · "+a.account_id.slice(0,8);$("accounts").append(o)});if(!state.accounts.length){state.selected="";$("summary").textContent="尚无模拟账户，请先创建。";return}state.selected=state.accounts[0].account_id;await loadAccount()}
function renderOrders(items){const host=$("orders");host.replaceChildren();if(!items||!items.length){host.textContent="暂无记录";return}const t=document.createElement("table"),head=document.createElement("tr");["股票代码","方向","委托数量","已成交","剩余","委托价","累计费用","委托时间","行情快照","模型版本","对比批次","模型角色","状态","操作"].forEach(label=>{const th=document.createElement("th");th.textContent=label;head.append(th)});const thead=document.createElement("thead");thead.append(head);t.append(thead);const body=document.createElement("tbody");items.forEach(item=>{const tr=document.createElement("tr");[item.code,item.side,item.quantity,item.filled_quantity,item.remaining_quantity,item.limit_price,item.cumulative_fees,item.created_at??"-",item.market_snapshot_id??"-",item.model_version_id??"-",item.model_comparison_run_id??"-",item.model_comparison_role??"-",item.status].forEach(value=>{const td=document.createElement("td");td.textContent=value??"-";tr.append(td)});const action=document.createElement("td");if(["pending","partially_filled"].includes(item.status)){const button=document.createElement("button");button.type="button";button.textContent="撤单";button.addEventListener("click",async()=>{button.disabled=true;try{await api("/api/v1/paper/orders/"+encodeURIComponent(item.order_id)+"/cancel",{method:"POST",body:"{}"});await loadAccount();$("message").textContent="撤单成功"}catch(error){$("message").textContent=error.message;button.disabled=false}});action.append(button)}else{action.textContent="—"}tr.append(action);body.append(tr)});t.append(body);host.append(t)}
async function loadAccount(){const id=state.selected;if(!id)return;const [a,p,o,f,v,r]=await Promise.all([api("/api/v1/paper/accounts/"+id),api("/api/v1/paper/accounts/"+id+"/positions"),api("/api/v1/paper/accounts/"+id+"/orders"),api("/api/v1/paper/accounts/"+id+"/fills"),api("/api/v1/paper/accounts/"+id+"/valuation"),api("/api/v1/paper/accounts/"+id+"/reconciliation")]);$("summary").textContent="账户："+a.name+"　现金："+a.cash_balance+"　可用："+v.available_cash+"　市值："+(v.market_value??"行情不完整")+"　总资产："+(v.total_equity??"暂不可计算")+"　累计盈亏："+(v.return_amount??"暂不可计算")+"　收益率："+(v.return_pct===null?"暂不可计算":v.return_pct+"%")+"　状态："+a.status;$("positions").innerHTML=table(v.positions,[["code","股票代码"],["quantity","持仓数量"],["sellable_quantity","可卖数量"],["average_cost","平均成本"],["last_price","最新价"],["market_value","市值"],["unrealized_pnl","浮动盈亏"]]);renderOrders(o.items);$("fills").innerHTML=table(f.items,[["code","股票代码"],["side","方向"],["quantity","成交数量"],["price","成交价"],["gross_amount","成交金额"],["commission","佣金"],["stamp_duty","印花税"],["transfer_fee","过户费"],["slippage","滑点"],["market_snapshot_id","行情快照"],["model_version_id","模型版本"],["model_comparison_run_id","对比批次"],["model_comparison_role","模型角色"],["trade_date","成交日期"],["created_at","实际成交时间"]]);$("reconciliation").innerHTML="<p>"+(r.status==="consistent"?"账本一致":"发现账本差异")+" · 委托 "+esc(r.order_count)+" · 成交 "+esc(r.fill_count)+" · 异常 "+esc(r.discrepancy_count)+"</p><p>模型晋级门禁："+(r.promotion_eligible===true?"通过":"阻止晋级")+"</p>"+table(r.discrepancies,[["code","异常类型"],["order_id","委托 ID"],["fill_id","成交 ID"],["security_code","证券代码"],["fill_security_code","成交证券"],["expected_amount","预期金额"],["position_average_cost","持仓平均成本"],["fill_rebuilt_average_cost","成交重建平均成本"],["position_quantity","持仓数量"],["fill_rebuilt_quantity","成交重建数量"],["ledger_amount","账本金额"],["order_model_version_id","委托模型版本"],["order_model_comparison_run_id","委托对比批次"],["order_model_comparison_role","委托模型角色"],["fill_model_version_id","成交模型版本"],["fill_model_comparison_run_id","成交对比批次"],["fill_model_comparison_role","成交模型角色"],["ledger_entry_id","账本流水 ID"],["ledger_event_type","账本事件"],["expected_idempotency_key","预期幂等键"],["expected_initial_cash","账户初始资金"],["ledger_amount","账本金额"],["ledger_reference_id","账本引用"],["idempotency_key","实际幂等键"]])}
$("executionDate").value=new Date(Date.now()-new Date().getTimezoneOffset()*60000).toISOString().slice(0,10);$("executeMatching").addEventListener("click",async()=>{if(!state.selected){$("message").textContent="请先创建模拟账户";return}const tradeDate=$("executionDate").value;if(!tradeDate){$("message").textContent="请选择撮合日期";return}const button=$("executeMatching");button.disabled=true;button.textContent="撮合中…";try{const result=await api("/api/v1/paper/executions/daily",{method:"POST",body:JSON.stringify({trade_date:tradeDate,bar_source:"baostock",limit_source:"baostock_rule_v1",account_id:state.selected})});await loadAccount();$("message").textContent="撮合完成："+result.processed+" 笔委托已处理，"+result.expired_count+" 笔委托过期"}catch(error){$("message").textContent=error.message}finally{button.disabled=false;button.textContent="执行当日模拟撮合"}});
$("accounts").addEventListener("change",async e=>{state.selected=e.target.value;try{await loadAccount()}catch(err){$("message").textContent=err.message}});
$("create").addEventListener("submit",async e=>{e.preventDefault();const form=new FormData(e.target);try{await api("/api/v1/paper/accounts",{method:"POST",body:JSON.stringify({name:form.get("name"),initial_cash:form.get("cash")})});await loadAccounts();$("message").textContent="账户创建成功"}catch(err){$("message").textContent=err.message}});
async function moveCash(direction){if(!state.selected){$("message").textContent="请先创建模拟账户";return}const amount=$("cashAmount").value;if(!(Number(amount)>0)){$("message").textContent="请输入有效金额";return}try{await api("/api/v1/paper/accounts/"+state.selected+"/cash/"+direction,{method:"POST",body:JSON.stringify({client_transaction_id:(crypto.randomUUID?crypto.randomUUID():"cash-"+Date.now()+"-"+Math.random().toString(16).slice(2)),amount:String(amount)})});await loadAccount();$("message").textContent=direction==="deposit"?"模拟资金已追加":"模拟资金已提取"}catch(error){$("message").textContent=error.message}}$("deposit").addEventListener("click",()=>moveCash("deposit"));$("withdraw").addEventListener("click",()=>moveCash("withdrawal"));
$("trade").addEventListener("submit",async e=>{e.preventDefault();if(!state.selected){$("message").textContent="请先创建模拟账户";return}const f=new FormData(e.target);try{await api("/api/v1/paper/accounts/"+state.selected+"/orders",{method:"POST",body:JSON.stringify({client_order_id:(crypto.randomUUID?crypto.randomUUID():"web-"+Date.now()+"-"+Math.random().toString(16).slice(2)),code:String(f.get("code")).trim(),side:f.get("side"),quantity:Number(f.get("quantity")),limit_price:String(f.get("price")),reason:"Web paper trading"})});await loadAccount();$("message").textContent="模拟委托已提交"}catch(err){$("message").textContent=err.message}});
$("logout").addEventListener("click",async()=>{try{await api("/api/v1/auth/logout",{method:"POST",body:"{}"})}finally{location.href="/login"}});
(async()=>{try{await api("/api/v1/auth/me");await loadAccounts()}catch(err){$("message").textContent=err.message}})();
</script></body></html>"""


def build_router(current_user_dependency=None) -> APIRouter:
    dependencies = [Depends(current_user_dependency)] if current_user_dependency is not None else []
    router = APIRouter(tags=["paper-dashboard"], dependencies=dependencies)

    @router.get("/paper", response_class=HTMLResponse, include_in_schema=False)
    def paper_dashboard():
        return HTMLResponse(PAPER_DASHBOARD_HTML)

    return router
