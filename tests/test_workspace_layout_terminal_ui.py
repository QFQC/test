from pathlib import Path


def test_workspace_layout_settings_controls_are_connected_to_persistent_api():
    source = (Path(__file__).resolve().parents[1] / "ashare" / "v130_terminal.py").read_text(
        encoding="utf-8"
    )

    for element_id in (
        "workspaceLayoutName", "workspaceLayoutSelect", "workspaceLayoutCreate",
        "workspaceLayoutSave", "workspaceLayoutLoad", "workspaceLayoutDefault", "workspaceLayoutReset",
    ):
        assert f'id="{element_id}"' in source

    assert '"/api/v1/workspace/layouts"' in source
    assert '"/api/v1/workspace/layouts/"+encodeURIComponent(id)' in source
    assert '"/api/v1/workspace/layouts/"+encodeURIComponent(currentWorkspaceLayout.id)+"/default"' in source
    assert '"/api/v1/workspace/layouts/reset"' in source
    assert "expected_version:currentWorkspaceLayout.version" in source

    # The saved snapshot contains the supported workbench, chart, screener,
    # money-flow and multi-chart state; restoring it reapplies the saved page.
    assert "function captureWorkspaceLayout()" in source
    assert 'active_page:active?.dataset.page||"workspace"' in source
    assert "chart:{code:" in source
    assert "screener:{logic:" in source
    assert "money_flow:{code:" in source
    assert "multi_chart:{count:" in source
    assert "function applyWorkspaceLayout(layout)" in source
    assert "applyWorkspaceLayout(currentWorkspaceLayout.layout)" in source
    assert 'applyWorkspaceLayout({})' in source
    assert "if(restoreDefault&&chosen)" in source

    # Navigation uses the existing placeholder page for the AI assistant and
    # keeps the settings page behind the same navigation controller.
    assert 'const showSettings=button.dataset.page==="settings"' in source
    assert 'if(button.dataset.page==="assistant")loadAiStrategyChoices()' in source
    assert 'if(showSettings){loadSettingsAccount();loadUserPreferences();loadSettingsIntegrations();}' in source

    # The global task entry leads to the persisted workbench task/alert summary.
    assert 'id="globalTaskEntry"' in source
    assert '$("dashTasks")?.scrollIntoView' in source
    assert 'id="dashRefresh"' in source
    assert 'dashboardApi("/api/v1/workspace/task-alert-summary?limit=6")' in source
    assert 'dashboardApi("/api/v1/backtests/runs?limit=6")' in source
    assert "(t.recent_completed||[])" in source
    assert "(trainingData.recent_completed||[])" in source
    assert "const events=a.recent||[]" in source
