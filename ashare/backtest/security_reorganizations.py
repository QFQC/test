"""Validated, point-in-time share-only security reorganization events."""
from pathlib import Path
from io import BytesIO
import math
import pandas as pd
from .models import BacktestError


def load_security_reorganizations(path, codes, start_date, end_date, *, source_bytes=None):
    if not path:
        return None
    source = Path(path).expanduser()
    if source_bytes is None and not source.is_file():
        raise BacktestError(f"找不到证券变更文件：{source}")
    try:
        frame = pd.read_csv(BytesIO(source_bytes) if source_bytes is not None else source, dtype={"source_code": "string", "target_code": "string", "event_id": "string"})
    except Exception as exc:
        raise BacktestError(f"读取证券变更 CSV 失败：{exc}") from exc
    required = {"event_id", "event_type", "source_code", "target_code", "effective_date", "exchange_ratio", "fractional_cash_price"}
    missing = required - set(frame.columns)
    if missing:
        raise BacktestError(f"证券变更文件缺少字段：{sorted(missing)}")
    for col in ("event_id", "event_type", "source_code", "target_code"):
        frame[col] = frame[col].astype("string").str.strip()
        if frame[col].isna().any() or frame[col].eq("").any():
            raise BacktestError(f"证券变更 {col} 存在空值")
    if frame.event_id.duplicated().any():
        raise BacktestError("证券变更 event_id 不得重复")
    if not frame.event_type.str.lower().eq("share_exchange").all():
        raise BacktestError("V13 仅支持 event_type=share_exchange；现金并购/吸收合并暂不支持")
    if (frame.source_code == frame.target_code).any():
        raise BacktestError("证券变更 source_code 与 target_code 不能相同")
    frame["effective_date"] = pd.to_datetime(frame.effective_date, errors="coerce")
    if frame.effective_date.isna().any():
        raise BacktestError("证券变更 effective_date 存在无效日期")
    for col in ("exchange_ratio", "fractional_cash_price"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
        if frame[col].isna().any() or not frame[col].map(lambda x: math.isfinite(float(x))).all():
            raise BacktestError(f"证券变更 {col} 必须为有限数值")
    if (frame.exchange_ratio <= 0).any() or (frame.fractional_cash_price < 0).any():
        raise BacktestError("换股比例必须为正数，零碎股现金价格不能为负数")
    frame = frame[(frame.effective_date.dt.date >= start_date) & (frame.effective_date.dt.date <= end_date)].copy()
    if frame.empty:
        return frame.reset_index(drop=True)
    selected = set(codes)
    missing_codes = (set(frame.source_code) | set(frame.target_code)) - selected
    if missing_codes:
        raise BacktestError(
            "证券变更涉及未纳入本次回测行情代码集合的证券："
            + ", ".join(sorted(missing_codes))
            + "。请将变更前后代码都加入 backtest.codes，并确保两者均有对应历史行情。"
        )
    return frame.sort_values(["effective_date", "event_id"]).reset_index(drop=True)
