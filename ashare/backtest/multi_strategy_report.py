"""CSV/JSON export helpers for multi-strategy sleeve attribution."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from .multi_strategy import build_strategy_attribution


def export_multi_strategy_report(ledger, output_dir):
    """Export virtual sleeve positions and realized strategy attribution."""
    target = Path(output_dir).expanduser()
    target.mkdir(parents=True, exist_ok=True)
    attribution = build_strategy_attribution(ledger.realized)
    positions = ledger.snapshot()
    pd.DataFrame(attribution).to_csv(target / "strategy_attribution.csv", index=False,
                                     encoding="utf-8-sig")
    pd.DataFrame(positions).to_csv(target / "strategy_sleeve_positions.csv", index=False,
                                   encoding="utf-8-sig")
    payload = {"strategy_attribution": attribution, "sleeve_positions": positions}
    (target / "multi_strategy_summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"output_dir": str(target.resolve()), "attribution_rows": len(attribution),
            "position_rows": len(positions)}


def export_multi_strategy_result(result, output_dir):
    """Export strategy attribution embedded in a multi-strategy BacktestResult."""
    target = Path(output_dir).expanduser()
    target.mkdir(parents=True, exist_ok=True)
    metadata = getattr(result, "metadata", {}) or {}
    if not metadata.get("multi_strategy_enabled"):
        raise ValueError("BacktestResult 不是多策略回测结果")
    attribution = metadata.get("strategy_attribution", [])
    positions = metadata.get("strategy_sleeve_positions", [])
    realized = metadata.get("strategy_realized_fills", [])
    equity_curve = metadata.get("strategy_equity_curve", [])
    equity_summary = metadata.get("strategy_equity_summary", [])
    pd.DataFrame(attribution).to_csv(
        target / "strategy_attribution.csv", index=False, encoding="utf-8-sig"
    )
    pd.DataFrame(positions).to_csv(
        target / "strategy_sleeve_positions.csv", index=False, encoding="utf-8-sig"
    )
    pd.DataFrame(realized).to_csv(
        target / "strategy_realized_fills.csv", index=False, encoding="utf-8-sig"
    )
    pd.DataFrame(equity_curve).to_csv(
        target / "strategy_equity_curve.csv", index=False, encoding="utf-8-sig"
    )
    pd.DataFrame(equity_summary).to_csv(
        target / "strategy_equity_summary.csv", index=False, encoding="utf-8-sig"
    )
    payload = {
        "strategy_name": result.strategy_name,
        "initial_cash": result.initial_cash,
        "final_equity": result.final_equity,
        "total_return": result.total_return,
        "strategy_attribution": attribution,
        "sleeve_positions": positions,
        "realized_fills": realized,
        "strategy_equity_curve": equity_curve,
        "strategy_equity_summary": equity_summary,
        "strategy_cash": metadata.get("strategy_cash", {}),
    }
    (target / "multi_strategy_summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {
        "output_dir": str(target.resolve()),
        "attribution_rows": len(attribution),
        "position_rows": len(positions),
        "realized_fill_rows": len(realized),
        "equity_curve_rows": len(equity_curve),
        "equity_summary_rows": len(equity_summary),
    }
