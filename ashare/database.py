
from datetime import date, datetime
import os
from zoneinfo import ZoneInfo
from pathlib import Path

from sqlalchemy import (
    create_engine,
    event,
    CHAR,
    String,
    Float,
    Integer,
    BigInteger,
    Date,
    DateTime,
    Boolean,
    Text,
    Numeric,
    CheckConstraint,
    UniqueConstraint,
    Index,
    ForeignKey,
    func,
    inspect,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    sessionmaker,
    relationship,
)

from ashare.config import PROJECT_ROOT, get_config_value


class Base(DeclarativeBase):
    pass

def now_shanghai_naive():
    """获取北京时间，并转换为 SQLite 兼容的无时区时间。"""
    return datetime.now(
        ZoneInfo("Asia/Shanghai")
    ).replace(tzinfo=None)

# 1. 股票基础信息
from decimal import Decimal


class PaperAccount(Base):
    __tablename__ = "paper_accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="CNY", server_default="CNY")
    initial_cash: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    cash_balance: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    reserved_cash: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False, default=Decimal("0"))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    last_execution_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive, onupdate=now_shanghai_naive)

    __table_args__ = (
        CheckConstraint("initial_cash > 0", name="ck_paper_account_initial_cash"),
        CheckConstraint("cash_balance >= reserved_cash AND reserved_cash >= 0", name="ck_paper_account_available_cash"),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_paper_account_status"),
    )


class StockStrategyDefinition(Base):
    """ORM metadata for the existing owner-scoped immutable strategy registry."""

    __tablename__ = "stock_strategy_definitions"

    id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    strategy_key: Mapped[str] = mapped_column(String(80), nullable=False)
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    __table_args__ = (
        UniqueConstraint("owner_id", "name", name="uq_stock_strategy_owner_name"),
        Index("idx_stock_strategy_owner_updated", "owner_id", "is_archived", "updated_at"),
    )


class PaperStrategySignal(Base):
    """Immutable owner-scoped strategy signal tied to one saved strategy version."""

    __tablename__ = "paper_strategy_signals"

    signal_id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    signal_run_id: Mapped[str] = mapped_column(CHAR(36), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False)
    strategy_definition_id: Mapped[str] = mapped_column(
        CHAR(36), ForeignKey("stock_strategy_definitions.id", ondelete="RESTRICT"), nullable=False
    )
    strategy_version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    strategy_key: Mapped[str] = mapped_column(String(80), nullable=False)
    config_sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    signal_date: Mapped[date] = mapped_column(Date, nullable=False)
    execute_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    code: Mapped[str] = mapped_column(String(10), nullable=False)
    action: Mapped[str] = mapped_column(String(8), nullable=False)
    score: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    target_weight: Mapped[Decimal | None] = mapped_column(Numeric(12, 8), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)

    __table_args__ = (
        UniqueConstraint("signal_run_id", "code", name="uq_paper_strategy_signal_run_code"),
        CheckConstraint("strategy_version_number > 0", name="ck_paper_strategy_signal_version"),
        CheckConstraint("action IN ('buy','sell','hold')", name="ck_paper_strategy_signal_action"),
        CheckConstraint("execute_date IS NULL OR execute_date >= signal_date", name="ck_paper_strategy_signal_dates"),
        Index("idx_paper_strategy_signal_owner_date", "owner_id", "signal_date", "execute_date"),
        Index("idx_paper_strategy_signal_strategy_version", "strategy_definition_id", "strategy_version_number"),
    )


class PaperOrder(Base):
    __tablename__ = "paper_orders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), nullable=False)
    client_order_id: Mapped[str] = mapped_column(String(128), nullable=False)
    code: Mapped[str] = mapped_column(String(10), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    order_type: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    limit_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    filled_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    average_fill_price: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False, default=Decimal("0"))
    cumulative_fees: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False, default=Decimal("0"))
    reserved_amount: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False, default=Decimal("0"))
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    reject_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    market_snapshot_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Immutable, queryable execution attribution; reason remains human-readable only.
    model_version_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    model_comparison_run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    model_comparison_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    strategy_signal_id: Mapped[str | None] = mapped_column(
        CHAR(36), ForeignKey("paper_strategy_signals.signal_id", ondelete="RESTRICT"), nullable=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive, onupdate=now_shanghai_naive)

    __table_args__ = (
        UniqueConstraint("account_id", "client_order_id", name="uq_paper_order_client_id"),
        CheckConstraint("side IN ('buy', 'sell')", name="ck_paper_order_side"),
        CheckConstraint("order_type IN ('limit', 'market')", name="ck_paper_order_type"),
        CheckConstraint("quantity > 0 AND filled_quantity >= 0 AND filled_quantity <= quantity", name="ck_paper_order_quantity"),
        CheckConstraint("status IN ('pending', 'partially_filled', 'filled', 'cancelled', 'rejected', 'expired')", name="ck_paper_order_status"),
        CheckConstraint("(order_type = 'limit' AND limit_price > 0) OR (order_type = 'market' AND limit_price IS NULL)", name="ck_paper_order_limit_price"),
        CheckConstraint("model_version_id IS NULL OR model_version_id > 0", name="ck_paper_order_model_version"),
        CheckConstraint("model_comparison_run_id IS NULL OR model_comparison_run_id > 0", name="ck_paper_order_model_run"),
        CheckConstraint("(model_version_id IS NULL AND model_comparison_run_id IS NULL AND model_comparison_role IS NULL) OR (model_version_id IS NOT NULL AND model_version_id > 0 AND model_comparison_role IS NOT NULL AND model_comparison_role IN ('candidate','incumbent') AND ((model_comparison_run_id IS NULL AND model_comparison_role='candidate') OR (model_comparison_run_id IS NOT NULL AND model_comparison_run_id > 0)))", name="ck_paper_order_model_attribution"),
        Index("idx_paper_orders_model_attribution", "model_comparison_run_id", "model_comparison_role", "model_version_id"),
        Index("idx_paper_orders_strategy_signal", "strategy_signal_id"),
        Index("idx_paper_orders_account_created", "account_id", "created_at"),
        Index("idx_paper_orders_account_status", "account_id", "status"),
        Index("idx_paper_orders_status_expiry", "status", "expires_on"),
    )


