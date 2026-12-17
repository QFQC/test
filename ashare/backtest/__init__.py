"""A-share historical backtesting package."""
from .models import BacktestConfig, BacktestResult, BacktestError
from .engine import run_backtest, run_multi_strategy_backtest
from .service import run_backtest_service
from .optimization import (
    optimize_parameters,
    optimize_with_holdout,
    walk_forward_validation,
)
from .optimization_report import export_optimization_report

__all__ = [
    "BacktestConfig", "BacktestResult", "BacktestError", "run_backtest",
    "run_multi_strategy_backtest",
    "run_backtest_service", "optimize_parameters", "optimize_with_holdout",
    "walk_forward_validation", "export_optimization_report",
    "analyze_backtest_robustness", "analyze_return_distribution",
    "analyze_rolling_stability", "analyze_regime_performance",
    "run_robustness_scenarios", "export_robustness_report",
]
from .robustness import (
    analyze_backtest_robustness,
    analyze_return_distribution,
    analyze_rolling_stability,
    analyze_regime_performance,
    run_robustness_scenarios,
)
from .robustness_report import export_robustness_report



# V17 multi-strategy portfolio primitives
from .multi_strategy import (
    StrategySpec, MultiStrategyConfig, MergedSignal, StrategyBudget,
    StrategySleeveLedger, allocate_strategy_budgets,
    resolve_signal_conflicts, build_strategy_attribution,
    allocate_capped_lots, build_strategy_equity_summary,
)
from .multi_strategy_report import export_multi_strategy_report, export_multi_strategy_result

__all__.extend([
    "StrategySpec", "MultiStrategyConfig", "MergedSignal", "StrategyBudget",
    "StrategySleeveLedger", "allocate_strategy_budgets",
    "resolve_signal_conflicts", "build_strategy_attribution",
    "allocate_capped_lots", "build_strategy_equity_summary",
    "export_multi_strategy_report", "export_multi_strategy_result",
])


# V17.4 coordinated checkpoint API
from .checkpoint import (
    export_backtest_checkpoint, restore_backtest_checkpoint,
    fingerprint_payload, fingerprint_file, build_engine_checkpoint,
    validate_engine_checkpoint, BacktestCheckpointStore,
)
__all__.extend([
    "export_backtest_checkpoint", "restore_backtest_checkpoint",
    "fingerprint_payload", "fingerprint_file", "build_engine_checkpoint",
    "validate_engine_checkpoint", "BacktestCheckpointStore",
])


# V18 file-based task and experiment management (no database dependency)
from .run_registry import BacktestRunRegistry, config_snapshot, summarize_result
from .service import run_multi_strategy_backtest_service
__all__.extend([
    "BacktestRunRegistry", "config_snapshot", "summarize_result",
    "run_multi_strategy_backtest_service",
])


# V18.1 optimization batch registration
from .optimization_service import run_registered_optimization
__all__.append("run_registered_optimization")


# V18.2 reproducibility/version manifests
from .versioning import (
    build_strategy_code_manifest, build_parameter_manifest,
    build_data_manifest, build_version_manifest,
)
__all__.extend([
    "build_strategy_code_manifest", "build_parameter_manifest",
    "build_data_manifest", "build_version_manifest",
])
