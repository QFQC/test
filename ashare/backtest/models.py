from dataclasses import dataclass, field
from datetime import date, datetime
from math import isfinite
from numbers import Real
from typing import Optional


class BacktestError(RuntimeError):
    """Base exception for backtest failures."""


@dataclass
class BacktestConfig:
    start_date: date
    end_date: date
    strategy_name: str
    strategy_params: dict = field(default_factory=dict)
    codes: Optional[list[str]] = None
    stock_pool: Optional[list[str]] = None
    factor_data_path: Optional[str] = None
    security_status_path: Optional[str] = None
    corporate_actions_path: Optional[str] = None
    corporate_action_strict: bool = False
    delisting_settlements_path: Optional[str] = None
    security_reorganizations_path: Optional[str] = None
    historical_price_limits_path: Optional[str] = None
    historical_limit_rules_path: Optional[str] = None
    stale_price_warning_sessions: int = 5
    initial_cash: float = 1_000_000.0
    source: str = "baostock"
    signal_adjust_type: str = "qfq"
    execution_adjust_type: str = "none"
    allow_adjusted_execution: bool = False
    benchmark_code: Optional[str] = None
    commission_rate: float = 0.0003
    min_commission: float = 5.0
    stamp_duty_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001
    slippage_rate: float = 0.001
    max_participation_rate: float = 0.10
    max_position: float = 0.95
    max_single_weight: float = 0.10
    min_listing_days: int = 60
    lot_size: int = 100
    allow_unverified_limit_fill: bool = False
    cancel_unfilled_orders_daily: bool = True
    stop_loss_pct: Optional[float] = 0.08
    take_profit_pct: Optional[float] = None
    trailing_stop_pct: Optional[float] = None
    max_holding_days: Optional[int] = None
    # V14 portfolio risk controls (appended to preserve positional compatibility).
    industry_data_path: Optional[str] = None
    max_industry_weight: float = 0.30
    position_sizing_mode: str = "equal_weight"
    risk_budget_per_position: float = 0.03
    volatility_lookback: int = 20
    historical_fee_schedule_path: Optional[str] = None
    # Immutable owner-scoped strategy snapshot identity used for reproducible runs.
    strategy_version_ref: Optional[dict] = None

    def __post_init__(self):
        if not isinstance(self.start_date, date) or not isinstance(self.end_date, date):
            raise ValueError("start_date/end_date 必须是 date 或 datetime")
        if isinstance(self.start_date, datetime):
            self.start_date = self.start_date.date()
        if isinstance(self.end_date, datetime):
            self.end_date = self.end_date.date()
        if self.start_date > self.end_date:
            raise ValueError("start_date 不能晚于 end_date")
        if not isinstance(self.strategy_name, str) or not self.strategy_name.strip():
            raise ValueError("strategy_name 不能为空")
        if not isinstance(self.strategy_params, dict):
            raise ValueError("strategy_params 必须是字典")
        if not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("source 必须是非空字符串")
        for field_name in ("signal_adjust_type", "execution_adjust_type"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or value not in ("none", "qfq", "hfq"):
                raise ValueError(f"{field_name} 仅支持 none/qfq/hfq")
        for field_name in ("codes", "stock_pool"):
            values = getattr(self, field_name)
            if values is None:
                continue
            if not isinstance(values, list) or not values:
                raise ValueError(f"{field_name} 必须是非空字符串列表")
            if any(not isinstance(value, str) or not value.strip() for value in values):
                raise ValueError(f"{field_name} 必须只包含非空字符串代码")
            normalized = [value.strip() for value in values]
            if len(normalized) != len(set(normalized)):
                raise ValueError(f"{field_name} 不得包含重复代码")
            setattr(self, field_name, normalized)
        for field_name in (
            "allow_adjusted_execution", "allow_unverified_limit_fill",
            "cancel_unfilled_orders_daily", "corporate_action_strict",
        ):
            if not isinstance(getattr(self, field_name), bool):
                raise ValueError(f"{field_name} 必须是布尔值")
        if self.corporate_action_strict and not self.corporate_actions_path:
            raise ValueError(
                "启用 corporate_action_strict 时必须配置 corporate_actions_path"
            )
        # Normalize configurable numeric values once; reject bools and strings.
        def _finite_number(name, value, *, minimum=None, maximum=None,
                           min_inclusive=True, max_inclusive=True):
            if isinstance(value, bool) or not isinstance(value, Real):
                raise ValueError(f"{name} 必须是数值")
            normalized = float(value)
            if not isfinite(normalized):
                raise ValueError(f"{name} 必须是有限数值")
            if minimum is not None and (
                normalized < minimum if min_inclusive else normalized <= minimum
            ):
                raise ValueError(f"{name} 超出允许范围")
            if maximum is not None and (
                normalized > maximum if max_inclusive else normalized >= maximum
            ):
                raise ValueError(f"{name} 超出允许范围")
            setattr(self, name, normalized)
            return normalized

        _finite_number("initial_cash", self.initial_cash, minimum=0, min_inclusive=False)
        for name in ("max_position", "max_single_weight", "max_industry_weight",
                     "risk_budget_per_position", "max_participation_rate"):
            _finite_number(name, getattr(self, name), minimum=0, maximum=1,
                           min_inclusive=False)
        if self.max_single_weight > self.max_position:
            raise ValueError("max_single_weight 不能大于 max_position")
        if self.position_sizing_mode not in ("equal_weight", "risk_budget"):
            raise ValueError("position_sizing_mode 仅支持 equal_weight/risk_budget")
        if not isinstance(self.volatility_lookback, int) or isinstance(self.volatility_lookback, bool) or self.volatility_lookback < 5:
            raise ValueError("volatility_lookback 必须是至少 5 的整数")
        if not isinstance(self.lot_size, int) or isinstance(self.lot_size, bool) or self.lot_size <= 0:
            raise ValueError("lot_size 必须是正整数")
        for name in ("commission_rate", "min_commission", "stamp_duty_rate",
                     "transfer_fee_rate", "slippage_rate"):
            _finite_number(name, getattr(self, name), minimum=0)
        for name in ("stop_loss_pct", "take_profit_pct", "trailing_stop_pct"):
            value = getattr(self, name)
            if value is not None:
                _finite_number(name, value, minimum=0, maximum=1,
                               min_inclusive=False, max_inclusive=False)
        if (
            not isinstance(self.min_listing_days, int)
            or isinstance(self.min_listing_days, bool)
            or self.min_listing_days < 0
        ):
            raise ValueError('min_listing_days 必须是非负整数')
        for name in ('factor_data_path', 'security_status_path', 'corporate_actions_path', 'delisting_settlements_path', 'security_reorganizations_path', 'historical_price_limits_path', 'historical_limit_rules_path', 'industry_data_path', 'historical_fee_schedule_path'):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f'{name} 必须是非空文件路径字符串')
        if (not isinstance(self.stale_price_warning_sessions, int)
                or isinstance(self.stale_price_warning_sessions, bool)
                or self.stale_price_warning_sessions <= 0):
            raise ValueError("stale_price_warning_sessions 必须是正整数")
        if self.max_holding_days is not None and (
            not isinstance(self.max_holding_days, int)
            or isinstance(self.max_holding_days, bool)
            or self.max_holding_days <= 0
        ):
            raise ValueError("max_holding_days 必须是正整数")