class PaperFill(Base):
    __tablename__ = "paper_fills"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), nullable=False)
    order_id: Mapped[str] = mapped_column(ForeignKey("paper_orders.id", ondelete="RESTRICT"), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    code: Mapped[str] = mapped_column(String(10), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    gross_amount: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    commission: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    stamp_duty: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    transfer_fee: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    slippage: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    net_cash_change: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    market_snapshot_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Copied from the immutable order at fill creation, never parsed from reason.
    model_version_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    model_comparison_run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    model_comparison_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    strategy_signal_id: Mapped[str | None] = mapped_column(
        ForeignKey("paper_strategy_signals.signal_id", ondelete="RESTRICT"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)

    __table_args__ = (
        CheckConstraint("side IN ('buy', 'sell')", name="ck_paper_fill_side"),
        CheckConstraint("quantity > 0 AND price > 0 AND gross_amount > 0", name="ck_paper_fill_amounts"),
        CheckConstraint("model_version_id IS NULL OR model_version_id > 0", name="ck_paper_fill_model_version"),
        CheckConstraint("model_comparison_run_id IS NULL OR model_comparison_run_id > 0", name="ck_paper_fill_model_run"),
        CheckConstraint("(model_version_id IS NULL AND model_comparison_run_id IS NULL AND model_comparison_role IS NULL) OR (model_version_id IS NOT NULL AND model_version_id > 0 AND model_comparison_role IS NOT NULL AND model_comparison_role IN ('candidate','incumbent') AND ((model_comparison_run_id IS NULL AND model_comparison_role='candidate') OR (model_comparison_run_id IS NOT NULL AND model_comparison_run_id > 0)))", name="ck_paper_fill_model_attribution"),
        Index("idx_paper_fills_model_attribution", "model_comparison_run_id", "model_comparison_role", "model_version_id"),
        Index("idx_paper_fills_strategy_signal", "strategy_signal_id"),
        Index("idx_paper_fills_account_date", "account_id", "trade_date"),
        Index("idx_paper_fills_order", "order_id", "created_at"),
    )


class PaperLedgerEntry(Base):
    __tablename__ = "paper_ledger_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    reference_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    balance_after: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)

    __table_args__ = (
        CheckConstraint("amount != 0 AND balance_after >= 0", name="ck_paper_ledger_amount"),
        CheckConstraint("event_type IN ('deposit', 'withdrawal', 'buy_fill', 'sell_fill', 'buy_reservation', 'reservation_release', 'fee_adjustment', 'corporate_action')", name="ck_paper_ledger_event"),
        Index("idx_paper_ledger_account_created", "account_id", "created_at"),
    )


class PaperPosition(Base):
    __tablename__ = "paper_positions"

    account_id: Mapped[str] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), primary_key=True)
    code: Mapped[str] = mapped_column(String(10), primary_key=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sellable_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    average_cost: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False, default=Decimal("0"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive, onupdate=now_shanghai_naive)

    __table_args__ = (
        CheckConstraint("quantity >= 0 AND sellable_quantity >= 0 AND sellable_quantity <= quantity", name="ck_paper_position_quantity"),
        CheckConstraint("average_cost >= 0", name="ck_paper_position_cost"),
    )


class PaperCorporateActionApplication(Base):
    """Idempotent account-level application of confirmed bonus/capitalization shares."""

    __tablename__ = "paper_corporate_action_applications"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(
        ForeignKey("paper_accounts.id", ondelete="RESTRICT"), nullable=False
    )
    event_id: Mapped[str] = mapped_column(
        ForeignKey("stock_public_events.id", ondelete="RESTRICT"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(10), nullable=False)
    record_date: Mapped[date] = mapped_column(Date, nullable=False)
    effective_date: Mapped[date] = mapped_column(Date, nullable=False)
    record_date_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    entitlement_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    shares_per_10: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    contract_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    applied_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)

    __table_args__ = (
        UniqueConstraint("account_id", "event_id", name="uq_paper_corporate_action_account_event"),
        CheckConstraint("record_date_quantity > 0 AND entitlement_quantity > 0", name="ck_paper_corporate_action_quantities"),
        CheckConstraint("effective_date >= record_date AND shares_per_10 > 0", name="ck_paper_corporate_action_dates_ratio"),
        Index("idx_paper_corporate_action_account_effective", "account_id", "effective_date"),
        Index("idx_paper_corporate_action_event", "event_id", "code"),
    )


class PaperCashDividendApplication(Base):
    """Idempotent gross cash-dividend entitlement credited at the confirmed payment date."""
    __tablename__ = "paper_cash_dividend_applications"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), nullable=False)
    event_id: Mapped[str] = mapped_column(ForeignKey("stock_public_events.id", ondelete="RESTRICT"), nullable=False)
    code: Mapped[str] = mapped_column(String(10), nullable=False)
    record_date: Mapped[date] = mapped_column(Date, nullable=False)
    payment_date: Mapped[date] = mapped_column(Date, nullable=False)
    eligible_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    cash_per_share: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    gross_amount: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    contract_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    applied_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)
    tax_lots_initialized: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    __table_args__ = (
        UniqueConstraint("account_id", "event_id", name="uq_paper_cash_dividend_account_event"),
        CheckConstraint("eligible_quantity > 0 AND cash_per_share > 0 AND gross_amount > 0", name="ck_paper_cash_dividend_amounts"),
        CheckConstraint("payment_date >= record_date", name="ck_paper_cash_dividend_dates"),
        Index("idx_paper_cash_dividend_account_payment", "account_id", "payment_date"),
        Index("idx_paper_cash_dividend_event", "event_id", "code"),
    )


