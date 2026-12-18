from datetime import date

import pandas as pd

from ashare import web


SIGNAL_DATE = date(2026, 12, 17)


def _market_frame():
    return pd.DataFrame([
        {"code": "sh600000", "trade_date": SIGNAL_DATE, "close": 10.0},
        {"code": "sh600001", "trade_date": SIGNAL_DATE, "close": 20.0},
        {"code": "sh600002", "trade_date": date(2026, 12, 16), "close": 30.0},
    ])


def _load_market_frame(codes, signal_date, lookback_days, source, adjust_type):
    # Mirrors the normalized, de-duplicated universe returned by the loader.
    return ["sh600000", "sh600001", "sh600002"], _market_frame()


def test_factor_api_reports_requested_universe_coverage(monkeypatch):
    monkeypatch.setattr(web, "_load_market_frame", _load_market_frame)
    monkeypatch.setattr(web, "_calculate_factor_frame", lambda frame, factors: frame.assign(momentum=0.5))
    monkeypatch.setattr(web, "_market_coverage", lambda frame, codes: {"included_codes": list(codes)})

    request = web.FactorCalculationRequest(
        codes=["sh600000", "sh600001", "sh600002", "sh600000"],
        factors=["momentum"],
        signal_date=SIGNAL_DATE,
    )
    result = web.calculate_factor_api(request)

    assert result["data_coverage_summary"] == {
        "requested_symbols": 3,
        "included_symbols": 2,
        "excluded_symbols": 1,
        "coverage_rate": 2 / 3,
        "excluded_codes": ["sh600002"],
    }
    assert {item["code"] for item in result["items"]} == {"sh600000", "sh600001"}


def test_strategy_api_reports_requested_universe_coverage(monkeypatch):
    import ashare.strategies.strategy_context as strategy_context
    from importlib import import_module
    strategy_registry_module = import_module("ashare.strategies.strategy_registry")
    import ashare.strategies.strategy_service as strategy_service

    monkeypatch.setattr(web, "_load_market_frame", _load_market_frame)
    monkeypatch.setattr(strategy_registry_module.strategy_registry, "contains", lambda name: True)
    monkeypatch.setattr(strategy_context, "StrategyContext", lambda **kwargs: kwargs)

    class Result:
        @staticmethod
        def to_dict():
            return {"signals": []}

    monkeypatch.setattr(strategy_service, "run_strategy", lambda **kwargs: Result())
    monkeypatch.setattr(web, "_market_coverage", lambda frame, codes: {"included_codes": list(codes)})

    request = web.StrategyRunRequest(
        strategy_name="coverage-test",
        signal_date=SIGNAL_DATE,
        codes=["sh600000", "sh600001", "sh600002", "sh600000"],
        apply_risk_filter=False,
    )
    result = web.run_strategy_api(request)

    assert result["data_coverage_summary"] == {
        "requested_symbols": 3,
        "included_symbols": 2,
        "excluded_symbols": 1,
        "coverage_rate": 2 / 3,
        "excluded_codes": ["sh600002"],
    }
    assert result["execution_notice"].startswith("Research signal output only")
