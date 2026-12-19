"""Point-in-time A-share price-limit data and rule tables.

Historical rules are external evidence, not inferred from today's exchange settings.
When a rule file is configured, a missing match is deliberately unverified.
"""
from __future__ import annotations

import math
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from io import BytesIO

import pandas as pd

from .models import BacktestError


def _read_csv(path: str, label: str, source_bytes: bytes | None = None) -> pd.DataFrame:
    file_path = Path(path).expanduser()
    if source_bytes is None and not file_path.is_file():
        raise BacktestError(f"找不到{label}文件：{file_path}")
    try:
        return pd.read_csv(BytesIO(source_bytes) if source_bytes is not None else file_path, dtype={"code": "string", "board": "string"})
    except Exception as exc:
        raise BacktestError(f"读取{label} CSV 失败：{exc}") from exc


def _canonical_board(value) -> str:
    if value is None or pd.isna(value):
        return ""
    text = str(value).strip().casefold()
    if any(token in text for token in ("科创", "star", "688")):
        return "科创板"
    if any(token in text for token in ("创业", "chinext", "300", "301")):
        return "创业板"
    if any(token in text for token in ("北交", "beijing", "bj")):
        return "北交所"
    if any(token in text for token in ("主板", "main", "sh", "sz", "沪", "深")):
        return "主板"
    return text


def _normalise_codes(frame: pd.DataFrame) -> None:
    frame["code"] = frame["code"].astype("string").str.strip()
    if frame["code"].isna().any() or frame["code"].eq("").any():
        raise BacktestError("历史涨跌停价文件包含空证券代码")


def _bool_or_wildcard(series: pd.Series, label: str) -> pd.Series:
    values = series.astype("string").str.strip().str.lower()
    allowed = {"true", "false", "1", "0", "yes", "no", "*", "any"}
    if values.isna().any() or not values.isin(allowed).all():
        raise BacktestError(f"{label} 必须为 true/false、0/1 或 *")
    return values.map({
        "true": True, "1": True, "yes": True,
        "false": False, "0": False, "no": False,
        "*": None, "any": None,
    })