class PaperDividendTaxLot(Base):
    """Record-date dividend entitlement tied to one immutable acquisition batch."""
    __tablename__ = "paper_dividend_tax_lots"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), nullable=False)
    application_id: Mapped[str] = mapped_column(ForeignKey("paper_cash_dividend_applications.id", ondelete="RESTRICT"), nullable=False)
    code: Mapped[str] = mapped_column(String(10), nullable=False)
    acquisition_date: Mapped[date] = mapped_column(Date, nullable=False)
    source_fill_id: Mapped[str | None] = mapped_column(ForeignKey("paper_fills.id", ondelete="RESTRICT"), nullable=True)
    source_rights_subscription_id: Mapped[str | None] = mapped_column(ForeignKey("paper_rights_issue_subscriptions.id", ondelete="RESTRICT"), nullable=True)
    original_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    remaining_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    cash_per_share: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)
    __table_args__ = (
        CheckConstraint("original_quantity > 0 AND remaining_quantity >= 0 AND remaining_quantity <= original_quantity", name="ck_paper_dividend_tax_lot_quantity"),
        CheckConstraint("cash_per_share > 0", name="ck_paper_dividend_tax_lot_cash"),
        CheckConstraint("(source_fill_id IS NOT NULL AND source_rights_subscription_id IS NULL) OR (source_fill_id IS NULL AND source_rights_subscription_id IS NOT NULL)", name="ck_paper_dividend_tax_lot_source"),
        UniqueConstraint("application_id", "source_fill_id", name="uq_paper_dividend_tax_lot_fill"),
        UniqueConstraint("application_id", "source_rights_subscription_id", name="uq_paper_dividend_tax_lot_rights"),
        Index("idx_paper_dividend_tax_lot_fifo", "account_id", "code", "acquisition_date", "application_id"),
    )


class PaperDividendTaxAllocation(Base):
    """FIFO sale allocation of a dividend-entitled acquisition batch."""
    __tablename__ = "paper_dividend_tax_allocations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), nullable=False)
    application_id: Mapped[str] = mapped_column(ForeignKey("paper_cash_dividend_applications.id", ondelete="RESTRICT"), nullable=False)
    tax_lot_id: Mapped[str] = mapped_column(ForeignKey("paper_dividend_tax_lots.id", ondelete="RESTRICT"), nullable=False)
    fill_id: Mapped[str] = mapped_column(ForeignKey("paper_fills.id", ondelete="RESTRICT"), nullable=False)
    sale_date: Mapped[date] = mapped_column(Date, nullable=False)
    sold_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)
    __table_args__ = (
        UniqueConstraint("tax_lot_id", "fill_id", name="uq_paper_dividend_tax_allocation_lot_fill"),
        CheckConstraint("sold_quantity > 0 AND tax_rate IN (0, 0.1, 0.2) AND tax_amount >= 0", name="ck_paper_dividend_tax_allocation_values"),
        Index("idx_paper_dividend_tax_allocation_account_sale", "account_id", "sale_date"),
        Index("idx_paper_dividend_tax_allocation_application", "application_id", "fill_id"),
    )


class PaperRightsIssueSubscription(Base):
    """Explicit paper-account rights subscription, pending confirmed allotment."""
    __tablename__ = "paper_rights_issue_subscriptions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), nullable=False)
    event_id: Mapped[str] = mapped_column(ForeignKey("stock_public_events.id", ondelete="RESTRICT"), nullable=False)
    code: Mapped[str] = mapped_column(String(10), nullable=False)
    record_date: Mapped[date] = mapped_column(Date, nullable=False)
    subscription_start_date: Mapped[date] = mapped_column(Date, nullable=False)
    subscription_end_date: Mapped[date] = mapped_column(Date, nullable=False)
    new_shares_listing_date: Mapped[date] = mapped_column(Date, nullable=False)
    entitled_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    subscribed_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unsubscribed_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    subscription_price: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    subscription_amount: Mapped[Decimal] = mapped_column(Numeric(20, 4), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending_allotment")
    waived_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    allotted_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    refund_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    allotment_fact_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    allotment_review_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    allotment_document_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    contract_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)
    __table_args__ = (
        UniqueConstraint("account_id", "event_id", name="uq_paper_rights_subscription_account_event"),
        CheckConstraint("entitled_quantity > 0 AND subscribed_quantity > 0 AND unsubscribed_quantity >= 0 AND subscribed_quantity + unsubscribed_quantity = entitled_quantity", name="ck_paper_rights_subscription_quantities"),
        CheckConstraint("subscription_price > 0 AND subscription_amount > 0", name="ck_paper_rights_subscription_amounts"),
        CheckConstraint("record_date <= subscription_start_date AND subscription_start_date <= subscription_end_date AND subscription_end_date <= new_shares_listing_date", name="ck_paper_rights_subscription_dates"),
        CheckConstraint("status IN ('pending_allotment','allotted','partially_allotted','not_allotted')", name="ck_paper_rights_subscription_status"),
        CheckConstraint("waived_quantity >= 0 AND waived_quantity <= unsubscribed_quantity", name="ck_paper_rights_subscription_waived"),
        CheckConstraint("(status = 'pending_allotment' AND allotted_quantity IS NULL AND refund_amount IS NULL AND settled_at IS NULL) OR (status != 'pending_allotment' AND allotted_quantity IS NOT NULL AND allotted_quantity >= 0 AND allotted_quantity <= subscribed_quantity AND refund_amount IS NOT NULL AND refund_amount >= 0 AND settled_at IS NOT NULL AND waived_quantity = unsubscribed_quantity)", name="ck_paper_rights_subscription_settlement"),
        Index("idx_paper_rights_subscription_account_window", "account_id", "subscription_end_date"),
        Index("idx_paper_rights_subscription_event", "event_id", "code"),
    )


