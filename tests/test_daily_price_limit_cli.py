from datetime import date

from ashare.data import daily_price_limit_cli


def test_cli_backfills_historical_date_range_with_free_baostock(monkeypatch, capsys):
    captured = {}
    def fake_refresh(start_date, end_date):
        captured.update(start_date=start_date, end_date=end_date)
        return {
            "source": "baostock_rule_v1",
            "trading_days": 3,
            "completed_days": 3,
            "failed_count": 0,
            "saved": 3,
        }

    monkeypatch.setattr(
        daily_price_limit_cli,
        "refresh_baostock_daily_price_limits",
        fake_refresh,
    )
    result = daily_price_limit_cli.main([
        "--start-date", "2026-12-16",
        "--end-date", "2026-12-18",
    ])

    assert result == 0
    assert captured == {
        "start_date": date(2026, 12, 16),
        "end_date": date(2026, 12, 18),
    }
    assert '"completed_days": 3' in capsys.readouterr().out


def test_cli_rejects_incomplete_historical_range(capsys):
    result = daily_price_limit_cli.main(["--start-date", "2026-12-16"])
    assert result == 1
    assert "ValueError" in capsys.readouterr().err


def test_cli_rejects_tushare_for_range_backfill(capsys):
    result = daily_price_limit_cli.main([
        "--start-date", "2026-12-16",
        "--end-date", "2026-12-18",
        "--limit-provider", "tushare",
    ])
    assert result == 1
    assert "ValueError" in capsys.readouterr().err
