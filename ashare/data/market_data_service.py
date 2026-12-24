"""市场行情更新计划与执行服务。

支持：
- 全市场上市股票
- 指定股票池
- 指定股票
- 增量更新
- 指定日期范围的历史补齐

本模块不直接请求数据源，实际采集统一委托 collection_service。
"""

from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from ashare.config import get_config_value
from ashare.database import (
    DailyBar,
    Stock,
    get_session,
)
from ashare.data.stock_service import normalize_stock_code
from ashare.data.trade_calendar_service import previous_trade_day


SOURCE = "baostock"
MARKET = "cn"
SUPPORTED_MARKETS = {"sh", "sz"}
SUPPORTED_MODES = {"incremental", "history"}
SUPPORTED_SCOPES = {"all", "pool", "codes"}
MARKET_INDEX_CODES = ("sh000001", "sz399001", "sz399006")


def _parse_date(value, field_name):
    """接受 date、datetime、YYYY-MM-DD 和 YYYYMMDD。"""
    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, date):
        return value

    if value is None:
        raise ValueError(f"{field_name} 不能为空")

    text = str(value).strip()

    if len(text) == 8 and text.isdigit():
        text = (
            f"{text[:4]}-{text[4:6]}-{text[6:]}"
        )

    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(
            f"{field_name} 日期格式无效：{value!r}"
        ) from exc


def _configured_start_date():
    """读取系统默认历史起始日期。"""
    value = get_config_value(
        "data",
        "start_date",
        default="20200101",
    )

    return _parse_date(value, "data.start_date")


def _default_end_date():
    """取交易日历中最近一个已记录的历史交易日，不包含当天。"""
    today = datetime.now(
        ZoneInfo("Asia/Shanghai")
    ).date()

    result = previous_trade_day(
        today,
        market=MARKET,
        include_current=False,
    )

    if result is None:
        raise RuntimeError(
            "交易日历中没有可用的历史交易日。"
            "请先同步交易日历，或显式传入 end_date。"
        )

    return result


def _to_provider_code(code):
    """将内部代码 sh600000 转成 Baostock 格式 sh.600000。"""
    normalized = normalize_stock_code(code)

    if normalized[:2] not in SUPPORTED_MARKETS:
        raise ValueError(
            f"当前 Baostock 行情采集暂不支持该市场：{normalized}"
        )

    return (
        normalized[:2]
        + "."
        + normalized[2:]
    )


def _resolve_codes(
    session,
    scope,
    pool_id=None,
    codes=None,
    active_only=True,
):
    """根据范围解析股票主数据。"""
    if scope not in SUPPORTED_SCOPES:
        raise ValueError(
            f"不支持的股票范围：{scope}"
        )

    if scope == "all":
        statement = select(Stock).order_by(Stock.code)

        if active_only:
            statement = statement.where(
                Stock.listing_status == "listed"
            )

        return list(session.scalars(statement).all())

    if scope == "pool":
        if pool_id is None:
            raise ValueError(
                "股票池范围必须提供 pool_id"
            )

        from ashare.data.stock_pool_service import get_stock_pool

        pool = get_stock_pool(pool_id)

        if pool is None:
            raise ValueError(
                f"股票池不存在：{pool_id}"
            )

        pool_codes = [
            item["code"]
            for item in pool["stocks"]
        ]

        if not pool_codes:
            return []

        statement = (
            select(Stock)
            .where(Stock.code.in_(pool_codes))
            .order_by(Stock.code)
        )

        if active_only:
            statement = statement.where(
                Stock.listing_status == "listed"
            )

        return list(session.scalars(statement).all())

    if codes is None:
        raise ValueError(
            "指定股票范围必须提供 codes"
        )

    if isinstance(codes, str):
        codes = [codes]

    normalized_codes = list(
        dict.fromkeys(
            normalize_stock_code(code)
            for code in codes
        )
    )

    if not normalized_codes:
        raise ValueError(
            "指定股票代码列表不能为空"
        )

    statement = (
        select(Stock)
        .where(Stock.code.in_(normalized_codes))
        .order_by(Stock.code)
    )

    if active_only:
        statement = statement.where(
            Stock.listing_status == "listed"
        )

    stocks = list(session.scalars(statement).all())

    found_codes = {
        stock.code for stock in stocks
    }

    missing_codes = sorted(
        set(normalized_codes) - found_codes
    )

    if missing_codes:
        raise ValueError(
            "以下股票不存在于股票主数据，"
            f"或不符合 active_only 条件：{missing_codes}"
        )

    return stocks