class Stock(Base):
    __tablename__ = "stocks"

    code: Mapped[str] = mapped_column(
        String(10), primary_key=True
    )
    name: Mapped[str] = mapped_column(
        String(50), nullable=False
    )
    market: Mapped[str] = mapped_column(
        String(10), nullable=False, default=""
    )
    industry: Mapped[str] = mapped_column(
        String(50), nullable=False, default=""
    )
    board: Mapped[str | None] = mapped_column(
        String(30), nullable=True
    )
    industry_classification: Mapped[str | None] = mapped_column(
        String(50), nullable=True
    )
    listing_date: Mapped[date | None] = mapped_column(
        Date, nullable=True
    )
    delisting_date: Mapped[date | None] = mapped_column(
        Date, nullable=True
    )
    listing_status: Mapped[str] = mapped_column(
        String(20), nullable=False,
        default="unknown", server_default="unknown"
    )
    source: Mapped[str | None] = mapped_column(
        String(30), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


class StockPool(Base):
    __tablename__ = "stock_pools"

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    name: Mapped[str] = mapped_column(
        String(100), nullable=False, unique=True
    )
    description: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    pool_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="manual",
        server_default="manual"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    items: Mapped[list["StockPoolItem"]] = relationship(
        back_populates="pool",
        cascade="all, delete-orphan",
    )


class StockPoolItem(Base):
    __tablename__ = "stock_pool_items"

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    pool_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("stock_pools.id", ondelete="CASCADE"),
        nullable=False,
    )
    code: Mapped[str] = mapped_column(
        String(10),
        ForeignKey("stocks.code"),
        nullable=False,
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    notes: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    pool: Mapped["StockPool"] = relationship(
        back_populates="items"
    )

    __table_args__ = (
        UniqueConstraint(
            "pool_id", "code",
            name="uq_stock_pool_code",
        ),
        Index("idx_stock_pool_items_code", "code"),
    )


# 2. 日线行情
class DailyBar(Base):
    __tablename__ = "daily_bars"

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    code: Mapped[str] = mapped_column(
        String(10), nullable=False
    )
    trade_date: Mapped[date] = mapped_column(
        Date, nullable=False
    )
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    volume: Mapped[float] = mapped_column(Float, nullable=False)
    amount: Mapped[float] = mapped_column(
        Float, nullable=False, default=0
    )
    preclose: Mapped[float | None] = mapped_column(Float, nullable=True)
    turn: Mapped[float | None] = mapped_column(Float, nullable=True)
    tradestatus: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pct_chg: Mapped[float | None] = mapped_column(Float, nullable=True)
    pe_ttm: Mapped[float | None] = mapped_column(Float, nullable=True)
    pb_mrq: Mapped[float | None] = mapped_column(Float, nullable=True)
    ps_ttm: Mapped[float | None] = mapped_column(Float, nullable=True)
    pcf_ncf_ttm: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_st: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source: Mapped[str] = mapped_column(
        String(30), nullable=False, default="unknown"
    )
    adjust_type: Mapped[str] = mapped_column(
        String(10), nullable=False, default="qfq"
    )
    collected_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    quality_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending"
    )

    __table_args__ = (
        UniqueConstraint(
            "code", "trade_date", "adjust_type", "source",
            name="uq_daily_bars_identity",
        ),
        Index("idx_daily_code_date", "code", "trade_date"),
        Index(
            "idx_daily_bars_coverage",
            "trade_date", "source", "adjust_type", "code",
        ),
    )


class DailyPriceLimit(Base):
    """Point-in-time exchange price limits from an explicitly identified provider."""
    __tablename__ = "daily_price_limits"
    code: Mapped[str] = mapped_column(String(10), primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    source: Mapped[str] = mapped_column(String(30), primary_key=True)
    upper_limit: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    lower_limit: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    security_status: Mapped[str] = mapped_column(String(16), nullable=False)
    collected_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)
    __table_args__ = (
        CheckConstraint("upper_limit > 0 AND lower_limit > 0 AND upper_limit >= lower_limit", name="ck_daily_price_limits_range"),
        CheckConstraint("security_status IN ('active', 'suspended', 'delisted', 'unknown', 'no_limit')", name="ck_daily_price_limits_security_status"),
        Index("idx_daily_price_limits_date_source", "trade_date", "source", "code"),
    )


class FinancialStatementSnapshot(Base):
    """Point-in-time financial indicators keyed by their actual announcement date."""
    __tablename__ = "financial_statement_snapshots"

    code: Mapped[str] = mapped_column(String(10), primary_key=True)
    report_period: Mapped[date] = mapped_column(Date, primary_key=True)
    ann_date: Mapped[date] = mapped_column(Date, primary_key=True)
    source: Mapped[str] = mapped_column(String(30), primary_key=True)
    roe: Mapped[float | None] = mapped_column(Float, nullable=True)
    debt_to_assets: Mapped[float | None] = mapped_column(Float, nullable=True)
    revenue_growth: Mapped[float | None] = mapped_column(Float, nullable=True)
    profit_growth: Mapped[float | None] = mapped_column(Float, nullable=True)
    gross_margin: Mapped[float | None] = mapped_column(Float, nullable=True)
    current_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    quick_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    operating_cashflow_to_revenue: Mapped[float | None] = mapped_column(Float, nullable=True)
    eps: Mapped[float | None] = mapped_column(Float, nullable=True)
    bps: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_revenue: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_profit_parent: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_assets: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_liabilities: Mapped[float | None] = mapped_column(Float, nullable=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)

    __table_args__ = (
        Index("idx_financial_snapshot_asof", "code", "ann_date", "report_period"),
        Index("idx_financial_snapshot_period", "report_period", "source", "code"),
    )


# 3. 数据源登记
class StockMoneyFlow(Base):
    """Daily provider-reported capital-flow aggregates; values retain provider semantics."""
    __tablename__ = "stock_money_flows"

    code: Mapped[str] = mapped_column(String(10), primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    source: Mapped[str] = mapped_column(String(30), primary_key=True)
    buy_small_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    sell_small_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    buy_medium_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    sell_medium_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    buy_large_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    sell_large_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    buy_extra_large_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    sell_extra_large_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)

    __table_args__ = (
        Index("idx_stock_money_flows_date_source", "trade_date", "source", "code"),
    )


class StockPublicEvent(Base):
    """Immutable, provenance-carrying public announcements and corporate actions."""
    __tablename__ = "stock_public_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source: Mapped[str] = mapped_column(String(50), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    code: Mapped[str] = mapped_column(String(10), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    available_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    effective_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    source_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    quality_status: Mapped[str] = mapped_column(String(16), nullable=False, default="unverified")
    collected_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)

    __table_args__ = (
        UniqueConstraint("source", "source_event_id", "code", name="uq_stock_public_event_source_event_code"),
        CheckConstraint("event_type IN ('announcement','dividend','bonus_issue','rights_issue','split','consolidation','suspension','resumption','delisting','regulatory','risk_notice','other')", name="ck_stock_public_event_type"),
        CheckConstraint("quality_status IN ('unverified','passed','failed')", name="ck_stock_public_event_quality"),
        CheckConstraint("available_at >= published_at", name="ck_stock_public_event_pit"),
        Index("idx_stock_public_events_code_available", "code", "available_at", "quality_status"),
        Index("idx_stock_public_events_type_effective", "event_type", "effective_at"),
    )


