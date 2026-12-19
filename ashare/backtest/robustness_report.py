"""Export robustness diagnostics and scenario results as JSON/CSV."""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any


def export_robustness_report(result: dict[str, Any], directory: str | Path) -> Path:
    if not isinstance(result, dict):
        raise TypeError("result 必须是 dict")
    target = Path(directory).expanduser()
    target.mkdir(parents=True, exist_ok=True)
    (target / "robustness_summary.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False, default=str),
        encoding="utf-8",
    )
    rows = result.get("results") or result.get("windows") or []
    if rows:
        flattened = []
        for row in rows:
            item = dict(row)
            for key, value in list(item.items()):
                if isinstance(value, (dict, list, tuple)):
                    item[key] = json.dumps(value, ensure_ascii=False, allow_nan=False, default=str)
            flattened.append(item)
        columns = list(dict.fromkeys(key for row in flattened for key in row))
        with (target / "robustness_details.csv").open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(flattened)
    else:
        (target / "robustness_details.csv").unlink(missing_ok=True)
    rolling = result.get("rolling_stability", {}).get("windows", [])
    if rolling:
        columns = list(dict.fromkeys(key for row in rolling for key in row))
        with (target / "rolling_stability.csv").open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rolling)
    else:
        (target / "rolling_stability.csv").unlink(missing_ok=True)
    regimes = result.get("regime_performance", {}).get("periods", [])
    if regimes:
        columns = list(dict.fromkeys(key for row in regimes for key in row))
        with (target / "regime_performance.csv").open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(regimes)
    else:
        (target / "regime_performance.csv").unlink(missing_ok=True)
    return target
