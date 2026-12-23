"""Deterministic end-to-end smoke for the managed backtest CLI and engine."""

import json

import pandas as pd

from ashare.backtest import engine
from ashare.backtest.cli import main
from ashare.strategies.short_ma_alignment import MovingAverageAlignmentStrategy
from ashare.strategies.strategy_registry import strategy_registry


def _market_bars(dates, adjust_type):
    rows = []
    for index, trade_date in enumerate(dates):
        close = 10.0 + index * 0.05
        rows.append({
            "code": "sh600000",
            "trade_date": pd.Timestamp(trade_date),
            "open": close - 0.02,
            "high": close + 0.05,
            "low": close - 0.05,
            "close": close,
            "volume": 10_000_000.0,
            "amount": close * 10_000_000.0,
            "source": "baostock",
            "adjust_type": adjust_type,
            "preclose": close - 0.05 if index else close,
            "tradestatus": 1,
            "turn": 1.0,
        })
    return pd.DataFrame(rows)


def test_managed_backtest_cli_runs_deterministic_isolated_baseline(
    tmp_path, monkeypatch, capsys
):
    # The production image defaults to explicit schema checks. This fixture
    # must remain fully detached from every database, including an empty DB.
    monkeypatch.setenv("STOCK1_DATABASE_AUTO_INIT", "true")
    monkeypatch.delenv("STOCK1_TASK_STORE_DIR", raising=False)
    # Keep this CLI/engine smoke independent from test-collection order and
    # any registry isolation performed by other strategy tests.
    monkeypatch.setitem(
        strategy_registry._strategies,
        "short_ma_alignment",
        MovingAverageAlignmentStrategy,
    )

    dates = list(pd.bdate_range("2025-01-02", periods=24).date)
    signal_bars = _market_bars(dates, "qfq")
    execution_bars = _market_bars(dates, "none")
    calendar = dates[20:24]

    def fake_load_backtest_data(start_date, end_date, codes=None,
                                source="baostock", adjust_type="qfq", session=None,
                                include_fundamentals=False, **kwargs):
        frame = signal_bars if adjust_type == "qfq" else execution_bars
        result = frame[
            (frame["trade_date"].dt.date >= start_date)
            & (frame["trade_date"].dt.date <= end_date)
        ].copy().reset_index(drop=True)
        result.attrs["data_quality_evidence"] = {"status": "passed"}
        return result

    monkeypatch.setattr(engine, "load_backtest_data", fake_load_backtest_data)
    monkeypatch.setattr(engine, "load_calendar", lambda start, end: calendar)
    monkeypatch.setattr(
        engine,
        "load_stock_metadata",
        lambda codes: {
            "sh600000": {
                "code": "sh600000",
                "name": "CI deterministic fixture",
                "board": "主板",
                "listing_date": dates[0].isoformat(),
            }
        },
    )

    config_path = tmp_path / "backtest-smoke.yaml"
    config_path.write_text(
        """
backtest:
  start_date: "{start}"
  end_date: "{end}"
  strategy_name: "short_ma_alignment"
  strategy_params:
    short_period: 3
    middle_period: 5
    long_period: 10
    top_n: 1
  codes: ["sh600000"]
  source: "baostock"
  signal_adjust_type: "qfq"
  execution_adjust_type: "none"
  initial_cash: 100000
  commission_rate: 0
  min_commission: 0
  stamp_duty_rate: 0
  transfer_fee_rate: 0
  slippage_rate: 0
  max_participation_rate: 0.5
  max_position: 0.5
  max_single_weight: 0.5
  min_listing_days: 1
  lot_size: 100
  allow_unverified_limit_fill: true
  stop_loss_pct: null
""".format(start=calendar[0].isoformat(), end=calendar[-1].isoformat()),
        encoding="utf-8",
    )

    output_dir = tmp_path / "report"
    argv = ["--config", str(config_path), "--output", str(output_dir)]

    assert main(argv) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["strategy_name"] == "short_ma_alignment"
    assert first["initial_cash"] == 100000.0
    assert first["final_equity"] > first["initial_cash"]
    assert first["input_fingerprint"]
    assert (output_dir / "summary.json").is_file()
    assert (output_dir / "equity_curve.csv").is_file()
    assert (output_dir / "trades.csv").is_file()

    assert main(argv) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["input_fingerprint"] == first["input_fingerprint"]
    assert second["final_equity"] == first["final_equity"]
    assert second["total_return"] == first["total_return"]
