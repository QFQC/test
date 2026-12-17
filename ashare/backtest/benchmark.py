import pandas as pd


def compare_benchmark(equity_curve, benchmark_bars):
    """
    Align strategy and benchmark on common trading dates.
    Returns period returns from the first aligned observation, excess return,
    daily-return correlation and aligned session count.
    """
    empty = {
        "benchmark_return": None,
        "strategy_aligned_return": None,
        "excess_return": None,
        "correlation": None,
        "aligned_sessions": 0,
    }
    if not equity_curve or benchmark_bars is None or benchmark_bars.empty:
        return empty

    strategy = pd.DataFrame(equity_curve)
    if not {"trade_date", "equity"}.issubset(strategy.columns):
        return empty
    if not {"trade_date", "close"}.issubset(benchmark_bars.columns):
        return empty

    strategy = strategy[["trade_date", "equity"]].copy()
    strategy["trade_date"] = pd.to_datetime(strategy["trade_date"], errors="coerce")
    strategy["equity"] = pd.to_numeric(strategy["equity"], errors="coerce")
    strategy = strategy.dropna().sort_values("trade_date")
    strategy = strategy.drop_duplicates("trade_date", keep="last")

    benchmark = benchmark_bars[["trade_date", "close"]].copy()
    benchmark["trade_date"] = pd.to_datetime(benchmark["trade_date"], errors="coerce")
    benchmark["close"] = pd.to_numeric(benchmark["close"], errors="coerce")
    benchmark = benchmark.dropna().sort_values("trade_date")
    benchmark = benchmark.drop_duplicates("trade_date", keep="last")

    merged = strategy.merge(benchmark, on="trade_date", how="inner").sort_values("trade_date")
    if len(merged) < 2:
        return empty
    if merged["equity"].iloc[0] <= 0 or merged["close"].iloc[0] <= 0:
        return empty

    strategy_return = merged["equity"].iloc[-1] / merged["equity"].iloc[0] - 1
    benchmark_return = merged["close"].iloc[-1] / merged["close"].iloc[0] - 1
    daily = merged[["equity", "close"]].pct_change().dropna()
    correlation = daily["equity"].corr(daily["close"]) if len(daily) >= 2 else None

    return {
        "benchmark_return": float(benchmark_return),
        "strategy_aligned_return": float(strategy_return),
        "excess_return": float(strategy_return - benchmark_return),
        "correlation": float(correlation) if pd.notna(correlation) else None,
        "aligned_sessions": int(len(merged)),
    }
