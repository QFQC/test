"""Visual editor for the declarative strategy rule composer."""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse

_RULE_BUILDER_HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>策略规则构建器</title>
<style>
:root{font-family:system-ui,sans-serif;color:#182230;background:#f4f6fa}*{box-sizing:border-box}body{margin:0}
header{background:#14233b;color:#fff;padding:18px 5vw}main{max-width:1100px;margin:24px auto;padding:0 18px}
section{background:#fff;border:1px solid #e2e7ef;border-radius:12px;padding:18px;margin-bottom:14px}
h1{font-size:20px;margin:0}h2{font-size:17px;margin:0 0 12px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
label{display:block;font-size:13px;color:#596579;margin:8px 0 4px}input,select,button{font:inherit;border:1px solid #cbd3df;border-radius:7px;padding:9px}
input,select{width:100%}.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}.row>*{flex:1;min-width:100px}
button{cursor:pointer;background:#175cd3;color:#fff;border:0}button.secondary{background:#e9eef7;color:#26364f}
.condition{display:grid;grid-template-columns:1.2fr .8fr 1fr auto;gap:8px;margin:8px 0}.muted{color:#697586;font-size:13px}.error{color:#b42318;white-space:pre-wrap}
footer{position:sticky;bottom:0;background:#f4f6fa;padding:12px 0}.condition button{background:#b42318}
@media(max-width:650px){.condition{grid-template-columns:1fr 1fr}.condition button{grid-column:2}}
</style></head><body>
<header><h1>Stock1 · 完整策略规则构建器</h1></header>
<main>
<section><div class="grid">
<div><label>策略名称</label><input id="name" maxlength="100" placeholder="例如：趋势突破组合"></div>
<div><label>已保存策略</label><select id="saved"><option value="">新建策略</option></select></div>
<div><label>版本变更说明</label><input id="note" maxlength="500" value="规则构建器保存"></div>
</div><p class="muted">策略配置保存为不可变版本；修改已保存策略会新增版本，不覆盖历史版本。</p></section>
<section><h2>股票池</h2><div class="grid">
<div><label>股票池来源</label><select id="poolSource"><option value="context">使用当前回测/策略上下文股票池</option><option value="explicit">使用显式股票代码</option></select></div>
<div><label>显式股票代码（逗号分隔）</label><input id="codes" placeholder="sh600000,sz000001"></div>
</div></section>
<section><h2>入场规则</h2><div class="row"><label>条件组合</label><select id="entryLogic"><option value="and">全部满足（AND）</option><option value="or">任一满足（OR）</option></select><button class="secondary" type="button" data-add="entry">添加入场条件</button></div><div id="entryRows"></div></section>
<section><h2>出场规则</h2><div class="row"><label>条件组合</label><select id="exitLogic"><option value="or">任一满足（OR）</option><option value="and">全部满足（AND）</option></select><button class="secondary" type="button" data-add="exit">添加出场条件</button></div><div id="exitRows"></div></section>
<section><h2>仓位规则</h2><div class="grid">
<div><label>仓位方式</label><input value="等权（equal_weight）" disabled></div>
<div><label>组合最大仓位（0–1）</label><input id="maxPosition" type="number" min="0.01" max="1" step="0.01" value="0.8"></div>
<div><label>单只股票最大权重（0–组合上限）</label><input id="maxSingle" type="number" min="0.01" max="1" step="0.01" value="0.2"></div>
<div><label>最大持仓股票数</label><input id="maxPositions" type="number" min="1" max="1000" step="1" value="10"></div>
</div></section>
<section><h2>风险规则</h2><label class="row"><input id="excludeSt" type="checkbox" checked style="width:auto"> 始终排除 ST 股票（ST 状态缺失时拒绝执行）</label>
<div class="row"><label>风险条件组合</label><select id="riskLogic"><option value="and">全部满足（AND）</option><option value="or">任一满足（OR）</option></select><button class="secondary" type="button" data-add="risk">添加风险条件</button></div><div id="riskRows"></div>
<p class="muted">行情和因子按信号日期的 PIT 快照计算；规则字段或数据缺失时失败关闭，不会自动扩大股票池。</p></section>
<footer><div class="row"><button id="save">保存策略版本</button><button id="reload" class="secondary">重新载入</button></div><p id="message" class="error"></p></footer>
</main>
<script>
const $=id=>document.getElementById(id);
const fields=[
 ["close","收盘价","number"],["pct_chg","涨跌幅","number"],["volume","成交量","number"],["amount","成交额","number"],["turn","换手率","number"],
 ["pe_ttm","市盈率 TTM","number"],["pb_mrq","市净率 MRQ","number"],["roe","ROE","number"],["revenue_growth","营收增长","number"],["profit_growth","利润增长","number"],["debt_ratio","资产负债率","number"],
 ["market","市场","text"],["industry","行业","text"],["is_st","是否 ST","boolean"]];
const numericOps=[["gt",">"],["gte","≥"],["lt","<"],["lte","≤"],["eq","="],["ne","≠"]];
function makeRow(section,initial){const row=document.createElement("div");row.className="condition";const field=document.createElement("select");fields.forEach(([key,label])=>{const o=document.createElement("option");o.value=key;o.textContent=label;field.append(o)});
const op=document.createElement("select"),value=document.createElement("input"),remove=document.createElement("button");remove.type="button";remove.textContent="删除";remove.addEventListener("click",()=>row.remove());
function refresh(){const spec=fields.find(x=>x[0]===field.value);op.replaceChildren();(spec[2]==="number"?numericOps:spec[2]==="text"?[["eq","="],["ne","≠"]]:[["eq","="],["ne","≠"]]).forEach(([key,label])=>{const o=document.createElement("option");o.value=key;o.textContent=label;op.append(o)});
value.type=spec[2]==="number"?"number":spec[2]==="boolean"?"text":"text";value.placeholder=spec[2]==="boolean"?"true / false":"条件值";if(spec[2]==="boolean")value.setAttribute("list","bool-options");else value.removeAttribute("list")}
field.addEventListener("change",refresh);row.append(field,op,value,remove);refresh();if(initial){field.value=initial.field;refresh();op.value=initial.operator;value.value=String(initial.value)}$(""+section+"Rows").append(row)}
document.body.insertAdjacentHTML("beforeend",'<datalist id="bool-options"><option value="true"><option value="false"></datalist>');
document.querySelectorAll("[data-add]").forEach(button=>button.addEventListener("click",()=>makeRow(button.dataset.add)));
function readGroup(section){const rows=[...$(""+section+"Rows").children];if(!rows.length&&section==="risk")return null;if(!rows.length)throw new Error("请至少配置一条"+(section==="entry"?"入场":"出场")+"规则");
const conditions=rows.map(row=>{const [field,operator,input]=row.children;const spec=fields.find(x=>x[0]===field.value);let value=input.value.trim();if(!value)throw new Error("规则条件值不能为空");if(spec[2]==="number"){value=Number(value);if(!Number.isFinite(value))throw new Error("数值条件必须是有限数字")}else if(spec[2]==="boolean"){if(!["true","false"].includes(value.toLowerCase()))throw new Error("ST 条件值仅支持 true/false");value=value.toLowerCase()==="true"}return {field:field.value,operator:operator.value,value}});
return {logic:$(section+"Logic").value,conditions}}
function readRules(){const source=$("poolSource").value;const codes=$("codes").value.split(",").map(x=>x.trim()).filter(Boolean);const stock_pool=source==="context"?{source:"context"}:{source:"explicit",codes};
const max_position=Number($("maxPosition").value),max_single_weight=Number($("maxSingle").value),max_positions=Number($("maxPositions").value);
return {stock_pool,entry:readGroup("entry"),exit:readGroup("exit"),position:{method:"equal_weight",max_position,max_single_weight,max_positions},risk:{exclude_st:$("excludeSt").checked,conditions:readGroup("risk")}}}
function renderGroup(section,tree){if(!tree)return;if(tree.logic&&Array.isArray(tree.conditions)&&tree.conditions.every(x=>x.field)){ $(section+"Logic").value=tree.logic;tree.conditions.forEach(item=>makeRow(section,item));return}
throw new Error("该版本包含更深层嵌套规则；请勿用简化编辑器覆盖。后续可通过高级规则导入/导出继续编辑。")}
async function api(path,options={}){const response=await fetch(path,{credentials:"same-origin",...options,headers:{"Content-Type":"application/json",...(options.headers||{})}});let data={};try{data=await response.json()}catch{}if(response.status===401){location.href="/login";throw new Error("请先登录")}if(!response.ok)throw new Error(data.detail||"请求失败");return data}
async function loadStrategies(){const data=await api("/api/v1/strategies");$("saved").replaceChildren(new Option("新建策略",""));(data.items||[]).filter(x=>x.strategy_key==="rule_composer").forEach(item=>$("saved").append(new Option(item.name+" · "+item.id,item.id)))}
async function loadSelected(){const id=$("saved").value;if(!id)return;const data=await api("/api/v1/strategies/"+encodeURIComponent(id)+"/versions");const latest=(data.items||[])[0];if(!latest)return;const rules=latest.params.rules;$("name").value=latest.name;$("poolSource").value=rules.stock_pool.source;$("codes").value=(rules.stock_pool.codes||[]).join(",");$("maxPosition").value=rules.position.max_position;$("maxSingle").value=rules.position.max_single_weight;$("maxPositions").value=rules.position.max_positions;$("excludeSt").checked=rules.risk.exclude_st;["entry","exit","risk"].forEach(section=>{ $(""+section+"Rows").replaceChildren();renderGroup(section,rules[section==="risk"?"conditions":section])})}
$("saved").addEventListener("change",async()=>{try{await loadSelected();$("message").textContent=""}catch(e){$("message").textContent=e.message}});
$("reload").addEventListener("click",async()=>{try{await loadStrategies();await loadSelected();$("message").textContent="已重新载入"}catch(e){$("message").textContent=e.message}});
$("save").addEventListener("click",async()=>{const button=$("save");button.disabled=true;try{const rules=readRules(),name=$("name").value.trim(),note=$("note").value.trim();if(!name)throw new Error("策略名称不能为空");let saved;if($("saved").value){saved=await api("/api/v1/strategies/"+encodeURIComponent($("saved").value)+"/versions",{method:"POST",body:JSON.stringify({params:{rules},change_note:note||"规则更新"})})}else{saved=await api("/api/v1/strategies",{method:"POST",body:JSON.stringify({name,strategy_key:"rule_composer",params:{rules},change_note:note||"初始规则"})})}
await loadStrategies();$("saved").value=saved.id;$("message").textContent="策略版本已保存："+saved.id+" · v"+saved.version_number}catch(e){$("message").textContent=e.message}finally{button.disabled=false}});
makeRow("entry");makeRow("exit");loadStrategies().catch(e=>$("message").textContent=e.message);
</script></body></html>"""


def build_router(user_dependency):
    router = APIRouter(dependencies=[Depends(user_dependency)])

    @router.get("/strategies/rule-builder", response_class=HTMLResponse)
    def strategy_rule_builder_page(user=Depends(user_dependency)):
        if not isinstance(user, dict) or not user.get("id"):
            raise HTTPException(status_code=401, detail="策略规则构建器需要登录账户")
        return HTMLResponse(_RULE_BUILDER_HTML)

    return router
