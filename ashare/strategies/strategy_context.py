from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

import pandas as pd


@dataclass
class StrategyContext:
    signal_date: date
    market_data: pd.DataFrame
    execute_date: Optional[date] = None
    factor_data: Optional[pd.DataFrame] = None
    stock_pool: Optional[list] = None
    benchmark_data: Optional[pd.DataFrame] = None
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        if isinstance(self.signal_date, datetime):
            self.signal_date = self.signal_date.date()

        if not isinstance(self.signal_date, date):
            raise TypeError("signal_date 必须是 date")

        if self.execute_date is not None:
            if isinstance(self.execute_date, datetime):
                self.execute_date = self.execute_date.date()

            if not isinstance(self.execute_date, date):
                raise TypeError("execute_date 必须是 date")

            if self.execute_date <= self.signal_date:
                raise ValueError(
                    "execute_date 必须晚于 signal_date"
                )

        if not isinstance(self.market_data, pd.DataFrame):
            raise TypeError("market_data 必须是 DataFrame")

        if self.factor_data is not None:
            if not isinstance(self.factor_data, pd.DataFrame):
                raise TypeError("factor_data 必须是 DataFrame")

        if self.stock_pool is not None:
            self.stock_pool = list(dict.fromkeys(self.stock_pool))

    def get_market_snapshot(self):
        """只返回信号日期及以前的数据。"""
        if "trade_date" not in self.market_data.columns:
            raise ValueError("market_data 缺少 trade_date")

        data = self.market_data.copy()
        data["trade_date"] = pd.to_datetime(
            data["trade_date"], errors="coerce"
        )

        if data["trade_date"].isna().any():
            raise ValueError("行情数据包含无效 trade_date")

        return data[
            data["trade_date"].dt.date <= self.signal_date
        ].copy()

    def get_latest_market_data(self):
        """获取每只股票截至 signal_date 的最新一条行情。"""
        data = self.get_market_snapshot()

        if "code" not in data.columns:
            raise ValueError("market_data 缺少 code")

        return (
            data.sort_values(
                ["code", "trade_date"],
                kind="stable",
            )
            .groupby("code", sort=False)
            .tail(1)
            .reset_index(drop=True)
        )

    def get_factor_snapshot(self):
        """获取信号日期可用的因子截面。"""
        if self.factor_data is None:
            return pd.DataFrame()

        data = self.factor_data.copy()

        if "trade_date" not in data.columns:
            raise ValueError("factor_data 缺少 trade_date")

        data["trade_date"] = pd.to_datetime(
            data["trade_date"], errors="coerce"
        )

        if data["trade_date"].isna().any():
            raise ValueError("因子数据包含无效 trade_date")

        data = data[
            data["trade_date"].dt.date == self.signal_date
        ]

        # The market-data query enriches adjusted price bars with the
        # same-day Baostock valuation snapshot (pe_ttm/pb_mrq/ps_ttm/
        # pcf_ncf_ttm/is_st). Those are point-in-time market fields and do
        # not carry a financial-report publication date. Keep the stricter
        # publication-date requirement for fundamental inputs, including
        # pe_ttm when it is supplied without the market-snapshot markers.
        market_snapshot_columns = {
            "pb_mrq", "ps_ttm", "pcf_ncf_ttm", "is_st",
        }
        has_market_snapshot = bool(
            market_snapshot_columns.intersection(data.columns)
        )
        fundamental_columns = {
            "pb", "roe", "revenue_growth", "profit_growth", "debt_ratio",
        }
        if not has_market_snapshot:
            fundamental_columns.add("pe_ttm")
        has_fundamental_values = bool(
            fundamental_columns.intersection(data.columns)
        )
        if has_fundamental_values and "report_publish_date" not in data.columns:
            raise ValueError(
                "基本面因子必须提供 report_publish_date，避免未来函数"
            )

        if "report_publish_date" in data.columns:
            data["report_publish_date"] = pd.to_datetime(
                data["report_publish_date"], errors="coerce"
            )
            if data["report_publish_date"].isna().any():
                raise ValueError("因子数据包含无效 report_publish_date")
            # Without an intraday publication timestamp, same-day filings
            # cannot be proven available before the close-based signal.
            data = data[
                data["report_publish_date"].dt.date < self.signal_date
            ]

        return data.copy()