@dataclass
class Order:
    order_id: int
    code: str
    side: str
    signal_date: date
    execute_date: date
    quantity: int
    reason: str = ""
    status: str = "pending"
    reject_reason: Optional[str] = None
    filled_quantity: int = 0
    attempt_count: int = 0
    gross_filled_amount: float = 0.0
    commission_paid: float = 0.0
    stamp_duty_paid: float = 0.0
    transfer_fee_paid: float = 0.0
    fee_schedule: Optional[dict] = None
    fee_schedule_source: Optional[str] = None
    attribution: dict = field(default_factory=dict)

    @property
    def remaining_quantity(self) -> int:
        return max(0, int(self.quantity) - int(self.filled_quantity))


@dataclass
class Fill:
    order_id: int
    code: str
    side: str
    trade_date: date
    quantity: int
    price: float
    gross_amount: float
    commission: float
    stamp_duty: float
    transfer_fee: float
    slippage: float
    net_cash_change: float
    attribution: dict = field(default_factory=dict)


@dataclass
class Position:
    code: str
    quantity: int = 0
    sellable_quantity: int = 0
    average_cost: float = 0.0
    last_price: float = 0.0
    market_value: float = 0.0
    buy_date: Optional[date] = None
    last_price_date: Optional[date] = None
    stale_sessions: int = 0
    valuation_status: str = "fresh"
    pending_bonus_quantity: int = 0
    entry_attributions: list[dict] = field(default_factory=list)


@dataclass
class BacktestResult:
    strategy_name: str
    start_date: date
    end_date: date
    initial_cash: float
    final_equity: float
    total_return: float
    annualized_return: float
    max_drawdown: float
    sharpe_ratio: Optional[float]
    win_rate: Optional[float]
    profit_loss_ratio: Optional[float]
    annualized_volatility: Optional[float] = None
    calmar_ratio: Optional[float] = None
    turnover: Optional[float] = None
    total_trading_costs: float = 0.0
    benchmark_return: Optional[float] = None
    strategy_aligned_return: Optional[float] = None
    excess_return: Optional[float] = None
    benchmark_correlation: Optional[float] = None
    benchmark_aligned_sessions: int = 0
    equity_curve: list[dict] = field(default_factory=list)
    trades: list[dict] = field(default_factory=list)
    orders: list[dict] = field(default_factory=list)
    daily_positions: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)

    def to_dict(self):
        return {
            "strategy_name": self.strategy_name,
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "initial_cash": self.initial_cash,
            "final_equity": self.final_equity,
            "total_return": self.total_return,
            "annualized_return": self.annualized_return,
            "max_drawdown": self.max_drawdown,
            "sharpe_ratio": self.sharpe_ratio,
            "win_rate": self.win_rate,
            "profit_loss_ratio": self.profit_loss_ratio,
            "annualized_volatility": self.annualized_volatility,
            "calmar_ratio": self.calmar_ratio,
            "turnover": self.turnover,
            "total_trading_costs": self.total_trading_costs,
            "benchmark_return": self.benchmark_return,
            "strategy_aligned_return": self.strategy_aligned_return,
            "excess_return": self.excess_return,
            "benchmark_correlation": self.benchmark_correlation,
            "benchmark_aligned_sessions": self.benchmark_aligned_sessions,
            "equity_curve": self.equity_curve,
            "trades": self.trades,
            "orders": self.orders,
            "daily_positions": self.daily_positions,
            "warnings": self.warnings,
            "metadata": self.metadata,
        }
