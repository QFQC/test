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
                "amount_unit": "万元",
                "amount_unit_label": "万元",
                "tier_classification": {
                    "small": "单笔主动成交金额 < 5 万元",
                    "medium": "5 万元至 20 万元",
                    "large": "20 万元至 100 万元",
                    "extra_large": ">= 100 万元",
                },
                "tier_net_semantics": "页面分档买卖差额为本系统按对应档位 buy_amount - sell_amount 派生；Tushare 未将其定义为供应商原生分档净流入字段。",
                "metric_semantics": "分档买卖金额按主动买卖单成交额统计；供应商 net_mf_amount 是基于 L2 主动买卖单计算的净流入额，不能用各档买入额减卖出额简单求和替代。",
                "net_to_gross_ratio_semantics": "本接口派生值：供应商 net_mf_amount / 各档买入与卖出金额总和；不是净流入占股票成交额比例，不是供应商原生字段。",
                "provider_documentation_url": "https://tushare.pro/document/2?doc_id=170",
                "page": page,
                "page_size": page_size,
                "total": total,
                "pages": (total + page_size - 1) // page_size,
                "items": items,
            }
        finally:
            session.close()

    return router
