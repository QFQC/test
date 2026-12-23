from pathlib import Path


def test_strategy_editor_exposes_typed_parameter_controls_and_json_fallback():
    source = Path("ashare/v130_terminal.py").read_text(encoding="utf-8")

    assert 'id="strategyParamFields"' in source
    assert 'id="strategyParams"' in source
    assert "function renderStrategyParamFields(params)" in source
    assert 'setAttribute("data-param-type","boolean")' in source
    assert 'setAttribute("data-param-type","number")' in source
    assert 'setAttribute("data-param-type","string")' in source
    assert 'setAttribute("data-param-type","json")' in source
    assert "function syncStrategyParamFields()" in source


def test_strategy_template_and_version_loads_refresh_structured_parameter_controls():
    source = Path("ashare/v130_terminal.py").read_text(encoding="utf-8")

    assert 'renderStrategyParamFields(strategyTemplates[0].default_params||{})' in source
    assert 'renderStrategyParamFields(item.default_params||{})' in source
    assert 'renderStrategyParamFields(latest.params)' in source
    assert 'renderStrategyParamFields(result.params)' in source
