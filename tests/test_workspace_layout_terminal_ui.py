from pathlib import Path


def test_workspace_layout_settings_controls_are_connected_to_persistent_api():
    source = (Path(__file__).resolve().parents[1] / "ashare" / "v130_terminal.py").read_text(
        encoding="utf-8"
    )
    for element_id in (
        "workspaceLayoutName", "workspaceLayoutSelect", "workspaceLayoutJson",
        "workspaceLayoutSave", "workspaceLayoutUpdate", "workspaceLayoutRestore",
        "workspaceLayoutDefault", "workspaceLayoutDelete", "workspaceLayoutReset",
    ):
        assert f'id="{element_id}"' in source
    assert '"/api/v1/workspace/layouts"' in source
    assert '"/api/v1/workspace/layouts/"+encodeURIComponent(item.id)' in source
    assert '"/api/v1/workspace/layouts/"+encodeURIComponent(item.id)+"/default"' in source
    assert '"/api/v1/workspace/layouts/reset"' in source
    assert "expected_version:item.version" in source
    assert "applyWorkspaceLayout(item.layout)" in source
    assert "restoreDefaultWorkspaceLayout()" in source
    assert 'const showAssistant=button.dataset.page==="assistant"' in source
    assert '$("assistant").hidden=!showAssistant' in source
    assert "visible_pages" in source
    assert 'throw new Error("可见页面必须是数组")' in source
    assert "setWorkspacePageChecks(item.layout?.visible_pages" in source
    assert "工作台和系统设置必须保留为可见页面" in source
    assert 'id="workspaceLayoutPages"' in source
    assert 'value="settings" checked disabled' in source
    assert 'value="workspace" checked disabled' in source
    assert "restoreDefaultWorkspaceLayout()" in source
    assert "if(showSettings){loadSettingsAccount();loadWorkspaceLayouts()}" in source
    assert 'id="workspaceOpsRefresh"' in source
    assert '"/api/v1/research/data-center/tasks?limit=100"' in source
    assert '"/api/v1/research/alerts/price-rules/events?limit=100"' in source
    assert 'String(item.status).toLowerCase()==="completed"' in source