def load_historical_price_limits(path, codes, start_date, end_date, *, source_bytes=None):
    """Load exact per-security, per-session upper/lower prices."""
    if not path:
        return None
    frame = _read_csv(path, "逐日历史涨跌停价", source_bytes=source_bytes)
    required = {"code", "trade_date", "upper_limit", "lower_limit"}
    missing = required - set(frame.columns)
    if missing:
        raise BacktestError(f"逐日历史涨跌停价文件缺少字段：{sorted(missing)}")
    _normalise_codes(frame)
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    if frame["trade_date"].isna().any():
        raise BacktestError("逐日历史涨跌停价 trade_date 存在无效日期")
    for col in ("upper_limit", "lower_limit"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
        if frame[col].isna().any() or not frame[col].map(
            lambda x: math.isfinite(float(x)) and float(x) > 0
        ).all():
            raise BacktestError(f"逐日历史涨跌停价 {col} 必须是有限正数")
    if (frame["upper_limit"] < frame["lower_limit"]).any():
        raise BacktestError("逐日历史涨跌停价 upper_limit 不能小于 lower_limit")
    frame = frame[
        frame["code"].isin(codes)
        & (frame["trade_date"].dt.date >= start_date)
        & (frame["trade_date"].dt.date <= end_date)
    ].copy()
    if frame.duplicated(["code", "trade_date"]).any():
        raise BacktestError("逐日历史涨跌停价存在重复 code + trade_date")
    return frame.sort_values(["code", "trade_date"]).reset_index(drop=True)


def load_historical_limit_rules(path, start_date, end_date, *, source_bytes=None):
    """Load effective-dated board/ST limit rules.

    CSV columns:
      board,effective_from,effective_to,is_st,limit_rate,
      no_limit_listing_sessions
    `is_st` may be `*` for a board-wide rule. Exact ST rows take precedence.
    """
    if not path:
        return None
    frame = _read_csv(path, "历史涨跌幅规则", source_bytes=source_bytes)
    required = {
        "board", "effective_from", "effective_to", "is_st", "limit_rate",
    }
    missing = required - set(frame.columns)
    if missing:
        raise BacktestError(f"历史涨跌幅规则文件缺少字段：{sorted(missing)}")
    frame["board"] = frame["board"].map(_canonical_board).astype("string")
    if frame["board"].isna().any() or frame["board"].eq("").any():
        raise BacktestError("历史涨跌幅规则 board 不能为空")
    for col in ("effective_from", "effective_to"):
        frame[col] = pd.to_datetime(frame[col], errors="coerce")
        if frame[col].isna().any():
            raise BacktestError(f"历史涨跌幅规则 {col} 存在无效日期")
    if (frame["effective_from"] > frame["effective_to"]).any():
        raise BacktestError("历史涨跌幅规则 effective_from 不能晚于 effective_to")
    frame["is_st"] = _bool_or_wildcard(frame["is_st"], "历史涨跌幅规则 is_st")
    frame["limit_rate"] = pd.to_numeric(frame["limit_rate"], errors="coerce")
    if frame["limit_rate"].isna().any() or not frame["limit_rate"].map(
        lambda x: math.isfinite(float(x)) and 0 < float(x) < 1
    ).all():
        raise BacktestError("历史涨跌幅规则 limit_rate 必须是 (0,1) 内的有限数值")
    if "no_limit_listing_sessions" not in frame.columns:
        frame["no_limit_listing_sessions"] = 0
    frame["no_limit_listing_sessions"] = pd.to_numeric(
        frame["no_limit_listing_sessions"], errors="coerce"
    )
    if frame["no_limit_listing_sessions"].isna().any():
        raise BacktestError("no_limit_listing_sessions 必须是非负整数")
    if (
        (frame["no_limit_listing_sessions"] < 0).any()
        or (frame["no_limit_listing_sessions"] % 1 != 0).any()
    ):
        raise BacktestError("no_limit_listing_sessions 必须是非负整数")
    frame["no_limit_listing_sessions"] = frame[
        "no_limit_listing_sessions"
    ].astype(int)
    frame = frame[
        (frame["effective_to"].dt.date >= start_date)
        & (frame["effective_from"].dt.date <= end_date)
    ].copy()
    frame = frame.sort_values(
        ["board", "is_st", "effective_from", "effective_to"]
    ).reset_index(drop=True)
    for (board, is_st), group in frame.groupby(
        ["board", "is_st"], dropna=False, sort=False
    ):
        previous_end = None
        for row in group.itertuples():
            begin, finish = row.effective_from.date(), row.effective_to.date()
            if previous_end is not None and begin <= previous_end:
                raise BacktestError(
                    f"历史涨跌幅规则区间重叠：board={board}, is_st={is_st}"
                )
            previous_end = finish
    return frame


def _round_cent(value: float) -> float:
    return float(
        Decimal(str(value)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    )


def resolve_historical_price_limit(
    *, code, trade_date, previous_close, board, is_st,
    listing_trading_days, db_upper, db_lower,
    price_limit_data, limit_rule_data,
):
    """Resolve limits in evidence priority order: exact CSV, effective rule, DB.

    Legacy inference is retained only when neither historical CSV is configured.
    A configured rule table with no matching row and no exact DB values fails closed.
    """
    from .limit_rules import PriceLimit, calculate_price_limit

    if price_limit_data is not None:
        exact = price_limit_data.get((str(code), trade_date))
        if exact is not None:
            upper, lower = exact
            return PriceLimit(
                float(upper), float(lower), None, True,
                "使用逐日历史涨跌停价 CSV",
            )

    rule_missing = False
    if limit_rule_data is not None:
        if not board:
            rule_missing = True
        else:
            board_key = _canonical_board(board)
            rows = limit_rule_data[
                (limit_rule_data["board"] == board_key)
                & (limit_rule_data["effective_from"].dt.date <= trade_date)
                & (limit_rule_data["effective_to"].dt.date >= trade_date)
            ]
            if is_st is None:
                rows = rows[rows["is_st"].isna()]
            else:
                exact = rows[rows["is_st"] == bool(is_st)]
                wildcard = rows[rows["is_st"].isna()]
                rows = exact if not exact.empty else wildcard
            if rows.empty:
                rule_missing = True
            else:
                rule = rows.iloc[0]
                no_limit_sessions = int(rule["no_limit_listing_sessions"])
                if no_limit_sessions:
                    if listing_trading_days is None:
                        return PriceLimit(
                            None, None, None, False,
                            "规则包含上市初期无涨跌幅限制期，但无法确认上市交易日序号",
                        )
                    if int(listing_trading_days) <= no_limit_sessions:
                        return PriceLimit(
                            None, None, float(rule["limit_rate"]), True,
                            "历史规则确认处于上市初期无涨跌幅限制期",
                        )
                if previous_close is None or not math.isfinite(float(previous_close)) or float(previous_close) <= 0:
                    return PriceLimit(None, None, None, False, "缺少有效前收盘价")
                rate = float(rule["limit_rate"])
                prev = float(previous_close)
                return PriceLimit(
                    _round_cent(prev * (1 + rate)),
                    _round_cent(prev * (1 - rate)),
                    rate, True, "使用生效日期匹配的历史涨跌幅规则 CSV",
                )

    # Explicit limit prices stored with the daily bar are exact daily evidence.
    if db_upper is not None and db_lower is not None:
        try:
            up, down = float(db_upper), float(db_lower)
            if math.isfinite(up) and math.isfinite(down) and up > 0 and down > 0 and up >= down:
                return PriceLimit(up, down, None, True, "使用行情数据库逐日涨跌停价")
        except (TypeError, ValueError):
            pass

    if limit_rule_data is not None and rule_missing:
        return PriceLimit(
            None, None, None, False,
            "历史涨跌幅规则 CSV 未覆盖该证券板块/日期/ST 状态",
        )
    if price_limit_data is not None:
        return PriceLimit(
            None, None, None, False,
            "逐日历史涨跌停价 CSV 未覆盖该证券/日期，拒绝推断",
        )

    # No historical rule file was supplied: preserve V10's legacy behaviour,
    # but callers receive the existing explanatory reason and warning.
    return calculate_price_limit(
        previous_close=previous_close,
        board=board,
        is_st=is_st,
        listing_trading_days=listing_trading_days,
        explicit_upper=db_upper,
        explicit_lower=db_lower,
    )
