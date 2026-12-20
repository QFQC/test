from datetime import date

import pandas as pd

from ashare.data import baostock_price_limit_provider as provider_module


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Session:
    def __init__(self, listing_date=date(2026, 12, 11)):
        self.listing_date = listing_date

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, statement):
        return _Rows([type("StockRow", (), {"code": "sh600000", "listing_date": self.listing_date, "delisting_date": None, "listing_status": "listed"})()])
    def scalars(self, statement):
        return _Rows([self.listing_date])


class _Provider:
    def __init__(self, is_st=0, sessions=6):
        self.is_st = is_st
        self.sessions = sessions

    def get_daily_market_snapshot(self, trade_date):
        return pd.DataFrame([{
            "code": "sh600000", "trade_date": trade_date,
            "preclose": 10.0, "tradestatus": 1, "is_st": self.is_st,
            "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2,
            "volume": 100000.0, "amount": 1020000.0, "turn": 1.2,
            "pct_chg": 2.0, "pe_ttm": 10.0, "pb_mrq": 1.0,
            "ps_ttm": 1.2, "pcf_ncf_ttm": 2.0,
            "source": "baostock", "adjust_type": "none",
        }])

    def query_trade_dates(self, start_date, end_date):
        days = pd.bdate_range(end=end_date, periods=self.sessions)
        return pd.DataFrame({
            "calendar_date": days.strftime("%Y-%m-%d"),
            "is_trading_day": [1] * len(days),
        })


def test_free_provider_calculates_limits_from_same_day_st_state_and_preclose(monkeypatch):
    day = date(2026, 12, 18)
    monkeypatch.setattr(provider_module, "SessionLocal", lambda: _Session())
    saved = {}
    monkeypatch.setattr(provider_module, "save_daily_price_limits", lambda rows: saved.update(rows=rows) or {"saved": len(rows), "source": rows[0]["source"]})
    import ashare.data.storage as storage
    monkeypatch.setattr(storage, "upsert_daily_bars", lambda frame: len(frame))

    result = provider_module._collect(_Provider(is_st=0, sessions=6), day)
    assert result["saved"] == 1
    assert saved["rows"][0]["upper_limit"].__str__() == "11.00"
    assert saved["rows"][0]["lower_limit"].__str__() == "9.00"
    assert saved["rows"][0]["security_status"] == "active"


def test_free_provider_uses_historical_st_state(monkeypatch):
    day = date(2026, 12, 18)
    monkeypatch.setattr(provider_module, "SessionLocal", lambda: _Session())
    saved = {}
    monkeypatch.setattr(provider_module, "save_daily_price_limits", lambda rows: saved.update(rows=rows) or {"saved": len(rows), "source": rows[0]["source"]})
    import ashare.data.storage as storage
    monkeypatch.setattr(storage, "upsert_daily_bars", lambda frame: len(frame))

    result = provider_module._collect(_Provider(is_st=1, sessions=6), day)
    assert result["saved"] == 1
    assert saved["rows"][0]["upper_limit"].__str__() == "10.50"
    assert saved["rows"][0]["lower_limit"].__str__() == "9.50"


def test_free_provider_persists_ipo_no_limit_sessions_explicitly(monkeypatch):
    day = date(2026, 12, 18)
    monkeypatch.setattr(
        provider_module, "SessionLocal",
        lambda: _Session(date(2026, 12, 14)),
    )
    import ashare.data.storage as storage
    monkeypatch.setattr(storage, "upsert_daily_bars", lambda frame: len(frame))
    saved = []
    monkeypatch.setattr(provider_module, "save_daily_price_limits", lambda rows: saved.extend(rows) or {"saved": len(rows), "source": "baostock_rule_v1"})
    result = provider_module._collect(_Provider(sessions=5), day)
    assert result["saved"] == 1
    assert saved[0]["security_status"] == "no_limit"
    assert saved[0]["upper_limit"] == saved[0]["lower_limit"]


def test_free_provider_skips_legacy_first_day_special_limit_without_guessing(monkeypatch):
    day = date(2020, 1, 3)
    class OldStockSession(_Session):
        def execute(self, statement):
            return _Rows([type("StockRow", (), {
                "code": "sh600000", "listing_date": date(2010, 1, 1),
                "delisting_date": None, "listing_status": "listed",
            })()])
    monkeypatch.setattr(provider_module, "SessionLocal", lambda: OldStockSession())
    import ashare.data.storage as storage
    monkeypatch.setattr(storage, "upsert_daily_bars", lambda frame: len(frame))
    saved = []
    monkeypatch.setattr(provider_module, "save_daily_price_limits", lambda rows: saved.extend(rows) or {"saved": len(rows), "source": "baostock_rule_v1"})
    result = provider_module._collect(_Provider(sessions=1), day)
    assert result["saved"] == 0
    assert saved == []
    assert result["skipped"]["ipo_special_limit_unsupported"] == 1



def test_free_provider_skips_legacy_ipo_special_first_session(monkeypatch):
    day = date(2026, 12, 18)
    monkeypatch.setattr(provider_module, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(provider_module, "ipo_no_limit_sessions", lambda code, listing_date: 0)
    monkeypatch.setattr(provider_module, "ipo_special_limit_sessions", lambda code, listing_date: 1)
    import ashare.data.storage as storage
    monkeypatch.setattr(storage, "upsert_daily_bars", lambda frame: len(frame))
    saved = []
    monkeypatch.setattr(
        provider_module,
        "save_daily_price_limits",
        lambda rows: saved.extend(rows) or {"saved": len(rows), "source": "baostock_rule_v1"},
    )

    result = provider_module._collect(_Provider(sessions=1), day)

    assert result["saved"] == 0
    assert saved == []
    assert result["skipped"]["ipo_legacy_special_first_session"] == 1



def test_historical_range_backfill_reuses_provider_and_aggregates_daily_results(monkeypatch):
    start = date(2026, 12, 16)
    end = date(2026, 12, 18)
    monkeypatch.setattr(provider_module, "SessionLocal", lambda: _Session())
    import ashare.data.storage as storage
    monkeypatch.setattr(storage, "upsert_daily_bars", lambda frame: len(frame))
    saved_days = []

    def save(rows):
        saved_days.append(rows[0]["trade_date"])
        return {"saved": len(rows), "source": rows[0]["source"]}

    monkeypatch.setattr(provider_module, "save_daily_price_limits", save)
    result = provider_module.refresh_baostock_daily_price_limits(
        start, end, provider=_Provider(sessions=6),
    )

    assert result["trading_days"] == 3
    assert result["completed_days"] == 3
    assert result["failed_count"] == 0
    assert result["saved"] == 3
    assert saved_days == [date(2026, 12, 16), date(2026, 12, 17), date(2026, 12, 18)]
