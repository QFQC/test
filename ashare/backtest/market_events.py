"""Point-in-time security status and corporate-action CSV loaders."""
from datetime import date
from pathlib import Path
from io import BytesIO
import hashlib
import json
import math
import pandas as pd
from .models import BacktestError


def _read_csv(path, label, expected_sha256=None, source_bytes=None):
    p = Path(path).expanduser()
    if source_bytes is None and not p.is_file():
        raise BacktestError(f"找不到{label}文件：{p}")
    try:
        raw = p.read_bytes() if source_bytes is None else source_bytes
        if expected_sha256 is not None:
            actual_sha256 = hashlib.sha256(raw).hexdigest()
            if actual_sha256 != expected_sha256:
                raise BacktestError(
                    f"{label}文件在覆盖校验后发生变化，拒绝混用不同版本"
                )
        return pd.read_csv(BytesIO(raw), dtype={"code": "string"})
    except BacktestError:
        raise
    except Exception as exc:
        raise BacktestError(f"读取{label}文件失败：{exc}") from exc


def _normalize_codes(frame, field="code"):
    frame[field] = frame[field].astype("string").str.strip()
    if frame[field].isna().any() or frame[field].eq("").any():
        raise BacktestError(f"{field} 存在空值")


def _date_window(start_date, end_date):
    """Return an inclusive calendar-date window as [start, end)."""
    start = pd.Timestamp(start_date).normalize()
    end_exclusive = pd.Timestamp(end_date).normalize() + pd.Timedelta(days=1)
    if end_exclusive <= start:
        raise BacktestError("回测日期范围无效")
    return start, end_exclusive


def load_security_status(path, codes, start_date, end_date, *, source_bytes=None):
    if not path:
        return None
    frame = _read_csv(path, "历史证券状态", source_bytes=source_bytes)
    required = {"code", "effective_from", "effective_to", "status", "is_st"}
    missing = required - set(frame.columns)
    if missing:
        raise BacktestError(f"历史证券状态文件缺少字段：{sorted(missing)}")
    _normalize_codes(frame)
    for col in ("effective_from", "effective_to"):
        frame[col] = pd.to_datetime(frame[col], errors="coerce")
        if frame[col].isna().any():
            raise BacktestError(f"历史证券状态 {col} 存在无效日期")
    frame["status"] = frame.status.astype("string").str.strip().str.lower()
    if not frame.status.isin(["active", "suspended", "delisted"]).all():
        raise BacktestError("历史证券状态 status 仅支持 active/suspended/delisted")
    flags = frame.is_st.astype("string").str.strip().str.lower()
    if not flags.isin(["true", "false", "1", "0", "yes", "no"]).all():
        raise BacktestError("历史证券状态 is_st 必须为布尔值或 0/1")
    frame["is_st"] = flags.isin(["true", "1", "yes"])
    if (frame.effective_from > frame.effective_to).any():
        raise BacktestError("历史证券状态 effective_from 不能晚于 effective_to")
    frame = frame[frame.code.isin(codes)].copy()
    start_ts, end_exclusive = _date_window(start_date, end_date)
    frame = frame[(frame.effective_to >= start_ts) & (frame.effective_from < end_exclusive)]
    frame = frame.sort_values(["code", "effective_from", "effective_to"]).reset_index(drop=True)
    for code, group in frame.groupby("code"):
        previous_end = None
        for row in group.itertuples():
            start, end = row.effective_from.date(), row.effective_to.date()
            if previous_end is not None and start <= previous_end:
                raise BacktestError(f"历史证券状态区间重叠：{code}")
            previous_end = end
    return frame


