"""Export backtest results without writing to the production database."""
import csv
import json
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from pathlib import Path


def _json_default(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(f"无法序列化类型：{type(value).__name__}")


def export_json(result, path):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = result.to_dict() if hasattr(result, "to_dict") else result
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default),
        encoding="utf-8",
    )
    return target


def export_csv(rows, path, fieldnames=None):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {key: json.dumps(value, ensure_ascii=False, sort_keys=True)
         if isinstance(value, (dict, list, tuple)) else value
         for key, value in row.items()}
        for row in rows
    ]
    if fieldnames is None:
        fieldnames = list(rows[0].keys()) if rows else []
    with target.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        if fieldnames:
            writer.writeheader()
            writer.writerows(rows)
    return target


def export_result_bundle(result, directory):
    """Write summary, equity, trades, orders, positions and benchmark metrics."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    export_json(result, directory / "summary.json")
    export_csv(result.equity_curve, directory / "equity_curve.csv")
    export_csv(result.trades, directory / "trades.csv")
    export_csv(result.orders, directory / "orders.csv")
    export_csv(result.daily_positions, directory / "daily_positions.csv")
    benchmark = (getattr(result, "metadata", {}) or {}).get("benchmark", {})
    export_json(benchmark, directory / "benchmark.json")
    metadata = getattr(result, "metadata", {}) or {}
    daily_risk = metadata.get("daily_portfolio_risk", [])
    if daily_risk:
        flattened = []
        for row in daily_risk:
            item = dict(row)
            item["industry_weights"] = json.dumps(
                item.get("industry_weights", {}), ensure_ascii=False
            )
            flattened.append(item)
        export_csv(flattened, directory / "daily_portfolio_risk.csv")
    else:
        (directory / "daily_portfolio_risk.csv").unlink(missing_ok=True)
    attribution = metadata.get("trade_attribution_by_industry", [])
    if attribution:
        export_csv(attribution, directory / "trade_attribution_by_industry.csv")
    else:
        (directory / "trade_attribution_by_industry.csv").unlink(missing_ok=True)
    return directory
