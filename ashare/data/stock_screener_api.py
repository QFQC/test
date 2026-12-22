"""PIT- and quality-gated V1.3.0 stock screener."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, func, or_

from ashare.database import DataQuality, DailyBar, FinancialStatementSnapshot, SessionLocal, Stock


def build_router(user_dependency) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/research",
        tags=["research-screener"],
        dependencies=[Depends(user_dependency)],
    )

    @router.get("/screener")
    def screen_research_universe(
        source: str = Query(default="baostock", min_length=1, max_length=30),
        adjust_type: str = Query(default="qfq", pattern="^(qfq|hfq|none)$"),
        market: str | None = Query(default=None, pattern="^(sh|sz|bj)$"),
        industry: str | None = Query(default=None, max_length=50),
        min_price: float | None = Query(default=None, gt=0),
        max_price: float | None = Query(default=None, gt=0),
        min_pct_chg: float | None = Query(default=None, ge=-100, le=1000),
        max_pct_chg: float | None = Query(default=None, ge=-100, le=1000),
        min_turnover: float | None = Query(default=None, ge=0),
        max_turnover: float | None = Query(default=None, ge=0),
        min_pe: float | None = Query(default=None, ge=0),
        max_pe: float | None = Query(default=None, ge=0),
        min_pb: float | None = Query(default=None, ge=0),
        max_pb: float | None = Query(default=None, ge=0),
        min_roe: float | None = Query(default=None, ge=-1000, le=1000),
        min_revenue_growth: float | None = Query(default=None, ge=-10000, le=100000),
        min_profit_growth: float | None = Query(default=None, ge=-10000, le=100000),
        max_debt_ratio: float | None = Query(default=None, gt=0, le=1000),
        logic: str = Query(default="and", pattern="^(and|or)$"),
        exclude_st: bool = True,
        limit: int = Query(default=100, ge=1, le=200),
    ):
        ranges = (
            (min_price, max_price, "价格"),
            (min_pct_chg, max_pct_chg, "涨跌幅"),
            (min_turnover, max_turnover, "换手率"),
            (min_pe, max_pe, "市盈率"),
            (min_pb, max_pb, "市净率"),
        )
        for lower, upper, label in ranges:
            if lower is not None and upper is not None and lower > upper:
                raise HTTPException(status_code=422, detail=f"{label}下限不能大于上限")

        session = SessionLocal()
        try:
            passed = session.query(DataQuality.id).filter(
                DataQuality.code == DailyBar.code,
                DataQuality.trade_date == DailyBar.trade_date,
                DataQuality.source == DailyBar.source,
                DataQuality.adjust_type == DailyBar.adjust_type,
                DataQuality.quality_status == "passed",
            ).exists()
            non_passed = session.query(DataQuality.id).filter(
                DataQuality.code == DailyBar.code,
                DataQuality.trade_date == DailyBar.trade_date,
                DataQuality.source == DailyBar.source,
                DataQuality.adjust_type == DailyBar.adjust_type,
                DataQuality.quality_status != "passed",
            ).exists()
            latest = session.query(
                DailyBar.code.label("code"),
                func.max(DailyBar.trade_date).label("trade_date"),
            ).filter(
                DailyBar.source == source,
                DailyBar.adjust_type == adjust_type,
                passed,
                ~non_passed,
            ).group_by(DailyBar.code).subquery()

            financial = session.query(
                FinancialStatementSnapshot.code.label("code"),
                FinancialStatementSnapshot.report_period.label("report_period"),
                FinancialStatementSnapshot.ann_date.label("ann_date"),
                FinancialStatementSnapshot.roe.label("roe"),
                FinancialStatementSnapshot.revenue_growth.label("revenue_growth"),
                FinancialStatementSnapshot.profit_growth.label("profit_growth"),
                FinancialStatementSnapshot.debt_to_assets.label("debt_to_assets"),
                func.row_number().over(
                    partition_by=FinancialStatementSnapshot.code,
                    order_by=(
                        FinancialStatementSnapshot.report_period.desc(),
                        FinancialStatementSnapshot.ann_date.desc(),
                        FinancialStatementSnapshot.source.asc(),
                    ),
                ).label("row_number"),
            ).join(
                latest, latest.c.code == FinancialStatementSnapshot.code,
            ).filter(
                FinancialStatementSnapshot.source.in_(
                    ["baostock_financial", "tushare_fina_indicator"]
                ),
                # Date-only announcement records are conservatively excluded
                # on the trade date itself to avoid same-day look-ahead.
                FinancialStatementSnapshot.ann_date < latest.c.trade_date,
            ).subquery()

            query = session.query(
                DailyBar, Stock.name, Stock.market, Stock.industry,
                financial.c.report_period, financial.c.ann_date,
                financial.c.roe, financial.c.revenue_growth,
                financial.c.profit_growth, financial.c.debt_to_assets,
            ).join(
                latest,
                and_(
                    latest.c.code == DailyBar.code,
                    latest.c.trade_date == DailyBar.trade_date,
                ),
            ).join(
                Stock, Stock.code == DailyBar.code,
            ).outerjoin(
                financial,
                and_(
                    financial.c.code == DailyBar.code,
                    financial.c.row_number == 1,
                ),
            ).filter(
                DailyBar.source == source,
                DailyBar.adjust_type == adjust_type,
            )
            conditions = []
            if market:
                conditions.append(Stock.market == market)
            if industry:
                conditions.append(Stock.industry.like(f"%{industry.strip()}%"))
            if min_price is not None:
                conditions.append(DailyBar.close >= min_price)
            if max_price is not None:
                conditions.append(DailyBar.close <= max_price)
            if min_pct_chg is not None:
                conditions.append(DailyBar.pct_chg >= min_pct_chg)
            if max_pct_chg is not None:
                conditions.append(DailyBar.pct_chg <= max_pct_chg)
            if min_turnover is not None:
                conditions.append(DailyBar.turn >= min_turnover)
            if max_turnover is not None:
                conditions.append(DailyBar.turn <= max_turnover)
            if min_pe is not None:
                conditions.append(DailyBar.pe_ttm >= min_pe)
            if max_pe is not None:
                conditions.append(DailyBar.pe_ttm <= max_pe)
            if min_pb is not None:
                conditions.append(DailyBar.pb_mrq >= min_pb)
            if max_pb is not None:
                conditions.append(DailyBar.pb_mrq <= max_pb)
            if min_roe is not None:
                conditions.append(financial.c.roe >= min_roe)
            if min_revenue_growth is not None:
                conditions.append(financial.c.revenue_growth >= min_revenue_growth)
            if min_profit_growth is not None:
                conditions.append(financial.c.profit_growth >= min_profit_growth)
            if max_debt_ratio is not None:
                conditions.append(financial.c.debt_to_assets <= max_debt_ratio)
            if conditions:
                query = query.filter(
                    or_(*conditions) if logic == "or" else and_(*conditions)
                )
            # Safety exclusions are hard gates and never weakened by OR logic.
            if exclude_st:
                query = query.filter(or_(DailyBar.is_st.is_(None), DailyBar.is_st == 0))

            rows = query.order_by(
                DailyBar.pct_chg.desc().nullslast(), DailyBar.code.asc()
            ).limit(limit).all()
            return {
                "source": source,
                "adjust_type": adjust_type,
                "quality_policy": "latest bar requires explicit passed quality and no non-passed audit record",
                "financial_pit_policy": "announcement date must be strictly earlier than each stock's selected trade date",
                "condition_logic": logic,
                "items": [{
                    "code": bar.code,
                    "name": name,
                    "market": stock_market,
                    "industry": stock_industry,
                    "trade_date": bar.trade_date.isoformat(),
                    "close": bar.close,
                    "pct_chg": bar.pct_chg,
                    "turnover": bar.turn,
                    "pe_ttm": bar.pe_ttm,
                    "pb_mrq": bar.pb_mrq,
                    "is_st": bar.is_st,
                    "quality_status": "passed",
                    "fundamental_report_period": report_period.isoformat() if report_period else None,
                    "fundamental_ann_date": ann_date.isoformat() if ann_date else None,
                    "roe": roe,
                    "revenue_growth": revenue_growth,
                    "profit_growth": profit_growth,
                    "debt_to_assets": debt_to_assets,
                } for (
                    bar, name, stock_market, stock_industry, report_period,
                    ann_date, roe, revenue_growth, profit_growth, debt_to_assets,
                ) in rows],
            }
        finally:
            session.close()

    return router
