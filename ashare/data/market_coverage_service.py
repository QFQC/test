"""Exchange-calendar-based market-data coverage aggregation."""
from datetime import date
from sqlalchemy import case, func
from ashare.database import DailyBar, DataQuality, Stock, TradeCalendar


def summarize_market_coverage(session, *, start_date: date, end_date: date,
                              source="baostock", adjust_type="qfq",
                              sample_limit=100, market=None):
    """Count expected/listed symbol-date observations, bars and quality exclusions.

    Expected symbols require a known listing_date and are eligible through the
    inclusive delisting_date. Only open dates present in TradeCalendar count.
    """
    if start_date > end_date:
        raise ValueError("start_date must not be later than end_date")
    if not isinstance(source, str) or not source.strip() or len(source.strip()) > 30:
        raise ValueError("source must contain 1 to 30 characters")
    source = source.strip()
    if adjust_type not in ("qfq", "hfq", "none"):
        raise ValueError("adjust_type must be qfq, hfq or none")
    if isinstance(sample_limit, bool) or not isinstance(sample_limit, int) or not 1 <= sample_limit <= 500:
        raise ValueError("sample_limit must be between 1 and 500")

    if market is not None:
        if not isinstance(market, str) or not market.strip() or len(market.strip()) > 10:
            raise ValueError("market must contain 1 to 10 characters")
        market = market.strip().lower()
        if market not in ("cn", "hk"):
            raise ValueError("market must be cn or hk")

    calendar_query = session.query(TradeCalendar.trade_date).filter(
        TradeCalendar.is_open == 1, TradeCalendar.trade_date >= start_date,
        TradeCalendar.trade_date <= end_date
    )
    if market is not None:
        calendar_query = calendar_query.filter(TradeCalendar.market == market)
    days = [r[0] for r in calendar_query.distinct().order_by(TradeCalendar.trade_date).all()]
    # The security master is small compared with the daily-bar universe.
    # Load its listing intervals once instead of rescanning the stocks table
    # for every exchange session in a multi-month coverage request.
    stock_query = session.query(
        Stock.code, Stock.listing_date, Stock.delisting_date
    )
    if market is not None:
        # Stock.market stores provider exchange prefixes (sh/sz/bj), while
        # TradeCalendar.market stores the calendar family (cn/hk).
        exchanges = {"cn": ("sh", "sz", "bj")}.get(market, (market,))
        stock_query = stock_query.filter(func.lower(Stock.market).in_(exchanges))
    stock_rows = stock_query.all()
    known_listing_date_symbols = sum(
        1 for _, listing_date, _ in stock_rows if listing_date is not None
    )
    unknown_listing_date_symbols = len(stock_rows) - known_listing_date_symbols

    daily, missing_samples, failed_samples, unverified_samples = [], [], [], []
    totals = dict(expected_observations=0, bar_observations=0,
                  failed_quality_observations=0, unverified_quality_observations=0,
                  researchable_observations=0, missing_observations=0)
    for day in days:
        expected = {
            code for code, listing_date, delisting_date in stock_rows
            if listing_date is not None
            and listing_date <= day
            and (delisting_date is None or delisting_date >= day)
        }
        present = {r[0] for r in session.query(DailyBar.code).filter(
            DailyBar.trade_date == day, DailyBar.source == source,
            DailyBar.adjust_type == adjust_type,
            DailyBar.code.in_(expected) if expected else False).distinct().all()}
        # Quality failures are independent observations: retain failures
        # even when the corresponding bar is absent. This lets operators see
        # both missing data and a failed quality record for the same symbol-day.
        quality_rows = session.query(
            DataQuality.code,
            func.max(case((DataQuality.quality_status == "failed", 1), else_=0)),
        ).filter(
            DataQuality.trade_date == day,
            DataQuality.source == source,
            DataQuality.adjust_type == adjust_type,
            DataQuality.code.in_(expected) if expected else False,
        ).group_by(DataQuality.code).all()
        quality_observed = {code for code, _ in quality_rows}
        # Multiple audit rows can exist for one symbol-day. Any failed row
        # keeps that observation failed; a passing row must not mask it.
        failed = {code for code, has_failure in quality_rows if has_failure}
        missing, failed = expected - present, expected & failed
        unverified = present - quality_observed
        researchable = present - failed
        row = dict(trade_date=day.isoformat(), expected_symbols=len(expected),
                   bar_symbols=len(present), failed_quality_symbols=len(failed),
                   unverified_quality_symbols=len(unverified),
                   researchable_symbols=len(researchable), missing_symbols=len(missing),
                   bar_coverage_rate=len(present)/len(expected) if expected else None,
                   researchable_coverage_rate=len(researchable)/len(expected) if expected else None)
        daily.append(row)
        totals["expected_observations"] += len(expected)
        totals["bar_observations"] += len(present)
        totals["failed_quality_observations"] += len(failed)
        totals["unverified_quality_observations"] += len(unverified)
        totals["researchable_observations"] += len(researchable)
        totals["missing_observations"] += len(missing)
        missing_samples.extend({"trade_date": day.isoformat(), "code": c}
                               for c in sorted(missing)[:max(0, sample_limit-len(missing_samples))])
        failed_samples.extend({"trade_date": day.isoformat(), "code": c}
                              for c in sorted(failed)[:max(0, sample_limit-len(failed_samples))])
        unverified_samples.extend({"trade_date": day.isoformat(), "code": c}
                                  for c in sorted(unverified)[:max(0, sample_limit-len(unverified_samples))])
    denom = totals["expected_observations"]
    totals["bar_coverage_rate"] = totals["bar_observations"]/denom if denom else None
    totals["researchable_coverage_rate"] = totals["researchable_observations"]/denom if denom else None
    return {
        "period": {"start_date": start_date.isoformat(), "end_date": end_date.isoformat()},
        "filters": {"source": source, "adjust_type": adjust_type, "market": market},
        "calendar": {"open_trade_days": len(days), "source": "trade_calendar",
                     "missing_calendar_days_are_not_assumed_open": True},
        "universe": {
            "known_listing_date_symbols": known_listing_date_symbols,
            "unknown_listing_date_symbols": unknown_listing_date_symbols,
            "eligibility": "listing_date <= trade_date and (delisting_date is null or delisting_date >= trade_date)",
        },
        "totals": totals,
        "samples": {"limit_per_category": sample_limit, "missing": missing_samples,
                    "missing_truncated": totals["missing_observations"] > len(missing_samples),
                    "failed_quality": failed_samples,
                    "failed_quality_truncated": totals["failed_quality_observations"] > len(failed_samples),
                    "unverified_quality": unverified_samples,
                    "unverified_quality_truncated": totals["unverified_quality_observations"] > len(unverified_samples)},
        "daily": daily,
    }
