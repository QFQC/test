from dataclasses import asdict, dataclass
from datetime import date
from math import isfinite
from pathlib import Path
from io import BytesIO

import pandas as pd

from .models import BacktestError


@dataclass(frozen=True)
class FeeSchedule:
    commission_rate: float = 0.0003
    min_commission: float = 5.0
    stamp_duty_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001

    def __post_init__(self):
        for name in (
            "commission_rate",
            "min_commission",
            "stamp_duty_rate",
            "transfer_fee_rate",
        ):
            value = getattr(self, name)
            if not isfinite(float(value)) or value < 0:
                raise ValueError(f"{name} 必须是有限非负数")

    def calculate(self, side: str, amount: float, market: str = "") -> dict:
        if side not in ("buy", "sell"):
            raise ValueError("成交方向必须是 buy 或 sell")
        if not isfinite(float(amount)) or amount < 0:
            raise ValueError("成交金额必须是有限非负数")

        commission = max(amount * self.commission_rate, self.min_commission)
        stamp = amount * self.stamp_duty_rate if side == "sell" else 0.0
        # 过户费按沪深股票成交金额估算；费率由回测配置显式控制。
        transfer = amount * self.transfer_fee_rate
        return {
            "commission": commission,
            "stamp_duty": stamp,
            "transfer_fee": transfer,
            "total": commission + stamp + transfer,
        }



def load_historical_fee_schedules(path, start_date: date, end_date: date, *, source_bytes=None):
    """Load effective-dated fee schedules; configured gaps are not inferred."""
    if not path:
        return None
    source = Path(path).expanduser()
    if source_bytes is None and not source.is_file():
        raise BacktestError(f"找不到历史费率文件：{source}")
    try:
        frame = pd.read_csv(BytesIO(source_bytes) if source_bytes is not None else source)
    except Exception as exc:
        raise BacktestError(f"读取历史费率 CSV 失败：{exc}") from exc
    if frame.empty:
        raise BacktestError("历史费率文件为空")
    required = {
        "effective_from", "effective_to", "source", "commission_rate",
        "min_commission", "stamp_duty_rate", "transfer_fee_rate",
    }
    missing = required - set(frame.columns)
    if missing:
        raise BacktestError(f"历史费率文件缺少字段：{sorted(missing)}")
    frame["source"] = frame["source"].astype("string").str.strip()
    if frame["source"].isna().any() or frame["source"].eq("").any():
        raise BacktestError("历史费率 source 必须是非空来源说明")
    for column in ("effective_from", "effective_to"):
        frame[column] = pd.to_datetime(frame[column], errors="coerce")
        if frame[column].isna().any():
            raise BacktestError(f"历史费率 {column} 存在无效日期")
    if (frame.effective_from > frame.effective_to).any():
        raise BacktestError("历史费率 effective_from 不能晚于 effective_to")
    for column in (
        "commission_rate", "min_commission",
        "stamp_duty_rate", "transfer_fee_rate",
    ):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
        if frame[column].isna().any() or not frame[column].map(
            lambda value: isfinite(float(value)) and float(value) >= 0
        ).all():
            raise BacktestError(f"历史费率 {column} 必须是有限非负数")
    frame = frame[
        (frame.effective_to.dt.date >= start_date)
        & (frame.effective_from.dt.date <= end_date)
    ].copy()
    if frame.empty:
        raise BacktestError(
            f"历史费率文件未覆盖回测区间 {start_date} 至 {end_date}"
        )
    frame = frame.sort_values(["effective_from", "effective_to"]).reset_index(drop=True)
    previous_end = None
    for row in frame.itertuples(index=False):
        begin, finish = row.effective_from.date(), row.effective_to.date()
        if previous_end is not None and begin <= previous_end:
            raise BacktestError("历史费率有效期存在重叠")
        previous_end = finish
    return frame


def resolve_historical_fee_schedule(trade_date: date, frame) -> FeeSchedule:
    """Resolve exactly one fee schedule for an execution date."""
    if frame is None:
        raise BacktestError("未配置历史费率数据")
    rows = frame[
        (frame.effective_from.dt.date <= trade_date)
        & (frame.effective_to.dt.date >= trade_date)
    ]
    if len(rows) != 1:
        raise BacktestError(
            f"历史费率文件未唯一覆盖成交日期 {trade_date}；拒绝使用固定费率替代"
        )
    row = rows.iloc[0]
    return FeeSchedule(
        commission_rate=float(row.commission_rate),
        min_commission=float(row.min_commission),
        stamp_duty_rate=float(row.stamp_duty_rate),
        transfer_fee_rate=float(row.transfer_fee_rate),
    )


def fee_schedule_to_dict(schedule: FeeSchedule) -> dict:
    return asdict(schedule)
