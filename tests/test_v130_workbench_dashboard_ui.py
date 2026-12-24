from ashare.v130_terminal import TERMINAL_HTML


def test_workbench_dashboard_wires_quality_gated_market_summaries():
    assert 'id="dashIndices"' in TERMINAL_HTML
    assert 'id="dashBreadth"' in TERMINAL_HTML
    assert 'id="dashIndustries"' in TERMINAL_HTML
    assert '"/api/v1/market/indices"' in TERMINAL_HTML
    assert '"/api/v1/market/breadth"' in TERMINAL_HTML
    assert '"/api/v1/market/industry-heat?limit=30"' in TERMINAL_HTML
    assert "成员等权平均涨跌幅，不代表官方行业指数" in TERMINAL_HTML


def test_workbench_dashboard_uses_owner_scoped_watchlist_and_alert_endpoints():
    assert 'id="dashWatchlist"' in TERMINAL_HTML
    assert '"/api/v1/watchlists/"+encodeURIComponent(id)+"/summary"' in TERMINAL_HTML
    assert '"/api/v1/workspace/task-alert-summary?limit=6"' in TERMINAL_HTML
    assert 'id="dashTrainingTasks"' in TERMINAL_HTML
    assert "trainingData=data.training||{}" in TERMINAL_HTML
    assert "预警仅查询当前用户" not in TERMINAL_HTML  # API response owns this scope declaration.
    assert "未使用演示数据" in TERMINAL_HTML


def test_workbench_dashboard_handles_missing_sources_without_fake_values():
    assert 'a.status==="unavailable"?"预警事件源暂不可用"' in TERMINAL_HTML
    assert "行情不可用" in TERMINAL_HTML
    assert '["q","market","industry","tradingStatus"]' in TERMINAL_HTML


def test_workbench_dashboard_shows_market_activity_with_source_disclosure():
    assert 'dashStat("成交额"' in TERMINAL_HTML
    assert 'dashStat("成交量"' in TERMINAL_HTML
    assert "单位沿用源数据" in TERMINAL_HTML


def test_money_flow_period_presets_and_chart_range_link_are_wired():
    assert 'id="flowPeriod"' in TERMINAL_HTML
    assert '近 5 个交易日' in TERMINAL_HTML
    assert '近 20 个交易日' in TERMINAL_HTML
    assert 'page_size:$("flowPeriod").value' in TERMINAL_HTML
    assert 'id="flowSyncChart"' in TERMINAL_HTML
    assert 'loadCandlestickChart();' in TERMINAL_HTML


def test_workspace_layout_controls_use_owner_scoped_versioned_api():
    assert 'id="workspaceLayoutSelect"' in TERMINAL_HTML
    assert '"/api/v1/workspace/layouts"' in TERMINAL_HTML
    assert 'expected_version:currentWorkspaceLayout.version' in TERMINAL_HTML
    assert '"/api/v1/workspace/layouts/reset"' in TERMINAL_HTML
    assert '"/default"' in TERMINAL_HTML
    assert "active_page" in TERMINAL_HTML
    assert "show_macd" in TERMINAL_HTML


def test_stock_research_exposes_evidence_backed_risk_information():
    assert 'id="researchRiskLoad"' in TERMINAL_HTML
    assert 'id="researchRiskMeta"' in TERMINAL_HTML
    assert '"/risk-information"' in TERMINAL_HTML
    assert "不能视为无风险" in TERMINAL_HTML
    assert "不能据此认定无风险" in TERMINAL_HTML
    assert "major_abnormal_events" in TERMINAL_HTML


def test_chart_drawing_tools_are_scoped_to_chart_query_and_saved_in_workspace_layout():
    assert 'id="chartDrawingTool"' in TERMINAL_HTML
    assert '<option value="line">趋势线</option>' in TERMINAL_HTML
    assert '<option value="horizontal">水平线</option>' in TERMINAL_HTML
    assert '<option value="rectangle">矩形区间</option>' in TERMINAL_HTML
    assert '<option value="fibonacci">斐波那契回撤</option>' in TERMINAL_HTML
    assert "currentChartDrawingSignature" in TERMINAL_HTML
    assert "drawings:chartDrawings.slice(-100)" in TERMINAL_HTML
    assert 'id="chartDrawingUndo"' in TERMINAL_HTML
    assert 'id="chartDrawingClear"' in TERMINAL_HTML


def test_chart_drawing_endpoint_editing_is_available():
    from pathlib import Path

    source = TERMINAL_HTML
    assert "selectedChartDrawingIndex" in source
    assert "正在编辑第 " in source
    assert "拖动可调整位置" in source
    assert 'item[editingDrawing.xKey]=point.x' in source