class StockPublicEventDocumentObservation(Base):
    """Metadata-only observation of an explicitly retrieved source PDF; no bytes or text."""
    __tablename__ = "stock_public_event_document_observations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    event_id: Mapped[str] = mapped_column(
        ForeignKey("stock_public_events.id", ondelete="RESTRICT"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(10), nullable=False)
    source: Mapped[str] = mapped_column(String(50), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    document_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    document_retrieved_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    parse_completed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False)
    pages_extracted: Mapped[int] = mapped_column(Integer, nullable=False)
    max_pages: Mapped[int] = mapped_column(Integer, nullable=False)
    text_characters: Mapped[int] = mapped_column(Integer, nullable=False)
    text_extraction_status: Mapped[str] = mapped_column(String(24), nullable=False)
    extractor: Mapped[str] = mapped_column(String(32), nullable=False)
    extractor_evidence_schema: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)

    __table_args__ = (
        CheckConstraint("page_count >= 0 AND pages_extracted >= 0 AND max_pages > 0", name="ck_public_event_document_pages"),
        CheckConstraint("text_characters >= 0", name="ck_public_event_document_characters"),
        CheckConstraint("text_extraction_status IN ('text_extracted','truncated','no_embedded_text')", name="ck_public_event_document_status"),
        Index("idx_public_event_documents_event_retrieved", "event_id", "document_retrieved_at"),
        Index("idx_public_event_documents_code_source_id", "code", "source", "source_event_id"),
    )