def load_corporate_actions(path, codes, start_date, end_date, *, expected_sha256=None, source_bytes=None):
    if not path:
        return None
    frame = _read_csv(path, "公司行为", expected_sha256=expected_sha256, source_bytes=source_bytes)
    required = {"code", "record_date", "cash_pay_date", "share_credit_date", "cash_per_share", "share_ratio"}
    missing = required - set(frame.columns)
    if missing:
        raise BacktestError(f"公司行为文件缺少字段：{sorted(missing)}")
    # V12 optional fields: withholding tax, rights issue, and split/consolidation.
    optional_defaults = {
        "cash_tax_rate": 0.0,
        "rights_ratio": 0.0,
        "rights_price": 0.0,
        "rights_pay_date": None,
        "rights_credit_date": None,
        "cash_ex_date": None,
        "rights_subscribe": True,
        "split_ratio": 1.0,
        "split_effective_date": None,
        "share_ex_date": None,
        "event_id": None,
    }
    for col, default in optional_defaults.items():
        if col not in frame.columns:
            frame[col] = default
    # Missing event IDs are later filled with strings. Keep an object dtype
    # under pandas 3.x, which otherwise may infer float64 from all-None values.
    frame["event_id"] = frame["event_id"].astype("object")
    _normalize_codes(frame)
    date_cols = ("record_date", "cash_ex_date", "cash_pay_date", "share_credit_date", "share_ex_date", "rights_pay_date", "rights_credit_date", "split_effective_date")
    raw_date_values = {col: frame[col].copy() for col in date_cols}
    for col in date_cols:
        frame[col] = pd.to_datetime(frame[col], errors="coerce")
        raw = raw_date_values[col]
        supplied = raw.notna() & raw.astype("string").str.strip().ne("")
        if (supplied & frame[col].isna()).any():
            raise BacktestError(f"公司行为 {col} 存在无效日期")
    numeric_cols = ("cash_per_share", "share_ratio", "cash_tax_rate", "rights_ratio", "rights_price", "split_ratio")
    for col in numeric_cols:
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
        if frame[col].isna().any() or not frame[col].map(lambda x: math.isfinite(float(x))).all():
            raise BacktestError(f"公司行为 {col} 必须是有限数值")
    for col in ("cash_per_share", "share_ratio", "rights_ratio", "rights_price"):
        if (frame[col] < 0).any():
            raise BacktestError(f"公司行为 {col} 不能为负数")
    if ((frame.cash_tax_rate < 0) | (frame.cash_tax_rate > 1)).any():
        raise BacktestError("cash_tax_rate 必须在 [0, 1] 范围内")
    if (frame.split_ratio <= 0).any():
        raise BacktestError("split_ratio 必须大于零；1 表示无拆并股")
    if frame.record_date.isna().any():
        raise BacktestError("公司行为 record_date 不能为空且必须有效")
    if ((frame.cash_per_share > 0) & frame.cash_pay_date.isna()).any():
        raise BacktestError("现金分红大于零时必须提供 cash_pay_date")
    if ((frame.share_ratio > 0) & frame.share_credit_date.isna()).any():
        raise BacktestError("送转比例大于零时必须提供 share_credit_date")
    has_bonus_ex_date = (frame.share_ratio > 0) & frame.share_ex_date.notna()
    if (has_bonus_ex_date & (frame.share_ex_date <= frame.record_date)).any():
        raise BacktestError("share_ex_date 必须晚于 record_date")
    if (has_bonus_ex_date & (frame.share_credit_date < frame.share_ex_date)).any():
        raise BacktestError("share_credit_date 不得早于 share_ex_date")
    has_cash_ex_date = (frame.cash_per_share > 0) & frame.cash_ex_date.notna()
    if (has_cash_ex_date & (frame.cash_ex_date <= frame.record_date)).any():
        raise BacktestError("cash_ex_date 必须晚于 record_date")
    if ((frame.cash_per_share > 0) & (frame.cash_pay_date <= frame.record_date)).any():
        raise BacktestError("cash_pay_date 必须晚于 record_date")
    if (has_cash_ex_date & (frame.cash_pay_date <= frame.cash_ex_date)).any():
        raise BacktestError("cash_pay_date 必须晚于 cash_ex_date")
    if ((frame.share_ratio > 0) & (frame.share_credit_date <= frame.record_date)).any():
        raise BacktestError("share_credit_date 必须晚于 record_date")
    has_rights = frame.rights_ratio > 0
    if (has_rights & ((frame.rights_price <= 0) | frame.rights_pay_date.isna() | frame.rights_credit_date.isna())).any():
        raise BacktestError("配股必须提供正 rights_price、rights_pay_date 和 rights_credit_date")
    if (has_rights & ((frame.rights_pay_date <= frame.record_date) | (frame.rights_credit_date < frame.rights_pay_date))).any():
        raise BacktestError("配股缴款日必须晚于登记日，到账日不得早于缴款日")
    has_split = frame.split_ratio != 1.0
    if (has_split & frame.split_effective_date.isna()).any():
        raise BacktestError("拆股/合股 split_ratio 不等于 1 时必须提供 split_effective_date")
    if (has_split & (frame.split_effective_date <= frame.record_date)).any():
        raise BacktestError("split_effective_date 必须晚于 record_date")
    flags = frame.rights_subscribe.astype("string").str.strip().str.lower()
    if not flags.isin(["true", "false", "1", "0", "yes", "no"]).all():
        raise BacktestError("rights_subscribe 必须为布尔值或 0/1")
    frame["rights_subscribe"] = flags.isin(["true", "1", "yes"])
    if frame.event_id.notna().any():
        ids = frame.event_id.dropna().astype(str).str.strip()
        if ids.eq("").any() or ids.duplicated().any():
            raise BacktestError("公司行为 event_id 不得为空或重复")
        frame.loc[frame.event_id.notna(), "event_id"] = ids.values
    frame = frame[frame.code.isin(codes)].copy()
    start_ts, end_exclusive = _date_window(start_date, end_date)
    relevant_dates = ["record_date", "cash_ex_date", "cash_pay_date", "share_credit_date", "share_ex_date", "rights_pay_date", "rights_credit_date", "split_effective_date"]
    relevant = pd.Series(False, index=frame.index)
    for col in relevant_dates:
        relevant |= frame[col].notna() & (frame[col] >= start_ts) & (frame[col] < end_exclusive)
    # Keep pre-start record dates whose settlement/effective date falls in range.
    relevant |= (frame.record_date < end_exclusive) & (
        (frame.cash_ex_date.notna() & (frame.cash_ex_date >= start_ts) & (frame.cash_ex_date < end_exclusive)) |
        (frame.cash_pay_date.notna() & (frame.cash_pay_date >= start_ts) & (frame.cash_pay_date < end_exclusive)) |
        (frame.share_credit_date.notna() & (frame.share_credit_date >= start_ts) & (frame.share_credit_date < end_exclusive)) |
        (frame.rights_pay_date.notna() & (frame.rights_pay_date >= start_ts) & (frame.rights_pay_date < end_exclusive)) |
        (frame.rights_credit_date.notna() & (frame.rights_credit_date >= start_ts) & (frame.rights_credit_date < end_exclusive)) |
        (frame.split_effective_date.notna() & (frame.split_effective_date >= start_ts) & (frame.split_effective_date < end_exclusive))
    )
    frame = frame[relevant].copy()
    duplicate_key = ["code", "record_date", "cash_ex_date", "cash_pay_date", "share_credit_date", "share_ex_date", "rights_pay_date", "rights_credit_date", "split_effective_date"]
    if frame.duplicated(duplicate_key).any():
        raise BacktestError("公司行为文件存在重复事件")
    if frame.event_id.isna().any():
        frame.loc[frame.event_id.isna(), "event_id"] = frame.loc[frame.event_id.isna()].apply(
            lambda r: "|".join([
                str(r.code), str(r.record_date.date()),
                *(str(r[col].date()) if pd.notna(r[col]) else "" for col in (
                    "cash_ex_date", "cash_pay_date", "share_credit_date", "share_ex_date",
                    "rights_pay_date", "rights_credit_date", "split_effective_date",
                )),
            ]), axis=1
        )
    if frame.event_id.astype("string").duplicated().any():
        raise BacktestError("公司行为 event_id 在自动生成后发生冲突，请为事件提供唯一 event_id")
    return frame.sort_values(["record_date", "code", "event_id"]).reset_index(drop=True)