def test_chart_drawing_endpoint_editing_and_backtest_dashboard_summary():
    from pathlib import Path

    source = Path("ashare/v130_terminal.py").read_text(encoding="utf-8")
    assert 'editingDrawing={...nearest}' in source
    assert 'item[editingDrawing.xKey]=point.x' in source
    assert '拖动可调整位置' in source
    assert '/api/v1/backtests/runs?limit=6' in source
    assert '回测注册表：' in source


def test_chart_annotations_store_and_resolve_date_price_anchors():
    from pathlib import Path

    source = Path("ashare/v130_terminal.py").read_text(encoding="utf-8")
    assert "function chartPointAnchor(point,rows)" in source
    assert "function chartAnchorPoint(anchor,rows)" in source
    assert "anchors:{start:chartPointAnchor(drawingStart,rows),end:chartPointAnchor(p,rows)}" in source
    assert "chartDrawingGeometry(d,rows)" in source
    assert "chartDrawingGeometry(d,chartDrawingRows)" in source
    assert "item.anchors[editingDrawing.xKey===\"x1\"?\"start\":\"end\"]" in source

def test_chart_price_alert_creation_requires_unadjusted_candle_and_audits_trigger_snapshot():
    assert 'id="chartAlertCreate"' in TERMINAL_HTML
    assert 'id="chartAlertTarget"' in TERMINAL_HTML
    assert 'window.chartAlertHover={code:$("chartCode").value.trim(),close:Number(row.close),trade_date:row.trade_date}' in TERMINAL_HTML
    assert '$("chartAdjust").value!=="none"' in TERMINAL_HTML
    assert 'source:"baostock"' in TERMINAL_HTML
    assert '交易日期、观察价和目标价快照' in TERMINAL_HTML


def test_multi_chart_workspace_is_configurable_quality_gated_and_saved():
    source = TERMINAL_HTML
    assert 'id="multiChartWorkspace"' in source
    assert 'id="multiChartCount"' in source
    assert 'id="multiChartSync"' in source
    assert 'data-period' in source
    assert 'data-adjust' in source
    assert 'function readMultiChartSlots()' in source
    assert 'function loadMultiChartSlot(card)' in source
    assert 'function bindMultiChartLinking(card,rows)' in source
    assert 'function applyMultiChartZoom(scale,center)' in source
    assert 'id="multiChartResetZoom"' in source
    assert 'publishDate(rows[index].trade_date)' in source
    assert 'if(index<0){let best=Infinity' in source
    assert 'applyMultiChartZoom(current*factor,normalized)' in source
    assert 'quality_policy!=="explicit_passed_only"' in source
    assert 'multi_chart:{count:' in source
    assert 'renderMultiChartSlots(Array.isArray(multi.slots)?multi.slots:[])' in source
    assert 'loadAllMultiChartSlots()' in source
    assert '跨图十字光标按交易日期联动' in source



def test_chart_drawing_refresh_uses_reprojected_date_price_geometry_for_every_shape():
    source = TERMINAL_HTML
    refresh = source[source.index("function refreshChartDrawings"):source.index("function setChartDrawingTool")]
    assert "const {x1,y1,x2,y2}=chartDrawingGeometry(d,chartDrawingRows)" in refresh
    assert "yy=y1+(y2-y1)*level" in refresh
    assert 'el.setAttribute("x",Math.min(x1,x2))' in refresh
    assert 'el.setAttribute("y1",y1)' in refresh
    assert "Math.min(d.x1,d.x2)" not in refresh
    assert "Math.min(d.y1,d.y2)" not in refresh


def test_watchlist_bulk_management_uses_atomic_owner_scoped_api():
    assert 'id="watchlistBulkCodes"' in TERMINAL_HTML
    assert 'id="watchlistBulkAdd"' in TERMINAL_HTML
    assert 'id="watchlistBulkRemove"' in TERMINAL_HTML
    assert 'id="watchlistSelectAll"' in TERMINAL_HTML
    assert 'data-select-code="' in TERMINAL_HTML
    assert '"/api/v1/watchlists/"+encodeURIComponent(id)+"/stocks/batch"' in TERMINAL_HTML
    assert 'operation:"add",codes' in TERMINAL_HTML
    assert 'operation:"remove",codes' in TERMINAL_HTML
    assert 'codes.length>100' in TERMINAL_HTML


def test_watchlist_groups_can_be_renamed_and_deleted_through_owner_scoped_api():
    assert 'id="watchlistRename"' in TERMINAL_HTML
    assert 'id="watchlistDelete"' in TERMINAL_HTML
    assert 'method:"PUT",body:JSON.stringify({name:name.trim()})' in TERMINAL_HTML
    assert 'method:"DELETE"' in TERMINAL_HTML
    assert '确定删除自选列表' in TERMINAL_HTML


