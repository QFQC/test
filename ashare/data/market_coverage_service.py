"""Exchange-calendar-based market-data coverage aggregation."""
from datetime import date
from sqlalchemy import case, func, or_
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

    daily, missing_samples, failed_samples, other_samples, unverified_samples = [], [], [], [], []
    totals = dict(expected_observations=0, bar_observations=0,
                  passed_quality_observations=0, failed_quality_observations=0,
                  other_quality_observations=0, unverified_quality_observations=0,
                  researchable_observations=0, missing_observations=0)

    # Batch a bounded number of sessions at a time. The prior per-session
    # implementation issued two aggregate queries for every open day; this
    # keeps memory bounded while reducing database round trips substantially.
    session_batch_size = 20
    for offset in range(0, len(days), session_batch_size):
        day_batch = days[offset:offset + session_batch_size]
        expected_by_day = {
            day: {
                code for code, listing_date, delisting_date in stock_rows
                if listing_date is not None
                and listing_date <= day
                and (delisting_date is None or delisting_date >= day)
            }
            for day in day_batch
        }
        bars_by_day = {day: set() for day in day_batch}
        quality_by_day = {day: {} for day in day_batch}
        if any(expected_by_day.values()):
            bar_query = session.query(
                DailyBar.trade_date, DailyBar.code
            ).join(
                Stock, Stock.code == DailyBar.code
            ).filter(
                DailyBar.trade_date.in_(day_batch),
                DailyBar.source == source,
                DailyBar.adjust_type == adjust_type,
                Stock.listing_date.isnot(None),
                Stock.listing_date <= DailyBar.trade_date,
                or_(
                    Stock.delisting_date.is_(None),
                    Stock.delisting_date >= DailyBar.trade_date,
                ),
            )
            if market is not None:
                bar_query = bar_query.filter(
                    func.lower(Stock.market).in_(exchanges)
                )
            bar_rows = bar_query.distinct().all()
            for trade_date, code in bar_rows:
                if code in expected_by_day.get(trade_date, set()):
                    bars_by_day[trade_date].add(code)

            quality_query = session.query(
                DataQuality.trade_date,
                DataQuality.code,
                func.max(case(
                    (DataQuality.quality_status == "failed", 3),
                    (DataQuality.quality_status != "passed", 2),
                    else_=1,
                )),
            ).join(
                Stock, Stock.code == DataQuality.code
            ).filter(
                DataQuality.trade_date.in_(day_batch),
                DataQuality.source == source,
                DataQuality.adjust_type == adjust_type,
                Stock.listing_date.isnot(None),
                Stock.listing_date <= DataQuality.trade_date,
                or_(
                    Stock.delisting_date.is_(None),
                    Stock.delisting_date >= DataQuality.trade_date,
                ),
            )
            if market is not None:
                quality_query = quality_query.filter(
                    func.lower(Stock.market).in_(exchanges)
                )
            quality_rows = quality_query.group_by(
                DataQuality.trade_date, DataQuality.code
            ).all()
            for trade_date, code, has_failure in quality_rows:
                if code in expected_by_day.get(trade_date, set()):
                    quality_by_day[trade_date][code] = int(has_failure)

        for day in day_batch:
            expected = expected_by_day[day]
            present = bars_by_day[day]
            quality_observed = set(quality_by_day[day])
            # Multiple audit rows can exist for one symbol-day. Any failed row
            # keeps that observation failed; a passing row must not mask it.
            failed = {
                code for code, status_rank in quality_by_day[day].items()
                if status_rank == 3
            }
            passed = {
                code for code, status_rank in quality_by_day[day].items()
                if status_rank == 1
            }
            other_quality = quality_observed - failed - passed
            missing, failed = expected - present, expected & failed
            unverified = present - quality_observed
            other_quality = present & other_quality
            passed = present & passed
            researchable = passed
            row = dict(trade_date=day.isoformat(), expected_symbols=len(expected),
                       bar_symbols=len(present), passed_quality_symbols=len(passed),
                       failed_quality_symbols=len(failed),
                       other_quality_symbols=len(other_quality),
                       unverified_quality_symbols=len(unverified),
                       researchable_symbols=len(researchable), missing_symbols=len(missing),
                       bar_coverage_rate=len(present)/len(expected) if expected else None,
                       researchable_coverage_rate=len(researchable)/len(expected) if expected else None)
            daily.append(row)
            totals["expected_observations"] += len(expected)
            totals["bar_observations"] += len(present)
            totals["passed_quality_observations"] += len(passed)
            totals["failed_quality_observations"] += len(failed)
            totals["other_quality_observations"] += len(other_quality)
            totals["unverified_quality_observations"] += len(unverified)
            totals["researchable_observations"] += len(researchable)
            totals["missing_observations"] += len(missing)
            missing_samples.extend({"trade_date": day.isoformat(), "code": c}
                                   for c in sorted(missing)[:max(0, sample_limit-len(missing_samples))])
            failed_samples.extend({"trade_date": day.isoformat(), "code": c}
                                  for c in sorted(failed)[:max(0, sample_limit-len(failed_samples))])
            other_samples.extend({"trade_date": day.isoformat(), "code": c}
                                 for c in sorted(other_quality)[:max(0, sample_limit-len(other_samples))])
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
                    "other_quality": other_samples,
                    "other_quality_truncated": totals["other_quality_observations"] > len(other_samples),
                    "unverified_quality": unverified_samples,
                    "unverified_quality_truncated": totals["unverified_quality_observations"] > len(unverified_samples)},
        "daily": daily,
    }