class StockPublicEventCandidateEvidence(Base):
    """Metadata-only registry proving a candidate fingerprint was emitted for an observation."""
    __tablename__ = "stock_public_event_candidate_evidence"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    event_id: Mapped[str] = mapped_column(
        ForeignKey("stock_public_events.id", ondelete="RESTRICT"), nullable=False
    )
    observation_id: Mapped[str] = mapped_column(
        ForeignKey("stock_public_event_document_observations.id", ondelete="RESTRICT"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(10), nullable=False)
    source: Mapped[str] = mapped_column(String(50), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_fingerprint_sha256: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    field_name: Mapped[str] = mapped_column(String(64), nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    character_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    character_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_text_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evidence_quote_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    normalization_schema: Mapped[str] = mapped_column(String(64), nullable=False)
    normalization_status: Mapped[str | None] = mapped_column(String(48), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    __table_args__ = (
        CheckConstraint("page_number IS NULL OR page_number > 0", name="ck_public_event_candidate_evidence_page"),
        CheckConstraint("character_start IS NULL OR character_start >= 0", name="ck_public_event_candidate_evidence_start"),
        CheckConstraint("character_end IS NULL OR character_end >= 0", name="ck_public_event_candidate_evidence_end"),
        Index("idx_public_event_candidate_evidence_observation", "observation_id", "field_name"),
    )


class StockPublicEventCandidateReview(Base):
    """Append-only operator attestation keyed to a metadata-only document observation."""
    __tablename__ = "stock_public_event_candidate_reviews"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    event_id: Mapped[str] = mapped_column(
        ForeignKey("stock_public_events.id", ondelete="RESTRICT"), nullable=False
    )
    observation_id: Mapped[str] = mapped_column(
        ForeignKey("stock_public_event_document_observations.id", ondelete="RESTRICT"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(10), nullable=False)
    source: Mapped[str] = mapped_column(String(50), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_fingerprint_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    field_name: Mapped[str] = mapped_column(String(64), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(48), nullable=False)
    reviewer_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    reviewed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    supersedes_review_id: Mapped[str | None] = mapped_column(
        ForeignKey("stock_public_event_candidate_reviews.id", ondelete="RESTRICT"),
        nullable=True,
    )

    __table_args__ = (
        UniqueConstraint("supersedes_review_id", name="uq_public_event_candidate_review_successor"),
        CheckConstraint("supersedes_review_id IS NULL OR supersedes_review_id <> id", name="ck_public_event_candidate_review_not_self"),
        CheckConstraint("decision IN ('confirmed_in_document','rejected_in_document','ambiguous')", name="ck_public_event_candidate_review_decision"),
        CheckConstraint("source = 'cninfo_public'", name="ck_public_event_candidate_review_source"),
        Index("idx_public_event_candidate_reviews_event_time", "event_id", "reviewed_at"),
        Index("idx_public_event_candidate_reviews_fingerprint", "candidate_fingerprint_sha256", "reviewed_at"),
    )


class StockPublicEventCorporateActionFact(Base):
    """Append-only manually confirmed corporate-action fact versions."""
    __tablename__ = "stock_public_event_corporate_action_facts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    event_id: Mapped[str] = mapped_column(
        ForeignKey("stock_public_events.id", ondelete="RESTRICT"), nullable=False
    )
    observation_id: Mapped[str] = mapped_column(
        ForeignKey("stock_public_event_document_observations.id", ondelete="RESTRICT"), nullable=False
    )
    review_id: Mapped[str] = mapped_column(
        ForeignKey("stock_public_event_candidate_reviews.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    code: Mapped[str] = mapped_column(String(10), nullable=False)
    source: Mapped[str] = mapped_column(String(50), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_fingerprint_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    field_name: Mapped[str] = mapped_column(String(64), nullable=False)
    normalized_value: Mapped[str] = mapped_column(String(128), nullable=False)
    unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    basis: Mapped[str | None] = mapped_column(String(32), nullable=True)
    effective_date: Mapped[date] = mapped_column(Date, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    reviewer_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    supersedes_fact_id: Mapped[str | None] = mapped_column(
        ForeignKey("stock_public_event_corporate_action_facts.id", ondelete="RESTRICT"),
        nullable=True,
    )

    __table_args__ = (
        UniqueConstraint("supersedes_fact_id", name="uq_public_event_fact_version_successor"),
        CheckConstraint("source = 'cninfo_public'", name="ck_public_event_fact_source"),
        CheckConstraint("supersedes_fact_id IS NULL OR supersedes_fact_id <> id", name="ck_public_event_fact_not_self"),
        Index("idx_public_event_fact_versions_event_field", "event_id", "field_name", "effective_date"),
        Index("idx_public_event_fact_versions_fingerprint", "candidate_fingerprint_sha256"),
    )


class StockPublicEventScan(Base):
    """Durable, non-attesting manifest of an explicitly requested source scan."""
    __tablename__ = "stock_public_event_scans"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source: Mapped[str] = mapped_column(String(50), nullable=False)
    code: Mapped[str] = mapped_column(String(10), nullable=False)
    requested_start_date: Mapped[date] = mapped_column(Date, nullable=False)
    requested_end_date: Mapped[date] = mapped_column(Date, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    finished_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    reported_total_pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pages_scanned: Mapped[int] = mapped_column(Integer, nullable=False)
    page_size: Mapped[int] = mapped_column(Integer, nullable=False)
    max_pages: Mapped[int] = mapped_column(Integer, nullable=False)
    fetched_count: Mapped[int] = mapped_column(Integer, nullable=False)
    saved_count: Mapped[int] = mapped_column(Integer, nullable=False)
    page_scan_status: Mapped[str] = mapped_column(String(16), nullable=False)
    failure_stage: Mapped[str | None] = mapped_column(String(40), nullable=True)
    failure_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    query_scope_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    page_response_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    page_response_digests_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    query_parameters_json: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint("requested_start_date <= requested_end_date", name="ck_public_event_scan_period"),
        CheckConstraint("pages_scanned >= 0 AND page_size > 0 AND max_pages > 0", name="ck_public_event_scan_pages"),
        CheckConstraint("fetched_count >= 0 AND saved_count >= 0", name="ck_public_event_scan_counts"),
        CheckConstraint("page_scan_status IN ('complete','partial','failed')", name="ck_public_event_scan_status"),
        Index("idx_public_event_scans_code_started", "code", "started_at"),
        Index("idx_public_event_scans_source_period", "source", "requested_start_date", "requested_end_date"),
    )


class DataSource(Base):
    __tablename__ = "data_sources"

    source: Mapped[str] = mapped_column(
        String(30), primary_key=True
    )
    provider: Mapped[str] = mapped_column(
        String(100), nullable=False
    )
    enabled: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="unknown"
    )
    last_success_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    cooldown_until: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    notes: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )


# 4. 数据质量记录
class DataQuality(Base):
    __tablename__ = "data_quality"

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    code: Mapped[str] = mapped_column(
        String(10), nullable=False
    )
    trade_date: Mapped[date] = mapped_column(
        Date, nullable=False
    )
    source: Mapped[str] = mapped_column(
        String(30), nullable=False
    )
    adjust_type: Mapped[str] = mapped_column(
        String(10), nullable=False
    )
    quality_status: Mapped[str] = mapped_column(
        String(20), nullable=False
    )
    checks_json: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    issues_json: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    checked_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, server_default=func.now()
    )

    __table_args__ = (
        Index("idx_quality_code_date", "code", "trade_date"),
        Index(
            "idx_data_quality_coverage",
            "trade_date", "source", "adjust_type", "quality_status", "code",
        ),
    )


# 5. 采集任务
class CollectTask(Base):
    __tablename__ = "collect_tasks"

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    task_type: Mapped[str] = mapped_column(
        String(30), nullable=False
    )
    source: Mapped[str] = mapped_column(
        String(30), nullable=False
    )
    adjust_type: Mapped[str] = mapped_column(
        String(8), nullable=False, default="qfq", server_default="'qfq'"
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending"
    )
    total_count: Mapped[int] = mapped_column(
        Integer, default=0
    )
    success_count: Mapped[int] = mapped_column(
        Integer, default=0
    )
    failed_count: Mapped[int] = mapped_column(
        Integer, default=0
    )
    last_code: Mapped[str | None] = mapped_column(
        String(10), nullable=True
    )
    start_date: Mapped[date | None] = mapped_column(
        Date, nullable=True
    )
    end_date: Mapped[date | None] = mapped_column(
        Date, nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    error_message: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, server_default=func.now()
    )
    # 任务执行权管理
    worker_id: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    lease_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    items: Mapped[list["CollectTaskItem"]] = relationship(
        back_populates="task"
    )
    __table_args__ = (
        Index("idx_collect_tasks_status", "status"),
        Index(
            "idx_collect_tasks_status_heartbeat",
            "status",
            "heartbeat_at",
        ),
    )

class StockPoolTrainingTask(Base):
    """Durable, owner-scoped history for stock-pool model training requests."""
    __tablename__ = "stock_pool_training_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")
    source: Mapped[str] = mapped_column(String(30), nullable=False)
    adjust_type: Mapped[str] = mapped_column(String(8), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    horizon: Mapped[int] = mapped_column(Integer, nullable=False)
    stock_pool_id: Mapped[str] = mapped_column(String(16), nullable=False)
    request_json: Mapped[str] = mapped_column(Text, nullable=False)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=now_shanghai_naive)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3, server_default="3")
    next_retry_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)
    lease_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        CheckConstraint("status IN ('queued','running','succeeded','failed','cancelled')", name="ck_stock_pool_training_task_status"),
        Index("idx_stock_pool_training_owner_created", "owner_id", "created_at"),
        Index("idx_stock_pool_training_status_created", "status", "created_at"),
    )


class StockPoolTrainingTaskLog(Base):
    """Owner-scoped append-only lifecycle events for model training tasks."""
    __tablename__ = "stock_pool_training_task_logs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False)
    event: Mapped[str] = mapped_column(String(40), nullable=False)
    message: Mapped[str] = mapped_column(String(240), nullable=False)
    detail_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)
    __table_args__ = (
        Index("idx_stock_pool_training_log_task", "task_id", "id"),
        Index("idx_stock_pool_training_log_owner", "owner_id", "created_at"),
    )


class StockPoolPredictionMonitorEvent(Base):
    """Persisted evidence from real owner-scoped stock-pool inference requests."""
    __tablename__ = "ml_stock_pool_prediction_monitor_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False)
    pool_id: Mapped[str] = mapped_column(String(16), nullable=False)
    horizon_days: Mapped[int] = mapped_column(Integer, nullable=False)
    model_version: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    feature_missingness_json: Mapped[str] = mapped_column(Text, nullable=False)
    input_drift_json: Mapped[str] = mapped_column(Text, nullable=False)
    prediction_distribution_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now_shanghai_naive)
    __table_args__ = (
        Index("idx_ml_prediction_monitor_owner_pool", "owner_id", "pool_id", "horizon_days", "id"),
    )