def plan_daily_bar_update(
    scope="all",
    pool_id=None,
    codes=None,
    mode="incremental",
    start_date=None,
    end_date=None,
    active_only=True,
    adjust_type="qfq",
):
    """生成日线行情更新计划，不执行真实采集。

    参数：
        scope:
            all    全市场
            pool   指定股票池
            codes  指定股票

        mode:
            incremental  增量更新
            history      指定起止日期历史补齐

        start_date:
            history 模式下为必填。
            incremental 模式下仅作为无历史数据股票的起始日期。

        end_date:
            不传时使用交易日历中最近一个已记录的历史交易日。

        active_only:
            是否仅处理 listing_status == "listed" 的股票。

        adjust_type:
            qfq、hfq 或 none；增量水位按对应复权口径独立计算。

    注意：
        增量更新以每只股票在 baostock/{adjust_type} 口径下的
        最新行情日期为基准，不负责自动扫描历史断档。none 首次增量仅采集最新计划交易日；历史补齐必须显式使用 history 模式。
        历史断档应使用 history 模式补齐。
    """
    if mode not in SUPPORTED_MODES:
        raise ValueError(
            f"不支持的更新模式：{mode}"
        )
    if adjust_type not in ("qfq", "hfq", "none"):
        raise ValueError("adjust_type 仅支持 qfq、hfq、none")

    start_fallback = (
        _parse_date(start_date, "start_date")
        if start_date is not None
        else _configured_start_date()
    )

    end = (
        _parse_date(end_date, "end_date")
        if end_date is not None
        else _default_end_date()
    )

    if mode == "history" and start_date is None:
        raise ValueError(
            "history 模式必须显式提供 start_date"
        )

    if start_fallback > end:
        raise ValueError(
            "开始日期不能晚于结束日期"
        )

    session = get_session()

    try:
        stocks = _resolve_codes(
            session=session,
            scope=scope,
            pool_id=pool_id,
            codes=codes,
            active_only=active_only,
        )

        if not stocks:
            return {
                "scope": scope,
                "mode": mode,
                "source": SOURCE,
                "adjust_type": adjust_type,
                "start_date": start_fallback.isoformat(),
                "end_date": end.isoformat(),
                "total_count": 0,
                "planned_count": 0,
                "skipped_count": 0,
                "groups": [],
                "skipped": [],
            }

        stock_codes = [
            stock.code for stock in stocks
        ]

        latest_rows = session.execute(
            select(
                DailyBar.code,
                func.max(DailyBar.trade_date),
            )
            .where(
                DailyBar.code.in_(stock_codes),
                DailyBar.source == SOURCE,
                DailyBar.adjust_type == adjust_type,
            )
            .group_by(DailyBar.code)
        ).all()

        latest_dates = {
            code: latest_date
            for code, latest_date in latest_rows
        }

        grouped_codes = defaultdict(list)
        skipped = []

        for stock in stocks:
            code = stock.code

            if code[:2] not in SUPPORTED_MARKETS:
                skipped.append({
                    "code": code,
                    "reason": "当前 Baostock 行情接口暂不支持该市场",
                })
                continue

            if mode == "history":
                stock_start = start_fallback

            else:
                latest_date = latest_dates.get(code)

                if latest_date is None:
                    # A first incremental none refresh must not silently turn
                    # into a full historical backfill. Bootstrap only the
                    # latest planned trading day; history mode is explicit.
                    stock_start = (
                        end if adjust_type == "none" else start_fallback
                    )
                else:
                    stock_start = latest_date + timedelta(days=1)

            if stock_start > end:
                skipped.append({
                    "code": code,
                    "reason": "该股票在指定结束日期前已无待更新区间",
                    "latest_date": (
                        latest_dates[code].isoformat()
                        if code in latest_dates
                        else None
                    ),
                })
                continue

            grouped_codes[stock_start.isoformat()].append(
                _to_provider_code(code)
            )

        groups = [
            {
                "start_date": group_start,
                "end_date": end.isoformat(),
                "codes": sorted(group_codes),
                "count": len(group_codes),
            }
            for group_start, group_codes
            in sorted(grouped_codes.items())
        ]

        index_count = 0
        if scope == "all" and adjust_type == "none":
            latest_index_rows = session.execute(
                select(DailyBar.code, func.max(DailyBar.trade_date))
                .where(
                    DailyBar.code.in_(MARKET_INDEX_CODES),
                    DailyBar.source == SOURCE,
                    DailyBar.adjust_type == adjust_type,
                )
                .group_by(DailyBar.code)
            ).all()
            latest_index_dates = dict(latest_index_rows)
            grouped_index_codes = defaultdict(list)
            for index_code in MARKET_INDEX_CODES:
                latest_date = latest_index_dates.get(index_code)
                if mode == "history":
                    index_start = start_fallback
                elif latest_date is None:
                    # Bootstrap only the latest planned trading day. Historical
                    # index backfill requires a separate explicit history request.
                    index_start = end
                else:
                    index_start = latest_date + timedelta(days=1)
                if index_start > end:
                    skipped.append({
                        "code": index_code,
                        "reason": "该指数在指定结束日期前已无待更新区间",
                        "latest_date": latest_date.isoformat() if latest_date else None,
                    })
                    continue
                grouped_index_codes[index_start.isoformat()].append(
                    _to_provider_code(index_code)
                )
            index_groups = [
                {
                    "start_date": group_start,
                    "end_date": end.isoformat(),
                    "codes": sorted(group_codes),
                    "count": len(group_codes),
                    "kind": "index",
                }
                for group_start, group_codes in sorted(grouped_index_codes.items())
            ]
            groups.extend(index_groups)
            index_count = len(MARKET_INDEX_CODES)

        planned_count = sum(
            group["count"] for group in groups
        )

        return {
            "scope": scope,
            "mode": mode,
            "source": SOURCE,
            "adjust_type": adjust_type,
            "start_date": start_fallback.isoformat(),
            "end_date": end.isoformat(),
            "total_count": len(stocks) + index_count,
            "planned_count": planned_count,
            "skipped_count": len(skipped),
            "groups": groups,
            "skipped": skipped,
        }

    finally:
        session.close()