def test_watchlist_sorting_and_column_visibility_controls_are_wired():
    assert 'id="watchlistSort"' in TERMINAL_HTML
    assert 'id="watchlistShowName"' in TERMINAL_HTML
    assert 'id="watchlistShowAdded"' in TERMINAL_HTML
    assert 'function applyWatchlistColumnVisibility()' in TERMINAL_HTML
    assert 'sort==="name-asc"' in TERMINAL_HTML
    assert 'sort==="added-desc"' in TERMINAL_HTML


def test_industry_heat_supports_sorting_and_verified_constituent_research_links():
    assert 'id="dashIndustrySort"' in TERMINAL_HTML
    assert 'value="average"' in TERMINAL_HTML
    assert 'value="advance"' in TERMINAL_HTML
    assert 'value="members"' in TERMINAL_HTML
    assert 'item.constituents||[]' in TERMINAL_HTML
    assert "research?code='+encodeURIComponent(stock.code)" in TERMINAL_HTML
    assert 'dashIndustrySort").addEventListener("change",loadDashboardIndustries)' in TERMINAL_HTML


def test_dashboard_refresh_preserves_selected_watchlist():
    source = TERMINAL_HTML
    loader = source[source.index("async function loadWorkspaceDashboard"):source.index('$("dashIndustrySort").addEventListener')]
    assert 'const selectedWatchlist=$("dashWatchlist").value' in loader
    assert 'await loadDashboardWatchlists(selectedWatchlist)' in loader


def test_dashboard_refresh_reads_watchlist_selection_after_parallel_panels_finish():
    source = TERMINAL_HTML
    loader = source[source.index("async function loadWorkspaceDashboard"):source.index('$("dashIndustrySort").addEventListener')]
    assert loader.index("await Promise.allSettled(") < loader.index('const selectedWatchlist=$("dashWatchlist").value')
    assert loader.index('const selectedWatchlist=$("dashWatchlist").value') < loader.index("await loadDashboardWatchlists(selectedWatchlist)")

def test_dashboard_refresh_keeps_watchlist_refresh_independent_of_panel_rejections():
    loader = TERMINAL_HTML[
        TERMINAL_HTML.index("async function loadWorkspaceDashboard"):
        TERMINAL_HTML.index('$("dashIndustrySort").addEventListener')
    ]
    assert "await Promise.allSettled(" in loader
    assert 'await loadDashboardWatchlists(selectedWatchlist)' in loader




def test_watchlist_summary_ignores_stale_responses_after_selection_changes():
    source = TERMINAL_HTML
    loader = source[source.index("let dashboardWatchlistSummaryRequestVersion"):
                    source.index("async function loadDashboardTasksAlerts")]
    assert "const requestVersion=++dashboardWatchlistSummaryRequestVersion" in loader
    assert 'if(requestVersion!==dashboardWatchlistSummaryRequestVersion||id!==$("dashWatchlist").value)return' in loader
    assert 'if(requestVersion===dashboardWatchlistSummaryRequestVersion&&id===$("dashWatchlist").value)' in loader
    assert loader.index("await dashboardApi(") < loader.index("if(requestVersion!==dashboardWatchlistSummaryRequestVersion")

def test_dashboard_refresh_ignores_stale_completion_before_watchlist_reload():
    source = TERMINAL_HTML
    loader = source[source.index("let workspaceDashboardRefreshVersion"):source.index('$("dashIndustrySort").addEventListener')]
    assert "const refreshVersion=++workspaceDashboardRefreshVersion" in loader
    assert "if(refreshVersion!==workspaceDashboardRefreshVersion)return" in loader
    assert loader.index("await Promise.allSettled(") < loader.index("if(refreshVersion!==workspaceDashboardRefreshVersion)return")
    assert loader.index("if(refreshVersion!==workspaceDashboardRefreshVersion)return") < loader.index('const selectedWatchlist=$("dashWatchlist").value')


def test_research_indicator_valuation_units_declaration_is_unique():
    # Regression guard for the browser SyntaxError that prevented the terminal
    # script from executing when loadResearchIndicators declared "units" twice.
    start = TERMINAL_HTML.index("async function loadResearchIndicators")
    end = TERMINAL_HTML.index("\nasync function ", start + 1)
    loader = TERMINAL_HTML[start:end]
    assert loader.count("const units=data.field_units||{};") == 1
    assert loader.count("const valuationUnits=data.field_units||{};") == 1



def test_terminal_script_has_no_escaped_newline_between_statements():
    # A literal backslash-n outside a JavaScript string breaks script parsing.
    assert "\\n$(" not in TERMINAL_HTML