# 6. 采集任务明细
class CollectTaskItem(Base):
    __tablename__ = "collect_task_items"

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )

    task_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("collect_tasks.id"),
        nullable=False,
    )

    code: Mapped[str] = mapped_column(
        String(10), nullable=False
    )

    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending"
    )

    fetched_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )

    inserted_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )

    updated_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )

    error_message: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )

    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=now_shanghai_naive,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=now_shanghai_naive,
        onupdate=now_shanghai_naive,
    )

    task: Mapped["CollectTask"] = relationship(
        back_populates="items"
    )

    __table_args__ = (
        UniqueConstraint(
            "task_id",
            "code",
            name="uq_collect_task_code",
        ),
        Index(
            "idx_task_items_task_status",
            "task_id",
            "status",
        ),
        Index(
            "idx_task_items_code",
            "code",
        ),
    )


# 7. 采集日志
class CollectLog(Base):
    __tablename__ = "collect_logs"

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    task_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    level: Mapped[str] = mapped_column(
        String(20), nullable=False
    )
    source: Mapped[str | None] = mapped_column(
        String(30), nullable=True
    )
    code: Mapped[str | None] = mapped_column(
        String(10), nullable=True
    )
    message: Mapped[str] = mapped_column(
        Text, nullable=False
    )
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, server_default=func.now()
    )


# 8. 交易日历
class TradeCalendar(Base):
    __tablename__ = "trade_calendar"

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    market: Mapped[str] = mapped_column(
        String(10), nullable=False
    )
    trade_date: Mapped[date] = mapped_column(
        Date, nullable=False
    )
    is_open: Mapped[int] = mapped_column(
        Integer, nullable=False
    )
    source: Mapped[str | None] = mapped_column(
        String(30), nullable=True
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "market", "trade_date",
            name="uq_trade_calendar_market_date"
        ),
        Index("idx_trade_calendar_open_date", "is_open", "trade_date"),
    )


# 数据库连接工厂与兼容初始化入口
def _resolve_database_path(database_path: str | Path) -> Path:
    """Resolve a local-development SQLite path against the project root."""
    path = Path(database_path).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


def create_database_engine(
    database_path: str | Path,
    *,
    echo: bool = False,
    timeout: float = 30.0,
    create_parent: bool = False,
):
    """Create a SQLAlchemy engine for MySQL production URLs or local test SQLite.

    Production Compose sets STOCK1_REQUIRE_MYSQL=true and must use a MySQL 8
    URL. SQLite path support remains solely for isolated tests and local dev.
    """
    if timeout <= 0:
        raise ValueError("timeout must be greater than zero")

    raw_value = str(database_path).strip()
    if not raw_value:
        raise ValueError("database_path must not be empty")

    if "://" in raw_value:
        db_url = raw_value
        if db_url.startswith("sqlite:///"):
            sqlite_path = db_url[len("sqlite:///"):]
            if sqlite_path and sqlite_path != ":memory:" and create_parent:
                _resolve_database_path(sqlite_path).parent.mkdir(parents=True, exist_ok=True)
    else:
        full_path = _resolve_database_path(raw_value)
        if create_parent:
            full_path.parent.mkdir(parents=True, exist_ok=True)
        db_url = f"sqlite:///{full_path.as_posix()}"

    connect_args = {"timeout": timeout} if db_url.startswith("sqlite:") else {}
    db_engine = create_engine(db_url, echo=echo, connect_args=connect_args, pool_pre_ping=True)
    require_mysql = os.getenv("STOCK1_REQUIRE_MYSQL", "false").strip().lower() in {"1", "true", "yes", "on"}
    if require_mysql and db_engine.dialect.name != "mysql":
        db_engine.dispose()
        raise RuntimeError("生产运行要求 MySQL 数据库；SQLite 仅允许用于本地开发和隔离测试")

    if db_engine.dialect.name == "sqlite":
        @event.listens_for(db_engine, "connect")
        def configure_sqlite_connection(dbapi_connection, connection_record):
            """Enable SQLite constraints and bounded lock waiting."""
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
            finally:
                cursor.close()

    return db_engine


def create_session_factory(
    bind,
    *,
    autoflush: bool = False,
    expire_on_commit: bool = False,
):
    """Build a session factory bound to the supplied engine or connection."""
    if bind is None:
        raise ValueError("bind must be an engine or connection")
    return sessionmaker(
        bind=bind,
        autoflush=autoflush,
        expire_on_commit=expire_on_commit,
    )


def init_database(database_path: str | Path | None = None):
    """Initialize the configured database, or an explicitly supplied database."""
    if database_path is None:
        database_path = os.getenv("STOCK1_DATABASE_URL", "").strip() or get_config_value(
            "database", "path", default="data/ashare.db"
        )

    db_engine = create_database_engine(
        database_path,
        echo=False,
        timeout=30,
        create_parent=True,
    )

    # 只创建不存在的表，不会删除或重建已有表
    Base.metadata.create_all(db_engine)

    return db_engine


def _database_auto_init_enabled() -> bool:
    value = os.getenv("STOCK1_DATABASE_AUTO_INIT", "true").strip().lower()
    return value not in {"0", "false", "no", "off"}


# Backwards-compatible default application database. Production containers set
# STOCK1_DATABASE_AUTO_INIT=false and initialize/migrate the database explicitly.
if _database_auto_init_enabled():
    engine = init_database()
else:
    _default_database_path = os.getenv("STOCK1_DATABASE_URL", "").strip() or get_config_value(
        "database", "path", default="data/ashare.db"
    )
    engine = create_database_engine(
        _default_database_path,
        timeout=30,
        create_parent=True,
    )

SessionLocal = create_session_factory(engine)