def validate_corporate_action_coverage(path, codes, start_date, end_date):
    """Validate an explicit source attestation for strict corporate-action mode.

    The adjacent manifest is named '<csv-path>.manifest.json'. It declares
    complete coverage; this validates the declaration and scope, not the
    upstream provider's factual accuracy.
    """
    if not path:
        raise BacktestError("严格公司行为模式必须配置 corporate_actions_path")
    source = Path(path).expanduser()
    manifest_path = Path(str(source) + ".manifest.json")
    if not source.is_file():
        raise BacktestError(f"找不到公司行为文件：{source}")
    if not manifest_path.is_file():
        raise BacktestError(
            f"严格公司行为模式缺少覆盖清单：{manifest_path}"
        )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise BacktestError(f"读取公司行为覆盖清单失败：{exc}") from exc
    if not isinstance(manifest, dict):
        raise BacktestError("公司行为覆盖清单必须是 JSON 对象")
    if manifest.get("schema_version") != 1:
        raise BacktestError("公司行为覆盖清单 schema_version 必须为 1")
    if manifest.get("coverage_complete") is not True:
        raise BacktestError("公司行为覆盖清单必须明确声明 coverage_complete=true")
    expected_sha256 = manifest.get("csv_sha256")
    actual_sha256 = hashlib.sha256(source.read_bytes()).hexdigest()
    if (
        not isinstance(expected_sha256, str)
        or len(expected_sha256) != 64
        or any(char not in "0123456789abcdef" for char in expected_sha256.lower())
        or expected_sha256.lower() != actual_sha256
    ):
        raise BacktestError("公司行为覆盖清单 csv_sha256 缺失或与 CSV 文件内容不匹配")
    provider = manifest.get("source")
    if not isinstance(provider, str) or not provider.strip():
        raise BacktestError("公司行为覆盖清单 source 必须是非空字符串")
    try:
        covered_start = date.fromisoformat(str(manifest["coverage_start"]))
        covered_end = date.fromisoformat(str(manifest["coverage_end"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise BacktestError("公司行为覆盖清单 coverage_start/coverage_end 必须为 ISO 日期") from exc
    if covered_start > covered_end:
        raise BacktestError("公司行为覆盖清单 coverage_start 不能晚于 coverage_end")
    if covered_start > start_date or covered_end < end_date:
        raise BacktestError(
            f"公司行为覆盖清单范围 {covered_start} 至 {covered_end} "
            f"未覆盖回测区间 {start_date} 至 {end_date}"
        )
    covered_codes = manifest.get("covered_codes")
    if not isinstance(covered_codes, list) or not covered_codes:
        raise BacktestError("公司行为覆盖清单 covered_codes 必须是非空数组")
    normalized_codes = {str(code).strip() for code in covered_codes}
    if any(not code for code in normalized_codes):
        raise BacktestError("公司行为覆盖清单 covered_codes 不得包含空代码")
    requested_codes = {str(code).strip() for code in codes}
    if "*" not in normalized_codes:
        missing_codes = requested_codes - normalized_codes
        if missing_codes:
            raise BacktestError(
                "公司行为覆盖清单未声明以下回测证券："
                + ", ".join(sorted(missing_codes))
            )
    return {
        "schema_version": 1,
        "source": provider.strip(),
        "coverage_start": covered_start.isoformat(),
        "coverage_end": covered_end.isoformat(),
        "coverage_complete": True,
        "csv_sha256": actual_sha256,
        "covered_codes": sorted(normalized_codes),
    }

def resolve_cash_ex_date(event, calendar):
    """Use an explicit cash ex-date, or the next exchange session after record date."""
    explicit = getattr(event, "cash_ex_date", None)
    if pd.notna(explicit):
        return explicit.date()
    record_date = event.record_date.date()
    return next((day for day in calendar if day > record_date), None)


def resolve_share_ex_date(event, calendar):
    """Use an explicit ex-date, or infer the next exchange session after record date."""
    explicit = getattr(event, "share_ex_date", None)
    if pd.notna(explicit):
        return explicit.date()
    record_date = event.record_date.date()
    return next((day for day in calendar if day > record_date), None)


def load_delisting_settlements(path, codes, start_date, end_date, *, source_bytes=None):
    if not path:
        return None
    frame = _read_csv(path, "退市现金结算", source_bytes=source_bytes)
    required = {"code", "settlement_date", "cash_per_share"}
    missing = required - set(frame.columns)
    if missing:
        raise BacktestError(f"退市现金结算文件缺少字段：{sorted(missing)}")
    _normalize_codes(frame)
    frame["settlement_date"] = pd.to_datetime(frame.settlement_date, errors="coerce")
    frame["cash_per_share"] = pd.to_numeric(frame.cash_per_share, errors="coerce")
    if frame.settlement_date.isna().any():
        raise BacktestError("退市结算 settlement_date 存在无效日期")
    if frame.cash_per_share.isna().any() or not frame.cash_per_share.map(lambda x: math.isfinite(float(x))).all():
        raise BacktestError("退市结算 cash_per_share 必须是有限数值")
    if (frame.cash_per_share < 0).any():
        raise BacktestError("退市结算 cash_per_share 不能为负数")
    frame = frame[frame.code.isin(codes)].copy()
    start_ts, end_exclusive = _date_window(start_date, end_date)
    frame = frame[(frame.settlement_date >= start_ts) & (frame.settlement_date < end_exclusive)]
    if frame.duplicated(["code", "settlement_date"]).any():
        raise BacktestError("退市现金结算文件存在重复 code + settlement_date")
    return frame.sort_values(["settlement_date", "code"]).reset_index(drop=True)


def status_on_day(status_frame, code, day):
    if status_frame is None:
        return None
    day_start, day_end = _date_window(day, day)
    rows = status_frame[(status_frame.code == code) & (status_frame.effective_from < day_end) & (status_frame.effective_to >= day_start)]
    if rows.empty:
        return None
    row = rows.iloc[0]
    return {"status": str(row.status), "is_st": bool(row.is_st)}
