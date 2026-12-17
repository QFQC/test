"""Load backtest configuration from YAML without importing the database layer."""
from __future__ import annotations
from datetime import date, datetime
from pathlib import Path
from typing import Any
from .models import BacktestConfig

def _as_date(value: Any, field: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 必须是日期或日期字符串")
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            pass
    raise ValueError(f"{field} 日期格式无效：{value!r}，支持 YYYY-MM-DD 或 YYYYMMDD")

def load_backtest_config(config_path: str | Path, *, overrides: dict[str, Any] | None = None) -> BacktestConfig:
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError("加载 YAML 配置需要安装 PyYAML") from exc
    path = Path(config_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"找不到回测配置文件：{path}")
    with path.open("r", encoding="utf-8-sig") as stream:
        document = yaml.safe_load(stream) or {}
    if not isinstance(document, dict):
        raise ValueError("配置文件根节点必须是 YAML mapping")
    section = document.get("backtest", {})
    if not isinstance(section, dict):
        raise ValueError("backtest 配置段必须是 mapping")
    values = dict(section)
    if overrides:
        unknown = set(overrides) - set(BacktestConfig.__dataclass_fields__)
        if unknown:
            raise ValueError(f"未知回测覆盖参数：{sorted(unknown)}")
        values.update(overrides)
    allowed = set(BacktestConfig.__dataclass_fields__)
    unknown = set(values) - allowed
    if unknown:
        raise ValueError(f"backtest 配置包含未知字段：{sorted(unknown)}")
    missing = [key for key in ("start_date", "end_date", "strategy_name") if key not in values]
    if missing:
        raise ValueError(f"backtest 配置缺少必填字段：{missing}")
    values["start_date"] = _as_date(values["start_date"], "start_date")
    values["end_date"] = _as_date(values["end_date"], "end_date")
    if values.get("strategy_params") is None:
        values["strategy_params"] = {}
    return BacktestConfig(**values)
