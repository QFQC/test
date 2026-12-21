from ashare import web


def test_research_dashboard_preserves_javascript_newline_escapes():
    response = web.research_dashboard(user={"id": "test-user"})
    html = response.body.decode("utf-8")

    # The dashboard is returned from a Python triple-quoted string. JavaScript
    # newline escapes must survive Python string evaluation as the two
    # characters \\ and n, rather than becoming literal line breaks inside
    # JavaScript single-quoted strings.
    assert "报告期：'+d.items.report_period+'\\n公告日期：" in html
    assert "数据来源：'+d.source+'\\n'" in html
    assert "模型：'+d.model_version+'\\n预测目标：" in html
    assert "股票池模型训练完成\\n模型标识：" in html

    # A syntax error in this inline script prevents every dashboard handler
    # from being registered, so keep representative bindings covered.
    assert "$('indicator').onclick=async" in html
    assert "$('fundamentals').onclick=async" in html
    assert "$('train').onclick=async" in html
    assert "$('poolTrain').onclick=async" in html
