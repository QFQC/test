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
.flow-bars{display:grid;gap:10px;margin:14px 0}.flow-bar-row{display:grid;grid-template-columns:90px minmax(0,1fr) 110px;gap:10px;align-items:center;font-size:12px}.flow-track{height:14px;display:flex;background:#1a2638;border-radius:4px;overflow:hidden}.flow-buy{background:#d66b76}.flow-sell{background:#3eaa91}.flow-legend{display:flex;gap:14px;color:var(--muted);font-size:11px;margin:8px 0}.flow-legend span:before{content:"";display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:5px;background:#d66b76}.flow-legend span:last-child:before{background:#3eaa91}
table{width:100%;border-collapse:collapse;min-width:850px;font-size:12px}th{text-align:left;color:var(--muted);font-weight:500}
th,td{padding:11px 8px;border-bottom:1px solid #1c293b}td.num,th.num{text-align:right}
tbody tr{cursor:pointer}tbody tr:hover{background:#172438}
.tag{display:inline-block;padding:3px 7px;border-radius:5px;background:#1a2c40;color:#9fc8f4;font-size:10px}
.tag.warn{background:#302719;color:var(--amber)}.empty{padding:30px;text-align:center;color:var(--muted)}
.pager{display:flex;align-items:center;justify-content:flex-end;gap:10px;margin-top:12px;color:var(--muted);font-size:12px}
.dashboard-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 14px}
.dashboard-grid>.card{min-width:0}.dashboard-wide{grid-column:1/-1}
.section-head{display:flex;align-items:center;justify-content:space-between;gap:10px}
.dashboard-list{display:grid;gap:7px;margin-top:12px}.dashboard-row{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:7px 0;border-bottom:1px solid #1c293b;font-size:12px}
.dashboard-row:last-child{border-bottom:0}.dashboard-row strong{font-variant-numeric:tabular-nums}
.dashboard-stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-top:12px}
.dashboard-stat{padding:10px;background:#0c1522;border-radius:7px;min-width:0}.dashboard-stat b{display:block;font-size:18px;font-variant-numeric:tabular-nums}.dashboard-stat span{color:var(--muted);font-size:11px}
.dashboard-columns{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
.dashboard-columns h3{font-size:13px;color:var(--muted);font-weight:500}
@media(max-width:900px){.dashboard-grid{grid-template-columns:1fr}.dashboard-wide{grid-column:auto}.dashboard-columns{grid-template-columns:1fr}}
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
<div class="card"><div class="section-head"><strong>个人工作区布局</strong><span id="workspaceLayoutMessage" class="muted">正在加载本人布局…</span></div><div class="toolbar"><select id="workspaceLayoutSelect" class="field" aria-label="选择已保存布局"><option value="">默认布局</option></select><input id="workspaceLayoutName" class="field" maxlength="80" placeholder="布局名称"><button class="action" id="workspaceLayoutCreate" type="button">保存为新布局</button><button class="action" id="workspaceLayoutSave" type="button">更新所选布局</button><button class="action" id="workspaceLayoutLoad" type="button">恢复布局</button><button class="action" id="workspaceLayoutDefault" type="button">设为默认</button><button class="action" id="workspaceLayoutReset" type="button">重置工作区</button></div><div class="muted">保存当前页面、图表日期/周期/复权及指标开关、选股条件；布局仅属于当前账户。版本冲突时需重新加载后再保存。</div></div>
<div class="dashboard-grid" aria-label="市场与账户摘要">
 <section class="card"><div class="section-head"><strong>市场指数</strong><span id="dashIndexAsOf" class="muted">尚未加载</span></div><div id="dashIndices" class="dashboard-list"><div class="empty">正在读取真实指数行情…</div></div></section>
 <section class="card"><div class="section-head"><strong>市场广度</strong><span id="dashBreadthDate" class="muted">尚未加载</span></div><div id="dashBreadth" class="dashboard-stats"><div class="empty">正在读取市场广度…</div></div><div id="dashBreadthNote" class="muted"></div></section>
 <section class="card"><div class="section-head"><strong>行业热度</strong><select id="dashIndustrySort" class="field" aria-label="行业热度排序"><option value="average">平均涨跌幅</option><option value="advance">上涨比例</option><option value="members">成分股数量</option></select><span id="dashIndustryDate" class="muted">尚未加载</span></div><div id="dashIndustries" class="dashboard-list"><div class="empty">正在读取行业统计…</div></div><div id="dashIndustryNote" class="muted"></div></section>
 <section class="card"><div class="section-head"><strong>自选摘要</strong><select id="dashWatchlist" class="field" aria-label="选择自选列表"><option value="">加载自选列表…</option></select></div><div id="dashWatchlistSummary" class="dashboard-stats"><div class="empty">选择自选列表查看真实行情摘要。</div></div><div id="dashWatchlistItems" class="dashboard-list"></div></section>
 <section class="card dashboard-wide"><div class="section-head"><strong>任务与预警</strong><button class="action" id="dashRefresh" type="button">刷新摘要</button></div><div class="dashboard-columns"><div><h3>失败 / 运行任务 / 回测</h3><div id="dashTasks" class="dashboard-list"><div class="empty">正在读取持久化任务状态…</div></div></div><div><h3>模型训练</h3><div id="dashTrainingTasks" class="dashboard-list"><div class="empty">正在读取本人模型训练任务…</div></div></div><div><h3>我的预警</h3><div id="dashAlerts" class="dashboard-list"><div class="empty">正在读取本人预警事件…</div></div></div></div><div id="dashTaskScope" class="muted"></div></section>
</div>
<div class="card"><strong>全市场股票总览</strong><div class="toolbar">
<input id="q" class="field" placeholder="股票代码或简称"><select id="market" class="field"><option value="">全部市场</option><option value="sh">沪市</option><option value="sz">深市</option><option value="bj">北交所</option></select>
<input id="industry" class="field" placeholder="行业包含"><select id="tradingStatus" class="field"><option value="">全部交易状态</option><option value="trading">交易中</option><option value="suspended">停牌</option><option value="unknown">未知/缺失</option></select>
<select id="sort" class="field"><option value="code:asc">代码升序</option><option value="name:asc">名称升序</option><option value="price:desc">价格降序</option><option value="pct_chg:desc">涨跌幅降序</option><option value="amount:desc">成交额降序</option><option value="trade_date:desc">行情日期降序</option></select>
<button class="action" id="search">查询</button><button class="action" id="reset">清空</button></div>
<div class="muted" id="summary" aria-live="polite">正在加载股票范围…</div><div style="overflow:auto;margin-top:8px"><table><thead><tr><th>代码</th><th>股票简称</th><th>市场</th><th>行业</th><th class="num">最新价</th><th class="num">涨跌幅</th><th class="num">成交额</th><th>交易状态</th><th>行情日期 / 质量</th></tr></thead><tbody id="rows"></tbody></table></div>
<div class="pager"><span id="pageInfo">—</span><button class="action" id="prev">上一页</button><button class="action" id="next">下一页</button></div>
</div></section><section id="charts" hidden><div class="eyebrow">MARKET FLOW / 02</div><h1>专业图表</h1><p class="muted">K 线只展示明确通过质量审计的真实日线；复权口径可切换。均线由当前返回的真实收盘价计算，不构造缺失行情。资金流数据单独标注供应商与统计口径。</p><div class="card"><h2>日线 K 线与技术均线</h2><div class="toolbar"><input id="chartCode" class="field" placeholder="股票代码，例如 sh600000"><input id="chartStart" class="field" type="date"><input id="chartEnd" class="field" type="date"><select id="chartPeriod" class="field"><option value="daily">日线</option><option value="weekly">周线</option><option value="monthly">月线</option></select><select id="chartAdjust" class="field"><option value="qfq">前复权</option><option value="hfq">后复权</option><option value="none">不复权</option></select><button class="action" id="chartLoad">加载 K 线</button><button class="action" id="chartResetView" type="button">重置视图</button></div><div class="toolbar"><label><input id="chartShowMA" type="checkbox" checked> MA5/10/20</label><label><input id="chartShowEMA" type="checkbox" checked> EMA12/26</label><label><input id="chartShowMACD" type="checkbox" checked> MACD</label><label><input id="chartShowRSI" type="checkbox" checked> RSI14</label></div><div class="toolbar"><label>绘图工具 <select id="chartDrawingTool" class="field"><option value="none">浏览/平移</option><option value="line">趋势线</option><option value="horizontal">水平线</option><option value="rectangle">矩形区间</option><option value="fibonacci">斐波那契回撤</option></select></label><button class="action" id="chartDrawingUndo" type="button">撤销绘图</button><button class="action" id="chartDrawingClear" type="button">清空绘图</button><span id="chartDrawingStatus" class="muted">绘图需先加载有效 K 线；保存布局可跨会话恢复。</span></div><div class="toolbar"><label>图表价格预警 <select id="chartAlertDirection" class="field"><option value="above">收盘价达到或高于</option><option value="below">收盘价达到或低于</option></select></label><input id="chartAlertTarget" class="field" type="number" min="0.0001" step="0.0001" placeholder="目标价" aria-label="图表预警目标价格"><button class="action" id="chartAlertCreate" type="button" disabled>创建图表价格预警</button><span id="chartAlertMessage" class="muted">请先加载不复权 K 线并悬停一根 K 线获取收盘价。</span></div><div id="chartSummary" class="muted">请输入股票代码和日期范围。</div><div id="candlestickChart" role="img" aria-label="真实日线 K 线图与成交量图" style="width:100%;min-height:300px;overflow:auto">暂无 K 线数据</div><div class="muted">周期：日线。MA5/MA10/MA20 为图表展示辅助指标；无有效行情的日期不补值。当前页面尚未提供分钟级数据。</div></div><div class="card" id="multiChartWorkspace"><div class="section-head"><h2>多图工作区</h2><span id="multiChartStatus" class="muted">最多 4 个独立标的图表</span></div><div class="toolbar"><label>布局 <select id="multiChartCount" class="field"><option value="2">双图</option><option value="4">四图</option></select></label><button class="action" id="multiChartSync" type="button">同步主图日期 / 周期 / 复权</button><span class="muted">各面板可单独选择周期与复权；日期范围使用主图设置</span><button class="action" id="multiChartLoad" type="button">刷新全部图表</button><button class="action" id="multiChartResetZoom" type="button">重置联动缩放</button></div><div class="muted">每个面板独立读取真实日线并执行质量门禁；同步按钮将上方主图的日期范围、周期和复权口径应用到全部面板。跨图十字光标按交易日期联动，滚轮缩放同步应用于全部面板。</div><div id="multiChartGrid" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,520px),1fr));gap:12px"></div></div><div class="card"><h2>资金流分析</h2><p class="muted">数据源：Tushare Pro moneyflow。买卖分档及金额单位遵循供应商定义，不将成交量或成交额推算为资金流。未采集时如实显示空状态。</p><div class="card"><div class="toolbar"><input id="flowCode" class="field" placeholder="股票代码，例如 sh600000"><input id="flowStart" class="field" type="date"><input id="flowEnd" class="field" type="date"><select id="flowPeriod" class="field" aria-label="资金流交易日范围"><option value="5">近 5 个交易日</option><option value="20" selected>近 20 个交易日</option><option value="60">近 60 个交易日</option></select><button class="action" id="flowSearch">查询资金流</button><button class="action" id="flowSyncChart" type="button" disabled>同步到 K 线</button></div><div id="flowSummary" class="muted">请输入股票代码和日期范围查询已采集数据。</div><div class="flow-legend"><span>主动买入金额</span><span>主动卖出金额</span></div><div id="flowBars" class="flow-bars"></div><div style="overflow:auto"><table><thead><tr><th>交易日</th><th class="num">超大单净额</th><th class="num">大单净额</th><th class="num">中单净额</th><th class="num">小单净额</th><th class="num">总净额</th><th class="num">净额/分档总额</th></tr></thead><tbody id="flowRows"><tr><td colspan="7" class="empty">尚未查询</td></tr></tbody></table></div></div></section><section id="screener" hidden><div class="eyebrow">QUANT FILTER / 03</div><h1>智能选股</h1><p class="muted">筛选仅使用明确通过质量审计的最新行情；财务指标严格要求公告日期早于该股票行情日期，避免同日披露时点不明造成前视偏差。</p><div class="card"><div class="toolbar"><select id="screenLogic" class="field"><option value="and">所有条件同时满足（AND）</option><option value="or">满足任一条件（OR）</option></select><button class="action" id="screenAddCondition">添加条件</button><button class="action" id="screenAddGroup">添加嵌套分组</button><button class="action" id="screenClearVisual">清空条件树</button><button class="action" id="screenVisualApply">应用可视化条件</button></div><div id="screenVisualBuilder" class="card" aria-label="可视化选股条件编辑器"><p class="muted">通过字段、操作符、数值和 AND/OR 分组构建条件树；条件树受服务端字段白名单、深度和数量限制。</p></div><details><summary>高级 JSON 条件（可选）</summary><textarea id="screenConditionGroups" class="field" rows="5" style="width:100%;font-family:monospace" spellcheck="false" placeholder="高级用户可直接编辑嵌套条件 JSON"></textarea></details><input id="screenSavedName" class="field" maxlength="100" placeholder="保存方案名称"><button class="action" id="screenSave">保存当前条件</button><select id="screenSavedList" class="field"><option value="">加载已保存方案</option></select><button class="action" id="screenSavedLoad">加载</button><button class="action" id="screenSavedRename">重命名</button><button class="action" id="screenSavedCopy">复制方案</button><button class="action" id="screenSavedDelete">删除方案</button><select id="screenMarket" class="field"><option value="">全部市场</option><option value="sh">沪市</option><option value="sz">深市</option><option value="bj">北交所</option></select><input id="screenIndustry" class="field" placeholder="行业包含"><input id="screenMinPrice" class="field" type="number" min="0" step="0.01" placeholder="最低价格"><input id="screenMaxPrice" class="field" type="number" min="0" step="0.01" placeholder="最高价格"><input id="screenMinPct" class="field" type="number" step="0.1" placeholder="最低涨跌幅%"><input id="screenMaxPct" class="field" type="number" step="0.1" placeholder="最高涨跌幅%"><input id="screenMinRoe" class="field" type="number" step="0.1" placeholder="最低 ROE%"><input id="screenMinRevenue" class="field" type="number" step="1" placeholder="最低营收同比%"><input id="screenMinProfit" class="field" type="number" step="1" placeholder="最低净利润同比%"><input id="screenMaxDebt" class="field" type="number" min="0" step="1" placeholder="最高负债率%"><button class="action" id="screenRun">执行筛选</button></div><div id="screenSummary" class="muted">调整条件后执行筛选。</div><div class="toolbar"><button class="action" id="screenHistoryLoad">查看扫描历史</button><span class="muted">仅保存本次扫描条件、时间、命中数和代码快照，不代替重新执行实时筛选。</span></div><div id="screenHistory" class="muted">暂无扫描历史</div><div id="screenHistoryDetail" class="card" hidden></div><div style="overflow:auto"><table><thead><tr><th>代码</th><th>简称</th><th>市场/行业</th><th>行情日期</th><th class="num">收盘价</th><th class="num">涨跌幅</th><th class="num">PE / PB</th><th class="num">ROE</th><th class="num">营收/利润增长</th><th class="num">负债率</th><th>质量</th></tr></thead><tbody id="screenRows"><tr><td colspan="11" class="empty">尚未执行筛选</td></tr></tbody></table></div></div></section><section id="watchlist" hidden><div class="eyebrow">PERSONAL RESEARCH / 04</div><h1>自选股</h1><p class="muted">自选列表按当前登录用户隔离。添加证券必须存在于系统股票主数据中。</p><div class="card"><div class="toolbar"><select id="watchlistSelect" class="field"></select><input id="watchlistName" class="field" placeholder="新自选列表名称"><button class="action" id="watchlistCreate">创建列表</button><button class="action" id="watchlistRename">重命名列表</button><button class="action" id="watchlistDelete">删除列表</button><button class="action" id="watchlistRefresh">刷新</button><select id="watchlistSort" class="field" aria-label="自选股排序"><option value="code-asc">代码升序</option><option value="code-desc">代码降序</option><option value="name-asc">名称升序</option><option value="added-desc">添加时间倒序</option></select><label><input id="watchlistShowName" type="checkbox" checked>显示简称</label><label><input id="watchlistShowAdded" type="checkbox" checked>显示添加时间</label></div><div class="toolbar"><input id="watchlistCode" class="field" placeholder="股票代码，例如 sh600000"><button class="action" id="watchlistAdd">添加股票</button></div><div class="toolbar"><textarea id="watchlistBulkCodes" class="field" rows="2" style="min-width:100%" placeholder="批量添加股票代码，逗号、空格或换行分隔，最多 100 只"></textarea><button class="action" id="watchlistBulkAdd">批量添加</button><button class="action" id="watchlistBulkRemove">批量移除所选</button></div><div id="watchlistMessage" class="muted" aria-live="polite"></div><div style="overflow:auto"><table><thead><tr><th><input id="watchlistSelectAll" type="checkbox" aria-label="全选当前自选列表"></th><th>股票代码</th><th class="watchlist-name-col">股票简称</th><th class="watchlist-added-col">添加时间</th><th>操作</th></tr></thead><tbody id="watchlistRows"><tr><td colspan="5" class="empty">正在加载自选列表…</td></tr></tbody></table></div></div></section><section id="trading" hidden><div class="eyebrow">PAPER PORTFOLIO / 09</div><h1>模拟交易</h1><p class="muted">仅模拟交易，不连接券商、不发送真实委托。资产估值依赖明确质量通过的真实行情；缺价时显示估值不完整。</p><div class="card"><div class="toolbar"><select id="paperAccount" class="field"></select><button class="action" id="paperRefresh">刷新账户</button><input id="paperName" class="field" placeholder="新模拟账户名称"><input id="paperCash" class="field" type="number" min="1" step="0.01" value="1000000" placeholder="初始资金"><button class="action" id="paperCreate">创建模拟账户</button></div><div id="paperSummary" class="muted">正在加载本人模拟账户…</div><div class="toolbar"><button class="action" id="paperValuation">刷新资产估值</button><input id="paperMovementAmount" class="field" type="number" min="0.01" step="0.01" placeholder="资金变动金额"><button class="action" id="paperDeposit">模拟入金</button><button class="action" id="paperWithdraw">模拟出金</button><button class="action" id="paperReconcile">账本对账</button><button class="action" id="paperLedger">查看资金流水</button></div><div id="paperResult" class="notice">请选择账户查看资产与持仓。</div><h2>历史净值曲线</h2><p class="muted">按交易日从模拟账本、成交和质量通过的真实行情重建；任一日期无法完整重建时，接口拒绝返回部分曲线。</p><div class="toolbar"><input id="paperNavStart" class="field" type="date"><input id="paperNavEnd" class="field" type="date"><button class="action" id="paperNavLoad">重建净值曲线</button></div><div id="paperNavStatus" class="muted">选择日期范围后重建历史净值。</div><div id="paperNavChart" class="card" aria-live="polite">暂无净值数据</div><div style="overflow:auto"><table><thead><tr><th>交易日</th><th class="num">现金</th><th class="num">持仓市值</th><th class="num">净值</th></tr></thead><tbody id="paperNavRows"><tr><td colspan="4" class="empty">尚未查询</td></tr></tbody></table></div><h2>提交模拟限价单</h2><div class="toolbar"><input id="paperOrderCode" class="field" placeholder="股票代码"><select id="paperOrderSide" class="field"><option value="buy">买入</option><option value="sell">卖出</option></select><input id="paperOrderQty" class="field" type="number" min="1" step="1" placeholder="数量（股）"><input id="paperOrderPrice" class="field" type="number" min="0.01" step="0.01" placeholder="限价"><input id="paperOrderExpiry" class="field" type="date"><button class="action" id="paperOrderSubmit">提交模拟委托</button></div><div id="paperOrderMessage" class="muted">模拟限价委托仅在模拟账户内生效；撮合由服务端依据合格行情和交易规则执行。</div><h2>委托记录</h2><div style="overflow:auto"><table><thead><tr><th>委托 ID</th><th>证券</th><th>方向</th><th class="num">数量</th><th class="num">成交</th><th class="num">限价</th><th>状态</th><th>操作</th></tr></thead><tbody id="paperOrderRows"><tr><td colspan="8" class="empty">尚未查询</td></tr></tbody></table></div><h2>成交记录</h2><div style="overflow:auto"><table><thead><tr><th>成交日期</th><th>证券</th><th>方向</th><th class="num">数量</th><th class="num">价格</th><th class="num">费用</th><th>订单 ID</th></tr></thead><tbody id="paperFillRows"><tr><td colspan="7" class="empty">尚未查询</td></tr></tbody></table></div><h2>持仓</h2><div style="overflow:auto"><table><thead><tr><th>证券代码</th><th class="num">持仓数量</th><th class="num">可卖数量</th><th class="num">平均成本</th><th class="num">市值</th><th>行情日期</th><th>估值状态</th></tr></thead><tbody id="paperPositions"><tr><td colspan="7" class="empty">尚未加载</td></tr></tbody></table></div><pre id="paperLedgerRows" class="muted" style="white-space:pre-wrap"></pre></div></section><section id="strategies" hidden><div class="eyebrow">STRATEGY RESEARCH / 06</div><h1>策略实验室</h1><p class="muted">复用现有经过服务端鉴权的研究工作台，提供历史模型训练、股票池训练与推荐、Walk-forward 参数优化、候选灰度绑定和生命周期查询。这里不另造一套不一致的策略逻辑。</p><div class="card"><div class="toolbar"><button class="action" id="openStrategyWorkbench">打开完整策略研究工作台</button><span class="muted">工作台包含个人股票池、训练/验证/测试区间、预测周期、推荐、样本外优化和候选灰度操作。</span></div><iframe id="strategyWorkbench" title="策略研究与模型训练工作台" src="/research" loading="lazy" style="width:100%;height:1500px;border:1px solid var(--line);border-radius:8px;background:#fff"></iframe></div><div class="card"><h2>个人策略编辑与版本管理</h2><p class="muted">策略参数由服务端注册策略校验；每次保存产生不可变版本快照和 SHA-256 指纹。历史版本可读取、复制，策略数据按登录账户隔离。</p><div class="toolbar"><select id="strategyTemplate" class="field"><option value="">加载策略模板中…</option></select><input id="strategyName" class="field" maxlength="100" placeholder="策略名称"><button class="action" id="strategyCreate">创建策略</button><button class="action" id="strategyRefresh">刷新列表</button></div><div class="toolbar"><textarea id="strategyParams" class="field" rows="6" style="min-width:100%;font-family:monospace" spellcheck="false">{}</textarea></div><div class="toolbar"><input id="strategyChangeNote" class="field" maxlength="500" placeholder="版本说明（保存新版本时必填）"><button class="action" id="strategySaveVersion" disabled>保存新版本</button><span id="strategyEditorMessage" class="muted" aria-live="polite">请选择模板或已有策略。</span></div><div style="overflow:auto"><table><thead><tr><th>策略名称</th><th>策略类型</th><th>当前版本</th><th>配置指纹</th><th>状态</th><th>操作</th></tr></thead><tbody id="strategyRows"><tr><td colspan="6" class="empty">尚未加载</td></tr></tbody></table></div><h3>版本历史</h3><div id="strategyVersionSummary" class="muted">选择策略后查看版本。</div><div style="overflow:auto"><table><thead><tr><th>版本</th><th>变更说明</th><th>配置指纹</th><th>创建时间</th><th>操作</th></tr></thead><tbody id="strategyVersionRows"><tr><td colspan="5" class="empty">尚未选择策略</td></tr></tbody></table></div></div></section><section id="alerts" hidden><div class="eyebrow">DATA & MODEL ALERTS / 11</div><h1>智能预警</h1><p class="muted">当前版本先接入可验证的数据质量与采集失败告警。仅根据数据库中的真实审计状态生成，不模拟价格触发、推送送达或模型异常。</p><div class="card"><div class="toolbar"><button class="action" id="alertsRefresh">刷新预警</button><span id="alertsSummary" class="muted">尚未查询</span></div><h2>数据质量异常</h2><div style="overflow:auto"><table><thead><tr><th>来源</th><th>复权类型</th><th>质量状态</th><th class="num">记录数</th><th class="num">涉及股票数</th><th>最新交易日</th></tr></thead><tbody id="alertQualityRows"><tr><td colspan="6" class="empty">尚未查询</td></tr></tbody></table></div><h2>采集任务失败</h2><div style="overflow:auto"><table><thead><tr><th>任务 ID</th><th>任务类型</th><th>来源</th><th>失败数</th><th>最后股票</th><th>结束时间</th><th>错误详情</th></tr></thead><tbody id="alertTaskRows"><tr><td colspan="7" class="empty">尚未查询</td></tr></tbody></table></div><h2>个人价格阈值规则</h2><p class="muted">规则按登录账户隔离；触发判断只使用明确通过质量审计的真实日线收盘价。同一规则同一交易日最多记录一次。</p><div class="toolbar"><input id="priceAlertCode" class="field" placeholder="股票代码，如 sh600000"><select id="priceAlertDirection" class="field"><option value="above">收盘价高于/等于目标</option><option value="below">收盘价低于/等于目标</option></select><input id="priceAlertTarget" class="field" type="number" min="0.0001" step="0.0001" placeholder="目标价格"><input id="priceAlertSource" class="field" value="baostock" placeholder="行情来源"><button class="action" id="priceAlertCreate">创建规则</button><button class="action" id="priceAlertEvaluate">检查价格触发</button><button class="action" id="priceAlertRefresh">刷新规则与记录</button></div><div id="priceAlertMessage" class="muted" aria-live="polite">规则尚未加载</div><div style="overflow:auto"><table><thead><tr><th>规则 ID</th><th>证券</th><th>方向</th><th class="num">目标价格</th><th>来源</th><th>状态</th><th>操作</th></tr></thead><tbody id="priceAlertRules"><tr><td colspan="7" class="empty">尚未查询</td></tr></tbody></table></div><h2>站内预警通知 <span id="priceAlertUnread" class="tag">未读 0</span></h2><div class="toolbar"><button class="action" id="priceAlertReadAll">全部标记已读</button></div><div style="overflow:auto"><table><thead><tr><th>交易日</th><th>证券</th><th>方向</th><th class="num">触发价</th><th class="num">目标价</th><th>规则 ID</th><th>状态</th><th>操作</th></tr></thead><tbody id="priceAlertEvents"><tr><td colspan="8" class="empty">尚未查询</td></tr></tbody></table></div><div class="notice">站内通知支持未读/已读与账户隔离；自动评估由调度器执行。邮件、短信等外部渠道及其投递回执仍未接入。</div></div></section><section id="settings" hidden><div class="eyebrow">ACCOUNT & ACCESS / 13</div><h1>系统设置</h1><p class="muted">账户身份与密码管理。用户角色、资源归属和服务端权限检查仍由后端强制执行。</p><div class="card"><h2>当前账户</h2><div id="settingsAccount" class="muted">正在读取账户信息…</div><button class="action" id="settingsRefresh">刷新账户信息</button></div><div class="card"><h2>修改登录密码</h2><div class="toolbar"><input id="settingsCurrentPassword" class="field" type="password" autocomplete="current-password" placeholder="当前密码"><input id="settingsNewPassword" class="field" type="password" minlength="10" autocomplete="new-password" placeholder="新密码（至少 10 位）"><button class="action" id="settingsChangePassword">修改密码</button></div><div id="settingsPasswordMessage" class="muted" aria-live="polite">修改成功后，其他登录会话将失效。</div></div><div class="card"><h2>权限管理</h2><p class="muted">管理员用户管理入口由服务端管理员角色保护；普通用户访问将被拒绝。</p><a href="/admin/users" target="_blank" rel="noopener" style="color:var(--cyan)">打开用户与权限管理（管理员）</a></div></section><section id="data" hidden><div class="eyebrow">DATA OPERATIONS / 12</div><h1>数据中心</h1><p class="muted">查看数据源健康状态、采集任务和质量审计汇总。此页面仅提供只读监控，不会自动触发采集或修改数据。</p><div class="card"><div class="toolbar"><button class="action" id="dataCenterRefresh">刷新数据中心</button><span id="dataCenterSummary" class="muted">尚未查询</span></div><h2>行情覆盖（交易所日历口径）</h2><div id="dataCoverageSummary" class="notice">尚未查询覆盖率</div><div style="overflow:auto"><table><thead><tr><th>交易日</th><th class="num">应有股票数</th><th class="num">有行情</th><th class="num">质量通过</th><th class="num">缺失</th><th class="num">行情覆盖率</th><th class="num">可研究覆盖率</th></tr></thead><tbody id="dataCoverageRows"><tr><td colspan="7" class="empty">尚未查询</td></tr></tbody></table></div><h2>数据源</h2><div style="overflow:auto"><table><thead><tr><th>来源</th><th>供应商</th><th>启用</th><th>状态</th><th>最近成功</th><th>冷却截止</th><th>更新</th></tr></thead><tbody id="dataSourceRows"><tr><td colspan="7" class="empty">尚未查询</td></tr></tbody></table></div><h2>数据质量</h2><p class="muted">质量状态按已保存的逐记录审计结果分组；passed 仅表示该记录通过现有规则，不代表数据源覆盖完整。数据源状态反映当前 Provider 运行状态，最近成功时间缺失时不推断为健康。</p><div style="overflow:auto"><table><thead><tr><th>来源</th><th>复权类型</th><th>质量状态</th><th class="num">记录数</th><th class="num">股票数</th><th>最新交易日</th></tr></thead><tbody id="dataQualityRows"><tr><td colspan="6" class="empty">尚未查询</td></tr></tbody></table></div><h2>采集任务</h2><p class="muted">状态与研究工作台任务摘要来自同一持久化采集任务记录；全局采集任务和日志仅管理员可见。仅管理员可对 BaoStock 日线中断/失败/部分失败任务显式发起恢复。</p><div style="overflow:auto"><table><thead><tr><th>任务 ID</th><th>任务类型</th><th>来源</th><th>状态</th><th class="num">总数</th><th class="num">成功</th><th class="num">失败</th><th>最后股票</th><th>开始/结束</th><th>详情</th></tr></thead><tbody id="dataTaskRows"><tr><td colspan="10" class="empty">尚未查询</td></tr></tbody></table></div><h3>采集任务详情</h3><pre id="dataTaskDetail" class="notice" style="white-space:pre-wrap;overflow-wrap:anywhere">选择任务后查看只读进度与日志；敏感错误详情由服务端脱敏。</pre><button id="dataTaskResume" class="action" type="button" hidden>恢复此任务</button></div></section><section id="backtests" hidden><div class="eyebrow">BACKTEST LAB / 07</div><h1>策略回测</h1><p class="muted">展示当前登录用户可访问的回测运行、实验和参数优化批次。任务存储未配置时明确显示，不构造模拟绩效。</p><div class="card"><h2>新建历史回测</h2><p class="muted">使用现有服务端回测引擎执行；仅接受真实历史行情及其质量门禁，不会生成演示绩效。</p><div class="toolbar"><input id="backtestStartDate" class="field" type="date" aria-label="开始日期"><input id="backtestEndDate" class="field" type="date" aria-label="结束日期"><select id="backtestSavedStrategy" class="field"><option value="">手动参数（未绑定保存版本）</option></select><select id="backtestStrategy" class="field"><option value="short_momentum_breakout">短线动量突破</option><option value="short_ma_alignment">均线多头排列</option><option value="short_volume_price">量价共振</option><option value="short_trend_pullback">趋势回踩</option><option value="mid_multi_factor">中线多因子</option><option value="mid_fundamental_trend">基本面趋势</option><option value="mid_valuation_quality">估值质量</option></select><input id="backtestCodes" class="field" placeholder="股票代码，逗号分隔（最多100只）" aria-label="股票代码"><input id="backtestInitialCash" class="field" type="number" min="1" step="10000" value="1000000" aria-label="初始资金"><input id="backtestBenchmark" class="field" placeholder="基准代码（可选，如 sh000300）"><select id="backtestSignalAdjust" class="field"><option value="qfq">信号前复权</option><option value="hfq">信号后复权</option><option value="none">信号不复权</option></select><select id="backtestExecutionAdjust" class="field"><option value="none">成交不复权</option><option value="qfq">成交前复权</option><option value="hfq">成交后复权</option></select><input id="backtestCommissionRate" class="field" type="number" min="0" max="0.1" step="0.0001" value="0.0003" aria-label="佣金费率"><input id="backtestMinCommission" class="field" type="number" min="0" value="5" aria-label="最低佣金"><input id="backtestStampDuty" class="field" type="number" min="0" max="0.1" step="0.0001" value="0.0005" aria-label="印花税率"><input id="backtestSlippage" class="field" type="number" min="0" max="0.1" step="0.0001" value="0.001" aria-label="滑点率"><input id="backtestParams" class="field" placeholder="策略参数 JSON，可留空" aria-label="策略参数 JSON"><button class="action" id="backtestExecute">执行历史回测</button></div><div id="backtestCreateMessage" class="notice">请选择历史日期范围和股票池。回测执行可能耗时；服务端会进行行情、数据质量和策略参数校验。</div></div><div class="card"><div class="toolbar"><select id="backtestStatus" class="field"><option value="">全部状态</option><option value="completed">已完成</option><option value="running">运行中</option><option value="failed">失败</option></select><button class="action" id="backtestRefresh">刷新回测记录</button></div><div id="backtestSummary" class="muted">尚未查询</div><h2>回测运行</h2><div style="overflow:auto"><table><thead><tr><th>运行 ID</th><th>策略</th><th>状态</th><th class="num">总收益</th><th class="num">最大回撤</th><th class="num">Sharpe</th><th class="num">交易笔数</th><th>创建时间</th></tr></thead><tbody id="backtestRows"><tr><td colspan="8" class="empty">尚未查询</td></tr></tbody></table></div><pre id="backtestDetail" class="notice">点击回测运行查看详细配置、绩效指标、错误状态和可用报告。</pre><div class="toolbar"><button class="action" id="backtestReplayExport" type="button" disabled>导出所选回测复现包</button><input id="backtestReplayFile" class="field" type="file" accept=".zip,application/zip" aria-label="选择回测复现 ZIP 包"><button class="action" id="backtestReplayImport" type="button">导入并重新执行</button></div><div id="backtestReplayMessage" class="notice" aria-live="polite">选择本人已完成的回测以导出复现包；导入会在当前环境重新执行真实回测，并返回证据及指标对比。</div><h2>实验记录</h2><div style="overflow:auto"><table><thead><tr><th>实验 ID</th><th>描述</th><th class="num">可访问回测数</th><th>更新时间</th></tr></thead><tbody id="backtestExperiments"><tr><td colspan="4" class="empty">尚未查询</td></tr></tbody></table></div><h2>优化批次</h2><div style="overflow:auto"><table><thead><tr><th>批次 ID</th><th>方法</th><th>登记状态</th><th>创建时间</th></tr></thead><tbody id="backtestBatches"><tr><td colspan="4" class="empty">尚未查询</td></tr></tbody></table></div></div></section><section id="assistant" hidden><div class="eyebrow">RESEARCH COPILOT / 08</div><h1>AI 研究助手</h1><p class="muted">生成式 AI 仅根据你提交的证据生成研究草稿；证据未由本页独立核验，事实/计算必须引用输入证据。无服务配置时明确不可用。</p><div class="card"><div class="toolbar"><button class="action" id="aiProviderCheck">检查 AI 服务配置</button><span class="muted" id="aiProviderStatus" aria-live="polite">尚未检查</span></div><div class="grid" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px"><label>股票代码<input id="aiResearchCode" class="field" placeholder="例如 sh600000"></label><label>研究任务<select id="aiResearchTask" class="field"><option value="stock_summary">个股摘要</option><option value="financial_interpretation">财务解读</option><option value="announcement_summary">公告摘要</option><option value="strategy_ideas">策略思路</option><option value="risk_checklist">风险清单</option></select></label></div><label>研究问题<textarea id="aiResearchQuestion" class="field" rows="3" style="width:100%" placeholder="描述需要分析的问题，以及不希望模型推断的事项"></textarea></label><div class="toolbar"><button class="action" id="aiResearchContextLoad">自动加载系统证据</button><span class="muted">仅加载质量通过行情与 PIT 财务；公告缺少可信持久化来源时会明确提示。</span></div><label>证据 JSON（每项需含 ref_id、label、source、observed_at、content）</label><textarea id="aiResearchEvidence" class="field" rows="8" style="width:100%" placeholder='[{"ref_id":"your-source-id","label":"证据名称","source":"数据来源","observed_at":"可用时间/观察时间","content":"已核验的原始证据内容"}]'></textarea><div class="toolbar"><button class="action" id="aiResearchGenerate">生成研究草稿</button><button class="action" id="aiResearchSave" disabled>保存为研究笔记</button></div><div class="notice" id="aiResearchMessage" aria-live="polite">请先检查服务状态并提交真实、可追溯的证据。不要粘贴密钥或敏感信息。</div><pre id="aiResearchResult" class="card" style="white-space:pre-wrap;overflow-wrap:anywhere">尚无研究草稿</pre></div><div class="card"><h2>其他研究证据入口</h2><div class="toolbar"><button class="action" data-jump="research">个股技术与财务研究</button><button class="action" data-jump="screener">PIT 智能选股</button><button class="action" data-jump="charts">资金流分析</button><button class="action" data-jump="backtests">回测证据</button><button class="action" data-jump="models">模型生命周期</button></div></div></section><section id="models" hidden><div class="eyebrow">MODEL OPERATIONS / 10</div><h1>模型管理中心</h1><p class="muted">读取现有股票池模型生命周期 API，展示冠军、候选、灰度账户、版本状态及审计事件。状态由服务端返回，不在前端推断晋级。</p><div class="card"><div class="toolbar"><input id="modelPoolId" class="field" maxlength="16" placeholder="股票池模型 ID"><select id="modelHorizon" class="field"><option value="1">1 日</option><option value="3">3 日</option><option value="5" selected>5 日</option><option value="10">10 日</option><option value="20">20 日</option></select><button class="action" id="modelLifecycleRefresh">查询生命周期</button></div><div id="modelLifecycleSummary" class="muted">输入本人股票池模型 ID 查询。</div><h2>候选与冠军同期对照归因</h2><div class="toolbar"><select id="modelComparisonRunId" class="field"><option value="">请先查询模型生命周期</option></select><input id="modelComparisonThroughDate" class="field" type="date"><button class="action" id="modelComparisonLoad">读取同期对照指标</button></div><pre id="modelComparisonResult" class="notice" aria-live="polite">输入本人 paired comparison run ID 和统计截止交易日。结果只读取共同交易日、双账户 NAV 和共享行情指纹均完整的同期对照证据。</pre><div class="grid" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px"><div class="card"><strong>当前冠军</strong><div id="modelChampion">—</div></div><div class="card"><strong>候选版本</strong><div id="modelCandidate">—</div></div><div class="card"><strong>生命周期状态</strong><div id="modelState">—</div></div><div class="card"><strong>灰度账户</strong><div id="modelRolloutAccounts">—</div></div></div><h2>模型版本</h2><div style="overflow:auto"><table><thead><tr><th>版本 ID</th><th>模型版本</th><th>状态</th><th class="num">已平仓交易</th></tr></thead><tbody id="modelVersions"><tr><td colspan="4" class="empty">尚未查询</td></tr></tbody></table></div><h2>晋级/回滚审计</h2><div style="overflow:auto"><table><thead><tr><th>时间</th><th>操作</th><th>原版本</th><th>目标版本</th><th>原因</th></tr></thead><tbody id="modelAudit"><tr><td colspan="5" class="empty">尚未查询</td></tr></tbody></table></div><h2>本人训练任务与特征缺失率</h2><div class="toolbar"><button class="action" id="modelTrainingTasksRefresh" type="button">刷新训练任务</button><span class="muted">只读取当前账户的持久化训练记录；运行中任务的心跳过期仅标记为 stale，不在此处自动恢复。</span></div><div id="modelTrainingTasksSummary" class="muted">尚未读取本人训练任务。</div><div style="overflow:auto"><table><thead><tr><th>任务</th><th>状态 / 完整性</th><th>股票池</th><th>训练区间</th><th>样本 / 心跳</th><th>操作</th><th>日志</th></tr></thead><tbody id="modelTrainingTasks"><tr><td colspan="7" class="empty">尚未查询</td></tr></tbody></table></div><div class="card"><div class="section-head"><strong>训练数据特征缺失率</strong><span id="modelFeatureDataset" class="muted">选择成功训练任务后读取</span></div><div id="modelFeatureSummary" class="muted">缺失率来自该训练任务保存的数据集观测；未观测的目录字段不显示虚构比例。</div><div style="overflow:auto"><table><thead><tr><th>特征</th><th>来源</th><th>PIT 可用性</th><th>必选</th><th>缺失处理</th><th class="num">缺失率</th></tr></thead><tbody id="modelFeatureRows"><tr><td colspan="6" class="empty">请选择一个成功任务查看特征观测。</td></tr></tbody></table></div></div><div class="card"><div class="section-head"><strong>真实推理监控记录</strong><button class="action" id="modelMonitoringRefresh" type="button">刷新监控</button></div><div id="modelMonitoringSummary" class="muted">输入上方股票池 ID 和预测周期后读取真实推理记录；无请求时不生成虚构监控样本。</div><div style="overflow:auto"><table><thead><tr><th>时间</th><th>模型</th><th>状态</th><th>缺失率</th><th>输入偏移</th><th>预测均值</th><th>预测变化</th></tr></thead><tbody id="modelMonitoringRows"><tr><td colspan="7" class="empty">尚未读取</td></tr></tbody></table></div></div><div class="notice">本页面仅展示生命周期状态和审计记录。候选晋级、冠军替换及回滚必须由服务端完整门禁执行，不提供绕过门禁的手动强制按钮。</div></div></section><section id="research" hidden><div class="eyebrow">SECURITY RESEARCH / 05</div><h1>个股研究</h1><p class="muted">技术指标和财务数据均来自已有研究 API；财务信息按公告日期匹配。没有已采集数据时如实显示缺失。</p><div class="card"><div class="toolbar"><input id="researchCode" class="field" placeholder="股票代码，例如 sh600000"><select id="researchAdjustType" class="field" aria-label="研究价格复权口径"><option value="qfq" selected>前复权</option><option value="hfq">后复权</option><option value="none">不复权</option></select><select id="researchIndicatorLimit" class="field" aria-label="技术指标历史样本"><option value="120">近 120 条</option><option value="250" selected>近 250 条</option><option value="500">近 500 条</option><option value="1000">近 1000 条</option></select><button class="action" id="researchLoadAll" type="button">加载全部研究信息</button><button class="action" id="researchIndicators">分析技术指标</button><button class="action" id="researchFundamentals">查询财务基本面</button><button class="action" id="researchOpenChart" type="button">在专业图表中打开</button></div><div id="researchMessage" class="muted" aria-live="polite">输入股票代码后查询。</div><div class="card"><h2>公告与公司行为（R-004）</h2><p class="muted">仅展示已持久化且可追溯的来源记录。按公告发布时间和实际可用时间执行 PIT 过滤；当前来源覆盖尚未获得独立证明，记录为空不代表没有公告。</p><div class="toolbar"><select id="researchEventType" class="field" aria-label="公告事件类型"><option value="">全部事件类型</option><option value="announcement">公司公告</option><option value="dividend">现金分红</option><option value="bonus_issue">送股/转增</option><option value="rights_issue">配股</option><option value="split">拆股</option><option value="consolidation">并股</option><option value="suspension">停牌</option><option value="resumption">复牌</option><option value="delisting">退市</option><option value="regulatory">监管事项</option><option value="risk_notice">风险提示</option><option value="other">其他</option></select><select id="researchEventQuality" class="field" aria-label="记录质量状态"><option value="">全部质量状态</option><option value="unverified">未核验</option><option value="passed">质量通过</option><option value="failed">质量失败</option></select><input id="researchEventAsOf" class="field" type="datetime-local" aria-label="信息截止时间（上海本地时间）"><select id="researchEventLimit" class="field" aria-label="返回条数"><option value="20">最近 20 条</option><option value="50" selected>最近 50 条</option><option value="100">最近 100 条</option></select><button class="action" id="researchEventsLoad" type="button">查询公告与公司行为</button></div><div id="researchEventsMeta" class="muted" aria-live="polite">尚未查询。未接入可信来源的事件不会被补造。</div><div id="researchEventsRows" class="grid" style="display:grid;gap:8px"></div></div><div class="card"><h2>风险信息与数据完整性</h2><div class="toolbar"><button class="action" id="researchRiskLoad" type="button">查询风险信息</button></div><div id="researchRiskMeta" class="muted" aria-live="polite">风险信息仅展示系统已持久化且证据通过的数据；未接入的风险类别会明确标记为不支持。</div><div id="researchRiskRows" class="grid" style="display:grid;gap:8px"></div></div><div class="card"><h2>研究笔记与证据</h2><div class="toolbar"><input id="researchNoteTitle" class="field" placeholder="笔记标题"><input id="researchNoteTags" class="field" placeholder="标签，逗号分隔"><button class="action" id="researchNotesLoad">加载笔记</button><button class="action" id="researchNoteSave">保存笔记</button><button class="action" id="researchNoteCancel" type="button" hidden>取消编辑</button></div><textarea id="researchNoteBody" class="field" rows="5" style="width:100%" placeholder="记录研究结论、风险和后续观察事项"></textarea><textarea id="researchNoteEvidence" class="field" rows="2" style="width:100%;margin-top:8px" placeholder="证据 URL，每行一个（仅 HTTP/HTTPS）"></textarea><div id="researchNotesMessage" class="muted" aria-live="polite">笔记按登录用户隔离；证据链接与正文一并保存。</div><div id="researchNotesList" class="grid" style="display:grid;gap:8px"></div></div><div class="grid" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px"><section><h2>技术指标</h2><div id="researchIndicatorMeta" class="muted">尚未查询</div><div style="overflow:auto"><table><thead><tr><th>指标</th><th class="num">最新值</th></tr></thead><tbody id="researchIndicatorRows"><tr><td colspan="2" class="empty">尚未查询</td></tr></tbody></table></div></section><section><h2>估值与行情快照</h2><div id="researchValuationMeta" class="muted">尚未查询</div><div style="overflow:auto"><table><thead><tr><th>字段</th><th class="num">最新值</th></tr></thead><tbody id="researchValuationRows"><tr><td colspan="2" class="empty">尚未查询</td></tr></tbody></table></div></section><section><h2>财务基本面</h2><div class="toolbar"><label for="researchFundamentalAsOf">PIT 查询截止日期</label><input id="researchFundamentalAsOf" type="date" class="field"></div><div id="researchFundamentalMeta" class="muted">尚未查询</div><div style="overflow:auto"><table><thead><tr><th>指标</th><th class="num">数值</th></tr></thead><tbody id="researchFundamentalRows"><tr><td colspan="2" class="empty">尚未查询</td></tr></tbody></table></div></section><section style="grid-column:1/-1"><h2>每日资金流</h2><div id="researchMoneyFlowMeta" class="muted">尚未查询；仅展示已采集的 Tushare Pro moneyflow 记录。</div><div style="overflow:auto"><table><thead><tr><th>交易日</th><th class="num">小单买卖差额（万元）</th><th class="num">中单买卖差额（万元）</th><th class="num">大单买卖差额（万元）</th><th class="num">超大单买卖差额（万元）</th><th class="num">供应商净流入（万元）</th><th>采集时间</th></tr></thead><tbody id="researchMoneyFlowRows"><tr><td colspan="7" class="empty">尚未查询</td></tr></tbody></table></div><button id="researchMoneyFlowLoad" type="button" class="action">读取最近 20 条</button></section></div></div></section><section id="placeholder" hidden><div class="eyebrow">V1.3.0 WORKSPACE</div><h1 id="placeholderTitle"></h1><div class="notice">该模块已纳入正式版本范围，正在按冻结需求基线开发。此处不会展示虚构行情、模拟绩效或伪造的已完成状态。</div></section>
</main></div>
<script>
const $=id=>document.getElementById(id);let page=1,total=0,pageSize=50;let chartDrawings=[];let chartDrawingTool="none";let chartDrawingSignature="";let selectedChartDrawingIndex=-1;let chartDrawingRows=[];
const fmt=v=>v===null||v===undefined?"—":Number(v).toLocaleString("zh-CN",{maximumFractionDigits:3});
const esc=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
async function load(){
 const [sort_by,sort_order]=$("sort").value.split(":");
 const params=new URLSearchParams({page:String(page),page_size:String(pageSize),sort_by,sort_order});
 for(const [key,id] of [["q","q"],["market","market"],["industry","industry"],["trading_status","tradingStatus"]])if($(id).value.trim())params.set(key,$(id).value.trim());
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
$("search").addEventListener("click",()=>{page=1;load()});$("reset").addEventListener("click",()=>{["q","market","industry","tradingStatus"].forEach(id=>$(id).value="");$("sort").value="code:asc";page=1;load()});
$("prev").addEventListener("click",()=>{if(page>1){page--;load()}});$("next").addEventListener("click",()=>{page++;load()});
$("q").addEventListener("keydown",e=>{if(e.key==="Enter"){page=1;load()}});
$("rows").addEventListener("click",e=>{const row=e.target.closest("tr[data-code]");if(row)location.href="/research?code="+encodeURIComponent(row.dataset.code)});
$("nav").addEventListener("click",e=>{const button=e.target.closest("button[data-page]");if(!button)return;document.querySelectorAll("nav button").forEach(x=>x.classList.toggle("active",x===button));const active=button.dataset.page==="workspace";const showCharts=button.dataset.page==="charts";const showScreener=button.dataset.page==="screener";const showWatchlist=button.dataset.page==="watchlist";const showResearch=button.dataset.page==="research";const showTrading=button.dataset.page==="trading";const showModels=button.dataset.page==="models";const showBacktests=button.dataset.page==="backtests";const showStrategies=button.dataset.page==="strategies";const showData=button.dataset.page==="data";const showSettings=button.dataset.page==="settings";const showAlerts=button.dataset.page==="alerts";$("workspace").hidden=!active;$("charts").hidden=!showCharts;$("screener").hidden=!showScreener;$("watchlist").hidden=!showWatchlist;$("research").hidden=!showResearch;$("trading").hidden=!showTrading;$("models").hidden=!showModels;$("backtests").hidden=!showBacktests;$("strategies").hidden=!showStrategies;$("data").hidden=!showData;$("settings").hidden=!showSettings;$("alerts").hidden=!showAlerts;$("placeholder").hidden=active||showCharts||showScreener||showWatchlist||showResearch||showTrading||showModels||showBacktests||showStrategies||showData||showSettings||showAlerts;if(!active&&!showCharts&&!showScreener&&!showWatchlist&&!showResearch&&!showTrading&&!showModels&&!showBacktests&&!showStrategies&&!showData&&!showSettings&&!showAlerts)$("placeholderTitle").textContent=button.textContent;if(showWatchlist)loadWatchlists();if(showModels)loadModelTrainingTasks();if(showTrading)loadPaperAccounts();if(showBacktests){loadBacktestHistory();loadSavedBacktestStrategies()}if(showStrategies)loadStrategyDefinitions();if(showData)loadDataCenter();if(showSettings)loadSettingsAccount();if(showAlerts)loadOperationalAlerts()});
let currentWorkspaceLayout=null;
function captureWorkspaceLayout(){
 const active=document.querySelector("nav button.active");
 return {active_page:active?.dataset.page||"workspace",chart:{code:$("chartCode").value,start:$("chartStart").value,end:$("chartEnd").value,period:$("chartPeriod").value,adjust:$("chartAdjust").value,show_ma:$("chartShowMA").checked,show_ema:$("chartShowEMA").checked,show_macd:$("chartShowMACD").checked,show_rsi:$("chartShowRSI").checked,drawings:chartDrawings.slice(-100)},screener:{logic:$("screenLogic").value,condition_groups:$("screenConditionGroups").value,market:$("screenMarket").value,industry:$("screenIndustry").value},money_flow:{code:$("flowCode").value,period:$("flowPeriod").value},multi_chart:{count:$("multiChartCount")?.value||"2",slots:readMultiChartSlots()}};
}
function applyWorkspaceLayout(layout){
 const value=layout||{},chart=value.chart||{},screen=value.screener||{},flow=value.money_flow||{};chartDrawings=Array.isArray(chart.drawings)?chart.drawings.filter(d=>d&&["line","horizontal","rectangle","fibonacci"].includes(d.tool)&&[d.x1,d.y1,d.x2,d.y2].every(v=>Number.isFinite(Number(v)))&&typeof d.signature==="string").slice(0,100):[];
 $("chartCode").value=chart.code||"";$("chartStart").value=chart.start||"";$("chartEnd").value=chart.end||"";
 $("chartPeriod").value=chart.period||"daily";$("chartAdjust").value=chart.adjust||"qfq";
 $("chartShowMA").checked=chart.show_ma!==false;$("chartShowEMA").checked=chart.show_ema!==false;$("chartShowMACD").checked=chart.show_macd!==false;$("chartShowRSI").checked=chart.show_rsi!==false;
 $("screenLogic").value=screen.logic||"and";$("screenConditionGroups").value=screen.condition_groups||"";$("screenMarket").value=screen.market||"";$("screenIndustry").value=screen.industry||"";
 $("flowCode").value=flow.code||"";$("flowPeriod").value=String(flow.period||"20");const multi=value.multi_chart||{};if($("multiChartCount"))$("multiChartCount").value=multi.count==="4"?"4":"2";renderMultiChartSlots(Array.isArray(multi.slots)?multi.slots:[]);
 const page=value.active_page||"workspace",button=document.querySelector('nav button[data-page="'+page+'"]');
 if(button)button.click();
 if(page==="charts"&&chart.code&&chart.start&&chart.end)loadCandlestickChart();if(Array.isArray(multi.slots)&&multi.slots.some(slot=>slot&&slot.code))loadAllMultiChartSlots();
}
async function loadWorkspaceLayouts(restoreDefault=true){
 try{const data=await watchApi("/api/v1/workspace/layouts");const select=$("workspaceLayoutSelect");select.replaceChildren();const empty=document.createElement("option");empty.value="";empty.textContent="选择布局…";select.append(empty);
 (data.items||[]).forEach(item=>{const option=document.createElement("option");option.value=item.id;option.textContent=item.name+(item.is_default?" · 默认":"");select.append(option)});
 const chosen=(data.items||[]).find(item=>item.is_default);
 if(restoreDefault&&chosen){select.value=chosen.id;currentWorkspaceLayout=chosen;applyWorkspaceLayout(chosen.layout);}
 $("workspaceLayoutMessage").textContent=(data.items||[]).length+" 个已保存布局";
 }catch(error){$("workspaceLayoutMessage").textContent="布局服务暂不可用："+error.message}
}
$("workspaceLayoutSelect").addEventListener("change",async()=>{const id=$("workspaceLayoutSelect").value;if(!id){currentWorkspaceLayout=null;return}try{currentWorkspaceLayout=await watchApi("/api/v1/workspace/layouts/"+encodeURIComponent(id));$("workspaceLayoutName").value=currentWorkspaceLayout.name;applyWorkspaceLayout(currentWorkspaceLayout.layout);$("workspaceLayoutMessage").textContent="已加载 "+currentWorkspaceLayout.name+" · v"+currentWorkspaceLayout.version}catch(error){$("workspaceLayoutMessage").textContent=error.message}});
$("workspaceLayoutLoad").addEventListener("click",async()=>{const id=$("workspaceLayoutSelect").value;if(!id){applyWorkspaceLayout({});$("workspaceLayoutMessage").textContent="已恢复默认工作区";return}try{currentWorkspaceLayout=await watchApi("/api/v1/workspace/layouts/"+encodeURIComponent(id));applyWorkspaceLayout(currentWorkspaceLayout.layout);$("workspaceLayoutName").value=currentWorkspaceLayout.name;$("workspaceLayoutMessage").textContent="布局已恢复"}catch(error){$("workspaceLayoutMessage").textContent=error.message}});
$("workspaceLayoutCreate").addEventListener("click",async()=>{const name=$("workspaceLayoutName").value.trim();if(!name){$("workspaceLayoutMessage").textContent="请填写布局名称";return}try{const item=await watchApi("/api/v1/workspace/layouts",{method:"POST",body:JSON.stringify({name,layout:captureWorkspaceLayout(),make_default:false})});currentWorkspaceLayout=item;await loadWorkspaceLayouts(false);$("workspaceLayoutSelect").value=item.id;$("workspaceLayoutName").value=item.name;$("workspaceLayoutMessage").textContent="新布局已保存 · v"+item.version}catch(error){$("workspaceLayoutMessage").textContent=error.message}});
$("workspaceLayoutSave").addEventListener("click",async()=>{if(!currentWorkspaceLayout||!$("workspaceLayoutSelect").value){$("workspaceLayoutMessage").textContent="请先选择要更新的布局";return}try{const item=await watchApi("/api/v1/workspace/layouts/"+encodeURIComponent(currentWorkspaceLayout.id),{method:"PUT",body:JSON.stringify({name:$("workspaceLayoutName").value.trim()||currentWorkspaceLayout.name,layout:captureWorkspaceLayout(),expected_version:currentWorkspaceLayout.version})});currentWorkspaceLayout=item;await loadWorkspaceLayouts(false);$("workspaceLayoutSelect").value=item.id;$("workspaceLayoutMessage").textContent="布局已更新 · v"+item.version}catch(error){$("workspaceLayoutMessage").textContent=error.message+"；请重新加载布局后再试"}});
$("workspaceLayoutDefault").addEventListener("click",async()=>{if(!currentWorkspaceLayout||!$("workspaceLayoutSelect").value){$("workspaceLayoutMessage").textContent="请先选择布局";return}try{currentWorkspaceLayout=await watchApi("/api/v1/workspace/layouts/"+encodeURIComponent(currentWorkspaceLayout.id)+"/default",{method:"POST"});await loadWorkspaceLayouts(false);$("workspaceLayoutSelect").value=currentWorkspaceLayout.id;$("workspaceLayoutMessage").textContent="默认布局已更新"}catch(error){$("workspaceLayoutMessage").textContent=error.message}});
$("workspaceLayoutReset").addEventListener("click",async()=>{try{await watchApi("/api/v1/workspace/layouts/reset",{method:"POST"});currentWorkspaceLayout=null;$("workspaceLayoutSelect").value="";applyWorkspaceLayout({});$("workspaceLayoutMessage").textContent="已清除默认布局指派并恢复工作区默认状态"}catch(error){$("workspaceLayoutMessage").textContent=error.message}});
async function dashboardApi(path){
 const response=await fetch(path,{credentials:"same-origin",headers:{"Accept":"application/json"}});
 const data=await response.json().catch(()=>({}));
 if(response.status===401){location.href="/login";throw Error("登录状态已失效")}
 if(!response.ok)throw Error(data.detail||("接口暂不可用（HTTP "+response.status+"）"));
 return data;
}
function dashStat(label,value){return '<div class="dashboard-stat"><b>'+esc(value??"—")+'</b><span>'+esc(label)+'</span></div>'}
function dashEmpty(message){return '<div class="empty">'+esc(message)+'</div>'}
async function loadDashboardIndices(){
 const target=$("dashIndices");target.innerHTML=dashEmpty("正在读取…");
 try{const data=await dashboardApi("/api/v1/market/indices");$("dashIndexAsOf").textContent="数据日期 "+(data.as_of||"未知")+" · "+(data.available_count??0)+"/"+(data.items||[]).length+" 可用";
 target.innerHTML=(data.items||[]).map(item=>'<div class="dashboard-row"><span><b>'+esc(item.name)+'</b><br><span class="muted">'+esc(item.code)+' · '+esc(item.trade_date||item.reason||"无数据")+'</span></span><span style="text-align:right"><strong>'+esc(item.close==null?"—":fmt(item.close))+'</strong><br><span class="muted">'+(item.pct_change==null?"—":fmt(item.pct_change)+"%")+'</span></span></div>').join("")||dashEmpty("暂无指数记录");
 }catch(error){$("dashIndexAsOf").textContent="不可用";target.innerHTML=dashEmpty(error.message)}
}
async function loadDashboardBreadth(){
 const target=$("dashBreadth");target.innerHTML=dashEmpty("正在读取…");
 try{const data=await dashboardApi("/api/v1/market/breadth"),c=data.counts||{};$("dashBreadthDate").textContent=(data.trade_date||"无交易日")+" · "+(data.status||"unknown");
 const activity=data.activity||{};
 target.innerHTML=[dashStat("上涨",c.advancing),dashStat("下跌",c.declining),dashStat("平盘",c.unchanged),dashStat("停牌",c.suspended),dashStat("未验证",c.unverified),dashStat("涨停 / 跌停",(c.limit_up==null||c.limit_down==null)?"不可用":c.limit_up+" / "+c.limit_down),dashStat("成交额",activity.status==="available"?activity.amount_total:"不可用"),dashStat("成交量",activity.status==="available"?activity.volume_total:"不可用")].join("");
 $("dashBreadthNote").textContent="质量通过 "+(data.coverage?.quality_approved??0)+" / 已上市 "+(data.coverage?.listed_universe??0)+"；成交汇总源："+(activity.source||"不可用")+"，单位沿用源数据；涨跌停仅在明确价格限制记录可用时统计。";
 }catch(error){$("dashBreadthDate").textContent="不可用";target.innerHTML=dashEmpty(error.message);$("dashBreadthNote").textContent=""}
}
async function loadDashboardIndustries(){
 const target=$("dashIndustries");target.innerHTML=dashEmpty("正在读取…");
 try{const data=await dashboardApi("/api/v1/market/industry-heat?limit=30");$("dashIndustryDate").textContent=(data.trade_date||"无交易日")+" · "+(data.status||"unknown");
 const sort=$("dashIndustrySort").value,items=(data.items||[]).slice().sort((a,b)=>sort==="advance"?b.advance_ratio-a.advance_ratio:sort==="members"?b.members-a.members:b.average_pct_change-a.average_pct_change).slice(0,6);
 target.innerHTML=items.map(item=>'<div class="dashboard-row"><span><b>'+esc(item.industry)+'</b> <span class="muted">· '+esc(item.members)+' 只</span><br><span class="muted">成分股：'+(item.constituents||[]).slice(0,5).map(stock=>'<a href="/research?code='+encodeURIComponent(stock.code)+'">'+esc(stock.code)+' '+esc(stock.name||"")+'</a>').join("、")+(item.constituents_truncated?" 等":"")+'</span></span><span style="text-align:right"><strong>'+fmt(item.average_pct_change)+'%</strong><br><span class="muted">上涨 '+esc(item.advancing)+' / 下跌 '+esc(item.declining)+'</span></span></div>').join("")||dashEmpty("暂无可验证行业行情");
 $("dashIndustryNote").textContent="成员等权平均涨跌幅，不代表官方行业指数；成分股链接进入研究页；概念板块未包含。";
 }catch(error){$("dashIndustryDate").textContent="不可用";target.innerHTML=dashEmpty(error.message);$("dashIndustryNote").textContent=""}
}
async function loadDashboardWatchlists(selected){
 const select=$("dashWatchlist");
 try{const data=await dashboardApi("/api/v1/watchlists");select.replaceChildren();(data.items||[]).forEach(item=>{const option=document.createElement("option");option.value=item.id;option.textContent=item.name+" · "+item.stock_count+" 只";select.append(option)});
 if(selected)select.value=String(selected);if(!select.value){$("dashWatchlistSummary").innerHTML=dashEmpty("暂无自选列表");$("dashWatchlistItems").innerHTML="";return}
 await loadDashboardWatchlistSummary();
 }catch(error){select.innerHTML='<option value="">自选列表不可用</option>';$("dashWatchlistSummary").innerHTML=dashEmpty(error.message)}
}
let dashboardWatchlistSummaryRequestVersion=0;
async function loadDashboardWatchlistSummary(){
 const requestVersion=++dashboardWatchlistSummaryRequestVersion;
 const id=$("dashWatchlist").value,target=$("dashWatchlistSummary");if(!id){target.innerHTML=dashEmpty("请选择自选列表");return}
 $("dashWatchlistItems").innerHTML="";
 try{const data=await dashboardApi("/api/v1/watchlists/"+encodeURIComponent(id)+"/summary");
 if(requestVersion!==dashboardWatchlistSummaryRequestVersion||id!==$("dashWatchlist").value)return;
 const s=data.summary||{};
 target.innerHTML=[dashStat("关注股票",s.total),dashStat("行情可用",s.available),dashStat("覆盖率",s.coverage_ratio==null?"—":(s.coverage_ratio*100).toFixed(1)+"%"),dashStat("上涨",s.advancing),dashStat("下跌",s.declining),dashStat("缺失 / 未验证",(s.missing??0)+" / "+(s.unverified??0))].join("");
 $("dashWatchlistItems").innerHTML=(data.items||[]).slice(0,5).map(item=>'<div class="dashboard-row"><span>'+esc(item.name||item.code)+' <span class="muted">'+esc(item.code)+'</span></span><span>'+esc(item.status==="available"?(item.pct_change==null?"—":fmt(item.pct_change)+"%"):item.status)+'</span></div>').join("")||dashEmpty("列表暂无股票");
 }catch(error){if(requestVersion===dashboardWatchlistSummaryRequestVersion&&id===$("dashWatchlist").value)target.innerHTML=dashEmpty(error.message)}
}
async function loadDashboardTasksAlerts(){
 const tasks=$("dashTasks"),training=$("dashTrainingTasks"),alerts=$("dashAlerts");tasks.innerHTML=dashEmpty("正在读取…");training.innerHTML=dashEmpty("正在读取…");alerts.innerHTML=dashEmpty("正在读取…");
 try{
  const [data,backtestData,trainingData]=await Promise.all([
   dashboardApi("/api/v1/workspace/task-alert-summary?limit=6"),
   dashboardApi("/api/v1/backtests/runs?limit=6").catch(error=>({items:[],configured:false,error:error.message})),
   dashboardApi("/api/v1/models/stock-pool/training-tasks?limit=6").catch(error=>({items:[],error:error.message}))
  ]),t=data.tasks||{},a=data.alerts||{};
  const rows=[...(t.failed||[]).map(x=>({kind:"失败",item:x})),...(t.active||[]).map(x=>({kind:"进行中",item:x}))].slice(0,6);
  const collectionRows=rows.map(({kind,item})=>'<div class="dashboard-row"><span>'+esc(kind)+' · '+esc(item.task_type)+' / '+esc(item.source)+'<br><span class="muted">采集任务 #'+esc(item.task_id)+' · '+esc(item.finished_at||item.started_at||"时间未知")+'</span></span><strong>'+esc(item.status)+'</strong></div>').join("");
  const runRows=(backtestData.items||[]).slice(0,6).map(item=>'<div class="dashboard-row"><span>回测 · '+esc(item.strategy_name||"策略未命名")+'<br><span class="muted">Run '+esc(item.run_id)+' · '+esc(item.created_at||"时间未知")+'</span></span><strong>'+esc(item.status)+'</strong></div>').join("");
  tasks.innerHTML=(collectionRows+runRows)||dashEmpty(backtestData.error?"回测注册表暂不可用；采集任务无待处理记录":backtestData.configured===false?"采集任务与回测注册表均无可用记录":"当前没有失败、运行中采集任务或已登记回测");
  training.innerHTML=(trainingData.items||[]).map(item=>'<div class="dashboard-row"><span>训练 #'+esc(item.id)+' · '+esc(item.stock_pool_id)+'<br><span class="muted">'+esc(item.stock_count)+' 只股票 · '+esc(item.start_date)+' 至 '+esc(item.end_date)+' · '+esc(item.created_at||"时间未知")+'</span></span><strong>'+esc(item.status)+'</strong></div>').join("")||dashEmpty(trainingData.error?"本人训练任务暂不可用；请检查训练任务注册表接口":"暂无本人模型训练记录");
  const events=a.recent||[];alerts.innerHTML=events.map(item=>'<div class="dashboard-row"><span>'+esc(item.code)+' · '+esc(item.trade_date||"日期未知")+'<br><span class="muted">观察价 '+esc(item.observed_price)+' / 目标价 '+esc(item.target_price)+'</span></span><strong>'+(item.is_read?"已读":"未读")+'</strong></div>').join("")||dashEmpty(a.status==="unavailable"?"预警事件源暂不可用":"暂无本人预警事件");
  $("dashTaskScope").textContent=(t.scope||data.note||"")+" · 回测注册表："+(backtestData.error?"查询失败":backtestData.configured===false?"未配置":(backtestData.items||[]).length+" 条可见记录")+" · 训练任务："+(trainingData.error?"查询失败":(trainingData.items||[]).length+" 条本人记录")+" · 未读预警："+(a.unread_count==null?"不可用":a.unread_count);
 }catch(error){tasks.innerHTML=dashEmpty(error.message);training.innerHTML=dashEmpty(error.message);alerts.innerHTML=dashEmpty(error.message);$("dashTaskScope").textContent="摘要接口暂不可用；未使用演示数据。"}
}
let workspaceDashboardRefreshVersion=0;
async function loadWorkspaceDashboard(){
 const refreshVersion=++workspaceDashboardRefreshVersion;
 // Each dashboard panel owns its own empty/error state. A rejected panel must
 // not prevent the independent watchlist panel from refreshing.
 await Promise.allSettled([loadDashboardIndices(),loadDashboardBreadth(),loadDashboardIndustries(),loadDashboardTasksAlerts()]);
 // A newer refresh owns the final watchlist request; stale completions must
 // not overwrite the latest dashboard selection.
 if(refreshVersion!==workspaceDashboardRefreshVersion)return;
 const selectedWatchlist=$("dashWatchlist").value;
 await loadDashboardWatchlists(selectedWatchlist);
}
$("dashIndustrySort").addEventListener("change",loadDashboardIndustries);
$("dashWatchlist").addEventListener("change",loadDashboardWatchlistSummary);
$("dashRefresh").addEventListener("click",loadWorkspaceDashboard);
function setDefaultChartDates(){
 const end=new Date(),start=new Date(end);start.setDate(start.getDate()-120);
 const iso=d=>d.getFullYear()+"-"+String(d.getMonth()+1).padStart(2,"0")+"-"+String(d.getDate()).padStart(2,"0");
 if(!$("chartEnd").value)$("chartEnd").value=iso(end);
 if(!$("chartStart").value)$("chartStart").value=iso(start);
}
function aggregateChartBars(rows,period){
 if(period==="daily")return rows;
 const groups=new Map();
 rows.forEach(row=>{
  const date=new Date(row.trade_date+"T00:00:00Z");
  if(!Number.isFinite(date.getTime()))throw Error("行情日期格式无效");
  let key;
  if(period==="monthly")key=date.getUTCFullYear()+"-"+String(date.getUTCMonth()+1).padStart(2,"0");
  else{const monday=new Date(date);monday.setUTCDate(monday.getUTCDate()-((monday.getUTCDay()+6)%7));key=monday.toISOString().slice(0,10)}
  const item=groups.get(key);
  if(!item)groups.set(key,{...row,open:Number(row.open),high:Number(row.high),low:Number(row.low),close:Number(row.close),volume:Number(row.volume||0)});
  else{item.high=Math.max(item.high,Number(row.high));item.low=Math.min(item.low,Number(row.low));item.close=Number(row.close);item.volume+=Number(row.volume||0);item.trade_date=row.trade_date}
 });
 return [...groups.values()].sort((a,b)=>a.trade_date.localeCompare(b.trade_date));
}
function chartPointAnchor(point,rows){
 if(!rows.length)return null;
 const width=1100,left=66,right=18,top=22,priceBottom=300;
 const xStep=(width-left-right)/rows.length,min=Math.min(...rows.map(r=>Number(r.low))),max=Math.max(...rows.map(r=>Number(r.high))),span=max-min||Math.max(max*.01,.01);
 const index=Math.max(0,Math.min(rows.length-1,Math.round((point.x-left)/xStep-.5)));
 const price=max-(point.y-top)/(priceBottom-top)*span;
 return {date:rows[index].trade_date,price:Number(price.toFixed(6))};
}
function chartAnchorPoint(anchor,rows){
 if(!anchor||!rows.length)return null;
 const index=rows.findIndex(row=>row.trade_date===anchor.date);
 if(index<0||!Number.isFinite(Number(anchor.price)))return null;
 const width=1100,left=66,right=18,top=22,priceBottom=300;
 const min=Math.min(...rows.map(r=>Number(r.low))),max=Math.max(...rows.map(r=>Number(r.high))),span=max-min||Math.max(max*.01,.01);
 return {x:left+(index+.5)*(width-left-right)/rows.length,y:priceBottom-(Number(anchor.price)-min)/span*(priceBottom-top)};
}
function chartDrawingGeometry(d,rows){
 if(!d.anchors)return {x1:Number(d.x1),y1:Number(d.y1),x2:Number(d.x2),y2:Number(d.y2)};
 const a=chartAnchorPoint(d.anchors.start,rows),b=chartAnchorPoint(d.anchors.end,rows);
 return a&&b?{x1:a.x,y1:a.y,x2:b.x,y2:b.y}:{x1:Number(d.x1),y1:Number(d.y1),x2:Number(d.x2),y2:Number(d.y2)};
}
function renderCandlesticks(rows){
 const width=1100,height=700,left=66,right=18,top=22,priceBottom=300,volumeTop=330,volumeBottom=400,macdTop=435,macdBottom=525,rsiTop=555,rsiBottom=645;
 const highs=rows.map(x=>Number(x.high)),lows=rows.map(x=>Number(x.low)),volumes=rows.map(x=>Number(x.volume||0)),closes=rows.map(x=>Number(x.close));
 if(rows.some((x,i)=>![x.open,x.high,x.low,x.close].every(v=>Number.isFinite(Number(v))&&Number(v)>0)||highs[i]<Math.max(Number(x.open),Number(x.close))||lows[i]>Math.min(Number(x.open),Number(x.close))||highs[i]<lows[i]||!Number.isFinite(volumes[i])||volumes[i]<0))throw Error("行情包含无效 OHLC 或成交量，已拒绝绘图");
 const showMA=$("chartShowMA").checked,showEMA=$("chartShowEMA").checked,showMACD=$("chartShowMACD").checked,showRSI=$("chartShowRSI").checked;
 const min=Math.min(...lows),max=Math.max(...highs),span=max-min||Math.max(max*0.01,0.01),vmax=Math.max(1,...volumes);
 const xStep=(width-left-right)/rows.length,candleW=Math.max(2,Math.min(9,xStep*.62));
 const xAt=i=>left+(i+.5)*xStep,y=v=>priceBottom-(v-min)/span*(priceBottom-top),vy=v=>volumeBottom-v/vmax*(volumeBottom-volumeTop);
 const ema=(values,period)=>{const out=[],alpha=2/(period+1);let current=null;values.forEach(value=>{current=current===null?value:value*alpha+current*(1-alpha);out.push(current)});return out};
 const ema12=ema(closes,12),ema26=ema(closes,26),macd=ema12.map((v,i)=>v-ema26[i]),signal=ema(macd,9),hist=macd.map((v,i)=>v-signal[i]);
 const rsi=Array(rows.length).fill(null);
 if(rows.length>14){let gains=0,losses=0;for(let i=1;i<=14;i++){const delta=closes[i]-closes[i-1];gains+=Math.max(delta,0);losses+=Math.max(-delta,0)}let avgGain=gains/14,avgLoss=losses/14;rsi[14]=avgLoss===0?100:100-100/(1+avgGain/avgLoss);for(let i=15;i<rows.length;i++){const delta=closes[i]-closes[i-1];avgGain=(avgGain*13+Math.max(delta,0))/14;avgLoss=(avgLoss*13+Math.max(-delta,0))/14;rsi[i]=avgLoss===0?100:100-100/(1+avgGain/avgLoss)}}
 let svg='<svg viewBox="0 0 '+width+' '+height+'" style="width:100%;min-width:720px;height:auto" xmlns="http://www.w3.org/2000/svg">';
 for(let i=0;i<=4;i++){const value=min+span*i/4,yy=y(value);svg+='<line x1="'+left+'" y1="'+yy+'" x2="'+(width-right)+'" y2="'+yy+'" stroke="#34445a" stroke-width="1"/><text x="'+(left-8)+'" y="'+(yy+4)+'" fill="#9aabc0" text-anchor="end" font-size="12">'+value.toFixed(2)+'</text>'}
 svg+='<line x1="'+left+'" y1="'+volumeTop+'" x2="'+(width-right)+'" y2="'+volumeTop+'" stroke="#53647b"/>';
 rows.forEach((row,i)=>{const x=xAt(i),open=Number(row.open),close=Number(row.close),high=Number(row.high),low=Number(row.low),up=close>=open,color=up?"#e65353":"#25a879";svg+='<g><title>'+esc(row.trade_date)+' · 开 '+open.toFixed(2)+' · 高 '+high.toFixed(2)+' · 低 '+low.toFixed(2)+' · 收 '+close.toFixed(2)+' · 量 '+volumes[i]+'</title>';svg+='<line x1="'+x+'" y1="'+y(high)+'" x2="'+x+'" y2="'+y(low)+'" stroke="'+color+'" stroke-width="1.4"/>';const bodyTop=Math.min(y(open),y(close)),bodyHeight=Math.max(1.2,Math.abs(y(open)-y(close)));svg+='<rect x="'+(x-candleW/2)+'" y="'+bodyTop+'" width="'+candleW+'" height="'+bodyHeight+'" fill="'+(up?color:"none")+'" stroke="'+color+'" stroke-width="1.2"/>';const volY=vy(volumes[i]);svg+='<rect x="'+(x-candleW/2)+'" y="'+volY+'" width="'+candleW+'" height="'+(volumeBottom-volY)+'" fill="'+color+'" opacity=".65"/></g>'});
 const moving=period=>rows.map((row,i)=>{if(i+1<period)return null;const avg=closes.slice(i-period+1,i+1).reduce((a,b)=>a+b,0)/period;return xAt(i)+","+y(avg)}).filter(Boolean);
 if(showMA){for(const [period,color] of [[5,"#f3c969"],[10,"#69b8ef"],[20,"#c18be8"]]){const points=moving(period);if(points.length>1)svg+='<polyline points="'+points.join(" ")+'" fill="none" stroke="'+color+'" stroke-width="1.8"/>'}}
 if(showEMA){for(const [values,color] of [[ema12,"#ff9f43"],[ema26,"#b7e36b"]]){const points=values.map((v,i)=>xAt(i)+","+y(v));if(points.length>1)svg+='<polyline points="'+points.join(" ")+'" fill="none" stroke="'+color+'" stroke-width="1.5" stroke-dasharray="5 3"/>'}}
 svg+='<text x="'+left+'" y="320" fill="#9aabc0" font-size="12">成交量</text>';
 if(showMACD&&rows.length>26){const values=macd.concat(signal,hist),lo=Math.min(0,...values),hi=Math.max(0,...values),range=hi-lo||1,my=v=>macdBottom-(v-lo)/range*(macdBottom-macdTop),zero=my(0);svg+='<line x1="'+left+'" y1="'+zero+'" x2="'+(width-right)+'" y2="'+zero+'" stroke="#53647b"/>';hist.forEach((v,i)=>{const x=xAt(i),yy=my(v);svg+='<rect x="'+(x-candleW/2)+'" y="'+Math.min(yy,zero)+'" width="'+candleW+'" height="'+Math.max(1,Math.abs(zero-yy))+'" fill="'+(v>=0?"#e65353":"#25a879")+'" opacity=".7"/>'});for(const [values,color] of [[macd,"#69b8ef"],[signal,"#f3c969"]])svg+='<polyline points="'+values.map((v,i)=>xAt(i)+","+my(v)).join(" ")+'" fill="none" stroke="'+color+'" stroke-width="1.6"/>';svg+='<text x="'+left+'" y="428" fill="#9aabc0" font-size="12">MACD(12,26,9)</text>'}
 if(showRSI&&rows.length>14){const ry=v=>rsiBottom-v/100*(rsiBottom-rsiTop);for(const level of [30,70])svg+='<line x1="'+left+'" y1="'+ry(level)+'" x2="'+(width-right)+'" y2="'+ry(level)+'" stroke="#53647b" stroke-dasharray="4 3"/>';const points=rsi.map((v,i)=>v===null?null:xAt(i)+","+ry(v)).filter(Boolean);if(points.length>1)svg+='<polyline points="'+points.join(" ")+'" fill="none" stroke="#c18be8" stroke-width="1.8"/>';svg+='<text x="'+left+'" y="548" fill="#9aabc0" font-size="12">RSI(14)</text>'}
 const ticks=Array.from(new Set([0,Math.floor((rows.length-1)/4),Math.floor((rows.length-1)/2),Math.floor((rows.length-1)*3/4),rows.length-1]));
 ticks.forEach(i=>{const x=xAt(i);svg+='<text x="'+x+'" y="675" fill="#9aabc0" text-anchor="middle" font-size="12">'+esc(rows[i].trade_date)+'</text>'});
 svg+='<line id="chartCrosshairV" x1="'+left+'" y1="'+top+'" x2="'+left+'" y2="'+rsiBottom+'" stroke="#d8e6f5" stroke-dasharray="4 4" opacity=".8" pointer-events="none" style="display:none"/><line id="chartCrosshairH" x1="'+left+'" y1="'+top+'" x2="'+(width-right)+'" y2="'+top+'" stroke="#d8e6f5" stroke-dasharray="4 4" opacity=".8" pointer-events="none" style="display:none"/>';
 if(chartDrawings.length){svg+='<g id="chartDrawings" pointer-events="none">';chartDrawings.forEach(d=>{if(d.signature!==chartDrawingSignature)return;const geometry=chartDrawingGeometry(d,rows),x1=geometry.x1,y1=geometry.y1,x2=geometry.x2,y2=geometry.y2;if(![x1,y1,x2,y2].every(Number.isFinite))return;const color="#f0c674";if(d.tool==="line")svg+='<line x1="'+x1+'" y1="'+y1+'" x2="'+x2+'" y2="'+y2+'" stroke="'+color+'" stroke-width="2.2"/>';else if(d.tool==="horizontal")svg+='<line x1="'+Math.min(x1,x2)+'" y1="'+y1+'" x2="'+Math.max(x1,x2)+'" y2="'+y1+'" stroke="'+color+'" stroke-width="2" stroke-dasharray="7 4"/>';else if(d.tool==="rectangle")svg+='<rect x="'+Math.min(x1,x2)+'" y="'+Math.min(y1,y2)+'" width="'+Math.abs(x2-x1)+'" height="'+Math.abs(y2-y1)+'" fill="'+color+'" fill-opacity=".08" stroke="'+color+'" stroke-width="2"/>';else if(d.tool==="fibonacci"){const levels=[0,.236,.382,.5,.618,.786,1];levels.forEach(level=>{const yy=y1+(y2-y1)*level;svg+='<line x1="'+Math.min(x1,x2)+'" y1="'+yy+'" x2="'+Math.max(x1,x2)+'" y2="'+yy+'" stroke="'+color+'" stroke-width="1" stroke-dasharray="5 3"/><text x="'+Math.min(x1,x2)+5+'" y="'+(yy-3)+'" fill="'+color+'" font-size="10">'+(level*100).toFixed(1)+'%</text>'})}});svg+='</g>'}svg+='</svg><div id="chartInteractionInfo" class="muted" aria-live="polite">滚轮缩放 · 按住拖动平移 · 指针悬停查看 OHLCV</div><div class="muted">价格范围 '+min.toFixed(2)+'–'+max.toFixed(2)+' · 成交量为供应商原始记录 · 指标仅按当前可用历史收盘价计算。'+(showMA?" MA5/10/20":"")+(showEMA?" EMA12/26":"")+(showMACD?" MACD(12,26,9)":"")+(showRSI?" RSI14":"")+'</div>';
 return svg;
}
function currentChartDrawingSignature(){return [$("chartCode").value.trim(),$("chartStart").value,$("chartEnd").value,$("chartPeriod").value,$("chartAdjust").value].join("|")}
function refreshChartDrawings(){
 const old=$("candlestickChart").querySelector("#chartDrawings");if(old)old.remove();
 const svg=$("candlestickChart").querySelector("svg");if(!svg)return;
 const ns="http://www.w3.org/2000/svg",g=document.createElementNS(ns,"g");g.id="chartDrawings";g.setAttribute("pointer-events","none");
 chartDrawings.forEach((d,index)=>{if(d.signature!==chartDrawingSignature)return;
  const {x1,y1,x2,y2}=chartDrawingGeometry(d,chartDrawingRows);
  const color="#f0c674";
  if(d.tool==="fibonacci"){
   [0,.236,.382,.5,.618,.786,1].forEach(level=>{const line=document.createElementNS(ns,"line"),label=document.createElementNS(ns,"text"),yy=y1+(y2-y1)*level;line.setAttribute("x1",Math.min(x1,x2));line.setAttribute("x2",Math.max(x1,x2));line.setAttribute("y1",yy);line.setAttribute("y2",yy);line.setAttribute("stroke",color);line.setAttribute("stroke-width","1");line.setAttribute("stroke-dasharray","5 3");label.setAttribute("x",Math.min(x1,x2)+5);label.setAttribute("y",yy-3);label.setAttribute("fill",color);label.setAttribute("font-size","10");label.textContent=(level*100).toFixed(1)+"%";g.append(line,label)});
  }else if(d.tool==="rectangle"){
   const el=document.createElementNS(ns,"rect");el.setAttribute("x",Math.min(x1,x2));el.setAttribute("y",Math.min(y1,y2));el.setAttribute("width",Math.abs(x2-x1));el.setAttribute("height",Math.abs(y2-y1));el.setAttribute("fill",color);el.setAttribute("fill-opacity",".08");el.setAttribute("stroke",color);el.setAttribute("stroke-width","2");g.appendChild(el);
  }else{
   const el=document.createElementNS(ns,"line");el.setAttribute("x1",d.tool==="horizontal"?Math.min(x1,x2):x1);el.setAttribute("x2",Math.max(x1,x2));el.setAttribute("y1",y1);el.setAttribute("y2",d.tool==="horizontal"?y1:y2);el.setAttribute("stroke",color);el.setAttribute("stroke-width","2");if(d.tool==="horizontal")el.setAttribute("stroke-dasharray","7 4");g.appendChild(el);
  }
  if(index===selectedChartDrawingIndex){
   [[x1,y1],[x2,y2]].forEach(([x,y])=>{const handle=document.createElementNS(ns,"circle");handle.setAttribute("cx",x);handle.setAttribute("cy",y);handle.setAttribute("r","5");handle.setAttribute("fill","#fff");handle.setAttribute("stroke",color);handle.setAttribute("stroke-width","2");g.appendChild(handle)});
  }
 });
 svg.appendChild(g);
}
function setChartDrawingTool(value){chartDrawingTool=value;$("chartDrawingTool").value=value;$("chartDrawingStatus").textContent=value==="none"?"浏览/平移模式":({line:"点击并拖动绘制趋势线",horizontal:"点击并拖动绘制水平线",rectangle:"点击并拖动绘制矩形区间",fibonacci:"点击并拖动绘制斐波那契回撤"}[value]||"")}
function bindChartInteractions(rows){
 const svg=$("candlestickChart").querySelector("svg"),info=$("chartInteractionInfo");
 if(!svg||!info)return;
 const base={x:0,y:0,width:1100,height:700},minScale=1,maxScale=8;
 svg.style.touchAction="none";
 const readView=()=>{const a=(svg.getAttribute("viewBox")||"0 0 1100 700").trim().split(/\s+/).map(Number);return {x:a[0],y:a[1],width:a[2],height:a[3]}};
 const setView=v=>{const width=Math.min(base.width,Math.max(base.width/maxScale,v.width)),height=Math.min(base.height,Math.max(base.height/maxScale,v.height));const x=Math.max(0,Math.min(base.width-width,v.x)),y=Math.max(0,Math.min(base.height-height,v.y));svg.setAttribute("viewBox",[x,y,width,height].join(" "));};
 const vertical=svg.querySelector("#chartCrosshairV"),horizontal=svg.querySelector("#chartCrosshairH");
 let drag=null,editingDrawing=null;
 const localPoint=event=>{const point=svg.createSVGPoint();point.x=event.clientX;point.y=event.clientY;return point.matrixTransform(svg.getScreenCTM().inverse())};
 let drawingStart=null,drawingPreview=null;
 svg.addEventListener("pointerdown",event=>{if(chartDrawingTool==="none"||event.button!==0)return;event.preventDefault();const p=localPoint(event);drawingStart={x:p.x,y:p.y};drawingPreview={tool:chartDrawingTool,x1:p.x,y1:p.y,x2:p.x,y2:p.y};svg.setPointerCapture(event.pointerId)});
 svg.addEventListener("pointermove",event=>{if(!drawingStart)return;const p=localPoint(event);drawingPreview.x2=p.x;drawingPreview.y2=p.y;refreshChartDrawings();let preview=svg.querySelector("#chartDrawingPreview");if(!preview){preview=document.createElementNS("http://www.w3.org/2000/svg",drawingPreview.tool==="rectangle"?"rect":"line");preview.id="chartDrawingPreview";preview.setAttribute("stroke","#fff");preview.setAttribute("stroke-width","2");preview.setAttribute("stroke-dasharray","4 3");svg.appendChild(preview)}if(drawingPreview.tool==="rectangle"){preview.setAttribute("x",Math.min(p.x,drawingStart.x));preview.setAttribute("y",Math.min(p.y,drawingStart.y));preview.setAttribute("width",Math.abs(p.x-drawingStart.x));preview.setAttribute("height",Math.abs(p.y-drawingStart.y));preview.setAttribute("fill","none")}else{preview.setAttribute("x1",drawingStart.x);preview.setAttribute("y1",drawingPreview.tool==="horizontal"?drawingStart.y:drawingStart.y);preview.setAttribute("x2",p.x);preview.setAttribute("y2",drawingPreview.tool==="horizontal"?drawingStart.y:p.y)}});
 svg.addEventListener("pointerup",event=>{if(!drawingStart)return;const p=localPoint(event);if(Math.hypot(p.x-drawingStart.x,p.y-drawingStart.y)>4){chartDrawings.push({tool:chartDrawingTool,x1:drawingStart.x,y1:drawingStart.y,x2:p.x,y2:p.y,anchors:{start:chartPointAnchor(drawingStart,rows),end:chartPointAnchor(p,rows)},signature:chartDrawingSignature});$("chartDrawingStatus").textContent="已绘制 "+chartDrawings.length+" 项；保存工作区布局以持久化。"}drawingStart=null;drawingPreview=null;svg.querySelector("#chartDrawingPreview")?.remove();refreshChartDrawings()});
 
 const updateCrosshair=(x,y)=>{const view=readView();vertical.setAttribute("x1",x);vertical.setAttribute("x2",x);vertical.setAttribute("y1",view.y);vertical.setAttribute("y2",view.y+view.height);horizontal.setAttribute("x1",view.x);horizontal.setAttribute("x2",view.x+view.width);horizontal.setAttribute("y1",y);horizontal.setAttribute("y2",y);vertical.style.display="";horizontal.style.display=""};
 svg.addEventListener("pointerdown",event=>{if(chartDrawingTool!=="none"||event.button!==0)return;const point=localPoint(event);let nearest=null;chartDrawings.forEach((item,index)=>{if(item.signature!==chartDrawingSignature)return;[[item.x1,item.y1,"x1","y1"],[item.x2,item.y2,"x2","y2"]].forEach(([x,y,xKey,yKey])=>{const distance=Math.hypot(point.x-x,point.y-y);if(distance<=12&&(!nearest||distance<nearest.distance))nearest={index,xKey,yKey,distance}})});if(nearest){selectedChartDrawingIndex=nearest.index;editingDrawing={...nearest};svg.setPointerCapture(event.pointerId);refreshChartDrawings();info.textContent="已选中绘图端点；拖动可调整位置，保存工作区布局以持久化。";$("chartDrawingStatus").textContent="正在编辑第 "+(nearest.index+1)+" 项绘图端点。";return}selectedChartDrawingIndex=-1;refreshChartDrawings();const view=readView();drag={clientX:event.clientX,clientY:event.clientY,view};svg.setPointerCapture(event.pointerId)});
 svg.addEventListener("pointermove",event=>{
  const point=localPoint(event);
  if(editingDrawing){const item=chartDrawings[editingDrawing.index];if(item){item[editingDrawing.xKey]=point.x;item[editingDrawing.yKey]=point.y;item.anchors=item.anchors||{};item.anchors[editingDrawing.xKey==="x1"?"start":"end"]=chartPointAnchor({x:item.x1,y:item.y1},rows);item.anchors[editingDrawing.xKey==="x2"?"end":"start"]=chartPointAnchor({x:item.x2,y:item.y2},rows);refreshChartDrawings()}return}
  if(drag){const rect=svg.getBoundingClientRect();setView({x:drag.view.x-(event.clientX-drag.clientX)*drag.view.width/rect.width,y:drag.view.y-(event.clientY-drag.clientY)*drag.view.height/rect.height,width:drag.view.width,height:drag.view.height});}
  updateCrosshair(point.x,point.y);
  const index=Math.max(0,Math.min(rows.length-1,Math.floor((point.x-66)/((1100-66-18)/rows.length))));
  const row=rows[index];
  if(row)info.textContent=row.trade_date+" · 开 "+Number(row.open).toFixed(2)+" · 高 "+Number(row.high).toFixed(2)+" · 低 "+Number(row.low).toFixed(2)+" · 收 "+Number(row.close).toFixed(2)+" · 量 "+Number(row.volume||0).toLocaleString()+" · 滚轮缩放/拖动平移";if(row&&$("chartAdjust").value==="none"){window.chartAlertHover={code:$("chartCode").value.trim(),close:Number(row.close),trade_date:row.trade_date};$("chartAlertTarget").value=Number(row.close).toFixed(4);$("chartAlertCreate").disabled=false;$("chartAlertMessage").textContent="已选中 "+row.trade_date+" 不复权收盘价；可修改目标价后创建。"}else if($("chartAdjust").value!=="none"){$("chartAlertCreate").disabled=true;$("chartAlertMessage").textContent="价格预警要求不复权 K 线，避免复权价格与真实成交价格口径不一致。"}
 });
 const stopDrag=()=>{drag=null;editingDrawing=null};
 svg.addEventListener("pointerup",stopDrag);svg.addEventListener("pointercancel",stopDrag);svg.addEventListener("lostpointercapture",stopDrag);
 svg.addEventListener("pointerleave",()=>{if(!drag){vertical.style.display="none";horizontal.style.display="none"}});
 svg.addEventListener("wheel",event=>{event.preventDefault();const point=localPoint(event),view=readView(),factor=event.deltaY<0?1/1.15:1.15;const width=Math.min(base.width,Math.max(base.width/maxScale,view.width*factor)),height=Math.min(base.height,Math.max(base.height/maxScale,view.height*factor));const ratioX=(point.x-view.x)/view.width,ratioY=(point.y-view.y)/view.height;setView({x:point.x-ratioX*width,y:point.y-ratioY*height,width,height})},{passive:false});
 $("chartResetView").onclick=()=>{svg.setAttribute("viewBox","0 0 1100 700");info.textContent="视图已重置。滚轮缩放 · 按住拖动平移 · 指针悬停查看 OHLCV"};
}
function readMultiChartSlots(){return Array.from(document.querySelectorAll("[data-multi-chart-slot]")).map((node)=>({code:node.querySelector("[data-code]")?.value.trim()||"",period:node.querySelector("[data-period]")?.value||"daily",adjust:node.querySelector("[data-adjust]")?.value||"qfq"})).slice(0,4)}
function renderMultiChartSlots(saved=[]){
 const count=$("multiChartCount").value==="4"?4:2,grid=$("multiChartGrid");grid.replaceChildren();
 for(let i=0;i<count;i++){
  const card=document.createElement("section");card.className="card";card.dataset.multiChartSlot=String(i);card.style.minWidth="0";
  const heading=document.createElement("div");heading.className="section-head";
  const title=document.createElement("strong");title.textContent="图表 "+(i+1);heading.appendChild(title);
  const status=document.createElement("span");status.className="muted";status.dataset.status="";status.textContent="等待加载";heading.appendChild(status);card.appendChild(heading);
  const toolbar=document.createElement("div");toolbar.className="toolbar";
  const input=document.createElement("input");input.className="field";input.placeholder="股票代码，例如 sh600000";input.maxLength=16;input.dataset.code="";input.value=saved[i]?.code||"";toolbar.appendChild(input);
  const period=document.createElement("select");period.className="field";period.dataset.period="";[["daily","日线"],["weekly","周线"],["monthly","月线"]].forEach(([value,label])=>{const option=document.createElement("option");option.value=value;option.textContent=label;period.append(option)});period.value=saved[i]?.period||$("chartPeriod").value;toolbar.appendChild(period);
  const adjust=document.createElement("select");adjust.className="field";adjust.dataset.adjust="";[["qfq","前复权"],["hfq","后复权"],["none","不复权"]].forEach(([value,label])=>{const option=document.createElement("option");option.value=value;option.textContent=label;adjust.append(option)});adjust.value=saved[i]?.adjust||$("chartAdjust").value;toolbar.appendChild(adjust);
  const load=document.createElement("button");load.className="action";load.type="button";load.textContent="加载";load.addEventListener("click",()=>loadMultiChartSlot(card));toolbar.appendChild(load);card.appendChild(toolbar);
  const summary=document.createElement("div");summary.className="muted";summary.dataset.summary="";summary.textContent="仅显示质量明确通过的真实行情";card.appendChild(summary);
  const chart=document.createElement("div");chart.dataset.chart="";chart.style.minWidth="0";chart.style.overflowX="auto";chart.textContent="请输入股票代码";card.appendChild(chart);
  grid.appendChild(card);
 }
}
async function loadMultiChartSlot(card){
 const code=card.querySelector("[data-code]").value.trim(),status=card.querySelector("[data-status]"),summary=card.querySelector("[data-summary]"),target=card.querySelector("[data-chart]");
 if(!code){status.textContent="缺少代码";summary.textContent="请填写股票代码";target.textContent="无图表";return}
 const start_date=$("chartStart").value,end_date=$("chartEnd").value,adjust_type=card.querySelector("[data-adjust]").value,period=card.querySelector("[data-period]").value;
 if(!start_date||!end_date||start_date>end_date||(new Date(end_date)-new Date(start_date))/86400000>370){status.textContent="参数无效";summary.textContent="请先在主图设置有效日期范围（最多 370 天）";target.textContent="无图表";return}
 status.textContent="读取中…";summary.textContent="正在读取质量明确通过的真实日线";target.textContent="加载中…";
 try{
  const query=new URLSearchParams({code,start_date,end_date,source:"baostock",adjust_type});
  const response=await fetch("/api/v1/market/daily-bars?"+query.toString(),{credentials:"same-origin"});
  const data=await response.json();if(!response.ok)throw Error(data.detail||"K 线查询失败");
  if(data.quality_policy!=="explicit_passed_only")throw Error("服务端未确认行情质量门禁，拒绝绘图");
  const dailyRows=data.items||[];if(!dailyRows.length)throw Error("该标的在当前范围内没有质量通过的真实行情");
  const rows=aggregateChartBars(dailyRows,period);target.innerHTML=renderCandlesticks(rows);bindMultiChartLinking(card,rows);applyMultiChartZoom(multiChartZoomScale,multiChartZoomCenter);
  summary.textContent=code+" · "+data.source+"/"+data.adjust_type+" · "+rows.length+" 根"+({daily:"日",weekly:"周",monthly:"月"}[period])+" K · "+rows[0].trade_date+" 至 "+rows[rows.length-1].trade_date+" · 质量通过";
  status.textContent="已加载";
 }catch(error){status.textContent="不可用";summary.textContent=error.message;target.textContent="未展示数据；质量或接口异常时失败关闭。"}
}
let multiChartZoomScale=1,multiChartZoomCenter=.5,multiChartLinkBusy=false;
function applyMultiChartZoom(scale,center){
 multiChartZoomScale=Math.max(1,Math.min(8,scale));multiChartZoomCenter=Math.max(0,Math.min(1,center));
 document.querySelectorAll("[data-multi-chart-slot] svg").forEach(svg=>{
  const width=1100/multiChartZoomScale,height=700/multiChartZoomScale;
  const x=Math.max(0,Math.min(1100-width,multiChartZoomCenter*1100-width/2));
  const y=(700-height)/2;
  svg.setAttribute("viewBox",[x,y,width,height].join(" "));
 });
}
function bindMultiChartLinking(card,rows){
 const svg=card.querySelector("[data-chart] svg");if(!svg)return;
 const vertical=svg.querySelector("#chartCrosshairV"),horizontal=svg.querySelector("#chartCrosshairH");
 const localPoint=event=>{const point=svg.createSVGPoint();point.x=event.clientX;point.y=event.clientY;return point.matrixTransform(svg.getScreenCTM().inverse())};
 const publishDate=date=>{
  if(multiChartLinkBusy)return;multiChartLinkBusy=true;
  try{document.querySelectorAll("[data-multi-chart-slot]").forEach(other=>{
   const otherSvg=other.querySelector("[data-chart] svg");if(!otherSvg)return;
   const line=otherSvg.querySelector("#chartCrosshairV"),otherRows=other.__chartRows||[];
   if(!line||!otherRows.length)return;
   let index=otherRows.findIndex(row=>row.trade_date===date);
   if(index<0){let best=Infinity;otherRows.forEach((row,i)=>{const distance=Math.abs(Date.parse(row.trade_date)-Date.parse(date));if(distance<best){best=distance;index=i}})}
   if(index<0)return;
   const x=66+(index+.5)*(1100-66-18)/otherRows.length;
   line.setAttribute("x1",x);line.setAttribute("x2",x);line.style.display="";
  })}finally{multiChartLinkBusy=false}
 };
 card.__chartRows=rows;
 svg.addEventListener("pointermove",event=>{
  const point=localPoint(event),index=Math.max(0,Math.min(rows.length-1,Math.floor((point.x-66)/((1100-66-18)/rows.length))));
  if(rows[index])publishDate(rows[index].trade_date);
  if(vertical&&rows[index]){const x=66+(index+.5)*(1100-66-18)/rows.length;vertical.setAttribute("x1",x);vertical.setAttribute("x2",x);vertical.style.display=""}
  if(horizontal){horizontal.style.display="none"}
 });
 svg.addEventListener("pointerleave",()=>{
  document.querySelectorAll("[data-multi-chart-slot] svg #chartCrosshairV").forEach(line=>line.style.display="none");
 });
 svg.addEventListener("wheel",event=>{
  event.preventDefault();const point=localPoint(event),view=(svg.getAttribute("viewBox")||"0 0 1100 700").split(/\s+/).map(Number);
  const normalized=Math.max(0,Math.min(1,point.x/1100));
  const current=1100/view[2],factor=event.deltaY<0?1.15:1/1.15;
  applyMultiChartZoom(current*factor,normalized);
 },{passive:false});
}
function loadAllMultiChartSlots(){document.querySelectorAll("[data-multi-chart-slot]").forEach(card=>{if(card.querySelector("[data-code]").value.trim())loadMultiChartSlot(card)})}
$("multiChartCount").addEventListener("change",()=>{const previous=readMultiChartSlots();renderMultiChartSlots(previous);});
$("multiChartSync").addEventListener("click",()=>{if(!$("chartStart").value||!$("chartEnd").value||$("chartStart").value>$("chartEnd").value){$("multiChartStatus").textContent="请先设置有效的主图日期范围";return}document.querySelectorAll("[data-multi-chart-slot]").forEach(card=>{card.querySelector("[data-period]").value=$("chartPeriod").value;card.querySelector("[data-adjust]").value=$("chartAdjust").value});loadAllMultiChartSlots();$("multiChartStatus").textContent="已将主图日期范围、周期和复权口径同步到全部面板"});
$("multiChartLoad").addEventListener("click",loadAllMultiChartSlots);
$("multiChartResetZoom").addEventListener("click",()=>applyMultiChartZoom(1,.5));
async function loadCandlestickChart(){
 window.chartAlertHover=null;$("chartAlertCreate").disabled=true;$("chartAlertMessage").textContent="请在新加载的不复权 K 线上悬停选择收盘价。";
 const code=$("chartCode").value.trim(),start_date=$("chartStart").value,end_date=$("chartEnd").value,adjust_type=$("chartAdjust").value;
 if(!code||!start_date||!end_date||start_date>end_date){$("chartSummary").textContent="请填写股票代码和有效日期范围。";return}
 if((new Date(end_date)-new Date(start_date))/86400000>370){$("chartSummary").textContent="单次最多查询 370 个自然日，请缩短日期范围。";return}
 $("chartSummary").textContent="正在读取质量明确通过的真实日线…";$("candlestickChart").textContent="加载中…";
 try{
  const query=new URLSearchParams({code,start_date,end_date,source:"baostock",adjust_type});
  const response=await fetch("/api/v1/market/daily-bars?"+query.toString(),{credentials:"same-origin"});
  const data=await response.json();if(!response.ok)throw Error(data.detail||"K 线查询失败");
  const dailyRows=data.items||[];
  if(data.quality_policy!=="explicit_passed_only")throw Error("服务端未确认行情质量门禁，拒绝绘图");
  if(!dailyRows.length){$("candlestickChart").textContent="当前日期范围没有质量通过的行情；不会补造 K 线。";$("chartSummary").textContent="无可用行情。";return}
  const period=$("chartPeriod").value,rows=aggregateChartBars(dailyRows,period);
  chartDrawingSignature=currentChartDrawingSignature();chartDrawingRows=rows;
  $("candlestickChart").innerHTML=renderCandlesticks(rows);
  bindChartInteractions(rows);
  const periodLabel={daily:"日",weekly:"周",monthly:"月"}[period];
  $("chartSummary").textContent=code+" · "+data.source+"/"+data.adjust_type+" · "+rows.length+" 根"+periodLabel+" K（由 "+dailyRows.length+" 条质量通过日线聚合） · "+rows[0].trade_date+" 至 "+rows[rows.length-1].trade_date+" · 仅明确质量通过";
 }catch(error){$("candlestickChart").textContent="K 线加载失败；未展示部分或估算数据。";$("chartSummary").textContent=error.message}
}
$("chartDrawingTool").addEventListener("change",event=>setChartDrawingTool(event.target.value));
$("chartDrawingUndo").addEventListener("click",()=>{const index=chartDrawings.map(d=>d.signature).lastIndexOf(chartDrawingSignature);if(index>=0){chartDrawings.splice(index,1);refreshChartDrawings();$("chartDrawingStatus").textContent="已撤销一项绘图。"}});
$("chartDrawingClear").addEventListener("click",()=>{chartDrawings=chartDrawings.filter(d=>d.signature!==chartDrawingSignature);refreshChartDrawings();$("chartDrawingStatus").textContent="当前图表绘图已清空。"});
$("chartAlertCreate").addEventListener("click",async()=>{
 const hover=window.chartAlertHover,code=$("chartCode").value.trim(),target=$("chartAlertTarget").value.trim();
 if($("chartAdjust").value!=="none"||!hover||hover.code!==code){$("chartAlertMessage").textContent="请先加载不复权 K 线并悬停当前股票的 K 线。";return}
 if(!Number.isFinite(Number(target))||Number(target)<=0){$("chartAlertMessage").textContent="目标价格必须是大于零的有效数值。";return}
 const button=$("chartAlertCreate");button.disabled=true;
 try{const result=await watchApi("/api/v1/research/alerts/price-rules",{method:"POST",body:JSON.stringify({code,direction:$("chartAlertDirection").value,target_price:target,source:"baostock"})});$("chartAlertMessage").textContent="已创建本人价格预警规则 #"+result.id+"；触发时将保存交易日期、观察价和目标价快照。";await loadPriceAlerts()}
 catch(error){$("chartAlertMessage").textContent=error.message}
 finally{button.disabled=false}
});
$("chartLoad").addEventListener("click",loadCandlestickChart);
["chartShowMA","chartShowEMA","chartShowMACD","chartShowRSI"].forEach(id=>$(id).addEventListener("change",loadCandlestickChart));
$("chartCode").addEventListener("keydown",event=>{if(event.key==="Enter")loadCandlestickChart()});
setDefaultChartDates();
renderMultiChartSlots();
$("flowSearch").addEventListener("click",async()=>{const code=$("flowCode").value.trim();if(!code){$("flowSummary").textContent="请填写股票代码。";return}const params=new URLSearchParams({page:"1",page_size:$("flowPeriod").value});if($("flowStart").value)params.set("start_date",$("flowStart").value);if($("flowEnd").value)params.set("end_date",$("flowEnd").value);$("flowSummary").textContent="正在读取已采集的供应商资金流数据…";try{const response=await fetch("/api/v1/stocks/"+encodeURIComponent(code)+"/money-flow?"+params.toString(),{credentials:"same-origin"});const data=await response.json();if(!response.ok)throw new Error(data.detail||"查询失败");window.latestFlowRange=data.items.length?{code:data.code,start:data.items[data.items.length-1].trade_date,end:data.items[0].trade_date}:null;$("flowSyncChart").disabled=!window.latestFlowRange;$("flowSummary").textContent=data.provider+" · "+data.metric_semantics+" · 共 "+data.total+" 条";if(data.items.length){const latest=data.items[0];const tiers=[["超大单",latest.buy_extra_large_amount,latest.sell_extra_large_amount],["大单",latest.buy_large_amount,latest.sell_large_amount],["中单",latest.buy_medium_amount,latest.sell_medium_amount],["小单",latest.buy_small_amount,latest.sell_small_amount]];const maxFlow=Math.max(1,...tiers.flatMap(t=>[t[1]||0,t[2]||0]));$("flowBars").innerHTML=tiers.map(t=>{const buy=t[1]||0,sell=t[2]||0;return '<div class="flow-bar-row"><span>'+t[0]+'</span><div class="flow-track"><div class="flow-buy" style="width:'+(buy/maxFlow*50)+'%"></div><div class="flow-sell" style="width:'+(sell/maxFlow*50)+'%"></div></div><span class="muted">'+fmt(buy-sell)+'</span></div>'}).join("");}else{$("flowBars").innerHTML="";}$("flowRows").innerHTML=data.items.length?data.items.map(x=>{const net=(buy,sell)=>buy==null&&sell==null?"—":fmt((buy||0)-(sell||0));return '<tr><td>'+esc(x.trade_date)+'</td><td class="num">'+net(x.buy_extra_large_amount,x.sell_extra_large_amount)+'</td><td class="num">'+net(x.buy_large_amount,x.sell_large_amount)+'</td><td class="num">'+net(x.buy_medium_amount,x.sell_medium_amount)+'</td><td class="num">'+net(x.buy_small_amount,x.sell_small_amount)+'</td><td class="num">'+fmt(x.net_amount)+'</td><td class="num">'+(x.net_to_gross_ratio==null?"—":fmt(x.net_to_gross_ratio*100)+"%")+'</td></tr>'}).join(""):'<tr><td colspan="7" class="empty">当前日期范围没有已采集的资金流数据。请先配置 TUSHARE_TOKEN 并运行资金流采集任务。</td></tr>'}catch(error){$("flowRows").innerHTML='<tr><td colspan="7" class="empty">'+esc(error.message)+'</td></tr>';$("flowSummary").textContent="资金流查询失败。"}});
$("flowSyncChart").addEventListener("click",()=>{const range=window.latestFlowRange;if(!range)return;$("chartCode").value=range.code;$("chartStart").value=range.start;$("chartEnd").value=range.end;document.querySelector('nav button[data-page="charts"]')?.click();loadCandlestickChart();});
async function watchApi(path,options={}){const response=await fetch(path,{credentials:"same-origin",...options,headers:{"Content-Type":"application/json",...(options.headers||{})}});const data=await response.json();if(response.status===401){location.href="/login";throw new Error("请先登录")}if(!response.ok){const error=new Error(data.detail||"请求失败");error.status=response.status;throw error}return data}
async function loadWatchlists(selectedId){try{const data=await watchApi("/api/v1/watchlists");const select=$("watchlistSelect");select.replaceChildren();(data.items||[]).forEach(item=>{const option=document.createElement("option");option.value=item.id;option.textContent=item.name+" · "+item.stock_count+" 只";select.append(option)});if(selectedId)select.value=String(selectedId);if(!select.value){$("watchlistRows").innerHTML='<tr><td colspan="5" class="empty">暂无自选列表，请先创建。</td></tr>';$("watchlistSelectAll").checked=false;return}await loadWatchlistStocks()}catch(error){$("watchlistMessage").textContent=error.message}}
function applyWatchlistColumnVisibility(){const nameVisible=$("watchlistShowName").checked,addedVisible=$("watchlistShowAdded").checked;document.querySelectorAll(".watchlist-name-col").forEach(cell=>{cell.hidden=!nameVisible});document.querySelectorAll(".watchlist-added-col").forEach(cell=>{cell.hidden=!addedVisible})}
async function loadWatchlistStocks(){const id=$("watchlistSelect").value;if(!id)return;try{const data=await watchApi("/api/v1/watchlists/"+encodeURIComponent(id)+"/stocks");const rows=(data.items||[]).slice();const sort=$("watchlistSort").value;rows.sort((a,b)=>sort==="code-desc"?String(b.code).localeCompare(String(a.code)):sort==="name-asc"?String(a.name||"").localeCompare(String(b.name||""),"zh-CN"):sort==="added-desc"?String(b.created_at||"").localeCompare(String(a.created_at||"")):String(a.code).localeCompare(String(b.code)));$("watchlistRows").innerHTML=rows.length?rows.map(item=>'<tr><td><input type="checkbox" data-select-code="'+esc(item.code)+'" aria-label="选择 '+esc(item.code)+'"></td><td>'+esc(item.code)+'</td><td class="watchlist-name-col">'+esc(item.name||"—")+'</td><td class="watchlist-added-col">'+esc(item.created_at||"—")+'</td><td><button class="action" data-remove="'+esc(item.code)+'">移除</button></td></tr>').join(""):'<tr><td colspan="5" class="empty">当前列表暂无股票</td></tr>';$("watchlistSelectAll").checked=false;applyWatchlistColumnVisibility();$("watchlistMessage").textContent="共 "+rows.length+" 只股票"}catch(error){$("watchlistMessage").textContent=error.message}}
$("watchlistCreate").addEventListener("click",async()=>{const name=$("watchlistName").value.trim();if(!name){$("watchlistMessage").textContent="请输入列表名称。";return}try{const data=await watchApi("/api/v1/watchlists",{method:"POST",body:JSON.stringify({name})});$("watchlistName").value="";await loadWatchlists(data.id)}catch(error){$("watchlistMessage").textContent=error.message}});
$("watchlistRename").addEventListener("click",async()=>{const id=$("watchlistSelect").value;if(!id){$("watchlistMessage").textContent="请先选择自选列表。";return}const current=$("watchlistSelect").selectedOptions[0]?.textContent.split(" · ")[0]||"";const name=window.prompt("请输入新的自选列表名称：",current);if(name===null)return;if(!name.trim()){$("watchlistMessage").textContent="列表名称不能为空。";return}try{await watchApi("/api/v1/watchlists/"+encodeURIComponent(id),{method:"PUT",body:JSON.stringify({name:name.trim()})});await loadWatchlists(id);$("watchlistMessage").textContent="自选列表已重命名。"}catch(error){$("watchlistMessage").textContent=error.message}});
$("watchlistDelete").addEventListener("click",async()=>{const id=$("watchlistSelect").value;if(!id){$("watchlistMessage").textContent="请先选择自选列表。";return}const name=$("watchlistSelect").selectedOptions[0]?.textContent.split(" · ")[0]||"当前列表";if(!confirm("确定删除自选列表“"+name+"”及其中全部股票？"))return;try{await watchApi("/api/v1/watchlists/"+encodeURIComponent(id),{method:"DELETE"});await loadWatchlists();$("watchlistMessage").textContent="自选列表已删除。"}catch(error){$("watchlistMessage").textContent=error.message}});
$("watchlistRefresh").addEventListener("click",()=>loadWatchlists($("watchlistSelect").value));
$("watchlistSelect").addEventListener("change",loadWatchlistStocks);$("watchlistSort").addEventListener("change",loadWatchlistStocks);$("watchlistShowName").addEventListener("change",applyWatchlistColumnVisibility);$("watchlistShowAdded").addEventListener("change",applyWatchlistColumnVisibility);
$("watchlistAdd").addEventListener("click",async()=>{const code=$("watchlistCode").value.trim(),id=$("watchlistSelect").value;if(!id){$("watchlistMessage").textContent="请先创建或选择自选列表。";return}if(!code){$("watchlistMessage").textContent="请输入股票代码。";return}try{await watchApi("/api/v1/watchlists/"+encodeURIComponent(id)+"/stocks",{method:"POST",body:JSON.stringify({code})});$("watchlistCode").value="";await loadWatchlists(id)}catch(error){$("watchlistMessage").textContent=error.message}});
$("watchlistRows").addEventListener("click",async event=>{const button=event.target.closest("button[data-remove]");if(!button)return;const id=$("watchlistSelect").value,code=button.dataset.remove;if(!confirm("确定从当前自选列表移除 "+code+"？"))return;try{await watchApi("/api/v1/watchlists/"+encodeURIComponent(id)+"/stocks/"+encodeURIComponent(code),{method:"DELETE"});await loadWatchlists(id)}catch(error){$("watchlistMessage").textContent=error.message}});
$("watchlistSelectAll").addEventListener("change",event=>{$("watchlistRows").querySelectorAll("input[data-select-code]").forEach(input=>{input.checked=event.target.checked})});
$("watchlistBulkAdd").addEventListener("click",async()=>{const id=$("watchlistSelect").value;const codes=$("watchlistBulkCodes").value.split(/[\s,，;；]+/).map(code=>code.trim()).filter(Boolean);if(!id){$("watchlistMessage").textContent="请先创建或选择自选列表。";return}if(!codes.length){$("watchlistMessage").textContent="请输入需要批量添加的股票代码。";return}if(codes.length>100){$("watchlistMessage").textContent="单次最多批量处理 100 只股票。";return}const button=$("watchlistBulkAdd");button.disabled=true;try{const result=await watchApi("/api/v1/watchlists/"+encodeURIComponent(id)+"/stocks/batch",{method:"POST",body:JSON.stringify({operation:"add",codes})});$("watchlistBulkCodes").value="";$("watchlistMessage").textContent="批量添加完成：新增 "+result.changed_count+" 只，已存在 "+result.unchanged_count+" 只。";await loadWatchlists(id)}catch(error){$("watchlistMessage").textContent="批量添加失败，未提交部分结果："+error.message}finally{button.disabled=false}});
$("watchlistBulkRemove").addEventListener("click",async()=>{const id=$("watchlistSelect").value;const codes=Array.from($("watchlistRows").querySelectorAll("input[data-select-code]:checked")).map(input=>input.dataset.selectCode);if(!id){$("watchlistMessage").textContent="请先创建或选择自选列表。";return}if(!codes.length){$("watchlistMessage").textContent="请先勾选需要移除的股票。";return}if(!confirm("确定从当前自选列表批量移除 "+codes.length+" 只股票？"))return;const button=$("watchlistBulkRemove");button.disabled=true;try{const result=await watchApi("/api/v1/watchlists/"+encodeURIComponent(id)+"/stocks/batch",{method:"POST",body:JSON.stringify({operation:"remove",codes})});$("watchlistMessage").textContent="批量移除完成："+result.changed_count+" 只。";await loadWatchlists(id)}catch(error){$("watchlistMessage").textContent="批量移除失败："+error.message}finally{button.disabled=false}});

async function paperApi(path,options={}){const response=await fetch(path,{credentials:"same-origin",...options,headers:{"Content-Type":"application/json",...(options.headers||{})}});const data=await response.json();if(response.status===401){location.href="/login";throw new Error("请先登录")}if(!response.ok)throw new Error(data.detail||"请求失败");return data}
async function loadPaperAccounts(selectedId){try{const data=await paperApi("/api/v1/paper/accounts?limit=100");const select=$("paperAccount");select.replaceChildren();(data.items||[]).forEach(item=>{const option=document.createElement("option");option.value=item.account_id;option.textContent=item.name+" · "+item.status;select.append(option)});if(selectedId)select.value=selectedId;if(!select.value){$("paperSummary").textContent="暂无本人模拟账户。创建账户后可查看账本和持仓。";$("paperPositions").innerHTML='<tr><td colspan="7" class="empty">暂无模拟账户</td></tr>';return}await loadPaperValuation()}catch(error){$("paperSummary").textContent=error.message}}
async function loadPaperOrders(){const id=$("paperAccount").value;if(!id)return;try{const [orders,fills]=await Promise.all([paperApi("/api/v1/paper/accounts/"+encodeURIComponent(id)+"/orders?limit=100"),paperApi("/api/v1/paper/accounts/"+encodeURIComponent(id)+"/fills?limit=100")]);$("paperOrderRows").innerHTML=(orders.items||[]).length?orders.items.map(x=>'<tr><td>'+esc(x.order_id)+'</td><td>'+esc(x.code)+'</td><td>'+ (x.side==="buy"?"买入":"卖出")+'</td><td class="num">'+esc(x.quantity)+'</td><td class="num">'+esc(x.filled_quantity)+'</td><td class="num">'+esc(x.limit_price)+'</td><td>'+esc(x.status)+'</td><td>'+(["open","partially_filled"].includes(x.status)?'<button class="action" data-cancel-order="'+esc(x.order_id)+'">撤单</button>':"—")+'</td></tr>').join(""):'<tr><td colspan="8" class="empty">暂无委托记录</td></tr>';$("paperFillRows").innerHTML=(fills.items||[]).length?fills.items.map(x=>'<tr><td>'+esc(x.trade_date)+'</td><td>'+esc(x.code)+'</td><td>'+(x.side==="buy"?"买入":"卖出")+'</td><td class="num">'+esc(x.quantity)+'</td><td class="num">'+esc(x.price)+'</td><td class="num">'+esc(Number(x.commission)+Number(x.stamp_duty)+Number(x.transfer_fee)+Number(x.slippage))+'</td><td>'+esc(x.order_id)+'</td></tr>').join(""):'<tr><td colspan="7" class="empty">暂无成交记录</td></tr>'}catch(error){$("paperOrderMessage").textContent=error.message}}
async function loadPaperValuation(){const id=$("paperAccount").value;if(!id)return;try{const [account,value]=await Promise.all([paperApi("/api/v1/paper/accounts/"+encodeURIComponent(id)),paperApi("/api/v1/paper/accounts/"+encodeURIComponent(id)+"/valuation")]);$("paperSummary").textContent=account.name+" · 状态 "+account.status+" · 初始资金 "+account.initial_cash+" · 可用现金 "+account.available_cash;$("paperResult").textContent="总权益："+(value.total_equity??"不可计算")+"；持仓市值："+(value.market_value??"不可计算")+"；净入金："+value.net_contributions+"；累计收益："+(value.return_amount??"不可计算")+"（"+(value.return_pct??"—")+"%）；估值"+(value.valuation_complete?"完整":"不完整")+"。价格源："+value.price_source;$("paperPositions").innerHTML=(value.positions||[]).length?(value.positions||[]).map(item=>'<tr><td>'+esc(item.code)+'</td><td class="num">'+esc(item.quantity)+'</td><td class="num">'+esc(item.sellable_quantity)+'</td><td class="num">'+esc(item.average_cost)+'</td><td class="num">'+esc(item.market_value??"—")+'</td><td>'+esc(item.price_date??"—")+'</td><td>'+(item.last_price!==null?"已估值":"缺少合格行情")+'</td></tr>').join(""):'<tr><td colspan="7" class="empty">暂无持仓</td></tr>'}catch(error){$("paperResult").textContent=error.message}await loadPaperOrders()}
async function loadPaperNav(){const id=$("paperAccount").value,start=$("paperNavStart").value,end=$("paperNavEnd").value;if(!id){$("paperNavStatus").textContent="请先选择本人模拟账户。";return}if(!start||!end||start>end){$("paperNavStatus").textContent="请选择有效的净值日期范围。";return}const query=new URLSearchParams({start_date:start,end_date:end,limit:"252"});$("paperNavStatus").textContent="正在按账本、成交和真实行情重建净值…";try{const result=await paperApi("/api/v1/paper/accounts/"+encodeURIComponent(id)+"/nav?"+query.toString());const rows=result.items||[];$("paperNavStatus").textContent=rows.length+" 个交易日 · "+result.source+"/"+result.adjust_type+" · "+(result.truncated?"结果达到 252 日上限":"完整返回");$("paperNavRows").innerHTML=rows.length?rows.map(item=>'<tr><td>'+esc(item.trade_date)+'</td><td class="num">'+esc(item.cash)+'</td><td class="num">'+esc(item.market_value)+'</td><td class="num">'+esc(item.nav)+'</td></tr>').join(""):'<tr><td colspan="4" class="empty">该日期范围没有可用交易日净值。</td></tr>';if(!rows.length){$("paperNavChart").textContent="暂无净值数据";return}const values=rows.map(item=>Number(item.nav));if(values.some(value=>!Number.isFinite(value)||value<=0))throw Error("服务端返回无效净值，已停止绘图");const min=Math.min(...values),max=Math.max(...values),span=max-min||1;const points=values.map((value,index)=>(24+index*752/Math.max(1,values.length-1))+","+(190-(value-min)/span*160)).join(" ");const series=values.length===1?'<circle cx="24" cy="110" r="5" fill="#55d6d0"/>':'<polyline points="'+points+'" fill="none" stroke="#55d6d0" stroke-width="3" stroke-linejoin="round" stroke-linecap="round"/>';$("paperNavChart").innerHTML='<svg viewBox="0 0 800 220" role="img" aria-label="模拟账户历史净值曲线" style="width:100%;height:auto"><line x1="24" y1="190" x2="776" y2="190" stroke="#42536a" stroke-width="1"/>'+series+'</svg><div class="muted">首日 '+esc(rows[0].trade_date)+'：'+esc(rows[0].nav)+' · 末日 '+esc(rows[rows.length-1].trade_date)+'：'+esc(rows[rows.length-1].nav)+'</div>'}catch(error){$("paperNavStatus").textContent="净值重建失败："+error.message;$("paperNavChart").textContent="未显示部分或估算净值；请检查账本、成交、公司行动和行情质量。";$("paperNavRows").innerHTML='<tr><td colspan="4" class="empty">净值重建失败</td></tr>'}}
$("paperOrderSubmit").addEventListener("click",async()=>{const id=$("paperAccount").value,code=$("paperOrderCode").value.trim(),quantity=Number($("paperOrderQty").value),limit_price=$("paperOrderPrice").value;if(!id||!code||!Number.isInteger(quantity)||quantity<=0||!limit_price||Number(limit_price)<=0){$("paperOrderMessage").textContent="请填写账户、股票代码、正整数数量和有效限价。";return}if(!confirm("确认提交模拟限价委托？该委托不会发送到真实券商。"))return;try{const payload={client_order_id:crypto.randomUUID(),code,side:$("paperOrderSide").value,quantity,limit_price,reason:"V1.3.0 terminal manual paper order"};if($("paperOrderExpiry").value)payload.expires_on=$("paperOrderExpiry").value;const result=await paperApi("/api/v1/paper/accounts/"+encodeURIComponent(id)+"/orders",{method:"POST",body:JSON.stringify(payload)});$("paperOrderMessage").textContent="模拟委托已提交："+result.order_id+" · 状态 "+result.status;await loadPaperOrders();await loadPaperValuation()}catch(error){$("paperOrderMessage").textContent=error.message}});
$("paperOrderRows").addEventListener("click",async event=>{const button=event.target.closest("button[data-cancel-order]");if(!button)return;const id=button.dataset.cancelOrder;if(!confirm("确认撤销模拟委托 "+id+"？"))return;try{await paperApi("/api/v1/paper/orders/"+encodeURIComponent(id)+"/cancel",{method:"POST"});$("paperOrderMessage").textContent="模拟委托已撤销。";await loadPaperOrders();await loadPaperValuation()}catch(error){$("paperOrderMessage").textContent=error.message}});
$("paperRefresh").addEventListener("click",()=>loadPaperAccounts($("paperAccount").value));
$("paperAccount").addEventListener("change",loadPaperValuation);
$("paperValuation").addEventListener("click",loadPaperValuation);
$("paperCreate").addEventListener("click",async()=>{const name=$("paperName").value.trim(),cash=$("paperCash").value;if(!name||!cash||Number(cash)<=0){$("paperSummary").textContent="请填写有效账户名称和初始资金。";return}try{const account=await paperApi("/api/v1/paper/accounts",{method:"POST",body:JSON.stringify({name,initial_cash:cash})});$("paperName").value="";await loadPaperAccounts(account.account_id)}catch(error){$("paperSummary").textContent=error.message}});
async function movePaperCash(kind){const id=$("paperAccount").value,amount=$("paperMovementAmount").value;if(!id||!amount||Number(amount)<=0){$("paperSummary").textContent="请选择账户并输入有效金额。";return}const label=kind==="deposit"?"入金":"出金";if(!confirm("确认对模拟账户执行"+label+" "+amount+" 元？该操作会写入资金账本。"))return;try{const result=await paperApi("/api/v1/paper/accounts/"+encodeURIComponent(id)+"/cash/"+(kind==="deposit"?"deposit":"withdrawal"),{method:"POST",body:JSON.stringify({client_transaction_id:crypto.randomUUID(),amount})});$("paperMovementAmount").value="";$("paperLedgerRows").textContent=label+"成功：\\n"+JSON.stringify(result,null,2);await loadPaperValuation()}catch(error){$("paperLedgerRows").textContent=label+"失败："+error.message}}
$("paperDeposit").addEventListener("click",()=>movePaperCash("deposit"));
$("paperWithdraw").addEventListener("click",()=>movePaperCash("withdrawal"));
$("paperReconcile").addEventListener("click",async()=>{const id=$("paperAccount").value;if(!id)return;try{const result=await paperApi("/api/v1/paper/accounts/"+encodeURIComponent(id)+"/reconciliation");$("paperLedgerRows").textContent="账本对账结果：\\n"+JSON.stringify(result,null,2)}catch(error){$("paperLedgerRows").textContent=error.message}});
$("paperLedger").addEventListener("click",async()=>{const id=$("paperAccount").value;if(!id)return;try{const result=await paperApi("/api/v1/paper/accounts/"+encodeURIComponent(id)+"/ledger?limit=100");$("paperLedgerRows").textContent=(result.items||[]).map(item=>[item.created_at,item.event_type,item.amount,item.balance_after,item.reference_id].join(" · ")).join("\\n")||"暂无资金流水"}catch(error){$("paperLedgerRows").textContent=error.message}});
function currentScreenerCriteria(){const criteria={source:"baostock",adjust_type:"qfq",logic:$("screenLogic").value,exclude_st:true,limit:100};const nested=$("screenConditionGroups").value.trim();if(nested)criteria.condition_groups=JSON.parse(nested);const fields=[["market","screenMarket"],["industry","screenIndustry"],["min_price","screenMinPrice"],["max_price","screenMaxPrice"],["min_pct_chg","screenMinPct"],["max_pct_chg","screenMaxPct"],["min_roe","screenMinRoe"],["min_revenue_growth","screenMinRevenue"],["min_profit_growth","screenMinProfit"],["max_debt_ratio","screenMaxDebt"]];fields.forEach(([key,id])=>{const value=$(id).value.trim();if(value)criteria[key]=["min_price","max_price","min_pct_chg","max_pct_chg","min_roe","min_revenue_growth","min_profit_growth","max_debt_ratio"].includes(key)?Number(value):value});return criteria}
let screenTreeUid=0;
const screenNumericFields=["close","pct_chg","turn","pe_ttm","pb_mrq","roe","revenue_growth","profit_growth","debt_to_assets"];
const screenFieldLabels={close:"收盘价",pct_chg:"涨跌幅%",turn:"换手率",pe_ttm:"PE(TTM)",pb_mrq:"PB",roe:"ROE",revenue_growth:"营收增长%",profit_growth:"利润增长%",debt_to_assets:"资产负债率%",market:"市场",industry:"行业"};
const screenOperatorLabels={eq:"等于",ne:"不等于",gt:"大于",gte:"大于等于",lt:"小于",lte:"小于等于",contains:"包含"};
function newScreenCondition(){return {uid:++screenTreeUid,field:"close",operator:"gte",value:10}}
let screenVisualRoot={uid:++screenTreeUid,logic:"and",conditions:[]};
let screenVisualError=null;
function screenApiNode(node,depth=1,state={count:0}){if(!node||typeof node!=="object"||Array.isArray(node))throw new Error("条件节点必须是对象。");if(Object.prototype.hasOwnProperty.call(node,"conditions")){if(Object.keys(node).sort().join(",")!=="conditions,logic"||!Array.isArray(node.conditions))throw new Error("条件分组结构无效。");if(depth>4)throw new Error("条件分组最多嵌套 4 层。");if(node.conditions.length<1||node.conditions.length>20)throw new Error("每个条件组必须包含 1 至 20 个子节点。");if(!["and","or"].includes(node.logic))throw new Error("条件组逻辑仅支持 AND/OR。");return {logic:node.logic,conditions:node.conditions.map(child=>screenApiNode(child,depth+1,state))}}if(Object.keys(node).sort().join(",")!=="field,operator,value")throw new Error("筛选条件结构无效。");state.count+=1;if(state.count>40)throw new Error("条件总数不能超过 40 条。");if(!Object.prototype.hasOwnProperty.call(screenFieldLabels,node.field))throw new Error("筛选字段不受支持。");const allowed=node.field==="market"||node.field==="industry"?["eq","ne",...(node.field==="industry"?["contains"]:[])]:["eq","ne","gt","gte","lt","lte"];if(!allowed.includes(node.operator))throw new Error("该字段不支持所选比较操作。");if(screenNumericFields.includes(node.field)){if(String(node.value??"").trim()===""||!Number.isFinite(Number(node.value)))throw new Error("请为数值条件填写有效数字。");return {field:node.field,operator:node.operator,value:Number(node.value)}}const value=String(node.value??"").trim();if(!value)throw new Error("请为文本条件填写有效值。");if(node.field==="market"&&!["sh","sz","bj"].includes(value))throw new Error("市场仅支持 sh/sz/bj。");return {field:node.field,operator:node.operator,value}}
function syncScreenVisualJson(){try{const tree=screenVisualRoot.conditions.length?screenApiNode(screenVisualRoot):null;$("screenConditionGroups").value=tree?JSON.stringify(tree,null,2):"";screenVisualError=null;return true}catch(error){screenVisualError=error.message;$("screenConditionGroups").value="";$("screenSummary").textContent=screenVisualError;return false}}
function findScreenNode(uid,node=screenVisualRoot,parent=null){if(node.uid===uid)return {node,parent};for(const child of node.conditions||[]){const found=findScreenNode(uid,child,node);if(found)return found}return null}
function renderScreenVisualBuilder(){
 const host=$("screenVisualBuilder");host.replaceChildren();
 const renderGroup=(group,depth)=>{
  const box=document.createElement("div");box.className="card";box.style.marginLeft=(depth*10)+"px";
  const heading=document.createElement("div");heading.className="toolbar";
  const title=document.createElement("strong");title.textContent=depth===1?"根条件组":"嵌套条件组";heading.append(title);
  if(depth>1){const logic=document.createElement("select");logic.className="field";["and","or"].forEach(value=>{const option=document.createElement("option");option.value=value;option.textContent=value.toUpperCase();logic.append(option)});logic.value=group.logic;logic.addEventListener("change",()=>{group.logic=logic.value;syncScreenVisualJson()});heading.append(logic)}
  const add=document.createElement("button");add.type="button";add.className="action";add.textContent="添加子条件";add.disabled=group.conditions.length>=20||screenConditionCount(screenVisualRoot)>=40;add.addEventListener("click",()=>{group.conditions.push(newScreenCondition());renderScreenVisualBuilder();syncScreenVisualJson()});heading.append(add);
  if(depth<4){const addGroup=document.createElement("button");addGroup.type="button";addGroup.className="action";addGroup.textContent="添加子分组";addGroup.disabled=group.conditions.length>=20||screenConditionCount(screenVisualRoot)>=40;addGroup.addEventListener("click",()=>{group.conditions.push({uid:++screenTreeUid,logic:"and",conditions:[newScreenCondition()]});renderScreenVisualBuilder();syncScreenVisualJson()});heading.append(addGroup)}
  if(depth>1){const found=findScreenNode(group.uid);const siblings=found&&found.parent?found.parent.conditions:[];const groupIndex=siblings.indexOf(group);const moveGroup=(offset)=>{const current=siblings.indexOf(group);const target=current+offset;if(current<0||target<0||target>=siblings.length)return;siblings.splice(current,1);siblings.splice(target,0,group);renderScreenVisualBuilder();syncScreenVisualJson()};const moveUp=document.createElement("button");moveUp.type="button";moveUp.className="action";moveUp.textContent="分组上移";moveUp.disabled=groupIndex<=0;moveUp.setAttribute("aria-label","分组上移");moveUp.addEventListener("click",()=>moveGroup(-1));const moveDown=document.createElement("button");moveDown.type="button";moveDown.className="action";moveDown.textContent="分组下移";moveDown.disabled=groupIndex<0||groupIndex>=siblings.length-1;moveDown.setAttribute("aria-label","分组下移");moveDown.addEventListener("click",()=>moveGroup(1));heading.append(moveUp,moveDown);const remove=document.createElement("button");remove.type="button";remove.className="action";remove.textContent="删除分组";remove.addEventListener("click",()=>{const current=findScreenNode(group.uid);if(current&&current.parent){current.parent.conditions=current.parent.conditions.filter(x=>x.uid!==group.uid);renderScreenVisualBuilder();syncScreenVisualJson()}});heading.append(remove)}
  box.append(heading);
  if(!group.conditions.length){const empty=document.createElement("p");empty.className="muted";empty.textContent="此分组暂无条件。";box.append(empty)}
  group.conditions.forEach(node=>{if(Array.isArray(node.conditions)){box.append(renderGroup(node,depth+1));return}
   const row=document.createElement("div");row.className="toolbar";
   const field=document.createElement("select");field.className="field";Object.entries(screenFieldLabels).forEach(([value,label])=>{const option=document.createElement("option");option.value=value;option.textContent=label;field.append(option)});field.value=node.field;
   const operator=document.createElement("select");operator.className="field";
   const value=document.createElement(node.field==="market"?"select":"input");value.className="field";
   const updateOperators=()=>{operator.replaceChildren();const allowed=node.field==="market"||node.field==="industry"?["eq","ne",...(node.field==="industry"?["contains"]:[])]:["eq","ne","gt","gte","lt","lte"];allowed.forEach(op=>{const option=document.createElement("option");option.value=op;option.textContent=screenOperatorLabels[op];operator.append(option)});if(!allowed.includes(node.operator))node.operator=allowed[0];operator.value=node.operator};
   const updateValue=()=>{if(node.field==="market"){value.replaceChildren();[["sh","沪市"],["sz","深市"],["bj","北交所"]].forEach(([v,label])=>{const option=document.createElement("option");option.value=v;option.textContent=label;value.append(option)});value.value=node.value==="sz"||node.value==="bj"?node.value:"sh"}else{value.type=screenNumericFields.includes(node.field)?"number":"text";value.step="any";value.value=node.value??"";value.placeholder="输入条件值"}};
   updateOperators();updateValue();field.addEventListener("change",()=>{node.field=field.value;node.value=node.field==="market"?"sh":screenNumericFields.includes(node.field)?10:"";renderScreenVisualBuilder();syncScreenVisualJson()});operator.addEventListener("change",()=>{node.operator=operator.value;syncScreenVisualJson()});value.addEventListener("input",()=>{node.value=value.value});value.addEventListener("change",()=>{node.value=value.value;syncScreenVisualJson()});
   row.append(field,operator,value);const index=group.conditions.indexOf(node);const moveUp=document.createElement("button");moveUp.type="button";moveUp.className="action";moveUp.textContent="上移";moveUp.disabled=index<=0;moveUp.setAttribute("aria-label","上移条件");moveUp.addEventListener("click",()=>{const current=group.conditions.indexOf(node);if(current<=0)return;group.conditions.splice(current,1);group.conditions.splice(current-1,0,node);renderScreenVisualBuilder();syncScreenVisualJson()});const moveDown=document.createElement("button");moveDown.type="button";moveDown.className="action";moveDown.textContent="下移";moveDown.disabled=index<0||index>=group.conditions.length-1;moveDown.setAttribute("aria-label","下移条件");moveDown.addEventListener("click",()=>{const current=group.conditions.indexOf(node);if(current<0||current>=group.conditions.length-1)return;group.conditions.splice(current,1);group.conditions.splice(current+1,0,node);renderScreenVisualBuilder();syncScreenVisualJson()});row.append(moveUp,moveDown);const remove=document.createElement("button");remove.type="button";remove.className="action";remove.textContent="删除";remove.addEventListener("click",()=>{group.conditions=group.conditions.filter(x=>x.uid!==node.uid);renderScreenVisualBuilder();syncScreenVisualJson()});row.append(remove);box.append(row);
  });
  return box;
 };
 const root=renderGroup(screenVisualRoot,1);host.append(root);
}
function screenConditionCount(node){return (node.conditions||[]).reduce((total,child)=>total+(Array.isArray(child.conditions)?screenConditionCount(child):1),0)}
function loadScreenVisualTree(raw){try{const convert=node=>Array.isArray(node.conditions)?{uid:++screenTreeUid,logic:node.logic,conditions:node.conditions.map(convert)}:{uid:++screenTreeUid,field:node.field,operator:node.operator,value:node.value};screenVisualRoot=raw?convert(raw):{uid:++screenTreeUid,logic:"and",conditions:[]};$("screenLogic").value=screenVisualRoot.logic||"and";renderScreenVisualBuilder();syncScreenVisualJson()}catch(error){$("screenSummary").textContent="无法载入可视化条件树："+error.message}}
$("screenAddCondition").addEventListener("click",()=>{if(screenVisualRoot.conditions.length>=20||screenConditionCount(screenVisualRoot)>=40){$("screenSummary").textContent="条件数量已达到服务端限制。";return}screenVisualRoot.conditions.push(newScreenCondition());renderScreenVisualBuilder();syncScreenVisualJson()});
$("screenAddGroup").addEventListener("click",()=>{if(screenVisualRoot.conditions.length>=20||screenConditionCount(screenVisualRoot)>=40){$("screenSummary").textContent="条件数量已达到服务端限制。";return}screenVisualRoot.conditions.push({uid:++screenTreeUid,logic:"and",conditions:[newScreenCondition()]});renderScreenVisualBuilder();syncScreenVisualJson()});
$("screenClearVisual").addEventListener("click",()=>{screenVisualRoot={uid:++screenTreeUid,logic:$("screenLogic").value==="or"?"or":"and",conditions:[]};renderScreenVisualBuilder();syncScreenVisualJson();$("screenSummary").textContent="可视化条件树已清空；其他筛选项保持不变。"});
$("screenVisualApply").addEventListener("click",()=>{syncScreenVisualJson();$("screenSummary").textContent="可视化条件已同步到扫描条件；请执行筛选以验证服务端规则。"});$("screenConditionGroups").addEventListener("change",()=>{try{const raw=$("screenConditionGroups").value.trim();loadScreenVisualTree(raw?JSON.parse(raw):null)}catch(error){$("screenSummary").textContent="高级 JSON 无法解析："+error.message}});
$("screenLogic").addEventListener("change",()=>{screenVisualRoot.logic=$("screenLogic").value;syncScreenVisualJson()});
renderScreenVisualBuilder();
function currentScreenerCriteria(){if(!syncScreenVisualJson())throw new Error(screenVisualError||"选股条件无效");const criteria={source:"baostock",adjust_type:"qfq",logic:$("screenLogic").value,exclude_st:true,limit:100};const nested=$("screenConditionGroups").value.trim();if(nested)criteria.condition_groups=JSON.parse(nested);const fields=[["market","screenMarket"],["industry","screenIndustry"],["min_price","screenMinPrice"],["max_price","screenMaxPrice"],["min_pct_chg","screenMinPct"],["max_pct_chg","screenMaxPct"],["min_roe","screenMinRoe"],["min_revenue_growth","screenMinRevenue"],["min_profit_growth","screenMinProfit"],["max_debt_ratio","screenMaxDebt"]];fields.forEach(([key,id])=>{const value=$(id).value.trim();if(value)criteria[key]=["min_price","max_price","min_pct_chg","max_pct_chg","min_roe","min_revenue_growth","min_profit_growth","max_debt_ratio"].includes(key)?Number(value):value});return criteria}
async function loadSavedScans(){try{const data=await watchApi("/api/v1/research/screener/saved");$("screenSavedList").innerHTML='<option value="">加载已保存方案</option>'+(data.items||[]).map(item=>'<option value="'+esc(item.id)+'">'+esc(item.name)+'</option>').join("");}catch(error){$("screenSummary").textContent="读取已保存选股方案失败："+error.message}}
$("screenSave").addEventListener("click",async()=>{const name=$("screenSavedName").value.trim();if(!name){$("screenSummary").textContent="请填写方案名称。";return}try{const result=await watchApi("/api/v1/research/screener/saved",{method:"POST",body:JSON.stringify({name,criteria:currentScreenerCriteria()})});$("screenSummary").textContent="已保存选股方案："+result.name;await loadSavedScans()}catch(error){$("screenSummary").textContent=error.message}});
$("screenSavedLoad").addEventListener("click",async()=>{const id=$("screenSavedList").value;if(!id)return;try{const data=await watchApi("/api/v1/research/screener/saved");const item=(data.items||[]).find(x=>x.id===id);if(!item)throw new Error("方案不存在");const c=item.criteria||{};const mapping={market:"screenMarket",industry:"screenIndustry",min_price:"screenMinPrice",max_price:"screenMaxPrice",min_pct_chg:"screenMinPct",max_pct_chg:"screenMaxPct",min_roe:"screenMinRoe",min_revenue_growth:"screenMinRevenue",min_profit_growth:"screenMinProfit",max_debt_ratio:"screenMaxDebt"};Object.entries(mapping).forEach(([key,id])=>$(id).value=c[key]??"");$("screenLogic").value=c.logic==="or"?"or":"and";$("screenConditionGroups").value=c.condition_groups?JSON.stringify(c.condition_groups,null,2):"";$("screenSummary").textContent="已加载方案："+item.name+"；点击执行筛选以获取当前实时质量门禁结果。"}catch(error){$("screenSummary").textContent=error.message}});
$("screenSavedRename").addEventListener("click",async()=>{const id=$("screenSavedList").value;if(!id)return;const name=prompt("请输入新的方案名称：");if(!name||!name.trim())return;try{const data=await watchApi("/api/v1/research/screener/saved");const item=(data.items||[]).find(x=>x.id===id);if(!item)throw new Error("方案不存在");await watchApi("/api/v1/research/screener/saved/"+encodeURIComponent(id),{method:"PATCH",body:JSON.stringify({name:name.trim(),criteria:item.criteria||{}})});$("screenSummary").textContent="已重命名选股方案。";await loadSavedScans();$("screenSavedList").value=id}catch(error){$("screenSummary").textContent=error.message}});
$("screenSavedCopy").addEventListener("click",async()=>{const id=$("screenSavedList").value;if(!id)return;const name=prompt("请输入复制后的方案名称：");if(!name||!name.trim())return;try{const result=await watchApi("/api/v1/research/screener/saved/"+encodeURIComponent(id)+"/copy",{method:"POST",body:JSON.stringify({name:name.trim()})});$("screenSummary").textContent="已复制方案："+result.name;await loadSavedScans();$("screenSavedList").value=result.id}catch(error){$("screenSummary").textContent=error.message}});
$("screenSavedDelete").addEventListener("click",async()=>{const id=$("screenSavedList").value;if(!id)return;try{await watchApi("/api/v1/research/screener/saved/"+encodeURIComponent(id),{method:"DELETE"});$("screenSummary").textContent="已删除保存方案。";await loadSavedScans()}catch(error){$("screenSummary").textContent=error.message}});
loadSavedScans();
async function loadScreenHistoryDetail(runId){
 try{
  const item=await watchApi("/api/v1/research/screener/history/"+encodeURIComponent(runId));
  const rows=item.results||[];
  $("screenHistoryDetail").hidden=false;
  $("screenHistoryDetail").innerHTML='<h3>历史结果快照</h3><p class="muted">'+esc(item.scanned_at)+' · '+esc(item.source)+' / '+esc(item.adjust_type)+' · '+esc(item.quality_policy)+' · '+esc(item.financial_pit_policy)+'</p><p class="muted">条件：'+esc(JSON.stringify(item.criteria||{}))+'</p>'+(rows.length?'<div style="overflow:auto"><table><thead><tr><th>代码</th><th>名称</th><th>行情日期</th><th>收盘价</th><th>涨跌幅</th><th>PE/PB</th><th>ROE</th><th>营收/利润增长</th><th>负债率</th></tr></thead><tbody>'+rows.map(x=>'<tr><td>'+esc(x.code)+'</td><td>'+esc(x.name)+'</td><td>'+esc(x.trade_date)+'</td><td>'+fmt(x.close)+'</td><td>'+fmt(x.pct_chg)+'%</td><td>'+fmt(x.pe_ttm)+' / '+fmt(x.pb_mrq)+'</td><td>'+fmt(x.roe)+'</td><td>'+fmt(x.revenue_growth)+' / '+fmt(x.profit_growth)+'</td><td>'+fmt(x.debt_to_assets)+'</td></tr>').join("")+'</tbody></table></div>':'<p class="muted">本次扫描没有命中股票。</p>');
 }catch(error){$("screenHistoryDetail").hidden=false;$("screenHistoryDetail").textContent="读取历史结果失败："+error.message}
}
$("screenHistoryLoad").addEventListener("click",async()=>{try{const data=await watchApi("/api/v1/research/screener/history?limit=50");const items=data.items||[];$("screenHistory").innerHTML=items.length?'<table><thead><tr><th>扫描时间</th><th>命中数</th><th>数据源/复权</th><th>条件逻辑</th><th>命中代码快照</th><th>操作</th></tr></thead><tbody>'+items.map(item=>'<tr><td>'+esc(item.scanned_at)+'</td><td>'+esc(item.result_count)+'</td><td>'+esc(item.source)+' / '+esc(item.adjust_type)+'</td><td>'+esc((item.criteria||{}).logic||"and")+'</td><td>'+esc((item.matched_codes||[]).join(", "))+'</td><td><button class="action" data-screen-history-id="'+esc(item.id)+'">查看结果</button></td></tr>').join("")+'</tbody></table>':'暂无扫描历史';$("screenHistoryDetail").hidden=true;$("screenHistory").querySelectorAll("[data-screen-history-id]").forEach(button=>button.addEventListener("click",()=>loadScreenHistoryDetail(button.getAttribute("data-screen-history-id"))))}catch(error){$("screenHistory").textContent="读取扫描历史失败："+error.message}});
$("screenRun").addEventListener("click",async()=>{let criteria;try{criteria=currentScreenerCriteria()}catch(error){$("screenSummary").textContent="嵌套条件 JSON 格式错误："+error.message;return}const params=new URLSearchParams(Object.entries(criteria).map(([key,value])=>[key,key==="condition_groups"?JSON.stringify(value):String(value)]));const fields=[["market","screenMarket"],["industry","screenIndustry"],["min_price","screenMinPrice"],["max_price","screenMaxPrice"],["min_pct_chg","screenMinPct"],["max_pct_chg","screenMaxPct"],["min_roe","screenMinRoe"],["min_revenue_growth","screenMinRevenue"],["min_profit_growth","screenMinProfit"],["max_debt_ratio","screenMaxDebt"]];$("screenSummary").textContent="正在执行质量与 PIT 门禁筛选…";try{const response=await fetch("/api/v1/research/screener?"+params.toString(),{credentials:"same-origin"});const data=await response.json();if(!response.ok)throw new Error(data.detail||"筛选失败");$("screenSummary").textContent="命中 "+data.items.length+" 只 · "+data.source+"/"+data.adjust_type+" · "+data.quality_policy+" · "+data.financial_pit_policy+" · 组合："+(data.condition_logic||"and").toUpperCase();$("screenRows").innerHTML=data.items.length?data.items.map(x=>'<tr><td>'+esc(x.code)+'</td><td>'+esc(x.name)+'</td><td>'+esc(x.market)+' / '+esc(x.industry||"—")+'</td><td>'+esc(x.trade_date)+'</td><td class="num">'+fmt(x.close)+'</td><td class="num">'+fmt(x.pct_chg)+'%</td><td class="num">'+fmt(x.pe_ttm)+' / '+fmt(x.pb_mrq)+'</td><td class="num">'+fmt(x.roe)+'</td><td class="num">'+fmt(x.revenue_growth)+' / '+fmt(x.profit_growth)+'</td><td class="num">'+fmt(x.debt_to_assets)+'</td><td><span class="tag">质量通过</span></td></tr>').join(""):'<tr><td colspan="11" class="empty">没有符合条件且通过质量审计的股票。</td></tr>'}catch(error){$("screenSummary").textContent=error.message;$("screenRows").innerHTML='<tr><td colspan="11" class="empty">筛选失败，请检查参数后重试。</td></tr>'}});
let editingResearchNoteId=null;
let editingResearchNoteVersion=null;
let editingResearchNoteEvidence=[];
function resetResearchNoteEditor(){
 editingResearchNoteId=null;editingResearchNoteVersion=null;editingResearchNoteEvidence=[];
 $("researchNoteTitle").value="";$("researchNoteBody").value="";
 $("researchNoteTags").value="";$("researchNoteEvidence").value="";
 $("researchNoteCancel").hidden=true;$("researchNoteSave").textContent="保存笔记";
}
async function loadResearchNotes(){
 const code=$("researchCode").value.trim();if(!code){$("researchNotesMessage").textContent="请先填写股票代码。";return}
 $("researchNotesMessage").textContent="正在加载本人研究笔记…";
 const list=$("researchNotesList");list.replaceChildren();
 try{
  const data=await watchApi("/api/v1/research/notes?code="+encodeURIComponent(code));
  if(!data.items.length){$("researchNotesMessage").textContent="当前股票暂无研究笔记。";return}
  for(const note of data.items){
   const card=document.createElement("article");card.className="card";
   const heading=document.createElement("strong");heading.textContent=note.title;card.appendChild(heading);
   const meta=document.createElement("div");meta.className="muted";
   meta.textContent=(note.tags||[]).join(" · ")+" · 创建于 "+(note.created_at||"未知")+" · 更新于 "+(note.updated_at||"未知");card.appendChild(meta);
   const body=document.createElement("p");body.style.whiteSpace="pre-wrap";body.textContent=note.body;card.appendChild(body);
   const evidence=document.createElement("div");evidence.className="grid";evidence.style.display="grid";evidence.style.gap="5px";
   const evidenceTitle=document.createElement("strong");evidenceTitle.textContent="证据引用（用户提供，未独立核验）";evidence.appendChild(evidenceTitle);
   if(Array.isArray(note.evidence)&&note.evidence.length){
    for(const item of note.evidence){
     const row=document.createElement("div");row.className="muted";
     const parsed=(()=>{try{return new URL(item.url)}catch(_){return null}})();
     if(parsed&&["http:","https:"].includes(parsed.protocol)){
      const link=document.createElement("a");link.href=parsed.href;link.target="_blank";link.rel="noopener noreferrer";link.textContent=item.label||parsed.href;row.appendChild(link);
     }else{const invalid=document.createElement("span");invalid.textContent=(item.label||"无效证据链接")+"（链接格式无效）";row.appendChild(invalid)}
     const detail=document.createElement("span");detail.textContent=" · 来源："+(item.source||"未注明")+(item.observed_at?" · 观察时间："+item.observed_at:"");row.appendChild(detail);
     evidence.appendChild(row);
    }
   }else{const empty=document.createElement("span");empty.className="muted";empty.textContent="暂无证据链接。";evidence.appendChild(empty)}
   card.appendChild(evidence);
   const actions=document.createElement("div"),edit=document.createElement("button"),archive=document.createElement("button");
   edit.type="button";edit.className="action";edit.textContent="编辑";
   edit.addEventListener("click",()=>{
    editingResearchNoteId=note.id;editingResearchNoteVersion=Number(note.version)||null;editingResearchNoteEvidence=Array.isArray(note.evidence)?note.evidence.map(item=>({...item})):[];$("researchNoteTitle").value=note.title;$("researchNoteBody").value=note.body;
    $("researchNoteTags").value=(note.tags||[]).join(",");
    $("researchNoteEvidence").value=(note.evidence||[]).map(item=>item.url).join("\n");
    $("researchNoteCancel").hidden=false;$("researchNoteSave").textContent="保存修改";
    $("researchNotesMessage").textContent="正在编辑笔记 "+note.id;
   });actions.appendChild(edit);
   archive.type="button";archive.className="action";archive.textContent="归档笔记";
   archive.addEventListener("click",async()=>{
    archive.disabled=true;
    try{
     await watchApi("/api/v1/research/notes/"+encodeURIComponent(note.id),{method:"DELETE"});
     if(editingResearchNoteId===note.id)resetResearchNoteEditor();
     await loadResearchNotes();
    }catch(error){archive.disabled=false;$("researchNotesMessage").textContent=error.message}
   });actions.appendChild(archive);card.appendChild(actions);list.appendChild(card);
  }
  $("researchNotesMessage").textContent="已加载 "+data.items.length+" 条本人研究笔记；证据链接可直接打开，用户提供的证据未被标记为独立核验。";
 }catch(error){$("researchNotesMessage").textContent="研究笔记加载失败："+error.message}
}
async function saveResearchNote(){
 const code=$("researchCode").value.trim(),title=$("researchNoteTitle").value.trim(),body=$("researchNoteBody").value;
 if(!code||!title||!body.trim()){$("researchNotesMessage").textContent="请填写股票代码、标题和正文。";return}
 const evidence=$("researchNoteEvidence").value.split(/\r?\n/).map(value=>value.trim()).filter(Boolean).map(url=>{const previous=editingResearchNoteEvidence.find(item=>item.url===url);return previous?{...previous}:{label:url,url,source:"user_reference"}});
 const saveButton=$("researchNoteSave");saveButton.disabled=true;
 try{
  const payload={code,title,body,tags:$("researchNoteTags").value.split(",").map(x=>x.trim()).filter(Boolean),evidence};
  const result=editingResearchNoteId?await watchApi("/api/v1/research/notes/"+encodeURIComponent(editingResearchNoteId),{method:"PATCH",body:JSON.stringify({title,body,tags:payload.tags,evidence,expected_version:editingResearchNoteVersion})}):await watchApi("/api/v1/research/notes",{method:"POST",body:JSON.stringify(payload)});
  resetResearchNoteEditor();
  $("researchNotesMessage").textContent="笔记已保存："+result.id;await loadResearchNotes();
 }catch(error){
  if(error.status===409){$("researchNotesMessage").textContent="保存冲突：这条笔记已在其他位置更新。当前编辑内容仍保留在编辑器中；请先复制未保存内容，再点击“加载笔记”并重新打开最新版本后合并修改。"}
  else{$("researchNotesMessage").textContent="笔记保存失败："+error.message}
 }
 finally{saveButton.disabled=false}
}

async function loadResearchPublicEvents(){
 const code=$("researchCode").value.trim();
 if(!code){$("researchEventsMeta").textContent="请先填写股票代码。";return}
 const params=new URLSearchParams();
 if($("researchEventType").value)params.set("event_type",$("researchEventType").value);
 if($("researchEventQuality").value)params.set("quality_status",$("researchEventQuality").value);
 if($("researchEventLimit").value)params.set("limit",$("researchEventLimit").value);
 const asOf=$("researchEventAsOf").value;
 if(asOf)params.set("as_of",asOf.replace("T"," ")+":00");
 $("researchEventsMeta").textContent="正在读取已持久化的公告与公司行为…";
 $("researchEventsRows").replaceChildren();
 try{
  const data=await watchApi("/api/v1/stocks/"+encodeURIComponent(code)+"/public-events?"+params.toString());
  $("researchEventsMeta").textContent="截止 "+data.as_of+" · 共 "+data.total_records+" 条，显示 "+data.returned_records+" 条 · 来源覆盖："+(data.coverage_complete?"已证明完整":"尚未证明完整");
  for(const item of (data.items||[])){
   const card=document.createElement("article");card.className="card";
   const heading=document.createElement("strong");heading.textContent=item.title;card.appendChild(heading);
   const meta=document.createElement("div");meta.className="muted";
   meta.textContent="类型："+item.event_type+" · 质量："+item.quality_status+" · 来源："+item.source;
   card.appendChild(meta);
   const times=document.createElement("div");times.className="muted";
   times.textContent="发布时间："+item.published_at+" · 可用时间："+item.available_at+" · 生效时间："+(item.effective_at||"未提供")+" · 首次采集："+(item.collected_at||"未知");
   card.appendChild(times);
   if(item.summary){const summary=document.createElement("p");summary.textContent=item.summary;card.appendChild(summary)}
   const source=document.createElement("a");source.href=item.source_url;source.target="_blank";source.rel="noopener noreferrer";source.textContent="打开公告详情页";card.appendChild(source);
   if(item.document_url && item.document_url.startsWith("https://static.cninfo.com.cn/")){
    const documentLink=document.createElement("a");documentLink.href=item.document_url;documentLink.target="_blank";documentLink.rel="noopener noreferrer";documentLink.textContent="在线查看 PDF 原文";documentLink.style.marginLeft="12px";card.appendChild(documentLink);
   }
   const hash=document.createElement("div");hash.className="muted";hash.textContent="来源事件 ID："+item.source_event_id+" · SHA-256："+item.content_sha256;card.appendChild(hash);
   $("researchEventsRows").appendChild(card);
  }
  if(!(data.items||[]).length)$("researchEventsRows").textContent="当前时点没有已持久化记录。该结果不代表没有公告或公司行为。";
 }catch(error){
  $("researchEventsMeta").textContent="公告与公司行为查询失败："+error.message;
  $("researchEventsRows").textContent="未能取得记录；不能据此认定不存在相关事件。";
 }
}
async function loadResearchRiskInformation(){
 const code=$("researchCode").value.trim();
 if(!code){$("researchRiskMeta").textContent="请先填写股票代码。";return}
 $("researchRiskMeta").textContent="正在读取已持久化的风险证据…";$("researchRiskRows").replaceChildren();
 try{
  const data=await watchApi("/api/v1/stocks/"+encodeURIComponent(code)+"/risk-information");
  $("researchRiskMeta").textContent="数据截止："+(data.as_of||"无可用日线")+" · 来源："+(data.data_source||"无")+" · 质量状态："+(data.quality_status||"unknown")+" · "+(data.complete?"已返回支持范围内的完整信息":"存在未知或不支持的风险类别，不能视为无风险");
  const labels={delisted:"退市状态",listing_status:"上市状态",market_data_quality:"行情质量",st:"ST 状态",suspension:"停牌状态",major_abnormal_events:"重大异常事件/公告"};
  for(const risk of (data.risks||[])){
   const card=document.createElement("div");card.className="notice";
   const title=document.createElement("strong");title.textContent=(labels[risk.code]||risk.code)+" · "+(risk.severity||"unknown");card.appendChild(title);
   const detail=document.createElement("div");detail.className="muted";detail.textContent="状态："+(risk.status||"unknown")+" · 证据："+(risk.source||"无")+(risk.trade_date?" · 日期："+risk.trade_date:"")+(risk.detail?" · "+risk.detail:"");card.appendChild(detail);
   if(Array.isArray(risk.known_events)&&risk.known_events.length){
    const events=document.createElement("div");events.className="grid";events.style.display="grid";events.style.gap="6px";
    for(const event of risk.known_events){
     const item=document.createElement("div");item.className="muted";
     const heading=document.createElement("strong");heading.textContent=(event.title||"未命名公告")+" · "+(event.event_type||"unknown");item.appendChild(heading);
     const timing=document.createElement("div");timing.textContent="发布时间："+(event.published_at||"未知")+" · 可用时间："+(event.available_at||"未知")+" · 首次采集："+(event.collected_at||"未知")+" · 质量："+(event.quality_status||"unknown");item.appendChild(timing);
     if(event.summary){const summary=document.createElement("div");summary.textContent=event.summary;item.appendChild(summary)}
     if(typeof event.source_url==="string"&&event.source_url.startsWith("https://")){const link=document.createElement("a");link.href=event.source_url;link.target="_blank";link.rel="noopener noreferrer";link.textContent="打开公告详情";item.appendChild(link)}
     if(typeof event.document_url==="string"&&event.document_url.startsWith("https://static.cninfo.com.cn/")){const link=document.createElement("a");link.href=event.document_url;link.target="_blank";link.rel="noopener noreferrer";link.textContent="在线查看 PDF";link.style.marginLeft="10px";item.appendChild(link)}
     events.appendChild(item);
    }
    card.appendChild(events);
   }
   $("researchRiskRows").appendChild(card);
  }
  if(!(data.risks||[]).length)$("researchRiskRows").textContent="接口未返回风险条目。";
 }catch(error){$("researchRiskMeta").textContent="风险信息查询失败："+error.message;$("researchRiskRows").textContent="未能取得风险证据；不能据此认定无风险。"}
}
async function loadResearchIndicators(){
 const code=$("researchCode").value.trim();
 if(!code){$("researchMessage").textContent="请填写股票代码。";return}
 $("researchIndicatorMeta").textContent="正在读取质量通过的行情并计算指标…";
 $("researchIndicatorRows").innerHTML='<tr><td colspan="2" class="empty">正在加载…</td></tr>';
 $("researchValuationMeta").textContent="正在读取估值与行情快照…";
 $("researchValuationRows").innerHTML='<tr><td colspan="2" class="empty">正在加载…</td></tr>';
 try{
  const query=new URLSearchParams({adjust_type:$("researchAdjustType").value,limit:$("researchIndicatorLimit").value});const data=await watchApi("/api/v1/stocks/"+encodeURIComponent(code)+"/indicators?"+query.toString());
  const entries=Object.entries(data.indicators||{});
  $("researchIndicatorRows").innerHTML=entries.length?entries.map(([name,value])=>'<tr><td>'+esc(name)+'</td><td class="num">'+esc(value??"—")+'</td></tr>').join(""):'<tr><td colspan="2" class="empty">暂无技术指标数据</td></tr>';
  const snapshot=data.market_snapshot||{};
  const st=snapshot.is_st===1||snapshot.is_st===true?"是":snapshot.is_st===0||snapshot.is_st===false?"否":"未知";
  const units=data.field_units||{};
  const valuation=[["收盘价（"+(units.price||"单位未核实")+"）",snapshot.close],["涨跌幅（"+(units.pct_chg||"单位未核实")+"）",snapshot.pct_chg],["成交量（"+(units.volume||"单位未核实")+"）",snapshot.volume],["成交额（"+(units.amount||"单位未核实")+"）",snapshot.amount],["换手率（"+(units.turnover||"单位未核实")+"）",snapshot.turn],["市盈率 PE (TTM, 倍)",snapshot.pe_ttm],["市净率 PB (MRQ, 倍)",snapshot.pb_mrq],["市销率 PS (TTM, 倍)",snapshot.ps_ttm],["市现率 PCF (TTM, 倍)",snapshot.pcf_ncf_ttm],["ST 标记",st]];
  $("researchValuationRows").innerHTML=valuation.map(([label,value])=>'<tr><td>'+esc(label)+'</td><td class="num">'+esc(value??"—")+'</td></tr>').join("");
  const freshness=data.freshness||{};
  const freshnessLabel=freshness.status==="current"?"与已同步交易日历一致":freshness.status==="stale"?"落后于已同步的最近交易日":freshness.status==="calendar_conflict"?"交易日历与行情日期冲突":"交易日历覆盖不足，无法判定";
  const params=Object.entries(data.indicator_parameters||{}).map(([name,value])=>name+"("+Object.entries(value).filter(([key])=>key!=="formula").map(([key,val])=>key+"="+(Array.isArray(val)?val.join("/"):val)).join(",")+")").join("；");
  const outputUnits=Object.entries(data.indicator_output_units||{}).map(([key,value])=>key+"="+value).join("；");
  $("researchIndicatorMeta").textContent="股票："+code+" · 计算区间："+(data.history_start_date||"—")+" 至 "+(data.history_end_date||data.trade_date||"—")+" · 使用 "+(data.history_rows??"—")+" 条质量通过行情 · 来源："+(data.source||"未知")+" · 复权："+(data.adjustment_semantics||data.adjust_type||"未知")+" · 新鲜度："+freshnessLabel+"（最近行情 "+(freshness.latest_persisted_trade_date||"—")+" / 预期交易日 "+(freshness.expected_latest_trade_date||"—")+"） · 指标参数："+params+" · 输出单位："+outputUnits;
  const units=data.field_units||{};
  $("researchValuationMeta").textContent="行情日期："+(data.trade_date||"—")+" · 来源："+(data.source||"未知")+" · 价格："+(units.price||"单位未核实")+" · 成交量："+(units.volume||"单位未核实")+" · 成交额："+(units.amount||"单位未核实")+" · 换手率："+(units.turnover||"单位未核实")+" · 采集时间："+(data.collected_at||"来源未提供")+" · 质量："+(data.quality_status||"unknown");
  $("researchMessage").textContent="技术指标及估值快照查询完成。";
 }catch(error){
  $("researchIndicatorMeta").textContent="查询失败；仅质量审计明确通过的行情可用于指标计算。";
  $("researchIndicatorRows").innerHTML='<tr><td colspan="2" class="empty">'+esc(error.message)+'</td></tr>';
  $("researchValuationMeta").textContent="估值快照不可用。";
  $("researchValuationRows").innerHTML='<tr><td colspan="2" class="empty">没有可展示的质量通过行情快照。</td></tr>';
  $("researchMessage").textContent="技术指标/估值查询失败："+error.message;
 }
}
async function loadResearchFundamentals(){
 const code=$("researchCode").value.trim();
 if(!code){$("researchMessage").textContent="请填写股票代码。";return}
 const asOf=$("researchFundamentalAsOf").value;
 const params=new URLSearchParams();if(asOf)params.set("as_of",asOf);
 $("researchFundamentalMeta").textContent="正在读取财务快照及 PIT 截止信息…";
 $("researchFundamentalRows").innerHTML='<tr><td colspan="2" class="empty">正在加载…</td></tr>';
 try{
  const data=await watchApi("/api/v1/stocks/"+encodeURIComponent(code)+"/fundamentals"+(params.toString()?"?"+params.toString():""));
  if(!data.available){
   $("researchFundamentalMeta").textContent="截止 "+(data.as_of_date||"—")+" 没有可用财务快照。";
   $("researchFundamentalRows").innerHTML='<tr><td colspan="2" class="empty">暂无数据，不以估算值补齐。</td></tr>';
   $("researchMessage").textContent=data.note||"暂无已采集财务数据。";return;
  }
  const labels={roe:"ROE",debt_to_assets:"资产负债率",revenue_growth:"营业收入同比",profit_growth:"归母净利润同比",gross_margin:"毛利率",current_ratio:"流动比率",quick_ratio:"速动比率",operating_cashflow_to_revenue:"经营现金流/营收",eps:"每股收益",bps:"每股净资产",total_revenue:"营业总收入",net_profit_parent:"归母净利润",total_assets:"总资产",total_liabilities:"总负债"};
  $("researchFundamentalMeta").textContent="PIT 截止日期："+(data.as_of_date||"—")+" · 报告期："+data.items.report_period+" · 公告日期："+data.items.ann_date+" · 采集时间："+(data.items.collected_at||"来源未提供")+" · 来源："+data.source+" · 可用时间规则："+(data.availability_rule||"announcement_date_strictly_before_as_of_date")+" · 公告时间粒度："+(data.availability_granularity||"date_only")+"；"+(data.field_unit_note||"财务字段单位按来源契约展示");
  const units=data.field_units||{};
  $("researchFundamentalRows").innerHTML=Object.entries(labels).map(([key,label])=>'<tr><td>'+label+'（'+(units[key]||"单位未核实")+'）</td><td class="num">'+esc(data.items[key]??"—")+'</td></tr>').join("");
  $("researchMessage").textContent=data.note||"财务快照查询完成。";
 }catch(error){
  $("researchFundamentalMeta").textContent="财务来源/时间元数据不可用；当前结果已清空，避免显示上次查询数据。";
  $("researchFundamentalRows").innerHTML='<tr><td colspan="2" class="empty">'+esc(error.message)+'</td></tr>';
  $("researchMessage").textContent="财务查询失败："+error.message;
 }
}

async function loadAllResearchPanels(){
 const code=$("researchCode").value.trim();
 if(!code){$("researchMessage").textContent="请先填写股票代码。";return}
 const button=$("researchLoadAll");button.disabled=true;
 $("researchMessage").textContent="正在并行读取行情/估值、财务、资金流、公告、风险和本人研究笔记…";
 try{
  await Promise.allSettled([
   loadResearchIndicators(),
   loadResearchFundamentals(),
   loadResearchMoneyFlow(),
   loadResearchPublicEvents(),
   loadResearchRiskInformation(),
   loadResearchNotes()
  ]);
  $("researchMessage").textContent="全部研究分区已完成读取尝试；请分别查看各分区状态，任何缺失/失败均未用估算数据补齐。";
 }finally{button.disabled=false}
}
$("researchNotesLoad").addEventListener("click",loadResearchNotes);\n$("researchLoadAll").addEventListener("click",loadAllResearchPanels);\n$("researchNoteSave").addEventListener("click",saveResearchNote);
$("researchNoteCancel").addEventListener("click",()=>{resetResearchNoteEditor();$("researchNotesMessage").textContent="已取消编辑。"});\n$("researchEventsLoad").addEventListener("click",loadResearchPublicEvents);
$("researchRiskLoad").addEventListener("click",loadResearchRiskInformation);
$("researchIndicators").addEventListener("click",loadResearchIndicators);
$("researchOpenChart").addEventListener("click",()=>{const code=$("researchCode").value.trim();if(!code){$("researchMessage").textContent="请先填写股票代码。";return}$("chartCode").value=code;$("chartAdjust").value=$("researchAdjustType").value;const chartNav=$("nav").querySelector('button[data-page="charts"]');if(chartNav)chartNav.click();$("chartLoad").click();});
async function loadResearchMoneyFlow(){const code=$("researchCode").value.trim();if(!code){$("researchMessage").textContent="请填写股票代码。";return}const body=$("researchMoneyFlowRows");body.innerHTML='<tr><td colspan="7" class="empty">正在读取资金流…</td></tr>';try{const data=await watchApi("/api/v1/stocks/"+encodeURIComponent(code)+"/money-flow?page=1&page_size=20");const net=(buy,sell)=>buy==null||sell==null?"—":fmt(Number(buy)-Number(sell));body.innerHTML=(data.items||[]).length?data.items.map(item=>'<tr><td>'+esc(item.trade_date)+'</td><td class="num">'+net(item.buy_small_amount,item.sell_small_amount)+'</td><td class="num">'+net(item.buy_medium_amount,item.sell_medium_amount)+'</td><td class="num">'+net(item.buy_large_amount,item.sell_large_amount)+'</td><td class="num">'+net(item.buy_extra_large_amount,item.sell_extra_large_amount)+'</td><td class="num">'+esc(item.net_amount??"—")+'</td><td>'+esc(item.collected_at||"—")+'</td></tr>').join(""):'<tr><td colspan="7" class="empty">当前股票暂无已采集资金流记录；这不代表资金流为零。</td></tr>';$("researchMoneyFlowMeta").textContent="来源："+(data.provider||data.source||"未知")+" · 金额单位："+(data.amount_unit_label||"未核实")+" · "+(data.metric_semantics||"供应商分档金额字段")+" · 分类："+Object.values(data.tier_classification||{}).join("；")+" · "+(data.tier_net_semantics||"分档差额语义未提供")+" · "+(data.net_to_gross_ratio_semantics||"不计算自定义比例")+" · 共 "+(data.total??0)+" 条记录；分页显示最近 20 条。";$("researchMessage").textContent="资金流读取完成。"}catch(error){body.innerHTML='<tr><td colspan="7" class="empty">'+esc(error.message)+'</td></tr>';$("researchMoneyFlowMeta").textContent="资金流来源或权限不可用；未以估算值补齐。";$("researchMessage").textContent="资金流读取失败："+error.message}}\n$("researchFundamentals").addEventListener("click",loadResearchFundamentals);\n$("researchMoneyFlowLoad").addEventListener("click",loadResearchMoneyFlow);
$("modelComparisonLoad").addEventListener("click",async()=>{const runId=Number($("modelComparisonRunId").value);const throughDate=$("modelComparisonThroughDate").value;if(!Number.isSafeInteger(runId)||runId<=0||!throughDate){$("modelComparisonResult").textContent="请输入有效的 comparison run ID 和统计截止交易日。";return}$("modelComparisonResult").textContent="正在校验账户归属并重建同期对照指标…";try{const params=new URLSearchParams({through_trade_date:throughDate});const result=await watchApi("/api/v1/models/stock-pool/paired-comparisons/"+encodeURIComponent(runId)+"/metrics?"+params.toString());const c=result.candidate_metrics||{};const i=result.incumbent_metrics||{};const g=result.relative_gate||{};const pct=v=>Number.isFinite(Number(v))?(Number(v)*100).toFixed(2)+"%":"—";const num=v=>Number.isFinite(Number(v))?Number(v).toFixed(4):"—";$("modelComparisonResult").textContent=["同期观察："+(g.observation_days??"—")+" 个交易日（"+(g.first_trade_date??"—")+" 至 "+(g.last_trade_date??result.through_trade_date??"—")+")","对照门禁："+(g.passed===true?"通过":g.passed===false?"未通过":"未形成结论"),"退化项："+((g.regressions||[]).join("、")||"无"),"","指标                 Candidate       Champion","净收益               "+pct(c.net_return)+"       "+pct(i.net_return),"Sharpe               "+num(c.sharpe_ratio)+"       "+num(i.sharpe_ratio),"最大回撤             "+pct(c.max_drawdown)+"       "+pct(i.max_drawdown),"","统计截止："+(result.through_trade_date||"—"),"比较策略："+(g.comparison_policy||"—")].join("\\n")}catch(error){$("modelComparisonResult").textContent=error.message}});$("modelLifecycleRefresh").addEventListener("click",async()=>{const poolId=$("modelPoolId").value.trim();if(!poolId){$("modelLifecycleSummary").textContent="请输入股票池模型 ID。";return}const params=new URLSearchParams({pool_id:poolId,horizon:$("modelHorizon").value,limit:"20"});$("modelLifecycleSummary").textContent="正在读取服务端生命周期记录…";try{const data=await watchApi("/api/v1/models/stock-pool/lifecycle?"+params.toString());const pairParams=new URLSearchParams({pool_id:poolId,horizon:$("modelHorizon").value,limit:"20"});const pairData=await watchApi("/api/v1/models/stock-pool/paired-comparisons?"+pairParams.toString());$("modelComparisonRunId").innerHTML=(pairData.items||[]).length?pairData.items.map(x=>"<option value=\""+esc(x.id)+"\">#"+esc(x.id)+" · candidate "+esc(x.candidate_version_id)+" vs champion "+esc(x.incumbent_version_id)+" · "+esc(x.status)+"</option>").join(""):"<option value=\"\">暂无同期对照运行</option>";const state=data.lifecycle||{};$("modelChampion").textContent=state.champion_version_id??"暂无冠军";$("modelCandidate").textContent=state.candidate_version_id??"暂无候选";$("modelState").textContent=(state.rollout_state||"inactive")+" · lifecycle v"+(state.version??0);$("modelRolloutAccounts").textContent=(data.rollout_accounts||[]).map(x=>x.candidate_version_id+" · "+x.account_id+" · "+x.market_source+"/"+x.adjust_type).join("\\n")||"暂无绑定灰度账户";$("modelVersions").innerHTML=(data.versions||[]).length?data.versions.map(x=>'<tr><td>'+esc(x.id)+'</td><td>'+esc(x.model_version)+'</td><td>'+esc(x.state)+'</td><td class="num">'+esc(x.closed_trades)+'</td></tr>').join(""):'<tr><td colspan="4" class="empty">暂无模型版本</td></tr>';$("modelAudit").innerHTML=(data.audit||[]).length?data.audit.map(x=>'<tr><td>'+esc(x.created_at)+'</td><td>'+esc(x.action)+'</td><td>'+esc(x.from_version_id??"—")+'</td><td>'+esc(x.to_version_id??"—")+'</td><td>'+esc(x.reason??"—")+'</td></tr>').join(""):'<tr><td colspan="5" class="empty">暂无生命周期审计记录</td></tr>';$("modelLifecycleSummary").textContent="已读取 "+(data.versions||[]).length+" 个模型版本和 "+(data.audit||[]).length+" 条审计记录。"}catch(error){$("modelLifecycleSummary").textContent=error.message;$("modelVersions").innerHTML='<tr><td colspan="4" class="empty">查询失败</td></tr>'}});
async function loadModelTrainingTasks(){
 const body=$("modelTrainingTasks"),summary=$("modelTrainingTasksSummary");
 body.innerHTML='<tr><td colspan="7" class="empty">正在读取本人训练任务…</td></tr>';
 summary.textContent="正在读取当前账户训练任务…";
 try{
  const data=await watchApi("/api/v1/models/stock-pool/training-tasks?limit=100");
  const items=data.items||[];
  body.innerHTML=items.length?items.map(item=>{
   const integrity=[item.task_integrity,item.request_integrity,item.result_integrity].filter(Boolean).join(" / ")||"—";
   const stale=item.is_stale===true?" · 心跳 stale":"";
   const attempts=Number.isInteger(item.attempt_count)?item.attempt_count:0;
   const maxAttempts=Number.isInteger(item.max_attempts)?item.max_attempts:3;
   const status=String(item.status||"unknown")+stale+" · 尝试 "+attempts+"/"+maxAttempts+" · "+integrity;
   const range=String(item.start_date||"—")+" 至 "+String(item.end_date||"—");
   const sample=item.result&&item.result.feature_missingness?item.result.feature_missingness.sample_count:"—";
   const canInspect=item.status==="succeeded"&&item.result_integrity==="valid"&&item.task_integrity==="valid";
   const canCancel=(item.status==="queued"||item.status==="running")&&!item.cancel_requested;
   return '<tr><td>#'+esc(item.id)+'</td><td>'+esc(status)+(item.cancel_requested?' · 取消待处理':'')+'</td><td>'+esc(item.stock_pool_id)+'</td><td>'+esc(range)+'</td><td>'+esc(sample)+' / '+esc(item.heartbeat_at||"—")+'</td><td>'+(canInspect?'<button class="action" type="button" data-feature-task="'+esc(item.id)+'">查看缺失率</button>':'')+(canCancel?'<button class="action" type="button" data-cancel-task="'+esc(item.id)+'">请求取消</button>':'—')+'</td><td><button class="action" type="button" data-task-logs="'+esc(item.id)+'">查看日志</button></td></tr>';
  }).join(""):'<tr><td colspan="6" class="empty">暂无本人训练任务记录。</td></tr>';
  summary.textContent="读取 "+items.length+" 条本人任务记录；任务结果和完整性状态均来自服务端持久化数据。";
 }catch(error){
  body.innerHTML='<tr><td colspan="7" class="empty">训练任务读取失败：'+esc(error.message)+'</td></tr>';
  summary.textContent="本人训练任务暂不可用。";
 }
}
async function loadModelPredictionMonitoring(){
 const poolId=$("modelPoolId").value.trim(),horizon=$("modelHorizon").value;
 const summary=$("modelMonitoringSummary"),body=$("modelMonitoringRows");
 if(!/^[a-f0-9]{16}$/.test(poolId)){summary.textContent="请先输入有效的 16 位股票池模型 ID。";return}
 summary.textContent="正在读取真实推理监控记录…";
 body.innerHTML='<tr><td colspan="7" class="empty">正在读取…</td></tr>';
 try{
  const query=new URLSearchParams({pool_id:poolId,horizon:horizon,limit:"30"});
  const data=await watchApi("/api/v1/models/stock-pool/monitoring?"+query.toString());
  const items=data.items||[];
  body.innerHTML=items.length?items.map(item=>{
   const missing=item.feature_missingness||{},rates=missing.rates||{},drift=item.input_drift||{},dist=item.prediction_distribution||{},pd=item.prediction_drift||{};
   const missingText=Object.keys(rates).length?Object.entries(rates).map(pair=>pair[0]+":"+((Number(pair[1])*100).toFixed(1))+"%").join("；"):"未记录";
   const input=Number.isFinite(Number(drift.mean_absolute_shift))?Number(drift.mean_absolute_shift).toFixed(3):"未形成";
   const prediction=dist.mean!==null&&dist.mean!==undefined&&Number.isFinite(Number(dist.mean))?Number(dist.mean).toFixed(4):"无预测";
   const delta=pd.mean_probability_delta!==null&&pd.mean_probability_delta!==undefined&&Number.isFinite(Number(pd.mean_probability_delta))?Number(pd.mean_probability_delta).toFixed(4):"基线不足";
   return "<tr><td>"+esc(item.created_at||"—")+"</td><td>"+esc(item.model_version||"—")+"</td><td>"+esc(item.status)+(item.error_code?" · "+esc(item.error_code):"")+"</td><td>"+esc(missingText)+"</td><td>"+esc(input)+"</td><td>"+esc(prediction)+"</td><td>"+esc(delta)+"</td></tr>";
  }).join(""):'<tr><td colspan="7" class="empty">暂无真实推理请求记录；不会生成模拟监控数据。</td></tr>';
  summary.textContent="读取 "+items.length+" 条真实推理记录；漂移基线不足时不作判断。";
 }catch(error){summary.textContent="推理监控读取失败："+error.message;body.innerHTML='<tr><td colspan="7" class="empty">监控记录不可用。</td></tr>'}
}
$("modelMonitoringRefresh").addEventListener("click",loadModelPredictionMonitoring);
async function loadModelTrainingFeatures(taskId){
 const summary=$("modelFeatureSummary"),dataset=$("modelFeatureDataset"),body=$("modelFeatureRows");
 summary.textContent="正在读取任务 #"+taskId+" 的特征目录与数据集观测…";
 dataset.textContent="任务 #"+taskId;
 body.innerHTML='<tr><td colspan="6" class="empty">正在读取…</td></tr>';
 try{
  const data=await watchApi("/api/v1/models/stock-pool/features?training_task_id="+encodeURIComponent(taskId));
  const observation=data.dataset_observation||{};
  dataset.textContent="任务 #"+taskId+" · "+(observation.sample_count??"—")+" 行 · "+((observation.period||[]).join(" 至 ")||"日期范围未知");
  summary.textContent=(data.feature_count??(data.features||[]).length)+" 项特征 · 缺失率在必选字段过滤/可选字段零填充前测量；目录定义不代表 PIT 证据已验证。";
  const features=data.features||[];
  body.innerHTML=features.length?features.map(feature=>{
   const rate=feature.missing_rate_status==="observed_on_training_dataset"&&Number.isFinite(Number(feature.missing_rate))?(Number(feature.missing_rate)*100).toFixed(2)+"%":"未观测";
   return '<tr><td>'+esc(feature.label||feature.name)+' <span class="muted">'+esc(feature.name)+'</span></td><td>'+esc(feature.source||"—")+'</td><td>'+esc(feature.pit_availability||"—")+'</td><td>'+((feature.required===true)?"是":"否")+'</td><td>'+esc(feature.missing_value_policy||"—")+'</td><td class="num">'+esc(rate)+'</td></tr>';
  }).join(""):'<tr><td colspan="6" class="empty">特征目录为空。</td></tr>';
 }catch(error){
  dataset.textContent="任务 #"+taskId;
  summary.textContent=error.message;
  body.innerHTML='<tr><td colspan="6" class="empty">特征观测不可用；未使用静态缺失率替代。</td></tr>';
 }
}
$("modelTrainingTasksRefresh").addEventListener("click",loadModelTrainingTasks);
$("modelTrainingTasks").addEventListener("click",async event=>{
 const feature=event.target.closest("button[data-feature-task]");
 const cancel=event.target.closest("button[data-cancel-task]");
 const logs=event.target.closest("button[data-task-logs]");
 if(feature){await loadModelTrainingFeatures(Number(feature.dataset.featureTask));return}
 if(cancel){
  const taskId=Number(cancel.dataset.cancelTask);
  if(!Number.isSafeInteger(taskId)||taskId<1)return;
  if(!confirm("确认请求取消训练任务 #"+taskId+"？任务会在下一个安全检查点停止。"))return;
  cancel.disabled=true;
  try{await watchApi("/api/v1/models/stock-pool/training-tasks/"+taskId+"/cancel",{method:"POST"});$("modelTrainingTasksSummary").textContent="已提交任务 #"+taskId+" 的取消请求；刷新查看状态。";await loadModelTrainingTasks()}
  catch(error){$("modelTrainingTasksSummary").textContent="取消请求失败："+error.message;cancel.disabled=false}
  return;
 }
 if(logs){
  const taskId=Number(logs.dataset.taskLogs);
  try{
   const data=await watchApi("/api/v1/models/stock-pool/training-tasks/"+taskId+"/logs?limit=100");
   const lines=(data.items||[]).map(item=>item.created_at+" · "+item.event+" · "+item.message);
   $("modelTrainingTasksSummary").textContent=lines.length?"任务 #"+taskId+" 日志：\\n"+lines.join("\\n"):"任务 #"+taskId+" 暂无日志。";
  }catch(error){$("modelTrainingTasksSummary").textContent="任务日志读取失败："+error.message}
 }
});
async function loadBacktestHistory(){const status=$("backtestStatus").value;const params=new URLSearchParams({limit:"100"});if(status)params.set("status",status);$("backtestSummary").textContent="正在读取本人可访问的回测记录…";try{const [runs,experiments,batches]=await Promise.all([watchApi("/api/v1/backtests/runs?"+params.toString()),watchApi("/api/v1/backtests/experiments?limit=100"),watchApi("/api/v1/backtests/optimization-batches?limit=100")]);$("backtestRows").innerHTML=(runs.items||[]).length?runs.items.map(x=>'<tr data-run-id="'+esc(x.run_id)+'"><td>'+esc(x.run_id)+'</td><td>'+esc(x.strategy_name??"—")+'</td><td>'+esc(x.status)+'</td><td class="num">'+esc(x.total_return??"—")+'</td><td class="num">'+esc(x.max_drawdown??"—")+'</td><td class="num">'+esc(x.sharpe_ratio??"—")+'</td><td class="num">'+esc(x.trade_count??"—")+'</td><td>'+esc(x.created_at??"—")+'</td></tr>').join(""):'<tr><td colspan="8" class="empty">没有可访问的回测运行记录</td></tr>';$("backtestExperiments").innerHTML=(experiments.items||[]).length?experiments.items.map(x=>'<tr><td>'+esc(x.experiment_id)+'</td><td>'+esc(x.description??"—")+'</td><td class="num">'+esc(x.run_count)+'</td><td>'+esc(x.updated_at??"—")+'</td></tr>').join(""):'<tr><td colspan="4" class="empty">没有可访问的实验记录</td></tr>';$("backtestBatches").innerHTML=(batches.items||[]).length?batches.items.map(x=>'<tr><td>'+esc(x.batch_id)+'</td><td>'+esc(x.method??"—")+'</td><td>'+esc(x.registration_status??"—")+'</td><td>'+esc(x.created_at??"—")+'</td></tr>').join(""):'<tr><td colspan="4" class="empty">没有可访问的优化批次</td></tr>';$("backtestSummary").textContent="运行 "+(runs.items||[]).length+" 条 · 实验 "+(experiments.items||[]).length+" 条 · 优化批次 "+(batches.items||[]).length+" 条"+(runs.configured===false?" · 任务存储未配置":"")}catch(error){$("backtestSummary").textContent=error.message}}
async function loadSavedBacktestStrategies(){
 try{
  const data=await watchApi("/api/v1/strategies");
  const items=data.items||[];
  $("backtestSavedStrategy").innerHTML='<option value="">手动参数（未绑定保存版本）</option>'+items.map(x=>'<option value="'+esc(x.id)+'" data-version="'+esc(x.version_number)+'" data-key="'+esc(x.strategy_key)+'">'+esc(x.name)+' · v'+esc(x.version_number)+'</option>').join("");
 }catch(error){$("backtestCreateMessage").textContent="保存策略列表不可用；仍可使用手动参数回测："+error.message}
}
$("backtestSavedStrategy").addEventListener("change",async()=>{
 const option=$("backtestSavedStrategy").selectedOptions[0];
 if(!option||!option.value)return;
 try{
  const result=await watchApi("/api/v1/strategies/"+encodeURIComponent(option.value)+"/versions/"+encodeURIComponent(option.dataset.version));
  if(!Array.from($("backtestStrategy").options).some(item=>item.value===result.strategy_key)){const dynamicOption=document.createElement("option");dynamicOption.value=result.strategy_key;dynamicOption.textContent=result.strategy_key;$("backtestStrategy").appendChild(dynamicOption)}
  $("backtestStrategy").value=result.strategy_key;
  $("backtestParams").value=JSON.stringify(result.params,null,2);
  $("backtestCreateMessage").textContent="已绑定 "+result.name+" v"+result.version_number+"；执行时会将不可变版本身份写入回测配置指纹。";
 }catch(error){$("backtestCreateMessage").textContent=error.message}
});
let selectedBacktestRunId=null;
$("backtestRows").addEventListener("click",async event=>{const row=event.target.closest("tr[data-run-id]");if(!row)return;const runId=row.dataset.runId;selectedBacktestRunId=runId;$("backtestReplayExport").disabled=false;$("backtestDetail").textContent="正在读取回测 "+runId+" 的详情…";try{const data=await watchApi("/api/v1/backtests/runs/"+encodeURIComponent(runId));const previews={};if(data.status==="completed"){for(const artifact of ["trades.csv","trade_attribution_by_industry.csv"]){try{const page=await watchApi("/api/v1/backtests/runs/"+encodeURIComponent(runId)+"/trade-preview?artifact_name="+encodeURIComponent(artifact)+"&limit=50");previews[artifact]={headers:page.headers,items:page.items,has_more:page.has_more}}catch(error){previews[artifact]={unavailable:error.message}}}}$("backtestDetail").textContent=JSON.stringify({run_id:data.run_id,status:data.status,experiment_id:data.experiment_id,created_at:data.created_at,started_at:data.started_at,finished_at:data.finished_at,config:data.config,metrics:data.metrics,versions:data.versions,error:data.error,has_checkpoint:data.has_checkpoint,artifacts:data.artifacts,trade_previews:previews},null,2)}catch(error){$("backtestDetail").textContent=error.message}});
$("backtestExecute").addEventListener("click",async()=>{const button=$("backtestExecute"),start_date=$("backtestStartDate").value,end_date=$("backtestEndDate").value,strategy_name=$("backtestStrategy").value,codes=$("backtestCodes").value.split(/[\\s,，;；]+/).map(x=>x.trim()).filter(Boolean),cash=Number($("backtestInitialCash").value);if(!start_date||!end_date||start_date>end_date){$("backtestCreateMessage").textContent="请填写有效日期范围，开始日期不得晚于结束日期。";return}if(!codes.length||codes.length>100||new Set(codes).size!==codes.length){$("backtestCreateMessage").textContent="请提供 1–100 个不重复的股票代码。";return}if(!Number.isFinite(cash)||cash<=0){$("backtestCreateMessage").textContent="初始资金必须为正数。";return}let strategy_params={};try{const raw=$("backtestParams").value.trim();if(raw){strategy_params=JSON.parse(raw);if(!strategy_params||Array.isArray(strategy_params)||typeof strategy_params!=="object")throw Error("策略参数必须是 JSON 对象")}}catch(error){$("backtestCreateMessage").textContent="策略参数 JSON 无效："+error.message;return}if(!confirm("确认使用真实历史行情执行模拟回测？该操作不会连接真实券商。"))return;button.disabled=true;button.textContent="回测执行中…";$("backtestCreateMessage").textContent="已提交执行请求，正在等待服务端回测引擎返回结果…";try{const savedOption=$("backtestSavedStrategy").selectedOptions[0];const savedRef=savedOption&&savedOption.value?{strategy_definition_id:savedOption.value,strategy_version_number:Number(savedOption.dataset.version)}:{};const benchmark_code=$("backtestBenchmark").value.trim()||null;const commission_rate=Number($("backtestCommissionRate").value),min_commission=Number($("backtestMinCommission").value),stamp_duty_rate=Number($("backtestStampDuty").value),slippage_rate=Number($("backtestSlippage").value);if([commission_rate,stamp_duty_rate,slippage_rate].some(v=>!Number.isFinite(v)||v<0||v>0.1)||!Number.isFinite(min_commission)||min_commission<0||min_commission>100000){throw Error("佣金/印花税/滑点费率须为 0–0.1，最低佣金须为 0–100000")}const result=await watchApi("/api/v1/backtests/runs",{method:"POST",body:JSON.stringify({...savedRef,start_date,end_date,strategy_name,strategy_params,codes,initial_cash:cash,source:"baostock",benchmark_code,signal_adjust_type:$("backtestSignalAdjust").value,execution_adjust_type:$("backtestExecutionAdjust").value,commission_rate,min_commission,stamp_duty_rate,transfer_fee_rate:0.00001,slippage_rate,max_participation_rate:0.1,max_position:0.95,max_single_weight:0.1,lot_size:100,checkpoint_every:5})});$("backtestCreateMessage").textContent="回测执行完成："+result.run_id+" · 状态 "+result.status+" · 总收益 "+(result.total_return??"不可用")+" · 最大回撤 "+(result.max_drawdown??"不可用")+"。请查看下方运行详情。";await loadBacktestHistory();const detail=await watchApi("/api/v1/backtests/runs/"+encodeURIComponent(result.run_id));$("backtestDetail").textContent=JSON.stringify(detail,null,2)}catch(error){$("backtestCreateMessage").textContent="回测未成功："+error.message+"。请检查任务存储、策略参数和历史行情覆盖。"}finally{button.disabled=false;button.textContent="执行历史回测"}});
$("backtestReplayExport").addEventListener("click",async()=>{
 const runId=selectedBacktestRunId;if(!runId){$("backtestReplayMessage").textContent="请先选择本人回测运行。";return}
 const button=$("backtestReplayExport");button.disabled=true;
 try{
  const response=await fetch("/api/v1/backtests/runs/"+encodeURIComponent(runId)+"/replay-bundle",{credentials:"same-origin"});
  if(!response.ok){let detail="复现包导出失败";try{const payload=await response.json();detail=payload.detail||detail}catch{}throw Error(detail)}
  const blob=await response.blob(),url=URL.createObjectURL(blob),link=document.createElement("a");
  link.href=url;link.download="backtest-"+runId+"-replay.zip";document.body.appendChild(link);link.click();link.remove();URL.revokeObjectURL(url);
  $("backtestReplayMessage").textContent="复现包已生成。导入时会核对代码、依赖、数据及质量指纹；不匹配时不会宣称复现成功。";
 }catch(error){$("backtestReplayMessage").textContent=error.message}
 finally{button.disabled=!selectedBacktestRunId}
});
$("backtestReplayImport").addEventListener("click",async()=>{
 const file=$("backtestReplayFile").files[0];if(!file){$("backtestReplayMessage").textContent="请先选择一个 ZIP 复现包。";return}
 if(file.size>256*1024*1024){$("backtestReplayMessage").textContent="复现包超过 256 MB 限制。";return}
 const button=$("backtestReplayImport");button.disabled=true;$("backtestReplayMessage").textContent="正在校验封套、安装内容寻址输入并重新执行回测…";
 try{
  const response=await fetch("/api/v1/backtests/replay/import",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/zip"},body:file});
  let payload={};try{payload=await response.json()}catch{}
  if(!response.ok)throw Error(payload.detail||"复现导入或执行失败");
  $("backtestReplayMessage").textContent=JSON.stringify(payload,null,2);await loadBacktestHistory();
 }catch(error){$("backtestReplayMessage").textContent="复现未完成："+error.message}
 finally{button.disabled=false}
});
$("backtestRefresh").addEventListener("click",loadBacktestHistory);
$("backtestStatus").addEventListener("change",loadBacktestHistory);
$("openStrategyWorkbench").addEventListener("click",()=>{window.open("/research","_blank","noopener")});
let activeStrategyId=null;
let activeStrategyVersion=null;
let strategyTemplates=[];
async function loadStrategyTemplates(){
 const data=await watchApi("/api/v1/strategies/templates");
 strategyTemplates=data.items||[];
 $("strategyTemplate").innerHTML=strategyTemplates.map(x=>'<option value="'+esc(x.name)+'">'+esc(x.name)+' · '+esc(x.description||x.category)+'</option>').join("");
 if(strategyTemplates.length){$("strategyParams").value=JSON.stringify(strategyTemplates[0].default_params||{},null,2)}
}
async function loadStrategyDefinitions(){
 $("strategyEditorMessage").textContent="正在读取本人策略与版本…";
 try{
  await loadStrategyTemplates();
  const data=await watchApi("/api/v1/strategies");
  const items=data.items||[];
  $("strategyRows").innerHTML=items.length?items.map(x=>'<tr data-strategy-id="'+esc(x.id)+'"><td>'+esc(x.name)+'</td><td>'+esc(x.strategy_key)+'</td><td>v'+esc(x.version_number??"—")+'</td><td><code>'+esc(x.config_sha256||"—")+'</code></td><td>'+(x.is_archived?'已归档':'启用')+'</td><td><button class="action" data-strategy-edit="'+esc(x.id)+'">编辑</button> <button class="action" data-strategy-copy="'+esc(x.id)+'">复制</button> <button class="action" data-strategy-rename="'+esc(x.id)+'">重命名</button> <button class="action" data-strategy-archive="'+esc(x.id)+'">归档</button></td></tr>').join(""):'<tr><td colspan="6" class="empty">当前账户尚未保存策略。可从上方模板创建。</td></tr>';
  $("strategyEditorMessage").textContent="已读取 "+items.length+" 个本人策略。";
  if(activeStrategyId&&!items.some(x=>x.id===activeStrategyId)){activeStrategyId=null;activeStrategyVersion=null;$("strategySaveVersion").disabled=true}
 }catch(error){$("strategyRows").innerHTML='<tr><td colspan="6" class="empty">'+esc(error.message)+'</td></tr>';$("strategyEditorMessage").textContent="策略列表读取失败。"}
}
async function loadStrategyVersions(id){
 activeStrategyId=id;
 const data=await watchApi("/api/v1/strategies/"+encodeURIComponent(id)+"/versions");
 const items=data.items||[];
 $("strategyVersionSummary").textContent="共 "+items.length+" 个不可变版本；最新版本 v"+(items[0]?.version_number??"—");
 $("strategyVersionRows").innerHTML=items.length?items.map(x=>'<tr><td>v'+esc(x.version_number)+'</td><td>'+esc(x.change_note)+'</td><td><code>'+esc(x.config_sha256)+'</code></td><td>'+esc(x.created_at)+'</td><td><button class="action" data-strategy-version="'+esc(x.version_number)+'">载入参数</button></td></tr>').join(""):'<tr><td colspan="5" class="empty">暂无版本</td></tr>';
 const latest=items[0];
 if(latest){activeStrategyVersion=Number(latest.version_number);$("strategySaveVersion").disabled=false}
}
$("strategyTemplate").addEventListener("change",()=>{const item=strategyTemplates.find(x=>x.name===$("strategyTemplate").value);if(item){$("strategyParams").value=JSON.stringify(item.default_params||{},null,2);activeStrategyId=null;activeStrategyVersion=null;$("strategySaveVersion").disabled=true}});
$("strategyCreate").addEventListener("click",async()=>{
 let params;try{params=JSON.parse($("strategyParams").value);if(!params||Array.isArray(params)||typeof params!=="object")throw Error("必须是 JSON 对象")}catch(error){$("strategyEditorMessage").textContent="参数 JSON 无效："+error.message;return}
 const name=$("strategyName").value.trim(),strategy_key=$("strategyTemplate").value;
 if(!name||!strategy_key){$("strategyEditorMessage").textContent="请填写策略名称并选择模板。";return}
 try{const result=await watchApi("/api/v1/strategies",{method:"POST",body:JSON.stringify({name,strategy_key,params,change_note:$("strategyChangeNote").value.trim()||"初始版本"})});$("strategyName").value="";$("strategyEditorMessage").textContent="策略已创建："+result.id+" · v"+result.version_number;await loadStrategyDefinitions();await loadStrategyVersions(result.id)}catch(error){$("strategyEditorMessage").textContent=error.message}
});
$("strategyRefresh").addEventListener("click",loadStrategyDefinitions);
$("strategySaveVersion").addEventListener("click",async()=>{
 if(!activeStrategyId)return;
 let params;try{params=JSON.parse($("strategyParams").value);if(!params||Array.isArray(params)||typeof params!=="object")throw Error("必须是 JSON 对象")}catch(error){$("strategyEditorMessage").textContent="参数 JSON 无效："+error.message;return}
 const change_note=$("strategyChangeNote").value.trim();if(!change_note){$("strategyEditorMessage").textContent="请填写本次变更说明。";return}
 try{const result=await watchApi("/api/v1/strategies/"+encodeURIComponent(activeStrategyId)+"/versions",{method:"POST",body:JSON.stringify({params,change_note})});$("strategyEditorMessage").textContent="已保存不可变版本 v"+result.version_number+" · "+result.config_sha256;await loadStrategyDefinitions();await loadStrategyVersions(activeStrategyId)}catch(error){$("strategyEditorMessage").textContent=error.message}
});
$("strategyRows").addEventListener("click",async event=>{
 const edit=event.target.closest("[data-strategy-edit]"),copy=event.target.closest("[data-strategy-copy]"),rename=event.target.closest("[data-strategy-rename]"),archive=event.target.closest("[data-strategy-archive]");
 try{
  if(edit){const id=edit.dataset.strategyEdit;const result=await watchApi("/api/v1/strategies/"+encodeURIComponent(id)+"/versions");const latest=result.items[0];activeStrategyId=id;activeStrategyVersion=Number(latest.version_number);$("strategyParams").value=JSON.stringify(latest.params,null,2);$("strategyChangeNote").value="";$("strategySaveVersion").disabled=false;await loadStrategyVersions(id);$("strategyEditorMessage").textContent="已载入 "+id+" 当前版本参数。"}
  if(copy){const id=copy.dataset.strategyCopy;const name=prompt("请输入复制后的策略名称：");if(!name)return;await watchApi("/api/v1/strategies/"+encodeURIComponent(id)+"/copy",{method:"POST",body:JSON.stringify({name})});await loadStrategyDefinitions()}
  if(rename){const id=rename.dataset.strategyRename;const name=prompt("请输入新的策略名称：");if(!name)return;await watchApi("/api/v1/strategies/"+encodeURIComponent(id),{method:"PATCH",body:JSON.stringify({name})});await loadStrategyDefinitions()}
  if(archive){const id=archive.dataset.strategyArchive;if(!confirm("归档策略？历史版本仍保留且不会被删除。"))return;await watchApi("/api/v1/strategies/"+encodeURIComponent(id),{method:"DELETE"});await loadStrategyDefinitions();if(activeStrategyId===id){activeStrategyId=null;$("strategySaveVersion").disabled=true}}
 }catch(error){$("strategyEditorMessage").textContent=error.message}
});
$("strategyVersionRows").addEventListener("click",async event=>{
 const button=event.target.closest("[data-strategy-version]");if(!button||!activeStrategyId)return;
 try{const result=await watchApi("/api/v1/strategies/"+encodeURIComponent(activeStrategyId)+"/versions/"+encodeURIComponent(button.dataset.strategyVersion));$("strategyParams").value=JSON.stringify(result.params,null,2);activeStrategyVersion=Number(result.version_number);$("strategyEditorMessage").textContent="已载入历史版本 v"+result.version_number+"；修改后可另存为新版本，不会覆盖历史。"}catch(error){$("strategyEditorMessage").textContent=error.message}
});

async function loadDataCenter(){ $("dataCenterSummary").textContent="正在读取数据源、质量审计和采集任务…";try{const [sources,quality,tasks,coverage]=await Promise.all([watchApi("/api/v1/research/data-center/sources"),watchApi("/api/v1/research/data-center/quality?limit=200"),watchApi("/api/v1/research/data-center/tasks?limit=100"),watchApi("/api/v1/research/data-center/coverage?source=baostock&adjust_type=qfq&market=cn")]);$("dataCoverageSummary").textContent="期间 "+coverage.period.start_date+" 至 "+coverage.period.end_date+" · 开市交易日 "+coverage.calendar.open_trade_days+" · 行情覆盖率 "+(coverage.totals.bar_coverage_rate==null?"—":(coverage.totals.bar_coverage_rate*100).toFixed(2)+"%")+" · 可研究覆盖率 "+(coverage.totals.researchable_coverage_rate==null?"—":(coverage.totals.researchable_coverage_rate*100).toFixed(2)+"%")+" · 未知上市日期股票 "+coverage.universe.unknown_listing_date_symbols;$("dataCoverageRows").innerHTML=(coverage.daily||[]).length?coverage.daily.map(x=>'<tr><td>'+esc(x.trade_date)+'</td><td class="num">'+esc(x.expected_symbols)+'</td><td class="num">'+esc(x.bar_symbols)+'</td><td class="num">'+esc(x.passed_quality_symbols)+'</td><td class="num">'+esc(x.missing_symbols)+'</td><td class="num">'+(x.bar_coverage_rate==null?"—":(x.bar_coverage_rate*100).toFixed(2)+"%")+'</td><td class="num">'+(x.researchable_coverage_rate==null?"—":(x.researchable_coverage_rate*100).toFixed(2)+"%")+'</td></tr>').join(""):'<tr><td colspan="7" class="empty">所选期间没有交易日历记录</td></tr>';$("dataSourceRows").innerHTML=(sources.items||[]).length?sources.items.map(x=>'<tr><td>'+esc(x.source)+'</td><td>'+esc(x.provider)+'</td><td>'+(x.enabled?"是":"否")+'</td><td>'+esc(x.status)+'</td><td>'+esc(x.last_success_at??"—")+'</td><td>'+esc(x.cooldown_until??"—")+'</td><td>'+esc(x.updated_at??"—")+'</td></tr>').join(""):'<tr><td colspan="7" class="empty">暂无数据源登记</td></tr>';$("dataQualityRows").innerHTML=(quality.items||[]).length?quality.items.map(x=>'<tr><td>'+esc(x.source)+'</td><td>'+esc(x.adjust_type)+'</td><td>'+esc(x.quality_status)+'</td><td class="num">'+esc(x.record_count)+'</td><td class="num">'+esc(x.stock_count)+'</td><td>'+esc(x.latest_trade_date??"—")+'</td></tr>').join(""):'<tr><td colspan="6" class="empty">暂无质量审计记录</td></tr>';$("dataTaskRows").innerHTML=(tasks.items||[]).length?tasks.items.map(x=>'<tr><td>'+esc(x.id)+'</td><td>'+esc(x.task_type)+'</td><td>'+esc(x.source)+'</td><td>'+esc(x.status)+(x.has_error?" · 有错误":"")+'</td><td class="num">'+esc(x.total_count)+'</td><td class="num">'+esc(x.success_count)+'</td><td class="num">'+esc(x.failed_count)+'</td><td>'+esc(x.last_code??"—")+'</td><td>'+esc(x.started_at??"—")+' / '+esc(x.finished_at??"—")+'</td><td><button class="action" type="button" data-collection-task="'+esc(x.id)+'">查看</button></td></tr>').join(""):'<tr><td colspan="10" class="empty">暂无采集任务</td></tr>';$("dataCenterSummary").textContent="数据源 "+(sources.items||[]).length+" 个 · 质量分组 "+(quality.items||[]).length+" 个 · 采集任务 "+(tasks.items||[]).length+" 条"}catch(error){$("dataCenterSummary").textContent=error.message}}
$("dataTaskRows").addEventListener("click",async event=>{const button=event.target.closest("[data-collection-task]");if(!button)return;const taskId=button.dataset.collectionTask;const detail=$("dataTaskDetail");detail.textContent="正在读取任务详情…";try{const result=await watchApi("/api/v1/research/data-center/tasks/"+encodeURIComponent(taskId)+"?log_limit=100");const task=result.task||{};const resume=$("dataTaskResume");resume.dataset.taskId=String(task.id);resume.hidden=!(task.task_type==="daily_bars"&&task.source==="baostock"&&["interrupted","failed","partial"].includes(task.status));const lines=["任务 #"+task.id,"类型："+(task.task_type??"—"),"来源："+(task.source??"—"),"状态："+(task.status??"unknown"),"总数："+(task.total_count??"—"),"成功："+(task.success_count??"—"),"失败："+(task.failed_count??"—"),"最后股票："+(task.last_code??"—"),"日期范围："+(task.start_date??"—")+" 至 "+(task.end_date??"—"),"开始："+(task.started_at??"—"),"结束："+(task.finished_at??"—"),"错误："+(task.has_error?"存在（详情已脱敏）":"无"),"日志：返回 "+(result.logs_returned??0)+" / "+(result.logs_total??0)+(result.logs_truncated?"（已截断）":"")];for(const log of result.logs||[])lines.push("["+(log.created_at??"—")+"] "+(log.level??"INFO")+(log.code?" "+log.code:"")+" "+(log.message??"—"));detail.textContent=lines.join("\n")}catch(error){detail.textContent="任务详情读取失败："+error.message}});
$("dataTaskResume").addEventListener("click",async()=>{const button=$("dataTaskResume"),taskId=button.dataset.taskId;if(!taskId)return;if(!window.confirm("确认恢复该 BaoStock 日线采集任务？系统将仅重新处理未完成明细。"))return;button.disabled=true;try{const result=await watchApi("/api/v1/research/data-center/tasks/"+encodeURIComponent(taskId)+"/resume",{method:"POST"});$("dataTaskDetail").textContent=result.message||"恢复请求已提交。";button.hidden=true;await loadDataCenter()}catch(error){$("dataTaskDetail").textContent="恢复请求失败："+error.message}finally{button.disabled=false}});
$("dataCenterRefresh").addEventListener("click",loadDataCenter);
async function loadSettingsAccount(){try{const data=await watchApi("/api/v1/auth/me");const user=data.user||{};$("settingsAccount").textContent="用户名："+(user.username??"—")+" · 账户 ID："+(user.id??"—")+" · 角色："+(user.role??"—")+" · 状态："+(user.is_active===false?"停用":"正常")}catch(error){$("settingsAccount").textContent=error.message}}
$("settingsRefresh").addEventListener("click",loadSettingsAccount);
$("settingsChangePassword").addEventListener("click",async()=>{const current_password=$("settingsCurrentPassword").value,new_password=$("settingsNewPassword").value;if(!current_password||new_password.length<10){$("settingsPasswordMessage").textContent="请输入当前密码，并确保新密码至少 10 位。";return}try{const data=await watchApi("/api/v1/auth/change-password",{method:"POST",body:JSON.stringify({current_password,new_password})});$("settingsPasswordMessage").textContent=data.message||"密码已修改，其他登录会话已失效。";$("settingsCurrentPassword").value="";$("settingsNewPassword").value=""}catch(error){$("settingsPasswordMessage").textContent=error.message}});
async function loadOperationalAlerts(){$("alertsSummary").textContent="正在读取数据质量与任务状态…";try{const [quality,summary]=await Promise.all([watchApi("/api/v1/research/data-center/quality?limit=200"),watchApi("/api/v1/workspace/task-alert-summary?limit=20")]);const anomalies=(quality.items||[]).filter(x=>x.quality_status!=="passed");const taskSummary=summary.tasks||{};const failures=taskSummary.status==="available"?(taskSummary.failed||[]):[];$("alertQualityRows").innerHTML=anomalies.length?anomalies.map(x=>'<tr><td>'+esc(x.source)+'</td><td>'+esc(x.adjust_type)+'</td><td>'+esc(x.quality_status)+'</td><td class="num">'+esc(x.record_count)+'</td><td class="num">'+esc(x.stock_count)+'</td><td>'+esc(x.latest_trade_date??"—")+'</td></tr>').join(""):'<tr><td colspan="6" class="empty">当前质量汇总中没有非通过状态记录</td></tr>';$("alertTaskRows").innerHTML=failures.length?failures.map(x=>'<tr><td>'+esc(x.task_id)+'</td><td>'+esc(x.task_type)+'</td><td>'+esc(x.source)+'</td><td>'+esc(x.failed_count)+'</td><td>—</td><td>'+esc(x.finished_at??"—")+'</td><td>'+(x.has_error?"错误详情已脱敏":"—")+'</td></tr>').join(""):taskSummary.status==="unavailable"?'<tr><td colspan="7" class="empty">采集任务状态不可用：'+esc(taskSummary.reason||"权限或存储未配置")+'</td></tr>':'<tr><td colspan="7" class="empty">当前没有失败采集任务</td></tr>';$("alertsSummary").textContent="质量异常分组 "+anomalies.length+" 个 · "+(taskSummary.status==="available"?"失败采集任务 "+failures.length+" 条":"采集任务按管理员权限隔离")}catch(error){$("alertsSummary").textContent=error.message}}
$("alertsRefresh").addEventListener("click",loadOperationalAlerts);
async function loadPriceAlerts(){try{const [rules,events]=await Promise.all([watchApi("/api/v1/research/alerts/price-rules"),watchApi("/api/v1/research/alerts/price-rules/events?limit=100")]);$("priceAlertRules").innerHTML=(rules.items||[]).length?rules.items.map(x=>'<tr><td>'+esc(x.id)+'</td><td>'+esc(x.code)+'</td><td>'+esc(x.direction)+'</td><td class="num">'+esc(x.target_price)+'</td><td>'+esc(x.source)+'</td><td>'+((x.is_active)?"启用":"停用")+'</td><td><button class="action" data-delete-price-rule="'+esc(x.id)+'">停用</button></td></tr>').join(""):'<tr><td colspan="7" class="empty">尚未创建价格规则</td></tr>';$("priceAlertEvents").innerHTML=(events.items||[]).length?events.items.map(x=>'<tr><td>'+esc(x.trade_date)+'</td><td>'+esc(x.code)+'</td><td>'+esc(x.direction??"—")+'</td><td class="num">'+esc(x.observed_price)+'</td><td class="num">'+esc(x.target_price)+'</td><td>'+esc(x.rule_id)+'</td><td>'+(x.is_read?"已读":"<b>未读</b>")+(x.read_at?" · "+esc(x.read_at):"")+'</td><td>'+(x.is_read?"—":'<button class="action" data-read-price-event="'+esc(x.id)+'">标记已读</button>')+'</td></tr>').join(""):'<tr><td colspan="8" class="empty">尚无触发记录</td></tr>';$("priceAlertUnread").textContent="未读 "+(events.unread_count??0);$("priceAlertMessage").textContent="本人规则 "+(rules.items||[]).length+" 条 · 触发记录 "+(events.items||[]).length+" 条"}catch(error){$("priceAlertMessage").textContent=error.message}}
$("priceAlertCreate").addEventListener("click",async()=>{try{const result=await watchApi("/api/v1/research/alerts/price-rules",{method:"POST",body:JSON.stringify({code:$("priceAlertCode").value.trim(),direction:$("priceAlertDirection").value,target_price:$("priceAlertTarget").value,source:$("priceAlertSource").value.trim()||"baostock"})});$("priceAlertMessage").textContent="规则已创建："+result.id;await loadPriceAlerts()}catch(error){$("priceAlertMessage").textContent=error.message}});
$("priceAlertEvaluate").addEventListener("click",async()=>{const button=$("priceAlertEvaluate");button.disabled=true;try{const result=await watchApi("/api/v1/research/alerts/price-rules/evaluate",{method:"POST",body:"{}"});$("priceAlertMessage").textContent="评估 "+result.evaluated_rules+" 条规则，新增触发 "+result.triggered.length+" 条；行情不可用 "+result.unavailable_rule_ids.length+" 条。";await loadPriceAlerts()}catch(error){$("priceAlertMessage").textContent=error.message}finally{button.disabled=false}});
$("priceAlertRefresh").addEventListener("click",loadPriceAlerts);
$("priceAlertReadAll").addEventListener("click",async()=>{const button=$("priceAlertReadAll");button.disabled=true;try{const result=await watchApi("/api/v1/research/alerts/price-rules/events/read-all",{method:"POST",body:"{}"});$("priceAlertMessage").textContent="已标记 "+result.updated+" 条通知为已读。";await loadPriceAlerts()}catch(error){$("priceAlertMessage").textContent=error.message}finally{button.disabled=false}});
$("priceAlertEvents").addEventListener("click",async event=>{const button=event.target.closest("[data-read-price-event]");if(!button)return;button.disabled=true;try{await watchApi("/api/v1/research/alerts/price-rules/events/"+encodeURIComponent(button.dataset.readPriceEvent)+"/read",{method:"PATCH",body:"{}"});await loadPriceAlerts()}catch(error){$("priceAlertMessage").textContent=error.message;button.disabled=false}});
$("priceAlertRules").addEventListener("click",async event=>{const button=event.target.closest("[data-delete-price-rule]");if(!button)return;button.disabled=true;try{await watchApi("/api/v1/research/alerts/price-rules/"+encodeURIComponent(button.dataset.deletePriceRule),{method:"DELETE"});await loadPriceAlerts()}catch(error){$("priceAlertMessage").textContent=error.message;button.disabled=false}});
let latestAiResearchDraft=null,latestAiResearchEvidence=null;
async function checkAiResearchProvider(){try{const status=await watchApi("/api/v1/research/assistant/provider-status");$("aiProviderStatus").textContent=status.configured?"已配置 · "+status.provider+" · "+status.model:"未配置 AI 服务端模型";$("aiResearchMessage").textContent=status.configured?"服务已配置；仍需提供可追溯证据。":"未配置时不会生成虚假结果。"}catch(error){$("aiProviderStatus").textContent=error.message}}
$("aiProviderCheck").addEventListener("click",checkAiResearchProvider);
$("aiResearchContextLoad").addEventListener("click",async()=>{
    const button=$("aiResearchContextLoad");button.disabled=true;
    try{
        const code=$("aiResearchCode").value.trim();
        if(!code)throw new Error("请先输入股票代码");
        const context=await watchApi("/api/v1/research/assistant/context/"+encodeURIComponent(code));
        $("aiResearchEvidence").value=JSON.stringify(context.evidence,null,2);
        $("aiResearchMessage").textContent="已加载 "+context.evidence.length+" 条系统证据（"+context.status+"）；"+context.data_gaps.join(" ");
        if(context.unsupported_task_types.includes($("aiResearchTask").value)){
            $("aiResearchMessage").textContent+=" 当前任务类型缺少系统公告来源；如有可信公告原文，可自行补充证据后再生成。";
        }
    }catch(error){$("aiResearchMessage").textContent=error.message}
    finally{button.disabled=false}
});
$("aiResearchGenerate").addEventListener("click",async()=>{const button=$("aiResearchGenerate");button.disabled=true;$("aiResearchSave").disabled=true;latestAiResearchDraft=null;try{const evidence=JSON.parse($("aiResearchEvidence").value);if(!Array.isArray(evidence))throw new Error("证据必须是 JSON 数组");const payload={code:$("aiResearchCode").value.trim(),task_type:$("aiResearchTask").value,question:$("aiResearchQuestion").value,evidence};const draft=await watchApi("/api/v1/research/assistant/draft",{method:"POST",body:JSON.stringify(payload)});latestAiResearchDraft={title:draft.title,summary:draft.summary,claims:draft.claims,limitations:draft.limitations};latestAiResearchEvidence=evidence;$("aiResearchResult").textContent=JSON.stringify(draft,null,2);$("aiResearchMessage").textContent=draft.notice;$("aiResearchSave").disabled=false}catch(error){$("aiResearchResult").textContent="未生成研究草稿";$("aiResearchMessage").textContent=error.message}finally{button.disabled=false}});
$("aiResearchSave").addEventListener("click",async()=>{if(!latestAiResearchDraft||!latestAiResearchEvidence)return;const button=$("aiResearchSave");button.disabled=true;try{const result=await watchApi("/api/v1/research/assistant/save-note",{method:"POST",body:JSON.stringify({code:$("aiResearchCode").value.trim(),report:latestAiResearchDraft,evidence:latestAiResearchEvidence})});$("aiResearchMessage").textContent="已保存到本人研究笔记："+result.id+"（股票 "+result.code+"；证据引用 "+result.evidence_ref_count+" 项）。";}catch(error){$("aiResearchMessage").textContent=error.message;button.disabled=false}});
document.querySelectorAll("[data-jump]").forEach(button=>button.addEventListener("click",()=>{const target=Array.from(document.querySelectorAll("nav button")).find(item=>item.dataset.page===button.dataset.jump);if(target)target.click()}));
load();loadWorkspaceDashboard();loadWorkspaceLayouts(true);
</script></body></html>"""


def build_router(user_dependency) -> APIRouter:
    router = APIRouter(tags=["v1.3.0-terminal"])

    @router.get("/terminal", response_class=HTMLResponse, include_in_schema=False)
    def terminal(_user=Depends(user_dependency)):
        return HTMLResponse(TERMINAL_HTML)

    return router
