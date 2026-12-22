from datetime import date

from ashare import web


def test_professional_chart_api_requires_explicit_passed_quality(monkeypatch):
    calls = {}

    def fake_get_daily_bars(code, **kwargs):
        calls["code"] = code
        calls.update(kwargs)
        return [{
            "code": code, "trade_date": date(2026, 12, 21),
            "open": 10.0, "high": 11.0, "low": 9.5, "close": 10.5,
            "volume": 1000, "source": "baostock", "adjust_type": "qfq",
        }]

    monkeypatch.setattr(web, "get_daily_bars", fake_get_daily_bars)
    result = web.daily_bars(
        code="sh600000",
        start_date=date(2026, 12, 1),
        end_date=date(2026, 12, 21),
        source="baostock",
        adjust_type="qfq",
    )

    assert calls["code"] == "sh600000"
    assert calls["exclude_failed_quality"] is True
    assert result["quality_policy"] == "explicit_passed_only"
    assert result["items"][0]["close"] == 10.5


def test_professional_chart_api_rejects_reversed_date_range():
    from fastapi import HTTPException
    import pytest

    with pytest.raises(HTTPException) as error:
        web.daily_bars(
            code="sh600000",
            start_date=date(2026, 12, 21),
            end_date=date(2026, 12, 1),
            source="baostock",
            adjust_type="qfq",
        )
    assert error.value.status_code == 422
