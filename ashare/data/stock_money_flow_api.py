"""Authenticated API for provider-attributed daily stock capital-flow observations."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import desc

from ashare.data.stock_service import normalize_stock_code
from ashare.database import SessionLocal, StockMoneyFlow

DEFAULT_SOURCE = "tushare_moneyflow"


def build_router(user_dependency) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/stocks",
        tags=["stock-money-flow"],
        dependencies=[Depends(user_dependency)],
    )

    @router.get("/{code}/money-flow")
    def get_stock_money_flow(
        code: str,
        start_date: date | None = None,
        end_date: date | None = None,
        source: str = Query(default=DEFAULT_SOURCE, pattern="^tushare_moneyflow$"),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=60, ge=1, le=250),
    ):
        try:
            normalized = normalize_stock_code(code)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
        if start_date and end_date and start_date > end_date:
            raise HTTPException(status_code=422, detail="start_date 不能晚于 end_date")

        session = SessionLocal()
        try:
            query = session.query(StockMoneyFlow).filter(
                StockMoneyFlow.code == normalized,
                StockMoneyFlow.source == source,
            )
            if start_date:
                query = query.filter(StockMoneyFlow.trade_date >= start_date)
            if end_date:
                query = query.filter(StockMoneyFlow.trade_date <= end_date)
            total = query.count()
            rows = (
                query.order_by(desc(StockMoneyFlow.trade_date))
                .offset((page - 1) * page_size)
                .limit(page_size)
                .all()
            )
            items = []
            for row in rows:
                amounts = {
                    name: getattr(row, name)
                    for name in (
                        "buy_small_amount", "sell_small_amount",
                        "buy_medium_amount", "sell_medium_amount",
                        "buy_large_amount", "sell_large_amount",
                        "buy_extra_large_amount", "sell_extra_large_amount",
                        "net_amount",
                    )
                }
                gross = sum(
                    value for key, value in amounts.items()
                    if key != "net_amount" and value is not None
                )
                items.append({
                    "code": row.code,
                    "trade_date": row.trade_date.isoformat(),
                    **amounts,
                    "gross_amount": gross if any(
                        value is not None for key, value in amounts.items()
                        if key != "net_amount"
                    ) else None,
                    "net_to_gross_ratio": (
                        row.net_amount / gross
                        if row.net_amount is not None and gross > 0 else None
                    ),
                    "source": row.source,
                    "collected_at": row.collected_at.isoformat() if row.collected_at else None,
                })
            return {
                "code": normalized,
                "source": source,
                "provider": "Tushare Pro moneyflow",
                "metric_semantics": "供应商按主动买卖成交单分档汇总的金额字段；分档及单位遵循 Tushare Pro moneyflow 文档，不等同于交易所逐笔资金净流入。",
                "page": page,
                "page_size": page_size,
                "total": total,
                "pages": (total + page_size - 1) // page_size,
                "items": items,
            }
        finally:
            session.close()

    return router
