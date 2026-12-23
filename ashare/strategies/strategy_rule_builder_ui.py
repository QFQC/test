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
.rule-group .row{align-items:center}.condition{display:grid;grid-template-columns:1.2fr .8fr 1fr auto auto auto;gap:8px;margin:8px 0}.muted{color:#697586;font-size:13px}.error{color:#b42318;white-space:pre-wrap}
footer{position:sticky;bottom:0;background:#f4f6fa;padding:12px 0}.condition button{background:#b42318}
@media(max-width:650px){.condition{grid-template-columns:1fr 1fr}.condition button{grid-column:2}}
</style></head><body>
<header><h1>Stock1 · 完整策略规则构建器</h1></header>
<main>
<section><div class="grid">
<div><label>策略名称</label><input id="name" maxlength="100" placeholder="例如：趋势突破组合"></div>
<div><label>已保存策略</label><select id="saved"><option value="">新建策略</option></select></div>
<div><label>历史版本</label><select id="version"><option value="">新建策略</option></select></div>
<div><label>版本变更说明</label><input id="note" maxlength="500" value="规则构建器保存"></div>
</div><div class="row" style="margin-top:10px"><button id="rename" class="secondary" type="button">重命名当前策略</button><button id="copy" class="secondary" type="button">复制当前版本</button></div><p class="muted">策略配置保存为不可变版本；历史版本只读载入，保存修改会新增版本，不覆盖历史版本。</p></section>
<section><h2>按不可变策略版本启动回测</h2><div class="grid">
<div><label>回测开始日期</label><input id="backtestStart" type="date" required></div>
<div><label>回测结束日期</label><input id="backtestEnd" type="date" required></div>
<div><label>回测股票代码（逗号分隔；显式股票池可留空）</label><input id="backtestCodes" placeholder="sh600000,sz000001"></div>
<div><label>初始资金（CNY）</label><input id="backtestCash" type="number" min="1" step="0.01" value="1000000"></div>
</div><button id="runBacktest" type="button">使用当前已保存版本启动回测</button><p class="muted">只提交已保存的不可变版本 ID 与版本参数快照；未保存的编辑内容不会混入本次回测。</p><pre id="backtestResult" hidden></pre></section>
<section><h2>股票池</h2><div class="grid">
<div><label>股票池来源</label><select id="poolSource"><option value="context">使用当前回测/策略上下文股票池</option><option value="explicit">使用显式股票代码</option></select></div>
<div><label>显式股票代码（逗号分隔）</label><input id="codes" placeholder="sh600000,sz000001"></div>
</div></section>
<section><h2>入场规则</h2><div class="row"><label>条件组合</label><select id="entryLogic"><option value="and">全部满足（AND）</option><option value="or">任一满足（OR）</option></select><button class="secondary" type="button" data-add="entry">添加入场条件</button><button class="secondary" type="button" data-add-group="entry">添加嵌套条件组</button></div><div id="entryRows"></div></section>
<section><h2>出场规则</h2><div class="row"><label>条件组合</label><select id="exitLogic"><option value="or">任一满足（OR）</option><option value="and">全部满足（AND）</option></select><button class="secondary" type="button" data-add="exit">添加出场条件</button><button class="secondary" type="button" data-add-group="exit">添加嵌套条件组</button></div><div id="exitRows"></div></section>
<section><h2>仓位规则</h2><div class="grid">
<div><label>仓位方式</label><input value="等权（equal_weight）" disabled></div>
<div><label>组合最大仓位（0–1）</label><input id="maxPosition" type="number" min="0.01" max="1" step="0.01" value="0.8"></div>
<div><label>单只股票最大权重（0–组合上限）</label><input id="maxSingle" type="number" min="0.01" max="1" step="0.01" value="0.2"></div>
<div><label>最大持仓股票数</label><input id="maxPositions" type="number" min="1" max="1000" step="1" value="10"></div>
</div></section>
<section><h2>风险规则</h2><label class="row"><input id="excludeSt" type="checkbox" checked style="width:auto"> 始终排除 ST 股票（ST 状态缺失时拒绝执行）</label>
<div class="row"><label>风险条件组合</label><select id="riskLogic"><option value="and">全部满足（AND）</option><option value="or">任一满足（OR）</option></select><button class="secondary" type="button" data-add="risk">添加风险条件</button><button class="secondary" type="button" data-add-group="risk">添加嵌套条件组</button></div><div id="riskRows"></div>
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
function moveNode(node,delta){const sibling=delta<0?node.previousElementSibling:node.nextElementSibling;if(!sibling)return;if(delta<0)node.parentNode.insertBefore(node,sibling);else node.parentNode.insertBefore(sibling,node)}\nfunction makeRow(section,parent,initial){const row=document.createElement("div");row.className="condition";row.dataset.kind="leaf";const field=document.createElement("select");fields.forEach(([key,label])=>{const o=document.createElement("option");o.value=key;o.textContent=label;field.append(o)});
const op=document.createElement("select"),value=document.createElement("input"),remove=document.createElement("button"),up=document.createElement("button"),down=document.createElement("button");remove.type="button";remove.textContent="删除";remove.addEventListener("click",()=>row.remove());up.type=down.type="button";up.className=down.className="secondary";up.textContent="上移";down.textContent="下移";up.addEventListener("click",()=>moveNode(row,-1));down.addEventListener("click",()=>moveNode(row,1));
function refresh(){const spec=fields.find(x=>x[0]===field.value);op.replaceChildren();(spec[2]==="number"?numericOps:spec[2]==="text"?[["eq","="],["ne","≠"]]:[["eq","="],["ne","≠"]]).forEach(([key,label])=>{const o=document.createElement("option");o.value=key;o.textContent=label;op.append(o)});
value.type=spec[2]==="number"?"number":"text";value.placeholder=spec[2]==="boolean"?"true / false":"条件值";if(spec[2]==="boolean")value.setAttribute("list","bool-options");else value.removeAttribute("list")}
field.addEventListener("change",refresh);row.append(field,op,value,remove,up,down);refresh();if(initial){field.value=initial.field;refresh();op.value=initial.operator;value.value=String(initial.value)}parent.append(row);return row}
function makeGroup(section,parent,initial,depth){if(depth>4)throw new Error("规则分组最多嵌套 4 层");const group=document.createElement("div");group.className="rule-group";group.dataset.kind="group";group.dataset.depth=String(depth);group.style.cssText="border:1px solid #d7dfeb;border-radius:9px;padding:10px;margin:8px 0;background:#f9fbfe";
const bar=document.createElement("div");bar.className="row";const logic=document.createElement("select");logic.dataset.role="logic";logic.append(new Option("全部满足（AND）","and"),new Option("任一满足（OR）","or"));const addLeaf=document.createElement("button");addLeaf.type="button";addLeaf.className="secondary";addLeaf.textContent="添加条件";addLeaf.addEventListener("click",()=>{if(children.children.length>=20){$("message").textContent="每个规则组最多 20 个子节点";return}makeRow(section,children)});const addGroup=document.createElement("button");addGroup.type="button";addGroup.className="secondary";addGroup.textContent="添加子组";addGroup.addEventListener("click",()=>{if(depth>=4){$("message").textContent="规则分组最多嵌套 4 层";return}if(children.children.length>=20){$("message").textContent="每个规则组最多 20 个子节点";return}makeGroup(section,children,null,depth+1)});const remove=document.createElement("button"),up=document.createElement("button"),down=document.createElement("button");remove.type=up.type=down.type="button";remove.className=up.className=down.className="secondary";remove.textContent="删除分组";remove.addEventListener("click",()=>group.remove());up.textContent="上移";down.textContent="下移";up.addEventListener("click",()=>moveNode(group,-1));down.addEventListener("click",()=>moveNode(group,1));const children=document.createElement("div");children.dataset.role="children";bar.append(logic,addLeaf,addGroup,remove,up,down);group.append(bar,children);if(initial){logic.value=initial.logic;(initial.conditions||[]).forEach(node=>renderNode(section,children,node,depth+1))}parent.append(group);return group}
function renderNode(section,parent,node,depth){if(node&&node.logic&&Array.isArray(node.conditions)){makeGroup(section,parent,node,depth);return}makeRow(section,parent,node)}
function countLeaves(node){if(node.dataset.kind==="leaf")return 1;return [...node.querySelector(":scope > [data-role=children]").children].reduce((sum,child)=>sum+countLeaves(child),0)}
document.body.insertAdjacentHTML("beforeend",'<datalist id="bool-options"><option value="true"><option value="false"></datalist>');
document.querySelectorAll("[data-add]").forEach(button=>button.addEventListener("click",()=>makeRow(button.dataset.add,$(button.dataset.add+"Rows"))));
document.querySelectorAll("[data-add-group]").forEach(button=>button.addEventListener("click",()=>{const root=$(button.dataset.add+"Rows");if(root.children.length>=20){$("message").textContent="每个规则组最多 20 个子节点";return}makeGroup(button.dataset.add,root,null,2)}));
function readNode(node){if(node.dataset.kind==="group"){const logic=node.querySelector(":scope > .row > [data-role=logic]").value,container=node.querySelector(":scope > [data-role=children]"),children=[...container.children];if(!children.length)throw new Error("规则分组不能为空");if(children.length>20)throw new Error("每个规则组最多 20 个子节点");return {logic,conditions:children.map(readNode)}}const [field,operator,input]=node.children;const spec=fields.find(x=>x[0]===field.value);let value=input.value.trim();if(!value)throw new Error("规则条件值不能为空");if(spec[2]==="number"){value=Number(value);if(!Number.isFinite(value))throw new Error("数值条件必须是有限数字")}else if(spec[2]==="boolean"){if(!["true","false"].includes(value.toLowerCase()))throw new Error("ST 条件值仅支持 true/false");value=value.toLowerCase()==="true"}return {field:field.value,operator:operator.value,value}}
function readGroup(section){const root=$(section+"Rows"),children=[...root.children];if(!children.length&&section==="risk")return null;if(!children.length)throw new Error("请至少配置一条"+(section==="entry"?"入场":"出场")+"规则");if(children.length>20)throw new Error("每个规则组最多 20 个子节点");const leaves=children.reduce((sum,node)=>sum+countLeaves(node),0);if(leaves>40)throw new Error("规则条件总数不能超过 40");return {logic:$(section+"Logic").value,conditions:children.map(readNode)}}
function readRules(){const source=$("poolSource").value;const codes=$("codes").value.split(",").map(x=>x.trim()).filter(Boolean);const stock_pool=source==="context"?{source:"context"}:{source:"explicit",codes};
const max_position=Number($("maxPosition").value),max_single_weight=Number($("maxSingle").value),max_positions=Number($("maxPositions").value);
return {stock_pool,entry:readGroup("entry"),exit:readGroup("exit"),position:{method:"equal_weight",max_position,max_single_weight,max_positions},risk:{exclude_st:$("excludeSt").checked,conditions:readGroup("risk")}}}
function renderGroup(section,tree){if(!tree)return;if(!tree.logic||!Array.isArray(tree.conditions))throw new Error("规则树结构无效，已停止载入以避免覆盖");$(section+"Logic").value=tree.logic;tree.conditions.forEach(node=>renderNode(section,$(section+"Rows"),node,2))}
async function api(path,options={}){const response=await fetch(path,{credentials:"same-origin",...options,headers:{"Content-Type":"application/json",...(options.headers||{})}});let data={};try{data=await response.json()}catch{}if(response.status===401){location.href="/login";throw new Error("请先登录")}if(!response.ok)throw new Error(data.detail||"请求失败");return data}
let editorReady=true,selectedSnapshot=null;
function validateTree(node,depth=1){if(!node||typeof node!=="object")throw new Error("策略规则节点格式无效");if(node.logic){if(depth>4||!Array.isArray(node.conditions)||!node.conditions.length||node.conditions.length>20)throw new Error("规则树超过可视化编辑器支持范围，已停止载入以防丢失规则");node.conditions.forEach(child=>validateTree(child,depth+1));return}if(!["field","operator","value"].every(key=>Object.prototype.hasOwnProperty.call(node,key)))throw new Error("策略条件字段不完整，已停止载入以防丢失规则")}
function resetEditor(){ selectedSnapshot=null;$("save").disabled=false;$("version").replaceChildren(new Option("新建策略",""));$("name").value="";$("poolSource").value="context";$("codes").value="";$("maxPosition").value="0.8";$("maxSingle").value="0.2";$("maxPositions").value="10";$("excludeSt").checked=true;["entry","exit","risk"].forEach(section=>$(""+section+"Rows").replaceChildren());makeRow("entry",$("entryRows"));makeRow("exit",$("exitRows"));editorReady=true}
async function loadStrategies(preferredId){const data=await api("/api/v1/strategies/mine");const current=preferredId||$("saved").value;$("saved").replaceChildren(new Option("新建策略",""));(data.items||[]).filter(x=>x.strategy_key==="rule_composer"&&!x.is_archived).forEach(item=>$("saved").append(new Option(item.name+" · "+item.id,item.id)));if(current&&[...$("saved").options].some(x=>x.value===current))$("saved").value=current}
async function loadSelected(versionNumber){const id=$("saved").value;if(!id){resetEditor();return}editorReady=false;$("save").disabled=true;const data=await api("/api/v1/strategies/"+encodeURIComponent(id)+"/versions");const versions=data.items||[];if(!versions.length)throw new Error("策略没有可用的不可变版本");$("version").replaceChildren(...versions.map(item=>new Option("v"+item.version_number+" · "+(item.change_note||"无说明"),String(item.version_number))));const selected=versions.find(item=>item.version_number===Number(versionNumber))||versions[0];selectedSnapshot=selected.params;const rules=selected.params&&selected.params.rules;if(!rules||!rules.stock_pool||!rules.position||!rules.risk)throw new Error("策略版本缺少完整规则结构，已停止载入以防丢失规则");validateTree(rules.entry);validateTree(rules.exit);if(rules.risk.conditions!==null)validateTree(rules.risk.conditions);$("version").value=String(selected.version_number);$("name").value=selected.name||($("saved").selectedOptions[0]?.textContent.split(" · ")[0]||"");$("poolSource").value=rules.stock_pool.source;$("codes").value=(rules.stock_pool.codes||[]).join(",");$("maxPosition").value=rules.position.max_position;$("maxSingle").value=rules.position.max_single_weight;$("maxPositions").value=rules.position.max_positions;$("excludeSt").checked=rules.risk.exclude_st;["entry","exit","risk"].forEach(section=>{$(""+section+"Rows").replaceChildren();renderGroup(section,rules[section==="risk"?"conditions":section])});editorReady=true;$("save").disabled=false;$("backtestResult").hidden=true}
$("saved").addEventListener("change",async()=>{try{await loadSelected();$("message").textContent=""}catch(e){editorReady=false;$("save").disabled=true;$("message").textContent=e.message}});
$("version").addEventListener("change",async()=>{try{await loadSelected(Number($("version").value));$("message").textContent="已载入指定历史版本（只读来源；保存将新增版本）"}catch(e){editorReady=false;$("save").disabled=true;$("message").textContent=e.message}});
$("reload").addEventListener("click",async()=>{try{await loadStrategies();await loadSelected();$("message").textContent="已重新载入"}catch(e){editorReady=false;$("save").disabled=true;$("message").textContent=e.message}});
$("rename").addEventListener("click",async()=>{try{const id=$("saved").value;if(!id)throw new Error("请先选择已保存策略");const result=await api("/api/v1/strategies/"+encodeURIComponent(id),{method:"PATCH",body:JSON.stringify({name:$("name").value.trim()})});await loadStrategies(id);$("message").textContent="策略已重命名："+result.name}catch(e){$("message").textContent=e.message}});
$("copy").addEventListener("click",async()=>{try{const id=$("saved").value;if(!id)throw new Error("请先选择已保存策略");const name=window.prompt("新策略名称");if(name===null)return;const version=Number($("version").value)||undefined;const copied=await api("/api/v1/strategies/"+encodeURIComponent(id)+"/copy",{method:"POST",body:JSON.stringify({name,version_number:version})});await loadStrategies(copied.id);$("saved").value=copied.id;await loadSelected(copied.version_number);$("message").textContent="已复制为新策略："+copied.name}catch(e){$("message").textContent=e.message}});
$("save").addEventListener("click",async()=>{const button=$("save");if(!editorReady){$("message").textContent="当前版本未完整载入，拒绝保存以避免覆盖规则";return}button.disabled=true;try{const rules=readRules(),name=$("name").value.trim(),note=$("note").value.trim();if(!name)throw new Error("策略名称不能为空");let saved;if($("saved").value){saved=await api("/api/v1/strategies/"+encodeURIComponent($("saved").value)+"/versions",{method:"POST",body:JSON.stringify({params:{rules},change_note:note||"规则更新"})})}else{saved=await api("/api/v1/strategies",{method:"POST",body:JSON.stringify({name,strategy_key:"rule_composer",params:{rules},change_note:note||"初始规则"})})}await loadStrategies(saved.id);$("saved").value=saved.id;await loadSelected(saved.version_number);$("message").textContent="策略版本已保存："+saved.id+" · v"+saved.version_number}catch(e){$("message").textContent=e.message}finally{button.disabled=false}});

$("runBacktest").addEventListener("click",async()=>{const button=$("runBacktest");button.disabled=true;$("backtestResult").hidden=true;try{const id=$("saved").value,version=Number($("version").value),start=$("backtestStart").value,end=$("backtestEnd").value;if(!editorReady||!id||!selectedSnapshot||!version)throw new Error("请先完整载入并选择一个不可变策略版本");if(!start||!end||start>end)throw new Error("请填写有效的回测开始日期和结束日期");const rules=selectedSnapshot.rules;if(!rules)throw new Error("所选策略版本缺少规则快照");let codes=rules.stock_pool.source==="explicit"?(rules.stock_pool.codes||[]):$("backtestCodes").value.split(",").map(x=>x.trim()).filter(Boolean);if(!Array.isArray(codes)||!codes.length||codes.length>100)throw new Error("回测股票代码必须为 1 至 100 个");const cash=Number($("backtestCash").value);if(!Number.isFinite(cash)||cash<=0)throw new Error("初始资金必须是正数");const response=await api("/api/v1/backtests/runs",{method:"POST",body:JSON.stringify({start_date:start,end_date:end,strategy_name:"rule_composer",strategy_params:selectedSnapshot,strategy_definition_id:id,strategy_version_number:version,codes,initial_cash:cash})});$("backtestResult").textContent=JSON.stringify(response,null,2);$("backtestResult").hidden=false;$("message").textContent="已按指定不可变策略版本提交并完成回测"}catch(error){$("message").textContent=error.message}finally{button.disabled=false}});
makeRow("entry",$("entryRows"));makeRow("exit",$("exitRows"));loadStrategies().catch(e=>$("message").textContent=e.message);
</script></body></html>"""


def build_router(user_dependency):
    router = APIRouter(dependencies=[Depends(user_dependency)])

    @router.get("/strategies/rule-builder", response_class=HTMLResponse)
    def strategy_rule_builder_page(user=Depends(user_dependency)):
        if not isinstance(user, dict) or not user.get("id"):
            raise HTTPException(status_code=401, detail="策略规则构建器需要登录账户")
        return HTMLResponse(_RULE_BUILDER_HTML)

    return router