def execute_daily_bar_update(plan):
    """执行已生成的行情更新计划。

    每个日期分组单独创建采集任务。
    单组失败会记录错误并继续处理其他分组。
    """
    if not isinstance(plan, dict):
        raise TypeError("plan 必须是字典")

    groups = plan.get("groups")

    if not isinstance(groups, list):
        raise ValueError("更新计划缺少有效 groups")

    if plan.get("source") != SOURCE:
        raise ValueError(
            "更新计划的数据源与当前采集器不一致"
        )

    adjust_type = plan.get("adjust_type", "qfq")
    if adjust_type not in ("qfq", "hfq", "none"):
        raise ValueError("更新计划 adjust_type 仅支持 qfq、hfq、none")

    from ashare.data.collection_service import collect_daily_bars

    task_results = []
    execution_errors = []

    for index, group in enumerate(groups, start=1):
        if not isinstance(group, dict):
            execution_errors.append({
                "group": index,
                "error": "分组格式无效",
            })
            continue

        group_codes = group.get("codes") or []

        if not group_codes:
            continue

        try:
            start = _parse_date(
                group.get("start_date"),
                "group.start_date",
            )
            end = _parse_date(
                group.get("end_date"),
                "group.end_date",
            )

            if start > end:
                raise ValueError(
                    "分组开始日期晚于结束日期"
                )

            normalized_codes = list(
                dict.fromkeys(
                    _to_provider_code(code)
                    for code in group_codes
                )
            )

            result = collect_daily_bars(
                codes=normalized_codes,
                start_date=start.isoformat(),
                end_date=end.isoformat(),
                adjust_type=adjust_type,
            )

            task_results.append(result)

        except Exception as exc:
            execution_errors.append({
                "group": index,
                "start_date": group.get("start_date"),
                "end_date": group.get("end_date"),
                "codes": group_codes,
                "error": str(exc),
            })

    return {
        "scope": plan.get("scope"),
        "mode": plan.get("mode"),
        "source": SOURCE,
        "adjust_type": adjust_type,
        "planned_count": plan.get("planned_count", 0),
        "skipped_count": plan.get("skipped_count", 0),
        "task_count": len(task_results),
        "error_group_count": len(execution_errors),
        "task_results": task_results,
        "execution_errors": execution_errors,
        "skipped": plan.get("skipped", []),
    }


def update_daily_bars(
    scope="all",
    pool_id=None,
    codes=None,
    mode="incremental",
    start_date=None,
    end_date=None,
    active_only=True,
    adjust_type="qfq",
):
    """一站式生成并执行日线行情更新计划。

    这是实际采集入口，会发起真实 Baostock 请求。
    开发和测试阶段不要调用此函数。
    """
    plan = plan_daily_bar_update(
        scope=scope,
        pool_id=pool_id,
        codes=codes,
        mode=mode,
        start_date=start_date,
        end_date=end_date,
        active_only=active_only,
        adjust_type=adjust_type,
    )

    result = execute_daily_bar_update(plan)

    result["plan"] = plan

    return result