MYSQL_REQUIRED_MIGRATION_VERSIONS = frozenset({
    "0013_v1_2_0_accounts_and_ml",
    "0014_v1_2_1_model_lifecycle",
    "0015_v1_2_1_rollout_account_binding",
    "0016_v1_2_1_rollout_nav_snapshots",
    "0017_v1_2_1_rollout_account_source",
    "0018_v1_2_1_candidate_scoped_rollout_accounts",
    "0019_v1_2_1_promotion_observation",
    "0020_v1_2_1_paired_incumbent_comparison",
    "0021_v1_2_1_paired_order_batch",
    "0022_v1_2_1_paired_market_input_fingerprint",
    "0023_v1_3_0_stock_money_flows",
    "0024_v1_3_0_price_alert_rules",
    "0025_v1_3_0_strategy_versions",
    "0026_v1_3_0_research_notes",
    "0027_v1_3_0_saved_screener_scans",
    "0028_v1_3_0_screener_run_history",
    "0029_v1_3_0_screener_result_snapshots",
    "0030_v1_3_0_price_alert_delivery_receipts",
    "0031_v1_3_0_paper_fill_attribution",
    "0032_v1_3_0_workspace_layouts",
    "0033_v1_3_0_stock_pool_training_tasks",
    "0034_v1_3_0_stock_public_events",
    "0035_v1_3_0_research_note_lock_version",
    "0036_v1_3_0_public_event_security_identity",
    "0037_v1_3_0_public_event_scan_manifests",
    "0038_v1_3_0_public_event_document_observations",
    "0039_v1_3_0_public_event_candidate_reviews",
    "0040_v1_3_0_public_event_candidate_evidence",
    "0041_v1_3_0_public_event_page_response_digests",
    "0042_v1_3_0_candidate_review_corrections",
    "0043_v1_3_0_stock_pool_training_task_cancellation",
    "0044_v1_3_0_stock_pool_training_task_logs",
    "0045_v1_3_0_stock_pool_prediction_monitoring",
    "0046_v1_3_0_stock_pool_training_task_queue",
    "0047_v1_3_0_paper_corporate_action_applications",
    "0048_v1_3_0_paper_strategy_signal_linkage",
    "0049_v1_3_0_paper_cash_dividend_applications",
    "0050_v1_3_0_paper_rights_issue_subscriptions",
    "0051_v1_3_0_paper_rights_issue_allotment_settlement",
    "0052_v1_3_0_paper_dividend_fifo_tax",
    "0053_v1_3_0_alert_rules_and_preferences",
    "0054_v1_3_0_watchlist_notes_preferences",
    "0055_v1_3_0_research_note_strategy_link",
    "0056_v1_3_0_corporate_action_fact_versions",
    "0057_market_collection_adjust_type",
})


def assert_schema_migrated(db_engine=None) -> dict:
    """Fail closed unless the versioned migration registry and bootstrap recovery point exist."""
    target_engine = db_engine or engine
    database_location = target_engine.url.database
    if (
        target_engine.dialect.name == "sqlite"
        and database_location
        and database_location != ":memory:"
        and not Path(database_location).is_file()
    ):
        raise RuntimeError(
            "Database file does not exist; initialize the database and apply migrations before startup."
        )
    with target_engine.connect() as connection:
        table_names = set(inspect(connection).get_table_names())
        required_tables = {"schema_migrations", "schema_migration_bootstrap"}
        if target_engine.dialect.name == "mysql":
            required_tables.update(Base.metadata.tables.keys())
            required_tables.update({
                "app_users", "app_sessions", "password_reset_tokens", "app_user_paper_accounts",
                "user_watchlists", "user_watchlist_stocks",
                "user_watchlist_stock_notes", "user_watchlist_preferences",
                "ml_model_versions", "ml_stock_predictions",
                "ml_stock_pool_model_versions", "ml_stock_pool_model_lifecycle",
                "ml_stock_pool_model_audit", "ml_stock_pool_rollout_accounts",
                "ml_stock_pool_rollout_nav_snapshots",
                "ml_stock_pool_paired_comparison_runs",
                "ml_stock_pool_paired_comparison_accounts",
                "ml_stock_pool_paired_comparison_nav",
                "stock_price_alert_rules", "stock_price_alert_events", "stock_price_alert_deliveries", "stock_alert_notification_preferences", "stock_workspace_layouts", "stock_pool_training_tasks",
                "stock_strategy_definitions", "stock_strategy_versions",
                "stock_research_notes",
                "stock_public_event_scans",
                "stock_public_event_document_observations",
                "stock_public_event_candidate_reviews",
                "stock_public_event_candidate_evidence",
                "stock_screener_runs", "stock_screener_run_results", "stock_public_events",
            })
        missing = sorted(required_tables - table_names)
        if missing:
            raise RuntimeError(
                "Database migrations have not been initialized; missing tables: "
                + ", ".join(missing)
            )
        applied_versions = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT version FROM schema_migrations"
            ).fetchall()
        }
        required_versions = {
            "0001_stock_master",
            "0002_market_data_base",
            "0003_collect_task_items",
            "0004_collect_task_lease",
            "0005_collect_log_lookup",
            "0006_daily_bar_market_fields",
            "0007_daily_valuation_fields",
            "0008_market_coverage_indexes",
            "0009_paper_trading",
            "0010_daily_price_limits",
            "0011_paper_execution_watermark",
            "0012_paper_order_expiry",
        }
        if target_engine.dialect.name == "sqlite":
            required_versions.add("0013_collect_task_adjust_type")
        elif target_engine.dialect.name == "mysql":
            required_versions.update(MYSQL_REQUIRED_MIGRATION_VERSIONS)
        missing_versions = sorted(required_versions - applied_versions)
        if missing_versions:
            raise RuntimeError(
                "Database schema migrations are incomplete: "
                + ", ".join(missing_versions)
            )
        migration_count = len(applied_versions)
        bootstrap_path = connection.exec_driver_sql(
            "SELECT backup_path FROM schema_migration_bootstrap WHERE id=1"
        ).scalar_one_or_none()
        if int(migration_count or 0) < 1 or not bootstrap_path:
            raise RuntimeError(
                "Database migration registry is incomplete or lacks its bootstrap recovery point."
            )
    if target_engine.dialect.name == "sqlite" and database_location and database_location != ":memory:":
        # The runner compares the recorded SHA-256 values with the migration
        # source files currently shipped with this application. A database
        # with drifted or unknown migrations must not enter service.
        from migrate import migration_status

        migration_states = migration_status(Path(database_location))
        invalid_states = [
            item for item in migration_states
            if item["status"] != "applied"
        ]
        if invalid_states:
            details = ", ".join(
                f"{item['version']}={item['status']}"
                for item in invalid_states
            )
            raise RuntimeError(
                "Database migration registry is not current: " + details
            )

    return {
        "migration_count": int(migration_count),
        "bootstrap_backup_path": str(bootstrap_path),
    }


def get_session():
    return SessionLocal()
