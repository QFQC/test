import numpy as np
import pandas as pd


MAD_SCALE = 1.4826


def _validate_series(series):
    if not isinstance(series, pd.Series):
        raise TypeError("因子数据必须是 pandas Series")

    return pd.to_numeric(series, errors="coerce").replace(
        [np.inf, -np.inf], np.nan
    )


def winsorize_mad(series, n=3.0):
    """
    MAD 去极值。
    以中位数为中心，限制在 median +/- n * 1.4826 * MAD。
    """
    values = _validate_series(series)

    if (
        isinstance(n, (bool, np.bool_))
        or not isinstance(n, (int, float, np.integer, np.floating))
        or not np.isfinite(n)
        or n <= 0
    ):
        raise ValueError("n 必须是有限正数")

    median = values.median()
    mad = (values - median).abs().median()

    if pd.isna(mad) or mad == 0:
        return values.copy()

    threshold = n * MAD_SCALE * mad

    return values.clip(
        lower=median - threshold,
        upper=median + threshold,
    )


def zscore(series):
    """普通 Z-score 标准化。"""
    values = _validate_series(series)

    mean = values.mean()
    std = values.std(ddof=0)

    if pd.isna(std) or std == 0:
        return pd.Series(
            np.nan,
            index=values.index,
            dtype=float,
        )

    return (values - mean) / std


def cross_sectional_normalize(
    data,
    factor_columns,
    date_column="trade_date",
    method="zscore",
    winsor_n=3.0,
):
    """
    按交易日进行因子截面标准化。

    method:
        zscore: MAD 去极值后做 Z-score
        none: 只做数值清洗，不标准化
    """
    if not isinstance(data, pd.DataFrame):
        raise TypeError("data 必须是 DataFrame")

    if date_column not in data.columns:
        raise ValueError(f"缺少日期字段：{date_column}")

    if method not in ("zscore", "none"):
        raise ValueError("method 仅支持 zscore 或 none")

    missing = set(factor_columns) - set(data.columns)
    if missing:
        raise ValueError(f"缺少因子字段：{sorted(missing)}")

    result = data.copy()

    for column in factor_columns:
        result[column] = pd.to_numeric(
            result[column], errors="coerce"
        ).replace([np.inf, -np.inf], np.nan)

        if method == "none":
            continue

        result[column] = result.groupby(
            date_column,
            sort=False,
            dropna=False,
        )[column].transform(
            lambda values: zscore(
                winsorize_mad(values, n=winsor_n)
            )
        )

    return result


def industry_neutralize(
    data,
    factor_columns,
    industry_column="industry",
    date_column="trade_date",
    standardize=True,
    winsor_n=3.0,
):
    """
    行业中性化：
    1. 按交易日和行业分组。
    2. 每个行业因子值减去行业均值。
    3. 可选：再做交易日截面 Z-score。

    行业为空的记录保留 NaN，不擅自归入其他行业。
    """
    if not isinstance(data, pd.DataFrame):
        raise TypeError("data 必须是 DataFrame")

    for column in (industry_column, date_column):
        if column not in data.columns:
            raise ValueError(f"缺少字段：{column}")

    missing = set(factor_columns) - set(data.columns)
    if missing:
        raise ValueError(f"缺少因子字段：{sorted(missing)}")

    result = data.copy()

    for column in factor_columns:
        values = pd.to_numeric(
            result[column], errors="coerce"
        ).replace([np.inf, -np.inf], np.nan)

        values = result.assign(
            _factor_value=values
        ).groupby(
            [date_column, industry_column],
            sort=False,
            dropna=True,
        )["_factor_value"].transform(
            lambda group: winsorize_mad(
                group, n=winsor_n
            )
        )

        industry_mean = result.assign(
            _factor_value=values
        ).groupby(
            [date_column, industry_column],
            sort=False,
            dropna=True,
        )["_factor_value"].transform("mean")

        neutralized = values - industry_mean

        result[column] = neutralized

        if standardize:
            result[column] = result.groupby(
                date_column,
                sort=False,
                dropna=False,
            )[column].transform(zscore)

    return result
