"""Export parameter-search and validation results as JSON/CSV artifacts."""
from __future__ import annotations

import csv
import json
from pathlib import Path


def export_optimization_report(result: dict, directory: str | Path) -> Path:
    target = Path(directory).expanduser()
    target.mkdir(parents=True, exist_ok=True)
    (target / "optimization_summary.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False, default=str),
        encoding="utf-8",
    )

    trials = []
    folds = result.get("folds", [])
    if result.get("method") == "grid_search":
        trials.extend(result.get("results", []))
    elif result.get("method") == "holdout":
        trials.extend((result.get("optimization") or {}).get("results", []))
    elif result.get("method") == "walk_forward":
        for fold in folds:
            optimization = fold.get("optimization") or {}
            for trial in optimization.get("results", []):
                row = dict(trial)
                row["fold"] = fold.get("fold")
                trials.append(row)

    if trials:
        flattened = []
        for row in trials:
            item = dict(row)
            item["params"] = json.dumps(item.get("params", {}), ensure_ascii=False)
            flattened.append(item)
        columns = list(dict.fromkeys(key for row in flattened for key in row))
        with (target / "optimization_trials.csv").open(
            "w", newline="", encoding="utf-8-sig"
        ) as stream:
            writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(flattened)
    else:
        # Re-exporting into an existing directory must not leave a stale trial
        # CSV that appears to belong to the newly written summary.
        (target / "optimization_trials.csv").unlink(missing_ok=True)

    if folds:
        rows = []
        for fold in folds:
            metrics = fold.get("test_metrics") or {}
            rows.append({
                "fold": fold.get("fold"),
                "status": fold.get("status"),
                "train_start": (fold.get("train_period") or [None, None])[0],
                "train_end": (fold.get("train_period") or [None, None])[1],
                "test_start": (fold.get("test_period") or [None, None])[0],
                "test_end": (fold.get("test_period") or [None, None])[1],
                "selected_params": json.dumps(fold.get("selected_params", {}), ensure_ascii=False),
                "train_data_fingerprint": (fold.get("optimization") or {}).get("data_fingerprint"),
                "train_input_fingerprint": ((fold.get("optimization") or {}).get("best_metrics") or {}).get("input_fingerprint"),
                **{f"test_{key}": value for key, value in metrics.items()},
                "error": fold.get("error"),
            })
        columns = list(dict.fromkeys(key for row in rows for key in row))
        with (target / "walk_forward_folds.csv").open(
            "w", newline="", encoding="utf-8-sig"
        ) as stream:
            writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
    else:
        # Likewise, remove a previous walk-forward artifact when the current
        # report has no folds.
        (target / "walk_forward_folds.csv").unlink(missing_ok=True)
    return target
