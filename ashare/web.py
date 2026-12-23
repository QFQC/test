"""Authenticated research and operations API plus the Stock1 dashboard.

Business routes require STOCK1_API_KEY. Historical backtest submission writes
only task/result metadata to the configured task registry; it never writes
market data, connects to a broker, or submits live orders. Liveness/readiness
probes remain unauthenticated.
"""
from __future__ import annotations

import csv
import hmac
import json
from itertools import islice
import math
from contextlib import asynccontextmanager
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import Cookie, Depends, FastAPI, HTTPException, Query, Security
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field
import pandas as pd
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.background import BackgroundTask
from starlette.requests import Request
from sqlalchemy import and_, func, or_, text
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest

from ashare.database import (
    CollectTask,
    DataSource,
    DataQuality,
    DailyBar,
    FinancialStatementSnapshot,
    SessionLocal,
    Stock,
    engine,
    assert_schema_migrated,
    now_shanghai_naive,
)
from ashare.data.market_query_service import get_daily_bars, get_daily_bar_coverage
from ashare.observability import configure_logging, request_id_context


from decimal import Decimal


class PaperAccountCreateRequest(BaseModel):
    model_config = {"extra": "forbid"}

    name: str = Field(min_length=1, max_length=100)
    initial_cash: Decimal = Field(gt=0, le=9999999999999999)




class PaperAccountStatusRequest(BaseModel):
    model_config = {"extra": "forbid"}

    enabled: bool


class PaperCashMovementRequest(BaseModel):
    model_config = {"extra": "forbid"}

    client_transaction_id: str = Field(min_length=1, max_length=128)
    amount: Decimal = Field(gt=0, le=9999999999999999)


class PaperExecutionRequest(BaseModel):
    model_config = {"extra": "forbid"}

    trade_date: date
    # Free Baostock snapshots are the default; Tushare can still be selected explicitly.
    bar_source: str = Field(default="baostock", min_length=1, max_length=30)
    limit_source: str = Field(default="baostock_rule_v1", min_length=1, max_length=30)
    account_id: str | None = Field(default=None, min_length=1, max_length=36)
    max_participation_rate: Decimal = Field(default=Decimal("0.05"), gt=0, le=1)
    commission_rate: Decimal = Field(default=Decimal("0.0003"), ge=0, le=Decimal("0.1"))
    min_commission: Decimal = Field(default=Decimal("5"), ge=0, le=Decimal("100000"))
    stamp_duty_rate: Decimal = Field(default=Decimal("0.0005"), ge=0, le=Decimal("0.1"))
    transfer_fee_rate: Decimal = Field(default=Decimal("0.00001"), ge=0, le=Decimal("0.1"))


class PaperLimitOrderRequest(BaseModel):
    model_config = {"extra": "forbid"}

    client_order_id: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=1, max_length=20)
    side: Literal["buy", "sell"]
    quantity: int = Field(gt=0, le=2**31 - 1)
    limit_price: Decimal = Field(gt=0, le=9999999.9999)
    expires_on: date | None = None
    reason: str = Field(default="", max_length=2000)
    strategy_signal_id: str | None = Field(default=None, min_length=36, max_length=36)


class PaperOrderRejectRequest(BaseModel):
    model_config = {"extra": "forbid"}

    reason: str = Field(min_length=1, max_length=2000)


class FactorCalculationRequest(BaseModel):
    model_config = {"extra": "forbid"}

    codes: list[str] = Field(min_length=1, max_length=50)
    factors: list[str] = Field(min_length=1, max_length=20)
    signal_date: date
    lookback_days: int = Field(default=365, ge=60, le=730)
    source: str = Field(default="baostock", min_length=1, max_length=30)
    adjust_type: Literal["qfq", "hfq", "none"] = "qfq"


class StrategyRunRequest(BaseModel):
    model_config = {"extra": "forbid"}

    strategy_name: str = Field(min_length=1, max_length=80)
    strategy_definition_id: str | None = Field(default=None, max_length=36)
    strategy_version_number: int | None = Field(default=None, ge=1)
    signal_date: date
    execute_date: date | None = None
    codes: list[str] = Field(min_length=1, max_length=50)
    factors: list[str] = Field(default_factory=list, max_length=20)
    params: dict[str, Any] = Field(default_factory=dict)
    lookback_days: int = Field(default=365, ge=60, le=730)
    source: str = Field(default="baostock", min_length=1, max_length=30)
    adjust_type: Literal["qfq", "hfq", "none"] = "qfq"
    apply_risk_filter: bool = True
    min_listing_days: int = Field(default=60, ge=0, le=3650)
    max_position: float = Field(default=1.0, gt=0, le=1)
    max_single_weight: float = Field(default=0.10, gt=0, le=1)

class BacktestExecutionRequest(BaseModel):
    """Bounded, authenticated request for a historical simulation run."""

    model_config = {"extra": "forbid"}

    start_date: date
    end_date: date
    strategy_name: str = Field(min_length=1, max_length=80)
    strategy_params: dict[str, Any] = Field(default_factory=dict)
    strategy_definition_id: str | None = Field(default=None, max_length=36)
    strategy_version_number: int | None = Field(default=None, ge=1)
    codes: list[str] = Field(min_length=1, max_length=100)
    initial_cash: float = Field(default=1_000_000, gt=0, le=1_000_000_000_000)
    source: str = Field(default="baostock", min_length=1, max_length=30)
    benchmark_code: str | None = Field(default=None, max_length=10)
    signal_adjust_type: Literal["qfq", "hfq", "none"] = "qfq"
    execution_adjust_type: Literal["qfq", "hfq", "none"] = "none"
    commission_rate: float = Field(default=0.0003, ge=0, le=0.1)
    min_commission: float = Field(default=5.0, ge=0, le=100_000)
    stamp_duty_rate: float = Field(default=0.0005, ge=0, le=0.1)
    transfer_fee_rate: float = Field(default=0.00001, ge=0, le=0.1)
    slippage_rate: float = Field(default=0.001, ge=0, le=0.1)
    max_participation_rate: float = Field(default=0.10, gt=0, le=1)
    max_position: float = Field(default=0.95, gt=0, le=1)
    max_single_weight: float = Field(default=0.10, gt=0, le=1)
    lot_size: int = Field(default=100, ge=1, le=100_000)
    experiment_id: str | None = Field(default=None, max_length=80)
    tags: list[str] = Field(default_factory=list, max_length=20)
    notes: str = Field(default="", max_length=2000)
    checkpoint_every: int = Field(default=5, ge=1, le=250)

    def to_backtest_config(self):
        from ashare.backtest.models import BacktestConfig

        if self.start_date > self.end_date:
            raise ValueError("start_date 不能晚于 end_date")
        if (self.end_date - self.start_date).days > 365 * 30:
            raise ValueError("回测日期范围不得超过 30 年")
        normalized = [code.strip() for code in self.codes]
        if any(not code for code in normalized) or len(normalized) != len(set(normalized)):
            raise ValueError("codes 必须是非空且不重复的证券代码")
        benchmark = self.benchmark_code.strip().lower() if self.benchmark_code else None
        if benchmark is not None and not (len(benchmark) == 8 and benchmark.startswith(("sh", "sz", "bj")) and benchmark[2:].isdigit()):
            raise ValueError("benchmark_code 必须使用 sh/sz/bj 前缀和 6 位数字")
        return BacktestConfig(
            start_date=self.start_date,
            end_date=self.end_date,
            strategy_name=self.strategy_name.strip(),
            strategy_params=self.strategy_params,
            codes=normalized,
            initial_cash=self.initial_cash,
            source=self.source,
            benchmark_code=benchmark,
            signal_adjust_type=self.signal_adjust_type,
            execution_adjust_type=self.execution_adjust_type,
            commission_rate=self.commission_rate,
            min_commission=self.min_commission,
            stamp_duty_rate=self.stamp_duty_rate,
            transfer_fee_rate=self.transfer_fee_rate,
            slippage_rate=self.slippage_rate,
            max_participation_rate=self.max_participation_rate,
            max_position=self.max_position,
            max_single_weight=self.max_single_weight,
            lot_size=self.lot_size,
        )


class StrategySpecRequest(BaseModel):
    model_config = {"extra": "forbid"}

    name: str = Field(min_length=1, max_length=80)
    weight: float = Field(default=1.0, gt=0, le=1_000_000)
    params: dict[str, Any] = Field(default_factory=dict)
    stock_pool: list[str] | None = Field(default=None, min_length=1, max_length=100)


class MultiStrategyExecutionRequest(BaseModel):
    model_config = {"extra": "forbid"}

    backtest: BacktestExecutionRequest
    strategies: list[StrategySpecRequest] = Field(min_length=2, max_length=20)
    conflict_policy: Literal["sell_wins", "buy_wins", "weighted_vote"] = "sell_wins"
    allocation_mode: Literal["fixed_weight", "equal_weight"] = "fixed_weight"
    experiment_id: str | None = Field(default=None, max_length=80)
    tags: list[str] = Field(default_factory=list, max_length=20)
    notes: str = Field(default="", max_length=2000)

    def to_configs(self):
        from ashare.backtest.multi_strategy import MultiStrategyConfig, StrategySpec

        first_spec = self.strategies[0]
        # The base config is also persisted as part of the run identity and is
        # checked on later detail/resume requests. Keep its model identity in
        # sync with the first strategy instead of retaining unrelated defaults.
        base = self.backtest.model_copy(update={
            "strategy_name": first_spec.name.strip(),
            "strategy_params": dict(first_spec.params),
        })
        config = base.to_backtest_config()
        specs = [
            StrategySpec(
                name=item.name,
                weight=item.weight,
                params=item.params,
                stock_pool=tuple(item.stock_pool) if item.stock_pool else None,
            )
            for item in self.strategies
        ]
        return config, MultiStrategyConfig(
            specs,
            conflict_policy=self.conflict_policy,
            allocation_mode=self.allocation_mode,
        )

class BacktestOptimizationRequest(BaseModel):
    model_config = {"extra": "forbid"}

    backtest: BacktestExecutionRequest
    experiment_id: str = Field(min_length=1, max_length=80)
    parameter_space: dict[str, list[Any]] = Field(min_length=1, max_length=20)
    method: Literal["grid_search", "holdout", "walk_forward"] = "grid_search"
    objective: Literal[
        "total_return", "annualized_return", "max_drawdown",
        "sharpe_ratio", "win_rate", "profit_loss_ratio",
    ] = "sharpe_ratio"
    max_combinations: int = Field(default=50, ge=1, le=50)
    min_closed_trades: int = Field(default=0, ge=0, le=10000)
    train_end: date | None = None
    train_window_days: int = Field(default=504, ge=30, le=3650)
    test_window_days: int = Field(default=63, ge=5, le=1000)
    step_days: int | None = Field(default=None, ge=5, le=1000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    notes: str = Field(default="", max_length=2000)
    batch_id: str | None = Field(default=None, min_length=1, max_length=80)
    resume_execution: bool = False

    def to_execution(self):
        config = self.backtest.to_backtest_config()
        if self.resume_execution and (self.method not in {"grid_search", "holdout", "walk_forward"} or not self.batch_id):
            raise ValueError("resume_execution 仅支持指定原 batch_id 的 grid_search、holdout 或 walk_forward")
        if self.batch_id is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", self.batch_id):
            raise ValueError("batch_id 格式无效")
        normalized_space = {}
        for name, values in self.parameter_space.items():
            key = name.strip() if isinstance(name, str) else ""
            if not key or key in normalized_space:
                raise ValueError("parameter_space 参数名必须非空且不能重复")
            if not isinstance(values, list) or not values or len(values) > 20:
                raise ValueError(f"参数 {key} 的候选值必须是 1–20 个标量")
            normalized_space[key] = values

        options = {
            "objective": self.objective,
            "max_combinations": self.max_combinations,
            "min_closed_trades": self.min_closed_trades,
            "checkpoint_every": self.backtest.checkpoint_every,
        }
        if self.method == "holdout":
            if self.train_end is None:
                raise ValueError("holdout 方法必须提供 train_end")
            options["train_end"] = self.train_end
        elif self.method == "walk_forward":
            if self.train_end is not None:
                raise ValueError("walk_forward 方法不接受 train_end")
            step = self.step_days or self.test_window_days
            if step < self.test_window_days:
                raise ValueError("step_days 不得小于 test_window_days")
            available_days = (config.end_date - config.start_date).days + 1
            if available_days < self.train_window_days + self.test_window_days:
                raise ValueError("日期范围不足以形成 walk-forward 窗口")
            folds = 1 + (
                available_days - self.train_window_days - self.test_window_days
            ) // step
            if folds > 12 or folds * self.max_combinations > 200:
                raise ValueError("walk_forward 规模超过 API 资源上限")
            options.update({
                "train_window_days": self.train_window_days,
                "test_window_days": self.test_window_days,
                "step_days": step,
            })
        elif self.train_end is not None:
            raise ValueError("grid_search 方法不接受 train_end")
        return config, normalized_space, options


class BacktestOptimizationRegistrationResumeRequest(BaseModel):
    """Resume registration of a previously computed optimization batch."""

    model_config = {"extra": "forbid"}

    backtest: BacktestExecutionRequest
    experiment_id: str = Field(min_length=1, max_length=80)
    tags: list[str] = Field(default_factory=list, max_length=20)
    notes: str = Field(default="", max_length=2000)


logger = configure_logging()
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
MAX_API_CONTENT_LENGTH = 256 * 1024
MAX_REPLAY_UPLOAD_BYTES = 256 * 1024 * 1024

# Factor and strategy calculations materialize multiple pandas frames per request.
# Keep only one such request active in the default low-memory single-process API.
_COMPUTE_REQUEST_SLOTS = threading.BoundedSemaphore(value=1)


BACKTEST_ARTIFACT_NAMES = (
    "summary.json",
    "equity_curve.csv",
    "trades.csv",
    "orders.csv",
    "daily_positions.csv",
    "benchmark.json",
    "daily_portfolio_risk.csv",
    "trade_attribution_by_industry.csv",
)


def _allocate_backtest_artifacts(task_store_dir: str):
    """Allocate private run-scoped checkpoint and report locations."""
    root = Path(task_store_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    checkpoint_dir = root / "checkpoints"
    report_root = root / "reports"
    for directory, label in (
        (checkpoint_dir, "回测检查点"),
        (report_root, "回测报告"),
    ):
        if directory.is_symlink():
            raise ValueError(f"{label}目录不得是符号链接")
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"{label}目录必须是普通目录")
        directory.chmod(0o700)

    run_id = uuid.uuid4().hex
    checkpoint_path = checkpoint_dir / f"{run_id}.json"
    output_dir = report_root / run_id
    if checkpoint_path.exists() or checkpoint_path.is_symlink():
        raise ValueError("回测检查点目标已存在，拒绝覆盖")
    if output_dir.exists() or output_dir.is_symlink():
        raise ValueError("回测报告目标已存在，拒绝覆盖")
    output_dir.mkdir(mode=0o700)
    return run_id, checkpoint_path, output_dir


def _build_backtest_run_registry(root: Path):
    """Build the registry reader for an already configured task-store root."""
    from ashare.backtest.run_registry import BacktestRunRegistry

    registry = BacktestRunRegistry.__new__(BacktestRunRegistry)
    registry.root = root
    registry.runs_dir = root / "runs"
    registry.experiments_dir = root / "experiments"
    registry.optimization_batches_dir = root / "optimization_batches"
    return registry


def _managed_report_directory(root: Path, run_id: str, stored_output_dir=None):
    """Resolve a report directory only when it is the expected task-store child."""
    report_root = root / "reports"
    expected = report_root / run_id
    if report_root.is_symlink() or expected.is_symlink():
        return None
    if stored_output_dir is not None:
        if not isinstance(stored_output_dir, str):
            return None
        try:
            if Path(stored_output_dir).expanduser().resolve() != expected.resolve():
                return None
        except (OSError, RuntimeError):
            return None
    try:
        expected.resolve().relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return None
    return expected


def _available_backtest_artifacts(root: Path, run_id: str, stored_output_dir=None):
    directory = _managed_report_directory(root, run_id, stored_output_dir)
    if directory is None or not directory.is_dir():
        return []
    return [
        name for name in BACKTEST_ARTIFACT_NAMES
        if not (directory / name).is_symlink() and (directory / name).is_file()
    ]


def require_compute_slot():
    """Limit memory-heavy research requests and fail fast instead of queueing work."""
    if not _COMPUTE_REQUEST_SLOTS.acquire(blocking=False):
        raise HTTPException(
            status_code=503,
            detail="Research compute capacity is busy; retry the request shortly.",
            headers={"Retry-After": "5"},
        )
    try:
        yield
    finally:
        _COMPUTE_REQUEST_SLOTS.release()


_METRICS_REGISTRY = CollectorRegistry()
HTTP_REQUESTS = Counter(
    "stock1_http_requests_total",
    "Total HTTP requests handled by Stock1.",
    ("method", "route", "status_code"),
    registry=_METRICS_REGISTRY,
)
HTTP_REQUEST_DURATION = Histogram(
    "stock1_http_request_duration_seconds",
    "HTTP request duration in seconds.",
    ("method", "route"),
    registry=_METRICS_REGISTRY,
)

@asynccontextmanager
async def lifespan(_app: FastAPI):
    assert_schema_migrated(engine)
    configured_key = os.getenv("STOCK1_API_KEY", "").strip()
    if configured_key and len(configured_key.encode("utf-8")) < 32:
        raise RuntimeError(
            "STOCK1_API_KEY must contain at least 32 random bytes when configured."
        )
    logger.info("api_starting")
    try:
        yield
    finally:
        logger.info("api_stopping")
        engine.dispose()


app = FastAPI(
    title="Stock1 A股量化研究系统 API",
    version="1.3.0",
    description="Browser account sessions, A-share research and indicators, ML probability screening, watchlists and simulation-only paper trading; no broker connectivity or live orders.",
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    lifespan=lifespan,
)


@app.middleware("http")
async def request_logging_middleware(request: Request, call_next):
    incoming = request.headers.get("X-Request-ID", "")
    request_id = incoming if re.fullmatch(r"[A-Za-z0-9._-]{1,80}", incoming) else uuid.uuid4().hex
    token = request_id_context.set(request_id)
    started = time.perf_counter()
    status_code = 500
    try:
        if request.url.path.startswith("/api/v1/"):
            raw_length = request.headers.get("content-length")
            if raw_length is not None:
                try:
                    content_length = int(raw_length)
                except ValueError:
                    response = JSONResponse(
                        status_code=400,
                        content={"detail": "Invalid Content-Length header."},
                    )
                    status_code = response.status_code
                    response.headers["X-Request-ID"] = request_id
                    response.headers.setdefault("X-Content-Type-Options", "nosniff")
                    response.headers.setdefault("X-Frame-Options", "DENY")
                    response.headers.setdefault("Referrer-Policy", "no-referrer")
                    response.headers.setdefault(
                        "Content-Security-Policy",
                        "default-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
                    )
                    response.headers["Cache-Control"] = "no-store"
                    return response
                if content_length < 0 or content_length > (MAX_REPLAY_UPLOAD_BYTES if request.url.path == "/api/v1/backtests/replay/import" else MAX_API_CONTENT_LENGTH):
                    response = JSONResponse(
                        status_code=413,
                        content={"detail": ("Replay ZIP exceeds the 256 MiB limit." if request.url.path == "/api/v1/backtests/replay/import" else "API request body exceeds the 256 KiB limit.")},
                    )
                    status_code = response.status_code
                    response.headers["X-Request-ID"] = request_id
                    response.headers.setdefault("X-Content-Type-Options", "nosniff")
                    response.headers.setdefault("X-Frame-Options", "DENY")
                    response.headers.setdefault("Referrer-Policy", "no-referrer")
                    response.headers.setdefault(
                        "Content-Security-Policy",
                        "default-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
                    )
                    response.headers["Cache-Control"] = "no-store"
                    return response

            # Replay ZIP uploads are streamed by their route and bounded there;
            # buffering a large archive here would duplicate hundreds of MB in memory.
            if request.url.path != "/api/v1/backtests/replay/import":
                # Buffer only up to the normal API limit before dispatching the request.
                body = bytearray()
                async for chunk in request.stream():
                    body.extend(chunk)
                    if len(body) > MAX_API_CONTENT_LENGTH:
                        response = JSONResponse(
                            status_code=413,
                            content={"detail": "API request body exceeds the 256 KiB limit."},
                        )
                        status_code = response.status_code
                        response.headers["X-Request-ID"] = request_id
                        response.headers.setdefault("X-Content-Type-Options", "nosniff")
                        response.headers.setdefault("X-Frame-Options", "DENY")
                        response.headers.setdefault("Referrer-Policy", "no-referrer")
                        response.headers.setdefault(
                            "Permissions-Policy",
                            "camera=(), microphone=(), geolocation=()",
                        )
                        response.headers.setdefault(
                            "Content-Security-Policy",
                            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                            "style-src 'self' 'unsafe-inline'; connect-src 'self'; "
                            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
                        )
                        response.headers["Cache-Control"] = "no-store"
                        return response

                buffered_body = bytes(body)
                body_delivered = False

                async def replay_receive():
                    nonlocal body_delivered
                    if body_delivered:
                        return {"type": "http.disconnect"}
                    body_delivered = True
                    return {
                        "type": "http.request",
                        "body": buffered_body,
                        "more_body": False,
                    }

                request._body = buffered_body
                request._stream_consumed = False
                request._receive = replay_receive

        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=()",
        )
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; connect-src 'self'; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
        )
        if request.url.path in {"/", "/metrics"} or request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response
    except Exception as exc:
        # Tracebacks can embed database URLs, SQL parameters, provider payloads
        # or local paths. Keep request logs useful without serializing them.
        logger.error(
            "request_failed",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "exception_type": type(exc).__name__,
            },
        )
        raise
    finally:
        duration = time.perf_counter() - started
        route = request.scope.get("route")
        metric_route = getattr(route, "path", "unmatched")
        HTTP_REQUESTS.labels(request.method, metric_route, str(status_code)).inc()
        HTTP_REQUEST_DURATION.labels(request.method, metric_route).observe(duration)
        logger.info(
            "http_request",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status_code": status_code,
                "duration_ms": round(duration * 1000, 2),
            },
        )
        request_id_context.reset(token)


def require_api_key(
    supplied_key: str | None = Security(api_key_header),
) -> None:
    configured_key = os.getenv("STOCK1_API_KEY", "").strip()
    if not configured_key:
        raise HTTPException(
            status_code=503,
            detail="API is disabled: configure STOCK1_API_KEY before use.",
        )
    if len(configured_key.encode("utf-8")) < 32:
        raise HTTPException(
            status_code=503,
            detail="STOCK1_API_KEY must contain at least 32 bytes.",
        )
    if not supplied_key or not hmac.compare_digest(
        supplied_key.encode("utf-8"), configured_key.encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="Invalid or missing API key.")


class UserRegisterRequest(BaseModel):
    model_config = {"extra": "forbid"}
    email: str = Field(min_length=3, max_length=254)
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=10, max_length=256)


class UserLoginRequest(BaseModel):
    model_config = {"extra": "forbid"}
    account: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class PasswordResetRequest(BaseModel):
    model_config = {"extra": "forbid"}
    email: str = Field(min_length=3, max_length=254)


class PasswordResetConfirmRequest(BaseModel):
    model_config = {"extra": "forbid"}
    token: str = Field(min_length=32, max_length=256)
    new_password: str = Field(min_length=10, max_length=256)


class UserPasswordChangeRequest(BaseModel):
    model_config = {"extra": "forbid"}
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=10, max_length=256)


class AdminPasswordResetRequest(BaseModel):
    model_config = {"extra": "forbid"}
    target_account: str = Field(min_length=1, max_length=254)
    temporary_password: str = Field(min_length=10, max_length=256)

class WatchlistCreateRequest(BaseModel):
    model_config = {"extra": "forbid"}
    name: str = Field(min_length=1, max_length=100)


class WatchlistStockRequest(BaseModel):
    model_config = {"extra": "forbid"}
    code: str = Field(min_length=1, max_length=20)

class WatchlistBulkStockRequest(BaseModel):
    model_config = {"extra": "forbid"}
    operation: Literal["add", "remove"]
    codes: list[str] = Field(min_length=1, max_length=100)


class WatchlistNoteRequest(BaseModel):
    model_config = {"extra": "forbid"}
    note: str = Field(max_length=500)


class WatchlistPreferencesRequest(BaseModel):
    model_config = {"extra": "forbid"}
    sort_by: Literal["code-asc", "code-desc", "name-asc", "added-desc"]
    visible_columns: list[Literal["name", "added", "note"]] = Field(max_length=3)


def _current_user(stock1_session: str | None = Cookie(default=None)):
    from ashare.auth.service import get_session_user
    user = get_session_user(stock1_session or "")
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


@app.post("/api/v1/auth/register", tags=["account"])
def register_account(payload: UserRegisterRequest):
    from ashare.auth.service import register_user
    try:
        return {"user": register_user(email=payload.email, username=payload.username, password=payload.password)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/auth/login", tags=["account"])
def login_account(payload: UserLoginRequest, response: Response):
    from ashare.auth.service import login_user
    result = login_user(account=payload.account, password=payload.password)
    if result is None:
        raise HTTPException(status_code=401, detail="账号或密码错误，或账号暂时锁定")
    user, token, expires = result
    secure_cookie = os.getenv("STOCK1_COOKIE_SECURE", "true").strip().lower() not in {"0", "false", "no", "off"}
    response.set_cookie(
        key="stock1_session", value=token, httponly=True, secure=secure_cookie,
        samesite="lax", expires=expires, path="/",
    )
    return {"user": user, "expires_at": expires.isoformat()}


@app.post("/api/v1/auth/logout", tags=["account"])
def logout_account(response: Response, stock1_session: str | None = Cookie(default=None)):
    from ashare.auth.service import revoke_session
    revoke_session(stock1_session or "")
    response.delete_cookie("stock1_session", path="/", httponly=True, samesite="lax")
    return {"status": "logged_out"}


@app.get("/api/v1/auth/me", tags=["account"])
def current_account(user: dict = Depends(_current_user)):
    return {"user": user}


def _normalize_browser_stock_code(value: str) -> str:
    from ashare.data.stock_service import normalize_stock_code
    code = value.strip().lower() if isinstance(value, str) else value
    if isinstance(code, str) and len(code) == 6 and code.isdigit():
        prefix = "bj" if code[0] in "48" or code.startswith("92") else "sh" if code[0] in "56" else "sz" if code[0] in "0123" else ""
        if prefix:
            code = prefix + code
    return normalize_stock_code(code)


@app.get("/api/v1/watchlists", tags=["watchlists"])
def list_user_watchlists(user: dict = Depends(_current_user)):
    session = SessionLocal()
    try:
        rows = session.execute(text("""
            SELECT w.id, w.name, w.created_at, COUNT(s.stock_code) AS stock_count
            FROM user_watchlists w
            LEFT JOIN user_watchlist_stocks s ON s.watchlist_id=w.id
            WHERE w.user_id=:user_id
            GROUP BY w.id, w.name, w.created_at
            ORDER BY w.created_at DESC, w.id DESC
        """), {"user_id": user["id"]}).mappings().all()
        return {"items": [dict(row) for row in rows]}
    finally:
        session.close()


@app.post("/api/v1/watchlists", tags=["watchlists"])
def create_user_watchlist(payload: WatchlistCreateRequest, user: dict = Depends(_current_user)):
    from sqlalchemy.exc import IntegrityError
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="自选列表名称不能为空")
    session = SessionLocal()
    try:
        result = session.execute(text("""
            INSERT INTO user_watchlists(user_id,name) VALUES (:user_id,:name)
        """), {"user_id": user["id"], "name": name})
        session.commit()
        return {"id": result.lastrowid, "name": name, "stock_count": 0}
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="自选股列表名称已存在") from exc
    finally:
        session.close()


@app.put("/api/v1/watchlists/{watchlist_id}", tags=["watchlists"])
def rename_user_watchlist(watchlist_id: int, payload: WatchlistCreateRequest, user: dict = Depends(_current_user)):
    from sqlalchemy.exc import IntegrityError
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="自选列表名称不能为空")
    session = SessionLocal()
    try:
        lock_clause = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
        owned = session.execute(text("SELECT id FROM user_watchlists WHERE id=:id AND user_id=:user_id" + lock_clause), {"id": watchlist_id, "user_id": user["id"]}).scalar_one_or_none()
        if owned is None:
            raise HTTPException(status_code=404, detail="自选股列表不存在")
        session.execute(text("UPDATE user_watchlists SET name=:name WHERE id=:id AND user_id=:user_id"), {"name": name, "id": watchlist_id, "user_id": user["id"]})
        session.commit()
        return {"id": watchlist_id, "name": name, "status": "renamed"}
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="自选股列表名称已存在") from exc
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@app.delete("/api/v1/watchlists/{watchlist_id}", tags=["watchlists"])
def delete_user_watchlist(watchlist_id: int, user: dict = Depends(_current_user)):
    session = SessionLocal()
    try:
        lock_clause = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
        owned = session.execute(text("SELECT id FROM user_watchlists WHERE id=:id AND user_id=:user_id" + lock_clause), {"id": watchlist_id, "user_id": user["id"]}).scalar_one_or_none()
        if owned is None:
            raise HTTPException(status_code=404, detail="自选股列表不存在")
        session.execute(text("DELETE FROM user_watchlist_stocks WHERE watchlist_id=:id"), {"id": watchlist_id})
        session.execute(text("DELETE FROM user_watchlists WHERE id=:id AND user_id=:user_id"), {"id": watchlist_id, "user_id": user["id"]})
        session.commit()
        return {"id": watchlist_id, "status": "deleted"}
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@app.get("/api/v1/watchlists/{watchlist_id}/stocks", tags=["watchlists"])
def list_user_watchlist_stocks(watchlist_id: int, user: dict = Depends(_current_user)):
    session = SessionLocal()
    try:
        owned = session.execute(text("""
            SELECT id FROM user_watchlists WHERE id=:id AND user_id=:user_id
        """), {"id": watchlist_id, "user_id": user["id"]}).scalar_one_or_none()
        if owned is None:
            raise HTTPException(status_code=404, detail="自选股列表不存在")
        rows = session.execute(text("""
            SELECT s.stock_code AS code, st.name, s.created_at, COALESCE(n.note,'') AS note
            FROM user_watchlist_stocks s
            LEFT JOIN stocks st ON st.code=s.stock_code
            LEFT JOIN user_watchlist_stock_notes n
              ON n.watchlist_id=s.watchlist_id AND n.stock_code=s.stock_code
            WHERE s.watchlist_id=:id ORDER BY s.created_at DESC, s.stock_code
        """), {"id": watchlist_id}).mappings().all()
        return {"items": [dict(row) for row in rows]}
    finally:
        session.close()


@app.get("/api/v1/watchlists/{watchlist_id}/preferences", tags=["watchlists"])
def get_user_watchlist_preferences(watchlist_id: int, user: dict = Depends(_current_user)):
    with SessionLocal() as session:
        owned = session.execute(text(
            "SELECT id FROM user_watchlists WHERE id=:id AND user_id=:user_id"
        ), {"id": watchlist_id, "user_id": user["id"]}).scalar_one_or_none()
        if owned is None:
            raise HTTPException(status_code=404, detail="自选股列表不存在")
        row = session.execute(text("""
            SELECT sort_by,visible_columns_json FROM user_watchlist_preferences
            WHERE watchlist_id=:id
        """), {"id": watchlist_id}).mappings().one_or_none()
    if row is None:
        return {"watchlist_id": watchlist_id, "sort_by": "code-asc",
                "visible_columns": ["name", "added", "note"]}
    try:
        visible = json.loads(row["visible_columns_json"])
    except (TypeError, ValueError):
        raise HTTPException(status_code=409, detail="自选列偏好数据损坏，拒绝应用")
    allowed = {"name", "added", "note"}
    if not isinstance(visible, list) or any(item not in allowed for item in visible) or len(set(visible)) != len(visible):
        raise HTTPException(status_code=409, detail="自选列偏好数据无效，拒绝应用")
    return {"watchlist_id": watchlist_id, "sort_by": row["sort_by"],
            "visible_columns": visible}


@app.put("/api/v1/watchlists/{watchlist_id}/preferences", tags=["watchlists"])
def save_user_watchlist_preferences(watchlist_id: int, payload: WatchlistPreferencesRequest,
                                    user: dict = Depends(_current_user)):
    visible = list(dict.fromkeys(payload.visible_columns))
    if len(visible) != len(payload.visible_columns):
        raise HTTPException(status_code=422, detail="可见列不能重复")
    now = now_shanghai_naive()
    with SessionLocal() as session:
        lock = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
        owned = session.execute(text(
            "SELECT id FROM user_watchlists WHERE id=:id AND user_id=:user_id" + lock
        ), {"id": watchlist_id, "user_id": user["id"]}).scalar_one_or_none()
        if owned is None:
            raise HTTPException(status_code=404, detail="自选股列表不存在")
        exists = session.execute(text(
            "SELECT watchlist_id FROM user_watchlist_preferences WHERE watchlist_id=:id"
        ), {"id": watchlist_id}).scalar_one_or_none()
        values = {"id": watchlist_id, "sort": payload.sort_by,
                  "columns": json.dumps(visible, ensure_ascii=False), "now": now}
        if exists is None:
            session.execute(text("""
                INSERT INTO user_watchlist_preferences
                  (watchlist_id,sort_by,visible_columns_json,updated_at)
                VALUES (:id,:sort,:columns,:now)
            """), values)
        else:
            session.execute(text("""
                UPDATE user_watchlist_preferences
                SET sort_by=:sort,visible_columns_json=:columns,updated_at=:now
                WHERE watchlist_id=:id
            """), values)
        session.commit()
    return {"watchlist_id": watchlist_id, "sort_by": payload.sort_by,
            "visible_columns": visible, "updated_at": now.isoformat()}


@app.put("/api/v1/watchlists/{watchlist_id}/stocks/{code}/note", tags=["watchlists"])
def save_user_watchlist_stock_note(watchlist_id: int, code: str, payload: WatchlistNoteRequest,
                                   user: dict = Depends(_current_user)):
    try:
        normalized = _normalize_browser_stock_code(code)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
    note = payload.note.strip()
    if any(ord(ch) < 32 and ch not in ("\\t", "\\n") for ch in note):
        raise HTTPException(status_code=422, detail="备注不能包含控制字符")
    with SessionLocal() as session:
        lock = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
        owned = session.execute(text(
            "SELECT id FROM user_watchlists WHERE id=:id AND user_id=:user_id" + lock
        ), {"id": watchlist_id, "user_id": user["id"]}).scalar_one_or_none()
        if owned is None:
            raise HTTPException(status_code=404, detail="自选股列表不存在")
        member = session.execute(text("""
            SELECT stock_code FROM user_watchlist_stocks
            WHERE watchlist_id=:id AND stock_code=:code
        """), {"id": watchlist_id, "code": normalized}).scalar_one_or_none()
        if member is None:
            raise HTTPException(status_code=404, detail="股票不在当前自选列表中")
        if not note:
            session.execute(text("""
                DELETE FROM user_watchlist_stock_notes
                WHERE watchlist_id=:id AND stock_code=:code
            """), {"id": watchlist_id, "code": normalized})
            status = "cleared"
        else:
            exists = session.execute(text("""
                SELECT watchlist_id FROM user_watchlist_stock_notes
                WHERE watchlist_id=:id AND stock_code=:code
            """), {"id": watchlist_id, "code": normalized}).scalar_one_or_none()
            values = {"id": watchlist_id, "code": normalized, "note": note,
                      "now": now_shanghai_naive()}
            if exists is None:
                session.execute(text("""
                    INSERT INTO user_watchlist_stock_notes
                      (watchlist_id,stock_code,note,updated_at)
                    VALUES (:id,:code,:note,:now)
                """), values)
            else:
                session.execute(text("""
                    UPDATE user_watchlist_stock_notes SET note=:note,updated_at=:now
                    WHERE watchlist_id=:id AND stock_code=:code
                """), values)
            status = "saved"
        session.commit()
    return {"watchlist_id": watchlist_id, "code": normalized,
            "note": note, "status": status}


@app.post("/api/v1/watchlists/{watchlist_id}/stocks", tags=["watchlists"])
def add_user_watchlist_stock(watchlist_id: int, payload: WatchlistStockRequest, user: dict = Depends(_current_user)):
    from sqlalchemy.exc import IntegrityError
    try:
        code = _normalize_browser_stock_code(payload.code)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
    session = SessionLocal()
    try:
        lock_clause = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
        owned = session.execute(text("SELECT id FROM user_watchlists WHERE id=:id AND user_id=:user_id" + lock_clause), {"id": watchlist_id, "user_id": user["id"]}).scalar_one_or_none()
        if owned is None:
            raise HTTPException(status_code=404, detail="自选股列表不存在")
        exists = session.execute(text("SELECT code FROM stocks WHERE code=:code"), {"code": code}).scalar_one_or_none()
        if exists is None:
            raise HTTPException(status_code=404, detail="股票代码不存在")
        session.execute(text("""
            INSERT INTO user_watchlist_stocks(watchlist_id,stock_code)
            VALUES (:watchlist_id,:code)
        """), {"watchlist_id": watchlist_id, "code": code})
        session.commit()
        return {"watchlist_id": watchlist_id, "code": code, "status": "added"}
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="该股票已在自选列表中") from exc
    finally:
        session.close()


@app.delete("/api/v1/watchlists/{watchlist_id}/stocks/{code}", tags=["watchlists"])
def remove_user_watchlist_stock(watchlist_id: int, code: str, user: dict = Depends(_current_user)):
    try:
        normalized = _normalize_browser_stock_code(code)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
    session = SessionLocal()
    try:
        lock_clause = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
        owned = session.execute(text("SELECT id FROM user_watchlists WHERE id=:id AND user_id=:user_id" + lock_clause), {"id": watchlist_id, "user_id": user["id"]}).scalar_one_or_none()
        if owned is None:
            raise HTTPException(status_code=404, detail="自选股列表不存在")
        result = session.execute(text("""
            DELETE FROM user_watchlist_stocks WHERE watchlist_id=:id AND stock_code=:code
        """), {"id": watchlist_id, "code": normalized})
        session.commit()
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail="自选股项目不存在")
        return {"watchlist_id": watchlist_id, "code": normalized, "status": "removed"}
    finally:
        session.close()

@app.post("/api/v1/watchlists/{watchlist_id}/stocks/batch", tags=["watchlists"])
def update_user_watchlist_stocks_batch(watchlist_id: int, payload: WatchlistBulkStockRequest, user: dict = Depends(_current_user)):
    """Atomically add or remove up to 100 owner-scoped watchlist stocks."""
    normalized_codes = []
    try:
        for raw_code in payload.codes:
            code = _normalize_browser_stock_code(raw_code)
            if code not in normalized_codes:
                normalized_codes.append(code)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
    if not normalized_codes:
        raise HTTPException(status_code=422, detail="至少需要一个有效股票代码")
    session = SessionLocal()
    try:
        lock_clause = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
        owned = session.execute(text("SELECT id FROM user_watchlists WHERE id=:id AND user_id=:user_id" + lock_clause), {"id": watchlist_id, "user_id": user["id"]}).scalar_one_or_none()
        if owned is None:
            raise HTTPException(status_code=404, detail="自选股列表不存在")
        changed, unchanged = [], []
        if payload.operation == "add":
            missing = [code for code in normalized_codes if session.execute(text("SELECT code FROM stocks WHERE code=:code"), {"code": code}).scalar_one_or_none() is None]
            if missing:
                raise HTTPException(status_code=404, detail="股票代码不存在：" + ", ".join(missing))
            for code in normalized_codes:
                exists = session.execute(text("SELECT stock_code FROM user_watchlist_stocks WHERE watchlist_id=:watchlist_id AND stock_code=:code"), {"watchlist_id": watchlist_id, "code": code}).scalar_one_or_none()
                if exists is not None:
                    unchanged.append(code)
                    continue
                session.execute(text("INSERT INTO user_watchlist_stocks(watchlist_id,stock_code) VALUES (:watchlist_id,:code)"), {"watchlist_id": watchlist_id, "code": code})
                changed.append(code)
        else:
            for code in normalized_codes:
                result = session.execute(text("DELETE FROM user_watchlist_stocks WHERE watchlist_id=:watchlist_id AND stock_code=:code"), {"watchlist_id": watchlist_id, "code": code})
                (changed if result.rowcount else unchanged).append(code)
        session.commit()
        return {"watchlist_id": watchlist_id, "operation": payload.operation, "requested": len(normalized_codes), "changed": changed, "unchanged": unchanged, "changed_count": len(changed), "unchanged_count": len(unchanged)}
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@app.post("/api/v1/auth/change-password", tags=["account"])
def change_account_password(
    payload: UserPasswordChangeRequest,
    user: dict = Depends(_current_user),
    stock1_session: str | None = Cookie(default=None),
):
    from ashare.auth.service import change_user_password
    try:
        changed = change_user_password(
            user_id=user["id"],
            current_password=payload.current_password,
            new_password=payload.new_password,
            current_token=stock1_session or "",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not changed:
        raise HTTPException(status_code=401, detail="当前密码不正确")
    return {"status": "password_changed", "other_sessions_revoked": True}


@app.post("/api/v1/admin/users/reset-password", tags=["account"])
def administrator_reset_account_password(
    payload: AdminPasswordResetRequest,
    admin: dict = Depends(_current_user),
):
    if admin.get("role") != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    from ashare.auth.service import admin_reset_user_password
    try:
        target = admin_reset_user_password(
            admin_user_id=admin["id"],
            target_account=payload.target_account,
            temporary_password=payload.temporary_password,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    logger.info(
        "administrator_password_reset",
        extra={"admin_user_id": admin["id"], "target_user_id": target["id"]},
    )
    return {"status": "password_reset", "target": {"id": target["id"], "username": target["username"]},
            "message": "临时密码已设置，请将其通过核验后的私密渠道交给用户，并建议用户登录后立即修改密码。"}


@app.post("/api/v1/auth/request-password-reset", tags=["account"])
def request_account_password_reset(_payload: PasswordResetRequest):
    raise HTTPException(status_code=410, detail="邮件找回已停用，请联系管理员重置密码")


@app.post("/api/v1/auth/reset-password", tags=["account"])
def confirm_account_password_reset(_payload: PasswordResetConfirmRequest):
    raise HTTPException(status_code=410, detail="邮件找回已停用，请联系管理员重置密码")


@app.get("/login", response_class=HTMLResponse, include_in_schema=False)
def login_page():
    return HTMLResponse("""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Stock1 登录</title><style>body{font:16px system-ui;background:#f4f6fa;display:grid;place-items:center;min-height:100vh;margin:0}.panel{background:white;padding:32px;border-radius:14px;width:min(380px,calc(100% - 48px));box-shadow:0 8px 32px #14213d12}input,button{box-sizing:border-box;width:100%;padding:12px;margin:8px 0;border:1px solid #ccd3df;border-radius:8px}button{background:#175cd3;color:white;border:0;font-weight:600;cursor:pointer}.muted{font-size:13px;color:#667085}#message{color:#b42318;min-height:1.4em}</style><main class="panel"><h2>Stock1 账户登录</h2><form id="login"><input name="account" autocomplete="username" placeholder="邮箱或用户名" required><input name="password" type="password" autocomplete="current-password" placeholder="密码" required><button>登录</button></form><p class="muted">还没有账户？<a href="/register">立即注册</a></p><p class="muted"><a href="/forgot-password">忘记密码？</a></p><p id="message"></p></main><script>document.querySelector('#login').addEventListener('submit',async e=>{e.preventDefault();const f=new FormData(e.target);const r=await fetch('/api/v1/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({account:f.get('account'),password:f.get('password')})});const d=await r.json();if(r.ok){location.href='/research'}else{document.querySelector('#message').textContent=d.detail||'登录失败'}})</script></html>""")


@app.get("/forgot-password", response_class=HTMLResponse, include_in_schema=False)
def forgot_password_page():
    return HTMLResponse("""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>管理员重置密码</title><style>body{font:16px system-ui;background:#f4f6fa;display:grid;place-items:center;min-height:100vh;margin:0}.panel{background:white;padding:32px;border-radius:14px;width:min(420px,calc(100% - 48px));box-shadow:0 8px 32px #14213d12}.muted{font-size:14px;color:#667085;line-height:1.6}</style><main class="panel"><h2>找回账户密码</h2><p class="muted">系统不使用邮箱、短信或邮件链接找回密码。请联系系统管理员，由管理员核实身份后重置密码。</p><a href="/login">返回登录</a></main></html>""")


@app.get("/reset-password", response_class=HTMLResponse, include_in_schema=False)
def reset_password_page():
    return HTMLResponse("""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>密码重置已停用</title><style>body{font:16px system-ui;background:#f4f6fa;display:grid;place-items:center;min-height:100vh;margin:0}.panel{background:white;padding:32px;border-radius:14px;width:min(420px,calc(100% - 48px));box-shadow:0 8px 32px #14213d12}.muted{font-size:14px;color:#667085;line-height:1.6}</style><main class="panel"><h2>密码重置链接已停用</h2><p class="muted">本系统不使用邮件重置链接。请联系系统管理员重置账户密码。</p><a href="/login">返回登录</a></main></html>""")


@app.get("/admin/users", response_class=HTMLResponse, include_in_schema=False)
def administrator_users_page(admin: dict = Depends(_current_user)):
    if admin.get("role") != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return HTMLResponse("""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>管理员账户管理</title><style>body{font:16px system-ui;background:#f4f6fa;display:grid;place-items:center;min-height:100vh;margin:0}.panel{background:white;padding:32px;border-radius:14px;width:min(440px,calc(100% - 48px));box-shadow:0 8px 32px #14213d12}input,button{box-sizing:border-box;width:100%;padding:12px;margin:8px 0;border:1px solid #ccd3df;border-radius:8px}button{background:#175cd3;color:white;border:0;font-weight:600;cursor:pointer}.muted{font-size:13px;color:#667085;line-height:1.6}#message{min-height:1.4em;color:#175cd3}</style><main class="panel"><h2>管理员重置用户密码</h2><p class="muted">仅已登录的管理员可以执行。请先核验用户身份，设置临时密码，并通过私密渠道交付。系统不会发送邮件或短信。</p><form id="reset"><label>用户账号（用户名或注册邮箱）</label><input name="target_account" maxlength="254" autocomplete="off" required><label>临时密码（至少 10 位）</label><input name="temporary_password" type="password" minlength="10" maxlength="256" autocomplete="new-password" required><button type="submit">重置密码</button></form><p id="message" role="status"></p><a href="/research">返回研究工作台</a></main><script>document.querySelector('#reset').addEventListener('submit',async e=>{e.preventDefault();const f=new FormData(e.currentTarget);const m=document.querySelector('#message');m.textContent='正在提交…';try{const r=await fetch('/api/v1/admin/users/reset-password',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({target_account:f.get('target_account'),temporary_password:f.get('temporary_password')})});const d=await r.json();m.textContent=r.ok?d.message:(d.detail||'重置失败');if(r.ok)e.currentTarget.reset()}catch(_){m.textContent='请求失败，请稍后重试'}})</script></html>""")





@app.get("/register", response_class=HTMLResponse, include_in_schema=False)
def register_page():
    return HTMLResponse("""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Stock1 注册</title><style>body{font:16px system-ui;background:#f4f6fa;display:grid;place-items:center;min-height:100vh;margin:0}.panel{background:white;padding:32px;border-radius:14px;width:min(380px,calc(100% - 48px));box-shadow:0 8px 32px #14213d12}input,button{box-sizing:border-box;width:100%;padding:12px;margin:8px 0;border:1px solid #ccd3df;border-radius:8px}button{background:#175cd3;color:white;border:0;font-weight:600;cursor:pointer}.muted{font-size:13px;color:#667085}#message{color:#b42318;min-height:1.4em}</style><main class="panel"><h2>创建 Stock1 账户</h2><form id="register"><input name="email" type="email" autocomplete="email" placeholder="邮箱" maxlength="254" required><input name="username" autocomplete="username" placeholder="用户名（1–64 字符）" maxlength="64" required><input name="password" type="password" autocomplete="new-password" placeholder="密码（至少 10 位）" minlength="10" maxlength="256" required><button>注册账户</button></form><p class="muted">已有账户？<a href="/login">返回登录</a></p><p id="message"></p></main><script>document.querySelector('#register').addEventListener('submit',async e=>{e.preventDefault();const f=new FormData(e.target);const r=await fetch('/api/v1/auth/register',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email:f.get('email'),username:f.get('username'),password:f.get('password')})});const d=await r.json();if(r.ok){document.querySelector('#message').textContent='注册成功，请登录';setTimeout(()=>location.href='/login',500)}else{document.querySelector('#message').textContent=d.detail||'注册失败'}})</script></html>""")

@app.get("/research", response_class=HTMLResponse, include_in_schema=False)
def research_dashboard(user: dict = Depends(_current_user)):
    return HTMLResponse("""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Stock1 研究工作台</title><style>body{font:15px system-ui;background:#f4f6fa;color:#172033;margin:0}.top{background:#14233b;color:white;padding:18px 5vw;display:flex;justify-content:space-between;align-items:center}.wrap{max-width:1100px;margin:24px auto;padding:0 16px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:16px}.card{background:white;border:1px solid #e4e8ef;border-radius:12px;padding:18px;margin-bottom:16px}input,select,textarea,button{font:inherit;padding:10px;border:1px solid #cbd3df;border-radius:8px;margin:5px 0}input,select,textarea{width:100%;box-sizing:border-box}button{background:#175cd3;color:white;border:0;cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f8fafc;padding:12px;border-radius:8px;max-height:360px;overflow:auto}.muted{color:#667085;font-size:13px}.result{overflow-x:auto;background:#f8fafc;padding:10px;border-radius:8px;max-height:420px;overflow-y:auto}a{color:#175cd3}</style><header class="top"><strong>Stock1 · A股研究工作台</strong><nav><a style="color:white" href="/paper">模拟交易</a>　<button id="logout">退出登录</button></nav></header><main class="wrap"><p class="muted">技术指标与模型概率为历史数据研究估计，不构成收益保证或投资建议。</p><div class="grid"><section class="card"><h2>个股技术指标</h2><input id="code" placeholder="股票代码，例如 600000"><button id="indicator">分析指标</button><button id="indicatorGuide" type="button">查看指标说明</button><div id="indicatorResult" class="result">输入股票代码后分析 MA、EMA、MACD、KDJ、RSI、BOLL、ATR 等指标</div></section><section class="card"><h2>财务基本面</h2><p class="muted">按公告日期进行时点匹配，展示 ROE、营收/利润增长、毛利率、负债率和现金流等数据。</p><input id="fundamentalCode" placeholder="股票代码，例如 600000"><button id="fundamentals">查询已采集财报</button><pre id="fundamentalResult">可使用免费 Baostock 数据源采集该股票财务指标</pre></section><section class="card"><h2>历史训练模型</h2><label>开始日期</label><input id="start" type="date" value="2020-01-01"><label>结束日期</label><input id="end" type="date"><label>预测周期</label><select id="horizon"><option value="1">1 个交易日</option><option value="3">3 个交易日</option><option value="5" selected>5 个交易日</option><option value="10">10 个交易日</option><option value="20">20 个交易日</option></select><button id="train">训练模型</button><pre id="modelResult">使用历史行情训练上涨概率模型</pre></section></div><section class="card"><h2>自选股票池模型训练与推荐</h2><p class="muted">输入一批 A 股代码（逗号、空格或换行分隔，最多 100 只）。模型使用历史行情与公告日前已公开的免费财务数据训练；训练完成后仅在该股票池内推荐。</p><label>股票代码列表</label><textarea id="poolCodes" rows="4" placeholder="600000, 000001, 300750"></textarea><button id="poolFromWatchlist" type="button">从当前自选列表载入股票</button><div class="grid"><div><label>历史开始日期</label><input id="poolStart" type="date" value="2020-01-01"></div><div><label>历史结束日期</label><input id="poolEnd" type="date"></div><div><label>预测周期</label><select id="poolHorizon"><option value="5" selected>5 个交易日</option><option value="10">10 个交易日</option><option value="20">20 个交易日</option></select></div><div><label>最低上涨概率</label><input id="poolMinProbability" type="number" min="0" max="1" step="0.05" value="0.55"></div></div><button id="poolTrain">训练股票池模型</button><button id="poolRecommend" type="button" disabled>生成股票池推荐</button><div class="grid"><div><label>样本外优化开始日期</label><input id="poolOptimizeStart" type="date" value="2023-01-01"></div><div><label>样本外优化结束日期</label><input id="poolOptimizeEnd" type="date"></div><div><label>优化目标</label><select id="poolObjective"><option value="sharpe_ratio" selected>风险调整后收益（Sharpe）</option><option value="win_rate">模拟交易胜率（至少 30 笔平仓）</option><option value="profit_loss_ratio">盈亏比</option><option value="total_return">总收益率</option></select></div></div><button id="poolOptimize" type="button" disabled>执行 Walk-forward 模拟优化</button><div class="grid"><div><label>候选灰度专用模拟账户</label><select id="poolRolloutAccount"><option value="">加载本人模拟账户…</option></select></div></div><button id="poolBindRollout" type="button" disabled>绑定候选灰度模拟账户</button><button id="poolShadowRecommend" type="button" disabled>查看候选模型推荐</button><label>已有股票池模型 ID（可选）</label><input id="poolLifecyclePoolId" maxlength="16" placeholder="输入本人已有的 16 位股票池模型 ID"><button id="poolLifecycleRefresh" type="button">刷新冠军/候选状态与审计</button><pre id="poolLifecycleResult">训练股票池后可查询当前冠军、候选、灰度状态及最近操作审计。</pre><pre id="poolRolloutResult">完成样本外优化并进入灰度后，可绑定无历史交易的专用模拟账户；候选模型只在模拟账户中运行。</pre><pre id="poolModelResult">等待提交股票池</pre><div id="poolRecommendationResult" class="result">训练完成后可查看池内推荐</div><pre id="poolOptimizationResult">样本外优化结果将在这里显示；通过门槛的候选模型进入模拟灰度，需通过净值验证后才晋级。</pre></section><section class="card"><h2>账户安全</h2><input id="currentPassword" type="password" autocomplete="current-password" placeholder="当前密码"><input id="newPassword" type="password" minlength="10" autocomplete="new-password" placeholder="新密码（至少 10 位）"><button id="changePassword">修改密码</button><pre id="passwordResult">修改密码后其他登录会话将失效</pre></section><section class="card"><h2>我的自选股</h2><input id="watchlistName" placeholder="新自选列表名称"><button id="createWatchlist">创建列表</button><select id="watchlists" aria-label="选择自选列表"></select><input id="watchlistCode" placeholder="股票代码，例如 600000"><button id="addWatchlistStock">加入自选</button><pre id="watchlistResult">尚未加载自选股</pre></section><section class="card"><h2>市场选股筛选器</h2><div class="grid"><select id="screenMarket"><option value="">全部交易所</option><option value="sh">沪市</option><option value="sz">深市</option><option value="bj">北交所</option></select><input id="screenIndustry" placeholder="行业名称"><input id="minPrice" type="number" min="0" step="0.01" placeholder="最低股价"><input id="maxPrice" type="number" min="0" step="0.01" placeholder="最高股价"><input id="minPct" type="number" step="0.01" placeholder="最低涨跌幅 %"><input id="maxPct" type="number" step="0.01" placeholder="最高涨跌幅 %"><input id="minTurn" type="number" min="0" step="0.01" placeholder="最低换手率 %"><input id="maxTurn" type="number" min="0" step="0.01" placeholder="最高换手率 %"><input id="minPe" type="number" min="0" step="0.01" placeholder="最低市盈率"><input id="maxPe" type="number" min="0" step="0.01" placeholder="最高市盈率"><input id="minPb" type="number" min="0" step="0.01" placeholder="最低市净率"><input id="maxPb" type="number" min="0" step="0.01" placeholder="最高市净率"><input id="minRoe" type="number" step="0.01" placeholder="最低 ROE %"><input id="minRevenueGrowth" type="number" step="0.01" placeholder="最低营收同比 %"><input id="minProfitGrowth" type="number" step="0.01" placeholder="最低净利润同比 %"><input id="maxDebtRatio" type="number" min="0" step="0.01" placeholder="最高资产负债率 %"></div><button id="screen">筛选股票</button><div id="screenResult" class="result">根据最新交易日数据筛选股票</div></section><section class="card"><h2>上涨概率选股筛选</h2><label>最低上涨概率（0–1）</label><input id="minProbability" type="number" min="0" max="1" step="0.05" value="0"><label>风险等级</label><select id="riskLevel"><option value="">全部</option><option value="相对较低">相对较低</option><option value="中">中</option><option value="高">高</option></select><label>市场</label><select id="predictionMarket"><option value="">全部</option><option value="sh">沪市</option><option value="sz">深市</option><option value="bj">北交所</option></select><label>行业（可选）</label><input id="predictionIndustry" placeholder="行业名称关键字"><button id="predictions">刷新预测</button><div id="predictionResult" class="result">尚未加载预测结果</div></section></main><script>const $=id=>document.getElementById(id);function renderTable(id,columns,rows){const host=$(id);host.replaceChildren();if(!rows||!rows.length){host.textContent='暂无数据';return}const table=document.createElement('table');table.style.width='100%';table.style.borderCollapse='collapse';const head=document.createElement('tr');columns.forEach(([key,label])=>{const th=document.createElement('th');th.textContent=label;th.style.textAlign='left';th.style.padding='8px';head.append(th)});const thead=document.createElement('thead');thead.append(head);table.append(thead);const body=document.createElement('tbody');rows.forEach(row=>{const tr=document.createElement('tr');columns.forEach(([key])=>{const td=document.createElement('td');td.textContent=Array.isArray(row[key])?row[key].map(x=>typeof x==='object'?((x.feature||'')+'：'+(x.direction||'')+' '+(x.contribution??'')):String(x)).join('；'):String(row[key]??'—');td.style.padding='8px';td.style.borderTop='1px solid #edf0f4';tr.append(td)});body.append(tr)});table.append(body);host.append(table)}function renderText(id,value){$(id).textContent=value}
async function api(path,options={}){const r=await fetch(path,{credentials:'same-origin',...options,headers:{'Content-Type':'application/json',...(options.headers||{})}});const d=await r.json();if(r.status===401){location.href='/login';throw Error('请先登录')}if(!r.ok)throw Error(d.detail||'请求失败');return d} const stockCodeFromUrl=new URLSearchParams(location.search).get('code');if(stockCodeFromUrl){$('code').value=stockCodeFromUrl;$('fundamentalCode').value=stockCodeFromUrl;}$('indicator').onclick=async()=>{try{const d=await api('/api/v1/stocks/'+encodeURIComponent($('code').value.trim())+'/indicators');renderTable('indicatorResult',[['name','指标'],['value','最新值']],Object.entries(d.indicators||{}).map(([name,value])=>({name,value})));}catch(e){renderText('indicatorResult',e.message)}};$('fundamentals').onclick=async()=>{try{const code=$('fundamentalCode').value.trim()||$('code').value.trim();const d=await api('/api/v1/stocks/'+encodeURIComponent(code)+'/fundamentals');if(!d.available){renderText('fundamentalResult','暂无已采集的财报数据。请先按用户指南运行免费 Baostock 财务指标采集命令；也可选用 Tushare 数据源。');return}const labels={roe:'ROE %',debt_to_assets:'资产负债率 %',revenue_growth:'营业收入同比 %',profit_growth:'归母净利润同比 %',gross_margin:'毛利率 %',current_ratio:'流动比率',quick_ratio:'速动比率',operating_cashflow_to_revenue:'经营现金流/营收',eps:'每股收益',bps:'每股净资产',total_revenue:'营业总收入',net_profit_parent:'归母净利润',total_assets:'总资产',total_liabilities:'总负债'};renderText('fundamentalResult','报告期：'+d.items.report_period+'\\n公告日期：'+d.items.ann_date+'\\n数据来源：'+d.source+'\\n'+Object.entries(labels).map(([key,label])=>label+'：'+(d.items[key]??'—')).join('\\n')+'\\n'+d.note)}catch(e){renderText('fundamentalResult',e.message)}};$('indicatorGuide').onclick=async()=>{try{const d=await api('/api/v1/indicators');renderTable('indicatorResult',[['label','指标'],['name','代码'],['default_periods','常用周期'],['meaning','说明']],d.guide||[])}catch(e){renderText('indicatorResult',e.message)}};$('train').onclick=async()=>{const button=$('train');button.disabled=true;button.textContent='训练中…';try{const d=await api('/api/v1/models/train',{method:'POST',body:JSON.stringify({start_date:$('start').value,end_date:$('end').value,horizon:Number($('horizon').value),source:'baostock',adjust_type:'qfq'})});renderText('modelResult','模型：'+d.model_version+'\\n预测目标：'+d.target+'\\n训练区间：'+d.train_period.join(' 至 ')+'\\n校准区间：'+(d.calibration_period||['未启用','未启用']).join(' 至 ')+'\\n验证样本：'+d.validation_metrics.samples+'\\n验证 AUC：'+d.validation_metrics.roc_auc+'\\n测试样本：'+d.test_metrics.samples+'\\n测试 AUC：'+d.test_metrics.roc_auc+'\\n说明：'+d.probability_note)}catch(e){renderText('modelResult',e.message)}finally{button.disabled=false;button.textContent='训练模型'}};$('screen').onclick=async()=>{try{const q=new URLSearchParams({limit:'100'});[['market','screenMarket'],['industry','screenIndustry'],['min_price','minPrice'],['max_price','maxPrice'],['min_pct_chg','minPct'],['max_pct_chg','maxPct'],['min_turnover','minTurn'],['max_turnover','maxTurn'],['min_pe','minPe'],['max_pe','maxPe'],['min_pb','minPb'],['max_pb','maxPb'],['min_roe','minRoe'],['min_revenue_growth','minRevenueGrowth'],['min_profit_growth','minProfitGrowth'],['max_debt_ratio','maxDebtRatio']].forEach(([key,id])=>{if($(id).value!=='')q.set(key,$(id).value)});const d=await api('/api/v1/screener?'+q.toString());renderTable('screenResult',[['code','代码'],['name','名称'],['close','收盘价'],['pct_chg','涨跌幅%'],['turnover','换手率%'],['pe_ttm','市盈率'],['pb_mrq','市净率'],['fundamental_report_period','财报期'],['fundamental_ann_date','公告日'],['roe','ROE%'],['revenue_growth','营收同比%'],['profit_growth','净利润同比%'],['debt_to_assets','负债率%']],d.items||[]);}catch(e){$('screenResult').textContent=e.message}};$('predictions').onclick=async()=>{try{const params=new URLSearchParams({limit:'50',horizon:$('horizon').value,min_probability:$('minProbability').value||'0'});if($('riskLevel').value)params.set('risk_level',$('riskLevel').value);if($('predictionMarket').value)params.set('market',$('predictionMarket').value);if($('predictionIndustry').value.trim())params.set('industry',$('predictionIndustry').value.trim());const d=await api('/api/v1/predictions?'+params.toString());renderTable('predictionResult',[['code','代码'],['name','名称'],['market','市场'],['industry','行业'],['trade_date','数据日期'],['horizon','预测周期'],['up_probability','上涨概率'],['risk_level','风险'],['drivers','主要影响因素']],d.items||[]);}catch(e){$('predictionResult').textContent=e.message}};let selectedPoolWatchlistId=null;$('poolCodes').oninput=()=>{selectedPoolWatchlistId=null};$('poolFromWatchlist').onclick=async()=>{try{const id=$('watchlists').value;if(!id)throw Error('请先创建或选择自选列表');const d=await api('/api/v1/watchlists/'+id+'/stocks');$('poolCodes').value=(d.items||[]).map(item=>item.code).join(String.fromCharCode(10));selectedPoolWatchlistId=Number(id);if(!d.items||!d.items.length)throw Error('当前自选列表暂无股票')}catch(e){renderText('poolModelResult',e.message)}};let trainedPoolId=null;$('poolEnd').value=new Date().toISOString().slice(0,10);$('poolOptimizeEnd').value=new Date().toISOString().slice(0,10);$('poolTrain').onclick=async()=>{const button=$('poolTrain');button.disabled=true;button.textContent='训练中…';trainedPoolId=null;$('poolRecommend').disabled=true;$('poolOptimize').disabled=true;$('poolBindRollout').disabled=true;$('poolShadowRecommend').disabled=true;try{const codes=$('poolCodes').value.split(/[\s,，;；]+/).map(x=>x.trim()).filter(Boolean);if(!codes.length)throw Error('请先输入股票代码');const d=await api('/api/v1/models/stock-pool/train',{method:'POST',body:JSON.stringify({codes,watchlist_id:selectedPoolWatchlistId,start_date:$('poolStart').value,end_date:$('poolEnd').value,horizon:Number($('poolHorizon').value),source:'baostock',adjust_type:'qfq'})});trainedPoolId=d.stock_pool_id;$('poolLifecyclePoolId').value=trainedPoolId;$('poolRecommend').disabled=false;$('poolOptimize').disabled=false;refreshPoolLifecycle();renderText('poolModelResult','股票池模型训练完成\\n模型标识：'+trainedPoolId+'\\n股票数量：'+d.stock_pool.length+'\\n训练样本：'+d.sample_counts.train+'\\n验证样本：'+d.sample_counts.validation_evaluation+'\\n测试样本：'+d.sample_counts.test+'\\n测试分类准确率（非交易胜率）：'+d.test_metrics.accuracy+'\\n测试 AUC：'+d.test_metrics.roc_auc+'\\n测试 Brier：'+d.test_metrics.brier_score+'\\n说明：'+d.probability_note);$('poolRecommend').click()}catch(e){renderText('poolModelResult',e.message)}finally{button.disabled=false;button.textContent='训练股票池模型'}};$('poolRecommend').onclick=async()=>{if(!trainedPoolId)return;try{const q=new URLSearchParams({pool_id:trainedPoolId,horizon:$('poolHorizon').value,limit:'20',min_probability:$('poolMinProbability').value||'0'});const d=await api('/api/v1/predictions/stock-pool?'+q.toString());renderTable('poolRecommendationResult',[['code','代码'],['name','名称'],['industry','行业'],['trade_date','数据日期'],['up_probability','上涨概率估计'],['risk_level','风险等级'],['drivers','主要影响因素']],d.items||[])}catch(e){renderText('poolRecommendationResult',e.message)}};$('poolOptimize').onclick=async()=>{if(!trainedPoolId)return;const button=$('poolOptimize');button.disabled=true;button.textContent='正在进行样本外模拟优化…';try{const d=await api('/api/v1/models/stock-pool/optimize',{method:'POST',body:JSON.stringify({pool_id:trainedPoolId,horizon:Number($('poolHorizon').value),start_date:$('poolOptimizeStart').value,end_date:$('poolOptimizeEnd').value,objective:$('poolObjective').value,parameter_space:{min_probability:[0.55,0.6],top_n:[5,10]},max_combinations:4,min_closed_trades:30,train_window_days:504,test_window_days:180,step_days:180})});$('poolBindRollout').disabled=d.promotion_status!=='shadow';$('poolShadowRecommend').disabled=d.promotion_status!=='shadow';renderText('poolOptimizationResult',['优化批次：'+d.batch.batch_id,'目标：'+d.objective,'候选状态：'+(d.promotion_status||'not_eligible'),d.candidate_version_id?'候选版本：'+d.candidate_version_id:'',d.promotion_block_reason?'未进入灰度原因：'+d.promotion_block_reason:'',d.evaluation?'样本外证据：'+JSON.stringify(d.evaluation):'',JSON.stringify(d.result,null,2)].join(String.fromCharCode(10)));refreshPoolLifecycle()}catch(e){renderText('poolOptimizationResult',e.message)}finally{button.disabled=false;button.textContent='执行 Walk-forward 模拟优化'}};async function refreshRolloutAccounts(){try{const d=await api('/api/v1/paper/accounts?limit=100');const select=$('poolRolloutAccount');select.replaceChildren();(d.items||[]).forEach(account=>{const option=document.createElement('option');option.value=account.account_id;option.textContent=account.name+' · '+account.status+' · '+account.account_id;select.append(option)});if(!select.options.length){const option=document.createElement('option');option.value='';option.textContent='暂无本人模拟账户，请先创建模拟账户';select.append(option)}}catch(e){$('poolRolloutResult').textContent='无法加载模拟账户：'+e.message}}
async function refreshPoolLifecycle(){const poolId=$('poolLifecyclePoolId').value.trim()||trainedPoolId;if(!poolId){$('poolLifecycleResult').textContent='请输入本人已有的股票池模型 ID，或先训练股票池模型';return}try{const q=new URLSearchParams({pool_id:poolId,horizon:$('poolHorizon').value,limit:'20'});const d=await api('/api/v1/models/stock-pool/lifecycle?'+q.toString());const state=d.lifecycle||{};const audit=(d.audit||[]).map(item=>[item.created_at,item.action,'from='+item.from_version_id,'to='+item.to_version_id,item.reason].filter(Boolean).join(' · '));renderText('poolLifecycleResult',['生命周期状态：'+(state.rollout_state||'inactive'),'当前冠军版本：'+(state.champion_version_id??'无'),'前一冠军版本：'+(state.previous_version_id??'无'),'灰度候选版本：'+(state.candidate_version_id??'无'),'灰度开始时间：'+(state.rollout_started_at||'—'),'生命周期版本号：'+(state.version??0),'灰度专用账户：',...((d.rollout_accounts||[]).map(item=>item.candidate_version_id+' · '+item.account_id+' · '+item.market_source+'/'+item.adjust_type).length?(d.rollout_accounts||[]).map(item=>item.candidate_version_id+' · '+item.account_id+' · '+item.market_source+'/'+item.adjust_type):['暂无绑定账户']),'模型版本记录：',...(d.versions||[]).map(item=>item.id+' · '+item.model_version+' · '+item.state+' · 已平仓 '+item.closed_trades+' 笔'),'最近操作审计：',...(audit.length?audit:['暂无审计记录'])].join(String.fromCharCode(10)))}catch(e){$('poolLifecycleResult').textContent=e.message}}
$('poolLifecycleRefresh').onclick=refreshPoolLifecycle;
$('poolBindRollout').onclick=async()=>{try{if(!trainedPoolId)throw Error('请先训练并完成股票池候选优化');const accountId=$('poolRolloutAccount').value;if(!accountId)throw Error('请选择专用模拟账户');const d=await api('/api/v1/models/stock-pool/rollout-account',{method:'POST',body:JSON.stringify({pool_id:trainedPoolId,horizon:Number($('poolHorizon').value),account_id:accountId})});$('poolRolloutResult').textContent='候选灰度账户绑定成功：'+d.account_id+'\\n请确认 scheduler 已启用 STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED，并具备完整涨跌停数据。';refreshPoolLifecycle()}catch(e){$('poolRolloutResult').textContent=e.message}};
$('poolShadowRecommend').onclick=async()=>{try{if(!trainedPoolId)throw Error('请先训练股票池模型');const q=new URLSearchParams({pool_id:trainedPoolId,horizon:$('poolHorizon').value,limit:'20'});const d=await api('/api/v1/models/stock-pool/shadow-predictions?'+q.toString());renderTable('poolRecommendationResult',[['code','代码'],['name','名称'],['trade_date','数据日期'],['up_probability','上涨概率'],['risk_level','风险等级']],d.items||[]);$('poolRolloutResult').textContent='当前候选版本：'+d.candidate_version_id+'；候选推荐仅用于灰度验证，尚未成为冠军模型。';refreshPoolLifecycle()}catch(e){$('poolRolloutResult').textContent=e.message}};
refreshRolloutAccounts();
$('changePassword').onclick=async()=>{try{const d=await api('/api/v1/auth/change-password',{method:'POST',body:JSON.stringify({current_password:$('currentPassword').value,new_password:$('newPassword').value})});$('passwordResult').textContent=JSON.stringify(d);$('currentPassword').value='';$('newPassword').value=''}catch(e){$('passwordResult').textContent=e.message}};$('createWatchlist').onclick=async()=>{try{await api('/api/v1/watchlists',{method:'POST',body:JSON.stringify({name:$('watchlistName').value.trim()})});await refreshWatchlists()}catch(e){$('watchlistResult').textContent=e.message}};$('addWatchlistStock').onclick=async()=>{try{const id=$('watchlists').value;if(!id)throw Error('请先创建自选列表');await api('/api/v1/watchlists/'+id+'/stocks',{method:'POST',body:JSON.stringify({code:$('watchlistCode').value.trim()})});await refreshWatchlists();$('watchlistResult').textContent='已加入自选'}catch(e){$('watchlistResult').textContent=e.message}};async function refreshWatchlists(){const d=await api('/api/v1/watchlists');const select=$('watchlists'),previous=select.value;select.replaceChildren();d.items.forEach(item=>{const option=document.createElement('option');option.value=item.id;option.textContent=item.name+' · '+item.stock_count+' 只';select.append(option)});if(d.items.some(item=>String(item.id)===previous))select.value=previous;if(select.value){const items=await api('/api/v1/watchlists/'+select.value+'/stocks');const host=$('watchlistResult');host.replaceChildren();if(!items.items.length){host.textContent='该列表暂无股票';return}items.items.forEach(stock=>{const row=document.createElement('div');row.style.display='flex';row.style.justifyContent='space-between';row.style.padding='7px 0';const label=document.createElement('span');label.textContent=stock.code+' '+(stock.name||'');const button=document.createElement('button');button.textContent='移除';button.addEventListener('click',async()=>{try{await api('/api/v1/watchlists/'+select.value+'/stocks/'+encodeURIComponent(stock.code),{method:'DELETE'});await refreshWatchlists()}catch(error){host.textContent=error.message}});row.append(label,button);host.append(row)})}else{$('watchlistResult').textContent='暂无自选列表'}};$('watchlists').onchange=()=>refreshWatchlists();refreshWatchlists().catch(e=>$('watchlistResult').textContent=e.message);$('logout').onclick=async()=>{try{await api('/api/v1/auth/logout',{method:'POST',body:'{}'})}finally{location.href='/login'}};$('end').value=new Date().toISOString().slice(0,10);api('/api/v1/auth/me').catch(()=>{});</script></html>""")




def require_user_or_api_key(
    stock1_session: str | None = Cookie(default=None),
    supplied_key: str | None = Security(api_key_header),
):
    if stock1_session:
        from ashare.auth.service import get_session_user
        user = get_session_user(stock1_session)
        if user is not None:
            return user
        raise HTTPException(status_code=401, detail="登录会话已失效，请重新登录")
    if supplied_key:
        require_api_key(supplied_key)
        return None
    if not os.getenv("STOCK1_API_KEY", "").strip():
        raise HTTPException(status_code=401, detail="请先登录")
    require_api_key(None)
    return None



def _ensure_paper_account_access(account_id: str, user: dict | None) -> None:
    if user is None:
        return
    from ashare.auth.service import assert_paper_account_access
    if not assert_paper_account_access(account_id=account_id, user_id=user["id"]):
        raise HTTPException(status_code=404, detail="Paper account not found.")


def _ensure_paper_order_access(order_id: str, user: dict | None) -> None:
    if user is None:
        return
    session = SessionLocal()
    try:
        account_id = session.execute(
            text("SELECT account_id FROM paper_orders WHERE id=:order_id"),
            {"order_id": order_id},
        ).scalar_one_or_none()
    finally:
        session.close()
    if account_id is None:
        raise HTTPException(status_code=404, detail="Paper order not found.")
    _ensure_paper_account_access(account_id, user)


from ashare.paper_trading.web_ui import build_router as build_paper_dashboard_router

app.include_router(build_paper_dashboard_router())

from ashare.ml.api import build_router as build_stock_analysis_router

app.include_router(build_stock_analysis_router(require_api_key, require_user_or_api_key, _current_user))

from ashare.data.stock_universe_api import build_router as build_stock_universe_router

app.include_router(build_stock_universe_router(require_user_or_api_key))

from ashare.v130_terminal import build_router as build_v130_terminal_router

app.include_router(build_v130_terminal_router(_current_user))

from ashare.data.industry_heat_api import build_router as build_industry_heat_router
app.include_router(build_industry_heat_router(_current_user))

from ashare.data.stock_risk_information_api import build_router as build_stock_risk_information_router

app.include_router(build_stock_risk_information_router(_current_user))

from ashare.data.market_indices_api import build_router as build_market_indices_router

app.include_router(build_market_indices_router(_current_user))

from ashare.data.market_breadth_api import build_router as build_market_breadth_router
app.include_router(build_market_breadth_router(_current_user))

from ashare.data.watchlist_summary_api import build_router as build_watchlist_summary_router
app.include_router(build_watchlist_summary_router(_current_user))

from ashare.data.workspace_task_alert_summary_api import build_router as build_workspace_task_alert_summary_router
app.include_router(build_workspace_task_alert_summary_router(_current_user))

from ashare.data.stock_money_flow_api import build_router as build_stock_money_flow_router

app.include_router(build_stock_money_flow_router(require_user_or_api_key))

from ashare.data.stock_screener_api import build_router as build_stock_screener_router

app.include_router(build_stock_screener_router(require_user_or_api_key))

from ashare.data.data_center_api import build_router as build_data_center_router

app.include_router(build_data_center_router(require_user_or_api_key))

from ashare.data.price_alert_rules_api import build_router as build_price_alert_rules_router

app.include_router(build_price_alert_rules_router(require_user_or_api_key))

from ashare.data.alert_rules_v2_api import build_router as build_smart_alerts_router
app.include_router(build_smart_alerts_router(require_user_or_api_key))

from ashare.data.stock_research_notes_api import build_router as build_stock_research_notes_router

app.include_router(build_stock_research_notes_router(require_user_or_api_key))

from ashare.data.ai_research_api import build_router as build_ai_research_router

app.include_router(build_ai_research_router(require_user_or_api_key))

from ashare.strategies.strategy_version_api import build_router as build_strategy_version_router

app.include_router(build_strategy_version_router(require_user_or_api_key))

from ashare.strategies.strategy_rule_builder_ui import build_router as build_strategy_rule_builder_ui_router

app.include_router(build_strategy_rule_builder_ui_router(_current_user))


def _assert_stock_pool_model_access(pool_id: str, horizon: int, user: dict | None) -> None:
    """Require an authenticated owner before a backtest can load a private pool model."""
    if user is None:
        raise HTTPException(status_code=401, detail="股票池模型回测必须使用模型所属账户登录")
    if not isinstance(pool_id, str) or not re.fullmatch(r"[a-f0-9]{16}", pool_id):
        raise HTTPException(status_code=422, detail="股票池模型标识无效")
    if isinstance(horizon, bool) or not isinstance(horizon, int) or not 1 <= horizon <= 60:
        raise HTTPException(status_code=422, detail="股票池模型预测周期无效")
    from ashare.ml.api import _stock_pool_model_path
    path = _stock_pool_model_path(pool_id, horizon)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="股票池模型不存在")
    try:
        model = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=500, detail="股票池模型文件无法读取") from exc
    if not isinstance(model, dict):
        raise HTTPException(status_code=404, detail="股票池模型不存在")
    if (
        model.get("stock_pool_id") != pool_id
        or str(model.get("owner_id")) != str(user["id"])
        or model.get("universe_scope") != "user_selected_stock_pool"
    ):
        raise HTTPException(status_code=404, detail="股票池模型不存在")


def _assert_backtest_run_owner(record: dict, user: dict | None) -> None:
    """Expose run records and artifacts only to the account that created them."""
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=404, detail="Backtest run not found.")
    metadata = record.get("metadata") if isinstance(record, dict) else None
    if not isinstance(metadata, dict) or metadata.get("owner_id") != str(user["id"]):
        raise HTTPException(status_code=404, detail="Backtest run not found.")


def _assert_stock_pool_models_in_run_record(record: dict, user: dict | None) -> None:
    """Enforce model ownership and reject incomplete persisted run identities."""
    if not isinstance(record, dict):
        raise HTTPException(status_code=404, detail="Backtest run not found.")
    config = record.get("config")
    if not isinstance(config, dict):
        # A missing/corrupt config cannot prove that a shared run is not tied to
        # another account's private stock-pool model.
        raise HTTPException(status_code=404, detail="Backtest run not found.")
    nested = config.get("backtest")
    if "backtest" in config and not isinstance(nested, dict):
        raise HTTPException(status_code=404, detail="Backtest run not found.")
    backtest_config = nested if isinstance(nested, dict) else config
    strategy_name = backtest_config.get("strategy_name")
    if not isinstance(strategy_name, str) or not strategy_name.strip():
        raise HTTPException(status_code=404, detail="Backtest run not found.")
    if strategy_name.strip() == "ml_stock_pool":
        params = backtest_config.get("strategy_params")
        params = params if isinstance(params, dict) else {}
        _assert_stock_pool_model_access(params.get("pool_id"), params.get("horizon", 5), user)
    if "multi_strategy" in config:
        multi = config.get("multi_strategy")
        if not isinstance(multi, dict) or not isinstance(multi.get("strategies"), list) or not multi["strategies"]:
            raise HTTPException(status_code=404, detail="Backtest run not found.")
        for spec in multi["strategies"]:
            if not isinstance(spec, dict) or not isinstance(spec.get("name"), str) or not spec["name"].strip():
                raise HTTPException(status_code=404, detail="Backtest run not found.")
            if spec["name"].strip() == "ml_stock_pool":
                params = spec.get("params")
                params = params if isinstance(params, dict) else {}
                _assert_stock_pool_model_access(params.get("pool_id"), params.get("horizon", 5), user)


def _assert_stock_pool_optimization_batch_access(payload: dict, registry, user: dict | None) -> None:
    """Authorize an optimization batch by its immutable strategy identity or trial records."""
    batch = payload.get("batch") if isinstance(payload, dict) else None
    if not isinstance(batch, dict):
        raise HTTPException(status_code=404, detail="Optimization batch not found.")
    identity = batch.get("strategy_identity")
    strategy_name = identity.get("strategy_name") if isinstance(identity, dict) else None
    valid_identity = isinstance(strategy_name, str) and bool(strategy_name.strip())
    if valid_identity and strategy_name.strip() == "ml_stock_pool":
        _assert_stock_pool_model_access(identity.get("pool_id"), identity.get("horizon", 5), user)
    trial_records = batch.get("trial_records")
    if not isinstance(trial_records, list):
        if valid_identity:
            return
        raise HTTPException(status_code=404, detail="Optimization batch not found.")
    if not trial_records:
        if valid_identity:
            return
        raise HTTPException(status_code=404, detail="Optimization batch not found.")
    for trial in trial_records:
        if not isinstance(trial, dict) or not isinstance(trial.get("run_id"), str):
            raise HTTPException(status_code=404, detail="Optimization batch not found.")
        try:
            run = registry.get_run(trial["run_id"])
        except (FileNotFoundError, ValueError):
            raise HTTPException(status_code=404, detail="Optimization batch not found.")
        _assert_stock_pool_models_in_run_record(run, user)


def _json_safe(value):
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, (date,)):
        return value.isoformat()
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if hasattr(value, "item"):
        try:
            return _json_safe(value.item())
        except (TypeError, ValueError):
            pass
    return str(value)


def _load_market_frame(codes, signal_date, lookback_days, source, adjust_type):
    from ashare.data.stock_service import normalize_stock_code

    try:
        normalized = list(dict.fromkeys(normalize_stock_code(code) for code in codes))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    from ashare.database import now_shanghai_naive
    if signal_date > now_shanghai_naive().date():
        raise HTTPException(status_code=422, detail="signal_date cannot be in the future.")
    start_date = signal_date - timedelta(days=lookback_days)
    try:
        market_data = get_daily_bars(
            normalized,
            start_date=start_date,
            end_date=signal_date,
            source=source,
            adjust_type=adjust_type,
            as_dataframe=True,
            exclude_failed_quality=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if market_data.empty:
        raise HTTPException(status_code=404, detail="No market data found for the requested codes/date range.")

    session = SessionLocal()
    try:
        rows = session.query(
            Stock.code,
            Stock.name,
            Stock.industry,
            Stock.board,
            Stock.listing_date,
            Stock.listing_status,
        ).filter(Stock.code.in_(normalized)).all()
    finally:
        session.close()

    master = pd.DataFrame([
        {
            "code": row.code,
            "name": row.name,
            "industry": row.industry,
            "board": row.board,
            "listing_date": row.listing_date,
            "listing_status": row.listing_status,
        }
        for row in rows
    ])
    if not master.empty:
        market_data = market_data.merge(master, on="code", how="left")
    else:
        market_data["name"] = None
        market_data["industry"] = None
        market_data["board"] = None
        market_data["listing_date"] = None
        market_data["listing_status"] = None

    return normalized, market_data


def _calculate_factor_frame(market_data, factors):
    from ashare.analysis.factor_registry import factor_registry
    from ashare.analysis.factor_service import calculate_factors
    import ashare.analysis.fundamental_factors  # noqa: F401
    import ashare.analysis.technical_factors  # noqa: F401
    import ashare.analysis.valuation_factors  # noqa: F401

    if not factors:
        return None
    if len(set(factors)) != len(factors):
        raise HTTPException(status_code=422, detail="Duplicate factor names are not allowed.")

    factor_input = market_data.drop(
        columns=["name", "industry", "board", "listing_date", "listing_status"],
        errors="ignore",
    )
    missing = {}
    for name in factors:
        try:
            definition = factor_registry.get(name).definition
        except KeyError as exc:
            raise HTTPException(status_code=422, detail=f"Unknown factor: {name}") from exc
        absent = sorted(set(definition.requires) - set(factor_input.columns))
        if absent:
            missing[name] = absent
    if missing:
        raise HTTPException(
            status_code=422,
            detail={"message": "Required factor input fields are unavailable.", "missing_fields": missing},
        )
    try:
        return calculate_factors(factor_input, factors, normalize=False)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _market_coverage(market_data, codes):
    latest = (
        market_data.groupby("code")["trade_date"].max().to_dict()
        if not market_data.empty else {}
    )
    return {
        code: latest[code].isoformat() if code in latest and hasattr(latest[code], "isoformat") else (
            str(latest[code]) if code in latest else None
        )
        for code in codes
    }


@app.get("/health/live", tags=["health"])
def liveness():
    return {"status": "ok"}


@app.get("/health/ready", tags=["health"])
def readiness():
    try:
        migration_state = assert_schema_migrated(engine)
        dialect = engine.dialect.name
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            if dialect == "sqlite":
                foreign_keys = connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one()
                busy_timeout = connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
                if foreign_keys != 1 or busy_timeout < 1000:
                    raise RuntimeError("sqlite_connection_pragmas_invalid")
                database_details = {
                    "sqlite_foreign_keys": True,
                    "busy_timeout_ms": int(busy_timeout),
                }
            elif dialect in {"mysql", "mariadb"}:
                foreign_key_checks = connection.exec_driver_sql(
                    "SELECT @@foreign_key_checks"
                ).scalar_one()
                if int(foreign_key_checks) != 1:
                    raise RuntimeError("mysql_foreign_key_checks_disabled")
                database_details = {"mysql_foreign_key_checks": True}
            else:
                raise RuntimeError("unsupported_database_dialect")
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"database_unavailable: {type(exc).__name__}",
        ) from exc
    return {
        "status": "ready",
        "database": "ok",
        "database_dialect": dialect,
        **database_details,
        "migration_count": migration_state["migration_count"],
    }


@app.get("/api/v1/system/status", dependencies=[Depends(require_api_key)])
def system_status():
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    from ashare.data.operations_status_service import summarize_refresh_operations
    session = SessionLocal()
    try:
        refresh_operations = summarize_refresh_operations(session, recent_limit=10)
    finally:
        session.close()

    def _schedule_value(name, default, minimum, maximum):
        raw = os.getenv(name, str(default)).strip()
        try:
            parsed = int(raw)
        except ValueError:
            return {"value": None, "valid": False}
        return {"value": parsed, "valid": minimum <= parsed <= maximum}

    return {
        "service": {"name": "stock1", "version": app.version},
        "runtime": {
            "python_version": ".".join(str(part) for part in sys.version_info[:3]),
            "database_auto_init": os.getenv(
                "STOCK1_DATABASE_AUTO_INIT", "true"
            ).strip().lower() not in {"0", "false", "no", "off"},
        },
        "database": {
            "available": True,
            "dialect": engine.dialect.name,
        },
        "scheduler": {
            "configured": os.getenv(
                "STOCK1_SCHEDULER_ENABLED", "false"
            ).strip().lower() in {"1", "true", "yes", "on"},
            "schedule": {
                "timezone": "Asia/Shanghai",
                "market_refresh": {
                    "hour": _schedule_value("STOCK1_SCHEDULER_HOUR", 16, 0, 23),
                    "minute": _schedule_value("STOCK1_SCHEDULER_MINUTE", 30, 0, 59),
                    "days": "mon-fri",
                },
                "recovery_interval_seconds": _schedule_value(
                    "STOCK1_RECOVERY_INTERVAL_SECONDS", 60, 15, 3600
                ),
            },
            "refresh_operations": refresh_operations,
        },
    }


@app.get("/metrics", dependencies=[Depends(require_api_key)], include_in_schema=False)
def metrics():
    return Response(generate_latest(_METRICS_REGISTRY), media_type=CONTENT_TYPE_LATEST)


@app.get("/", include_in_schema=False)
def dashboard(stock1_session: str | None = Cookie(default=None)):
    from ashare.auth.service import get_session_user
    if get_session_user(stock1_session or "") is not None:
        return RedirectResponse("/research", status_code=303)
    return RedirectResponse("/login", status_code=303)


@app.get("/api/v1/stocks", dependencies=[Depends(require_user_or_api_key)])
def list_stocks(
    q: str | None = Query(default=None, max_length=80),
    market: str | None = Query(default=None, pattern="^(sh|sz|bj)$"),
    listing_status: str | None = Query(default=None, pattern="^(listed|delisted|unknown)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
):
    session = SessionLocal()
    try:
        query = session.query(Stock)
        if q:
            pattern = f"%{q.strip()}%"
            query = query.filter((Stock.code.like(pattern)) | (Stock.name.like(pattern)))
        if market:
            query = query.filter(Stock.market == market)
        if listing_status:
            query = query.filter(Stock.listing_status == listing_status)
        total = query.count()
        rows = (
            query.order_by(Stock.code.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return {
            "items": [
                {
                    "code": row.code,
                    "name": row.name,
                    "market": row.market,
                    "industry": row.industry,
                    "board": row.board,
                    "listing_date": row.listing_date,
                    "delisting_date": row.delisting_date,
                    "listing_status": row.listing_status,
                    "source": row.source,
                }
                for row in rows
            ],
            "page": page,
            "page_size": page_size,
            "total": total,
        }
    finally:
        session.close()


@app.get("/api/v1/market/valuation-coverage", dependencies=[Depends(require_user_or_api_key)])
def valuation_snapshot_coverage(
    start_date: date | None = None,
    end_date: date | None = None,
    limit: int = Query(default=120, ge=1, le=1000),
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=422,
            detail="start_date must not be later than end_date.",
        )
    session = SessionLocal()
    try:
        query = session.query(
            DailyBar.trade_date.label("trade_date"),
            func.count(DailyBar.id).label("row_count"),
        ).filter(
            DailyBar.source == "baostock",
            DailyBar.adjust_type == "none",
            or_(
                DailyBar.pe_ttm.is_not(None),
                DailyBar.pb_mrq.is_not(None),
                DailyBar.ps_ttm.is_not(None),
                DailyBar.pcf_ncf_ttm.is_not(None),
            ),
        )
        if start_date:
            query = query.filter(DailyBar.trade_date >= start_date)
        if end_date:
            query = query.filter(DailyBar.trade_date <= end_date)
        total_days = query.with_entities(
            func.count(func.distinct(DailyBar.trade_date))
        ).scalar() or 0
        rows = query.group_by(DailyBar.trade_date).order_by(
            DailyBar.trade_date.desc()
        ).limit(limit).all()
        items = [
            {
                "trade_date": row.trade_date.isoformat(),
                "row_count": int(row.row_count),
            }
            for row in reversed(rows)
        ]
        return {
            "days_returned": len(items),
            "days_available": int(total_days),
            "truncated": total_days > limit,
            "earliest_returned_date": items[0]["trade_date"] if items else None,
            "latest_returned_date": items[-1]["trade_date"] if items else None,
            "items": items,
        }
    finally:
        session.close()


@app.get("/api/v1/market/latest-date", dependencies=[Depends(require_user_or_api_key)])
def latest_market_date(
    source: str = Query(default="baostock", min_length=1, max_length=30),
    adjust_type: str = Query(default="qfq", pattern="^(qfq|hfq|none)$"),
):
    session = SessionLocal()
    try:
        latest_date, row_count = session.query(
            func.max(DailyBar.trade_date),
            func.count(DailyBar.id),
        ).filter(
            DailyBar.source == source,
            DailyBar.adjust_type == adjust_type,
        ).one()
        return {
            "latest_trade_date": latest_date,
            "row_count": int(row_count or 0),
            "source": source,
            "adjust_type": adjust_type,
        }
    finally:
        session.close()


@app.get("/api/v1/market/daily-bars", dependencies=[Depends(require_user_or_api_key)])
def daily_bars(
    code: str = Query(min_length=8, max_length=9),
    start_date: date = Query(),
    end_date: date = Query(),
    source: str = Query(default="baostock", min_length=1, max_length=30),
    adjust_type: str = Query(default="qfq", pattern="^(qfq|hfq|none)$"),
):
    if start_date > end_date:
        raise HTTPException(status_code=422, detail="start_date must not exceed end_date")
    if (end_date - start_date).days > 370:
        raise HTTPException(status_code=422, detail="Date range is limited to 370 days per request.")
    try:
        rows = get_daily_bars(
            code,
            start_date=start_date,
            end_date=end_date,
            source=source,
            adjust_type=adjust_type,
            as_dataframe=False,
            exclude_failed_quality=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "code": code, "count": len(rows), "items": rows,
        "quality_policy": "explicit_passed_only",
        "source": source, "adjust_type": adjust_type,
    }


@app.post(
    "/api/v1/analysis/factors/calculate",
    dependencies=[Depends(require_user_or_api_key), Depends(require_compute_slot)],
)
def calculate_factor_api(request: FactorCalculationRequest):
    normalized, market_data = _load_market_frame(
        request.codes,
        request.signal_date,
        request.lookback_days,
        request.source,
        request.adjust_type,
    )
    latest_by_code = market_data.groupby("code")["trade_date"].max().to_dict()
    stale_codes = [
        code for code in normalized
        if latest_by_code.get(code) != request.signal_date
    ]
    eligible_codes = [
        code for code in normalized
        if latest_by_code.get(code) == request.signal_date
    ]
    if not eligible_codes:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "No requested stock has a daily bar on the requested factor signal date.",
                "signal_date": request.signal_date.isoformat(),
                "stale_or_missing_codes": stale_codes,
            },
        )
    market_data = market_data[market_data["code"].isin(eligible_codes)].copy()
    result = _calculate_factor_frame(market_data, request.factors)
    latest = (
        result.sort_values(["code", "trade_date"], kind="stable")
        .groupby("code", sort=False)
        .tail(1)
        .copy()
    )
    items = json.loads(
        latest.to_json(orient="records", date_format="iso")
    )
    return {
        "signal_date": request.signal_date.isoformat(),
        "factors": request.factors,
        "normalized": False,
        "data_coverage": _market_coverage(market_data, eligible_codes),
        "data_coverage_summary": {
            "requested_symbols": len(normalized),
            "included_symbols": len(eligible_codes),
            "excluded_symbols": len(stale_codes),
            "coverage_rate": (
                len(eligible_codes) / len(normalized) if normalized else None
            ),
            "excluded_codes": stale_codes,
        },
        "excluded_stale_codes": stale_codes,
        "items": items,
    }

@app.post(
    "/api/v1/strategies/run",
    dependencies=[Depends(require_user_or_api_key), Depends(require_compute_slot)],
)
def run_strategy_api(
    request: StrategyRunRequest,
    user: dict | None = Depends(require_user_or_api_key),
):
    import ashare.strategies  # noqa: F401
    from ashare.strategies.strategy_registry import strategy_registry
    from ashare.strategies.strategy_context import StrategyContext
    from ashare.strategies.strategy_service import run_strategy

    if not strategy_registry.contains(request.strategy_name):
        raise HTTPException(status_code=404, detail=f"Unknown strategy: {request.strategy_name}")

    strategy_snapshot = None
    if request.strategy_definition_id is not None or request.strategy_version_number is not None:
        if (not request.strategy_definition_id or request.strategy_version_number is None
                or not isinstance(user, dict) or not user.get("id")):
            raise HTTPException(status_code=401, detail="持久化策略信号必须登录并同时指定本人策略定义和版本。")
        from ashare.strategies.strategy_version_service import StrategyVersionError, get_version
        try:
            strategy_snapshot = get_version(
                str(user["id"]), request.strategy_definition_id,
                request.strategy_version_number,
            )
        except StrategyVersionError as exc:
            raise HTTPException(status_code=404, detail="策略定义或不可变版本不存在或无权访问。") from exc
        if strategy_snapshot["strategy_key"] != request.strategy_name.strip().lower():
            raise HTTPException(status_code=422, detail="策略版本与执行策略类型不一致。")
        if request.execute_date is None or request.execute_date <= request.signal_date:
            raise HTTPException(status_code=422, detail="持久化策略信号必须提供晚于信号日期的执行日期。")
        if request.params and request.params != strategy_snapshot["params"]:
            raise HTTPException(status_code=422, detail="执行参数与指定不可变策略版本不一致。")
        request.params = dict(strategy_snapshot["params"])

    normalized, market_data = _load_market_frame(
        request.codes,
        request.signal_date,
        request.lookback_days,
        request.source,
        request.adjust_type,
    )
    latest_available_date = market_data["trade_date"].max()
    if latest_available_date != request.signal_date:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Strategy signal API only accepts the latest available market date to avoid look-ahead from current stock-master fields.",
                "latest_available_date": str(latest_available_date),
            },
        )
    latest_by_code = market_data.groupby("code")["trade_date"].max().to_dict()
    excluded_stale_codes = [
        code for code in normalized
        if latest_by_code.get(code) != request.signal_date
    ]
    normalized = [
        code for code in normalized
        if latest_by_code.get(code) == request.signal_date
    ]
    if not normalized:
        raise HTTPException(
            status_code=422,
            detail="No requested stock has a daily bar on the signal date.",
        )
    market_data = market_data[market_data["code"].isin(normalized)].copy()
    if request.apply_risk_filter:
        latest_rows = (
            market_data.sort_values(["code", "trade_date"], kind="stable")
            .groupby("code", sort=False)
            .tail(1)
        )
        missing_trading_status = latest_rows.loc[
            latest_rows["tradestatus"].isna(), "code"
        ].tolist()
        missing_st_status = latest_rows.loc[
            latest_rows["is_st"].isna(), "code"
        ].tolist()
        if missing_trading_status:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": "Risk-filtered strategy signals require a stored point-in-time trading-status value. Refresh the affected symbols after applying migration 0006.",
                    "missing_codes": missing_trading_status,
                },
            )
        if missing_st_status:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": "Risk-filtered strategy signals require a point-in-time ST flag. Refresh the all-market valuation snapshot for the signal date.",
                    "missing_codes": missing_st_status,
                },
            )
        known_master_codes = set(
            market_data.loc[market_data["listing_status"].notna(), "code"]
        )
        missing_master = [
            code for code in normalized if code not in known_master_codes
        ]
        if missing_master:
            raise HTTPException(
                status_code=422,
                detail={"message": "Stock master data is required for risk filtering.", "missing_codes": missing_master},
            )

    factor_data = _calculate_factor_frame(market_data, request.factors) if request.factors else None
    try:
        context = StrategyContext(
            signal_date=request.signal_date,
            execute_date=request.execute_date,
            market_data=market_data,
            factor_data=factor_data,
            stock_pool=normalized,
            metadata={
                "source": request.source,
                "adjust_type": request.adjust_type,
                "lookback_days": request.lookback_days,
            },
        )
        result = run_strategy(
            name=request.strategy_name,
            context=context,
            params=request.params,
            apply_risk_filter=request.apply_risk_filter,
            min_listing_days=request.min_listing_days,
            max_position=request.max_position,
            max_single_weight=request.max_single_weight,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    persisted_signal_run = None
    if strategy_snapshot is not None:
        from ashare.strategies.strategy_signal_service import persist_strategy_signal_run
        try:
            persisted_signal_run = persist_strategy_signal_run(
                owner_id=str(user["id"]),
                strategy_snapshot=strategy_snapshot,
                result=result,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    response_result = _json_safe(result.to_dict())
    if persisted_signal_run is not None:
        signal_ids = persisted_signal_run["signals"]
        for signal in response_result.get("signals", []):
            signal["signal_id"] = signal_ids.get(signal["code"])

    return {
        "result": response_result,
        "signal_run_id": persisted_signal_run["signal_run_id"] if persisted_signal_run else None,
        "data_coverage": _market_coverage(market_data, normalized),
        "data_coverage_summary": {
            "requested_symbols": len(normalized) + len(excluded_stale_codes),
            "included_symbols": len(normalized),
            "excluded_symbols": len(excluded_stale_codes),
            "coverage_rate": (
                len(normalized) / (len(normalized) + len(excluded_stale_codes))
                if (normalized or excluded_stale_codes) else None
            ),
            "excluded_codes": excluded_stale_codes,
        },
        "excluded_stale_codes": excluded_stale_codes,
        "execution_notice": "Research signal output only. No orders are submitted.",
        "risk_filter_limitations": [
            "Risk-filtered strategy requests require a point-in-time Baostock ST flag from the daily valuation snapshot.",
            "Risk-filtered strategy requests require a point-in-time Baostock trading-status value; legacy rows must be refreshed after migration 0006.",
            "Upper/lower price-limit values are not stored, so those checks remain unavailable.",
            "The strategy signal endpoint is restricted to the latest available market date; use the backtest engine for historical strategy evaluation.",
        ],
    }


@app.get("/api/v1/screener", dependencies=[Depends(require_user_or_api_key)], tags=["stock-analysis"])
def screen_stocks(
    source: str = Query(default="baostock", min_length=1, max_length=30),
    adjust_type: str = Query(default="qfq", pattern="^(qfq|hfq|none)$"),
    market: str | None = Query(default=None, pattern="^(sh|sz|bj)$"),
    industry: str | None = Query(default=None, max_length=50),
    min_price: float | None = Query(default=None, gt=0),
    max_price: float | None = Query(default=None, gt=0),
    min_pct_chg: float | None = Query(default=None, ge=-100, le=1000),
    max_pct_chg: float | None = Query(default=None, ge=-100, le=1000),
    min_turnover: float | None = Query(default=None, ge=0),
    max_turnover: float | None = Query(default=None, ge=0),
    min_pe: float | None = Query(default=None, ge=0),
    max_pe: float | None = Query(default=None, ge=0),
    min_pb: float | None = Query(default=None, ge=0),
    max_pb: float | None = Query(default=None, ge=0),
    min_roe: float | None = Query(default=None, ge=-1000, le=1000),
    min_revenue_growth: float | None = Query(default=None, ge=-10000, le=100000),
    min_profit_growth: float | None = Query(default=None, ge=-10000, le=100000),
    max_debt_ratio: float | None = Query(default=None, gt=0, le=1000),
    exclude_st: bool = Query(default=True),
    limit: int = Query(default=100, ge=1, le=500),
):
    """Screen the latest available daily snapshot; missing valuation fields remain null."""
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(status_code=422, detail="min_price must not exceed max_price")
    if min_pct_chg is not None and max_pct_chg is not None and min_pct_chg > max_pct_chg:
        raise HTTPException(status_code=422, detail="min_pct_chg must not exceed max_pct_chg")
    if min_turnover is not None and max_turnover is not None and min_turnover > max_turnover:
        raise HTTPException(status_code=422, detail="min_turnover must not exceed max_turnover")
    if min_pe is not None and max_pe is not None and min_pe > max_pe:
        raise HTTPException(status_code=422, detail="min_pe must not exceed max_pe")
    if min_pb is not None and max_pb is not None and min_pb > max_pb:
        raise HTTPException(status_code=422, detail="min_pb must not exceed max_pb")
    session = SessionLocal()
    try:
        latest = session.query(func.max(DailyBar.trade_date)).filter(
            DailyBar.source == source, DailyBar.adjust_type == adjust_type
        ).scalar()
        if latest is None:
            return {"trade_date": None, "items": []}
        financial = session.query(
            FinancialStatementSnapshot.code.label("code"),
            FinancialStatementSnapshot.report_period.label("report_period"),
            FinancialStatementSnapshot.ann_date.label("ann_date"),
            FinancialStatementSnapshot.roe.label("roe"),
            FinancialStatementSnapshot.revenue_growth.label("revenue_growth"),
            FinancialStatementSnapshot.profit_growth.label("profit_growth"),
            FinancialStatementSnapshot.debt_to_assets.label("debt_to_assets"),
            func.row_number().over(
                partition_by=FinancialStatementSnapshot.code,
                order_by=(FinancialStatementSnapshot.report_period.desc(), FinancialStatementSnapshot.ann_date.desc(), FinancialStatementSnapshot.source.asc()),
            ).label("row_number"),
        ).filter(
            FinancialStatementSnapshot.source.in_(["baostock_financial", "tushare_fina_indicator"]),
            FinancialStatementSnapshot.ann_date < latest,
        ).subquery()
        query = session.query(
            DailyBar, Stock.name,
            financial.c.report_period, financial.c.ann_date,
            financial.c.roe, financial.c.revenue_growth,
            financial.c.profit_growth, financial.c.debt_to_assets,
        ).outerjoin(Stock, Stock.code == DailyBar.code).outerjoin(
            financial, and_(financial.c.code == DailyBar.code, financial.c.row_number == 1)
        ).filter(
            DailyBar.source == source, DailyBar.adjust_type == adjust_type, DailyBar.trade_date == latest,
            or_(DailyBar.tradestatus.is_(None), DailyBar.tradestatus != 0),
        )
        if market: query = query.filter(Stock.market == market)
        if industry: query = query.filter(Stock.industry == industry.strip())
        if min_price is not None: query = query.filter(DailyBar.close >= min_price)
        if max_price is not None: query = query.filter(DailyBar.close <= max_price)
        if min_pct_chg is not None: query = query.filter(DailyBar.pct_chg >= min_pct_chg)
        if max_pct_chg is not None: query = query.filter(DailyBar.pct_chg <= max_pct_chg)
        if min_turnover is not None: query = query.filter(DailyBar.turn >= min_turnover)
        if max_turnover is not None: query = query.filter(DailyBar.turn <= max_turnover)
        if min_pe is not None: query = query.filter(DailyBar.pe_ttm >= min_pe)
        if max_pe is not None: query = query.filter(DailyBar.pe_ttm <= max_pe)
        if min_pb is not None: query = query.filter(DailyBar.pb_mrq >= min_pb)
        if max_pb is not None: query = query.filter(DailyBar.pb_mrq <= max_pb)
        if min_roe is not None: query = query.filter(financial.c.roe >= min_roe)
        if min_revenue_growth is not None: query = query.filter(financial.c.revenue_growth >= min_revenue_growth)
        if min_profit_growth is not None: query = query.filter(financial.c.profit_growth >= min_profit_growth)
        if max_debt_ratio is not None: query = query.filter(financial.c.debt_to_assets <= max_debt_ratio)
        if exclude_st: query = query.filter((DailyBar.is_st.is_(None)) | (DailyBar.is_st == 0))
        rows = query.order_by(DailyBar.pct_chg.desc().nullslast(), DailyBar.code.asc()).limit(limit).all()
        return {"trade_date": latest.isoformat(), "source": source, "adjust_type": adjust_type,
                "items": [{"code": bar.code, "name": name, "close": bar.close, "pct_chg": bar.pct_chg,
                           "turnover": bar.turn, "pe_ttm": bar.pe_ttm, "pb_mrq": bar.pb_mrq,
                           "fundamental_report_period": report_period.isoformat() if report_period else None,
                           "fundamental_ann_date": ann_date.isoformat() if ann_date else None,
                           "roe": roe, "revenue_growth": revenue_growth, "profit_growth": profit_growth,
                           "debt_to_assets": debt_to_assets,
                           "volume": bar.volume, "amount": bar.amount, "is_st": bar.is_st}
                          for bar, name, report_period, ann_date, roe, revenue_growth, profit_growth, debt_to_assets in rows]}
    finally:
        session.close()


@app.get("/api/v1/data-quality", dependencies=[Depends(require_api_key)])
def list_data_quality(
    status: str | None = Query(default=None, pattern="^(passed|failed)$"),
    code: str | None = Query(default=None, min_length=8, max_length=9),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(status_code=422, detail="start_date must not exceed end_date")
    session = SessionLocal()
    try:
        query = session.query(DataQuality)
        if status:
            query = query.filter(DataQuality.quality_status == status)
        if code:
            from ashare.data.stock_service import normalize_stock_code
            try:
                normalized_code = normalize_stock_code(code)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            query = query.filter(DataQuality.code == normalized_code)
        if start_date:
            query = query.filter(DataQuality.trade_date >= start_date)
        if end_date:
            query = query.filter(DataQuality.trade_date <= end_date)
        total = query.count()
        rows = (
            query.order_by(DataQuality.checked_at.desc(), DataQuality.id.desc())
            .limit(limit)
            .all()
        )
        items = []
        for row in rows:
            try:
                checks = json.loads(row.checks_json) if row.checks_json else {}
            except json.JSONDecodeError:
                checks = {"invalid_json": True}
            try:
                issues = json.loads(row.issues_json) if row.issues_json else []
            except json.JSONDecodeError:
                issues = ["Stored issue details are invalid JSON."]
            items.append({
                "id": row.id,
                "code": row.code,
                "trade_date": row.trade_date,
                "source": row.source,
                "adjust_type": row.adjust_type,
                "quality_status": row.quality_status,
                "checks": checks,
                "issues": issues,
                "checked_at": row.checked_at,
            })
        return {"items": items, "limit": limit, "total": total}
    finally:
        session.close()


@app.get("/api/v1/data-quality/summary", dependencies=[Depends(require_api_key)])
def data_quality_summary(
    start_date: date | None = None,
    end_date: date | None = None,
    source: str | None = Query(default=None, min_length=1, max_length=30),
    adjust_type: str | None = Query(default=None, pattern="^(qfq|hfq|none)$"),
    issue_limit: int = Query(default=5000, ge=1, le=10000),
):
    """Return bounded quality coverage and deterministic issue rankings."""
    from ashare.database import now_shanghai_naive
    from ashare.data.data_quality_service import summarize_data_quality

    today = now_shanghai_naive().date()
    resolved_end = end_date or today
    resolved_start = start_date or (resolved_end - timedelta(days=29))
    if resolved_start > resolved_end:
        raise HTTPException(
            status_code=422,
            detail="start_date must not be later than end_date.",
        )
    if resolved_end > today:
        raise HTTPException(
            status_code=422,
            detail="end_date cannot be in the future.",
        )
    if (resolved_end - resolved_start).days > 365:
        raise HTTPException(
            status_code=422,
            detail="Date range is limited to 366 calendar days.",
        )

    session = SessionLocal()
    try:
        try:
            return summarize_data_quality(
                session,
                start_date=resolved_start,
                end_date=resolved_end,
                source=source,
                adjust_type=adjust_type,
                issue_limit=issue_limit,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        session.close()



@app.get("/api/v1/market-data/coverage", dependencies=[Depends(require_api_key)])
def market_data_coverage(
    start_date: date | None = None,
    end_date: date | None = None,
    source: str = Query(default="baostock", min_length=1, max_length=30),
    adjust_type: str = Query(default="qfq", pattern="^(qfq|hfq|none)$"),
    sample_limit: int = Query(default=100, ge=1, le=500),
    market: str = Query(default="cn", min_length=1, max_length=10),
):
    """Return exchange-calendar-based market data coverage."""
    from ashare.database import now_shanghai_naive
    from ashare.data.market_coverage_service import summarize_market_coverage
    today = now_shanghai_naive().date()
    resolved_end = end_date or today
    resolved_start = start_date or (resolved_end - timedelta(days=29))
    if resolved_start > resolved_end or resolved_end > today or (resolved_end - resolved_start).days > 365:
        raise HTTPException(
            status_code=422,
            detail="Invalid date range; maximum range is 366 days and future dates are not allowed.",
        )
    session = SessionLocal()
    try:
        try:
            return summarize_market_coverage(
                session,
                start_date=resolved_start,
                end_date=resolved_end,
                source=source,
                adjust_type=adjust_type,
                sample_limit=sample_limit,
                market=market,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        session.close()


@app.get("/api/v1/data-sources", dependencies=[Depends(require_api_key)])
def list_data_sources():
    session = SessionLocal()
    try:
        rows = session.query(DataSource).order_by(DataSource.source.asc()).all()
        return {
            "items": [
                {
                    "source": row.source,
                    "provider": row.provider,
                    "enabled": bool(row.enabled),
                    "status": row.status,
                    "last_success_at": row.last_success_at,
                    "cooldown_until": row.cooldown_until,
                    "updated_at": row.updated_at,
                }
                for row in rows
            ]
        }
    finally:
        session.close()


@app.get("/api/v1/market/coverage", dependencies=[Depends(require_api_key)])
def market_coverage(
    codes: str = Query(min_length=8, max_length=9 * 50 + 49),
    source: str = Query(default="baostock", min_length=1, max_length=30),
    adjust_type: str = Query(default="qfq", pattern="^(qfq|hfq|none)$"),
):
    code_list = [item.strip() for item in codes.split(",") if item.strip()]
    if not code_list or len(code_list) > 50:
        raise HTTPException(status_code=422, detail="Provide between 1 and 50 comma-separated stock codes.")
    try:
        coverage = get_daily_bar_coverage(
            code_list,
            source=source,
            adjust_type=adjust_type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"items": coverage}


@app.get("/api/v1/collect/tasks", dependencies=[Depends(require_api_key)])
def list_collect_tasks(
    status: str | None = Query(default=None, max_length=20),
    limit: int = Query(default=50, ge=1, le=200),
):
    session = SessionLocal()
    try:
        query = session.query(CollectTask)
        if status:
            query = query.filter(CollectTask.status == status)
        rows = (
            query.order_by(CollectTask.id.desc())
            .limit(limit)
            .all()
        )
        return {
            "items": [
                {
                    "id": row.id,
                    "task_type": row.task_type,
                    "source": row.source,
                    "status": row.status,
                    "total_count": row.total_count,
                    "success_count": row.success_count,
                    "failed_count": row.failed_count,
                    "last_code": row.last_code,
                    "started_at": row.started_at,
                    "finished_at": row.finished_at,
                    "has_error": bool(row.error_message),
                    "error_message": (
                        "error details redacted" if row.error_message else None
                    ),
                }
                for row in rows
            ]
        }
    finally:
        session.close()


@app.get("/api/v1/collect/tasks/{task_id}", dependencies=[Depends(require_api_key)])
def collect_task_detail(
    task_id: int,
    log_limit: int = Query(default=500, ge=1, le=2000),
    event_limit: int = Query(default=500, ge=1, le=2000),
):
    from ashare.data.collection_service import get_task_detail
    from ashare.data.market_refresh_service import get_market_refresh_detail

    parent_detail = get_market_refresh_detail(task_id, event_limit=event_limit)
    if parent_detail is not None:
        return parent_detail
    detail = get_task_detail(task_id, log_limit=log_limit)
    if detail is None:
        raise HTTPException(status_code=404, detail="Collect task not found.")
    return detail


@app.get("/api/v1/strategies", dependencies=[Depends(require_user_or_api_key)])
def list_strategies(
    category: str | None = Query(default=None, min_length=1, max_length=40),
):
    import ashare.strategies  # noqa: F401
    from ashare.strategies.strategy_service import list_strategies as service_list

    items = service_list(category=category)
    items.sort(key=lambda item: item["name"])
    return {
        "count": len(items),
        "category": category,
        "items": items,
    }


@app.get("/api/v1/factors", dependencies=[Depends(require_user_or_api_key)])
def list_factors(
    category: str | None = Query(default=None, min_length=1, max_length=40),
):
    from ashare.analysis import factor_registry as registry_module
    from ashare.analysis.factor_registry import factor_registry
    from importlib import import_module, reload

    factor_modules = (
        "ashare.analysis.fundamental_factors",
        "ashare.analysis.technical_factors",
        "ashare.analysis.valuation_factors",
    )
    for module_name in factor_modules:
        import_module(module_name)
    # A registry can be reset by an isolated test or administrative reload
    # while Python keeps factor modules cached. Re-register built-ins only when
    # the registry is completely empty; normal requests never reload modules.
    if not factor_registry.definitions():
        for module_name in factor_modules:
            module = import_module(module_name)
            # Tests and administrative reloads may replace the registry module
            # while factor modules retain an older imported decorator reference.
            module.register_factor = registry_module.register_factor
            reload(module)

    definitions = factor_registry.definitions()
    items = []
    seen = set()
    for _name, definition in sorted(definitions.items()):
        canonical = definition.name
        if canonical in seen:
            continue
        seen.add(canonical)
        if category is not None and definition.category != category:
            continue
        items.append({
            "name": canonical,
            "category": definition.category,
            "direction": definition.direction,
            "description": definition.description,
            "requires": list(definition.requires),
        })
    return {
        "count": len(items),
        "category": category,
        "items": items,
    }


@app.post("/api/v1/paper/accounts", dependencies=[Depends(require_user_or_api_key)])
def create_paper_account_api(payload: PaperAccountCreateRequest, user: dict | None = Depends(require_user_or_api_key)):
    """Create an isolated simulation-only cash account."""
    from ashare.paper_trading.service import create_account

    try:
        return create_account(
            payload.name, payload.initial_cash,
            owner_id=user["id"] if user is not None else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc



@app.post("/api/v1/paper/accounts/{account_id}/cash/deposit", dependencies=[Depends(require_user_or_api_key)])
def deposit_paper_cash_api(account_id: str, payload: PaperCashMovementRequest, user: dict | None = Depends(require_user_or_api_key)):
    _ensure_paper_account_access(account_id, user)
    from ashare.paper_trading.service import apply_cash_movement

    try:
        return apply_cash_movement(
            account_id, payload.client_transaction_id, "deposit", payload.amount
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/v1/paper/accounts/{account_id}/cash/withdrawal", dependencies=[Depends(require_user_or_api_key)])
def withdraw_paper_cash_api(account_id: str, payload: PaperCashMovementRequest, user: dict | None = Depends(require_user_or_api_key)):
    _ensure_paper_account_access(account_id, user)
    from ashare.paper_trading.service import apply_cash_movement

    try:
        return apply_cash_movement(
            account_id, payload.client_transaction_id, "withdrawal", payload.amount
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/v1/paper/accounts", dependencies=[Depends(require_user_or_api_key)])
def list_paper_accounts_api(
    limit: int = Query(default=100, ge=1, le=500),
    user: dict | None = Depends(require_user_or_api_key),
):
    from ashare.paper_trading.service import list_accounts, get_account
    if user is None:
        return {"items": list_accounts(limit=limit)}
    from ashare.auth.service import list_user_paper_account_ids
    account_ids = list_user_paper_account_ids(user_id=user["id"], limit=limit)
    return {"items": [item for account_id in account_ids if (item := get_account(account_id)) is not None]}


@app.get("/api/v1/paper/accounts/{account_id}", dependencies=[Depends(require_user_or_api_key)])
def get_paper_account_api(account_id: str, user: dict | None = Depends(require_user_or_api_key)):
    _ensure_paper_account_access(account_id, user)
    from ashare.paper_trading.service import get_account

    account = get_account(account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Paper account not found.")
    return account


@app.get("/api/v1/paper/accounts/{account_id}/positions", dependencies=[Depends(require_user_or_api_key)])
def list_paper_positions_api(account_id: str, user: dict | None = Depends(require_user_or_api_key)):
    _ensure_paper_account_access(account_id, user)
    from ashare.paper_trading.service import list_positions

    items = list_positions(account_id)
    if items is None:
        raise HTTPException(status_code=404, detail="Paper account not found.")
    return {"items": items}



@app.get("/api/v1/paper/accounts/{account_id}/valuation", tags=["paper-trading"])
def paper_account_valuation_api(account_id: str, user: dict | None = Depends(require_user_or_api_key)):
    _ensure_paper_account_access(account_id, user)
    from decimal import Decimal
    from sqlalchemy import and_
    from ashare.paper_trading.service import get_account, list_positions

    account = get_account(account_id)
    positions = list_positions(account_id)
    if account is None or positions is None:
        raise HTTPException(status_code=404, detail="Paper account not found.")
    codes = [item["code"] for item in positions]
    latest_prices = {}
    if codes:
        session = SessionLocal()
        try:
            latest = session.query(
                DailyBar.code.label("code"),
                func.max(DailyBar.trade_date).label("trade_date"),
            ).filter(
                DailyBar.code.in_(codes),
                DailyBar.source == "baostock",
                DailyBar.adjust_type == "none",
            ).group_by(DailyBar.code).subquery()
            latest_quality = session.query(
                DataQuality.code.label("code"),
                DataQuality.trade_date.label("trade_date"),
                DataQuality.source.label("source"),
                DataQuality.adjust_type.label("adjust_type"),
                func.max(DataQuality.id).label("quality_id"),
            ).filter(
                DataQuality.code.in_(codes),
                DataQuality.source == "baostock",
                DataQuality.adjust_type == "none",
            ).group_by(
                DataQuality.code, DataQuality.trade_date,
                DataQuality.source, DataQuality.adjust_type,
            ).subquery()
            rows = session.query(
                DailyBar.code, DailyBar.close, DailyBar.trade_date
            ).join(
                latest,
                and_(
                    DailyBar.code == latest.c.code,
                    DailyBar.trade_date == latest.c.trade_date,
                    DailyBar.source == "baostock",
                    DailyBar.adjust_type == "none",
                ),
            ).join(
                latest_quality,
                and_(
                    latest_quality.c.code == DailyBar.code,
                    latest_quality.c.trade_date == DailyBar.trade_date,
                    latest_quality.c.source == DailyBar.source,
                    latest_quality.c.adjust_type == DailyBar.adjust_type,
                ),
            ).join(
                DataQuality, DataQuality.id == latest_quality.c.quality_id,
            ).filter(
                DailyBar.quality_status == "passed",
                DataQuality.quality_status == "passed",
            ).all()
            latest_prices = {
                row.code: {"price": Decimal(str(row.close)), "trade_date": row.trade_date.isoformat()}
                for row in rows
            }
        finally:
            session.close()
    valued = []
    total_market_value = Decimal("0")
    complete = True
    for item in positions:
        quote = latest_prices.get(item["code"])
        if quote is None:
            complete = False
            valued.append({**item, "last_price": None, "price_date": None, "market_value": None, "unrealized_pnl": None})
            continue
        market_value = quote["price"] * item["quantity"]
        unrealized = (quote["price"] - Decimal(item["average_cost"])) * item["quantity"]
        total_market_value += market_value
        valued.append({
            **item,
            "last_price": str(quote["price"]),
            "price_date": quote["trade_date"],
            "market_value": str(market_value),
            "unrealized_pnl": str(unrealized),
        })
    cash = Decimal(account["cash_balance"])
    reserved = Decimal(account["reserved_cash"])
    net_contributions = None
    ledger_session = SessionLocal()
    try:
        net_contributions = Decimal(str(ledger_session.execute(text("""SELECT COALESCE(SUM(amount),0)
            FROM paper_ledger_entries
            WHERE account_id=:account_id AND event_type IN ('deposit','withdrawal')"""),
            {"account_id": account_id}).scalar_one()))
    finally:
        ledger_session.close()
    total_equity = cash + total_market_value if complete else None
    return_amount = total_equity - net_contributions if total_equity is not None else None
    return_pct = (return_amount / net_contributions * Decimal("100")) if return_amount is not None and net_contributions > 0 else None
    return {
        "account_id": account_id,
        "cash_balance": str(cash),
        "reserved_cash": str(reserved),
        "available_cash": str(cash - reserved),
        "market_value": str(total_market_value) if complete else None,
        "total_equity": str(total_equity) if total_equity is not None else None,
        "net_contributions": str(net_contributions),
        "return_amount": str(return_amount) if return_amount is not None else None,
        "return_pct": str(return_pct) if return_pct is not None else None,
        "valuation_complete": complete,
        "price_source": "baostock/none",
        "positions": valued,
    }


@app.get("/api/v1/paper/accounts/{account_id}/nav", dependencies=[Depends(require_user_or_api_key)], tags=["paper-trading"])
def paper_account_nav_history_api(
    account_id: str,
    start_date: date = Query(...),
    end_date: date = Query(...),
    limit: int = Query(default=252, ge=1, le=252),
    user: dict | None = Depends(require_user_or_api_key),
):
    """Rebuild daily paper NAV from ledger, fills and quality-approved market bars."""
    _ensure_paper_account_access(account_id, user)
    if start_date > end_date:
        raise HTTPException(status_code=422, detail="start_date 不能晚于 end_date")
    if (end_date - start_date).days > 550:
        raise HTTPException(status_code=422, detail="单次净值查询日期范围不能超过 550 个自然日")

    from ashare.ml.model_lifecycle_nav import reconstruct_daily_nav
    from ashare.ml.model_lifecycle import ModelLifecycleError

    with SessionLocal() as session:
        account_created_at = session.execute(text("""
            SELECT created_at FROM paper_accounts WHERE id=:account_id
        """), {"account_id": account_id}).scalar_one_or_none()
        if account_created_at is None:
            raise HTTPException(status_code=404, detail="Paper account not found.")
        if isinstance(account_created_at, str):
            try:
                account_created_at = datetime.fromisoformat(account_created_at)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail="Paper account creation timestamp is invalid.") from exc
        if not isinstance(account_created_at, datetime):
            raise HTTPException(status_code=409, detail="Paper account creation timestamp is invalid.")
        effective_start_date = max(start_date, account_created_at.date())
        trade_dates = session.execute(text("""
            SELECT trade_date
            FROM trade_calendar
            WHERE market='cn' AND is_open=1
              AND trade_date>=:start_date AND trade_date<=:end_date
            ORDER BY trade_date DESC
            LIMIT :fetch_limit
        """), {
            "start_date": effective_start_date,
            "end_date": end_date,
            "fetch_limit": limit + 1,
        }).scalars().all()
        truncated = len(trade_dates) > limit
        selected_dates = list(reversed(trade_dates[:limit]))
        items = []
        for trade_day in selected_dates:
            if isinstance(trade_day, str):
                try:
                    trade_day = date.fromisoformat(trade_day)
                except ValueError as exc:
                    raise HTTPException(status_code=409, detail="交易日历日期无效。") from exc
            try:
                snapshot = reconstruct_daily_nav(
                    session,
                    account_id=account_id,
                    trade_date=trade_day,
                    source="baostock",
                    adjust_type="none",
                    limit_source="baostock_rule_v1",
                )
            except ModelLifecycleError as exc:
                raise HTTPException(
                    status_code=409,
                    detail=f"{trade_day.isoformat()} 净值无法可信重建，已停止返回部分曲线：{exc}",
                ) from exc
            items.append({
                **snapshot,
                "trade_date": trade_day.isoformat(),
                "cash": str(snapshot["cash"]),
                "market_value": str(snapshot["market_value"]),
                "nav": str(snapshot["nav"]),
            })

    return {
        "account_id": account_id,
        "source": "baostock",
        "adjust_type": "none",
        "reconstruction": "paper_ledger_and_fills_with_quality_approved_daily_bars",
        "truncated": truncated,
        "items": items,
    }


@app.post("/api/v1/paper/accounts/{account_id}/status", dependencies=[Depends(require_user_or_api_key)])
def set_paper_account_status_api(account_id: str, payload: PaperAccountStatusRequest, user: dict | None = Depends(require_user_or_api_key)):
    _ensure_paper_account_access(account_id, user)
    from ashare.paper_trading.service import set_account_enabled

    try:
        account = set_account_enabled(account_id, payload.enabled)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if account is None:
        raise HTTPException(status_code=404, detail="Paper account not found.")
    return account


@app.get("/api/v1/paper/accounts/{account_id}/reconciliation", dependencies=[Depends(require_user_or_api_key)])
def reconcile_paper_account_api(account_id: str, user: dict | None = Depends(require_user_or_api_key)):
    _ensure_paper_account_access(account_id, user)
    from ashare.paper_trading.service import reconcile_paper_account

    report = reconcile_paper_account(account_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Paper account not found.")
    return report


@app.get("/api/v1/paper/accounts/{account_id}/ledger", dependencies=[Depends(require_user_or_api_key)])
def list_paper_ledger_api(
    account_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    user: dict | None = Depends(require_user_or_api_key),
):
    _ensure_paper_account_access(account_id, user)
    from ashare.paper_trading.service import list_ledger

    items = list_ledger(account_id, limit=limit)
    if items is None:
        raise HTTPException(status_code=404, detail="Paper account not found.")
    return {"items": items}




@app.get(
    "/api/v1/stocks/{code}/public-events/{event_id}/confirmed-corporate-action-contract",
    dependencies=[Depends(require_user_or_api_key)],
)
def get_confirmed_corporate_action_contract_api(
    code: str, event_id: str, user: dict | None = Depends(require_user_or_api_key),
):
    """Read a provenance-checked corporate-action contract without posting it."""
    from ashare.paper_trading.corporate_actions import (
        CorporateActionContractError, get_confirmed_cash_dividend_contract,
        get_confirmed_rights_issue_contract, get_confirmed_corporate_action_contract,
    )
    normalized_code = _normalize_browser_stock_code(code)
    try:
        from ashare.database import SessionLocal, StockPublicEvent
        with SessionLocal() as session:
            event = session.get(StockPublicEvent, event_id)
            if event is None or event.code != normalized_code:
                raise LookupError("公开事件不存在")
            event_type = event.event_type
        if event_type == "dividend":
            return get_confirmed_cash_dividend_contract(event_id)
        if event_type == "rights_issue":
            return get_confirmed_rights_issue_contract(event_id)
        if event_type == "bonus_issue":
            return get_confirmed_corporate_action_contract(event_id)
        raise CorporateActionContractError("当前事件类型没有可执行的权益契约")
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CorporateActionContractError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc



@app.post(
    "/api/v1/paper/accounts/{account_id}/corporate-actions/{event_id}/cash-dividend/apply",
    dependencies=[Depends(require_user_or_api_key)],
)
def apply_paper_cash_dividend_api(
    account_id: str, event_id: str, user: dict | None = Depends(require_user_or_api_key),
):
    if user is None:
        raise HTTPException(status_code=401, detail="现金分红入账需要本人登录账户")
    _ensure_paper_account_access(account_id, user)
    from ashare.database import now_shanghai_naive
    from ashare.paper_trading.corporate_actions import CorporateActionContractError, apply_confirmed_cash_dividend
    try:
        return apply_confirmed_cash_dividend(event_id, now_shanghai_naive().date(), account_id=account_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CorporateActionContractError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc



@app.post(
    "/api/v1/paper/accounts/{account_id}/corporate-actions/{event_id}/rights-issue/subscribe",
    dependencies=[Depends(require_user_or_api_key)],
)
def subscribe_paper_rights_issue_api(
    account_id: str, event_id: str, quantity: int = Query(..., ge=1),
    user: dict | None = Depends(require_user_or_api_key),
):
    if user is None:
        raise HTTPException(status_code=401, detail="配股认购需要本人登录账户")
    _ensure_paper_account_access(account_id, user)
    from ashare.database import now_shanghai_naive
    from ashare.paper_trading.corporate_actions import (
        CorporateActionContractError, subscribe_confirmed_rights_issue,
    )
    try:
        return subscribe_confirmed_rights_issue(
            event_id, account_id=account_id, quantity=quantity,
            as_of_date=now_shanghai_naive().date(),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CorporateActionContractError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc



@app.post(
    "/api/v1/paper/accounts/{account_id}/corporate-actions/{event_id}/rights-issue/settle",
    dependencies=[Depends(require_user_or_api_key)],
)
def settle_paper_rights_issue_api(
    account_id: str, event_id: str,
    user: dict | None = Depends(require_user_or_api_key),
):
    if user is None:
        raise HTTPException(status_code=401, detail="配股结算需要本人登录账户")
    _ensure_paper_account_access(account_id, user)
    from ashare.database import now_shanghai_naive
    from ashare.paper_trading.corporate_actions import (
        CorporateActionContractError, settle_confirmed_rights_issue_allotment,
    )
    try:
        return settle_confirmed_rights_issue_allotment(
            event_id, account_id=account_id, as_of_date=now_shanghai_naive().date(),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CorporateActionContractError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

@app.post(
    "/api/v1/paper/accounts/{account_id}/corporate-actions/{event_id}/apply",
    dependencies=[Depends(require_user_or_api_key)],
)
def apply_paper_corporate_action_api(
    account_id: str,
    event_id: str,
    user: dict | None = Depends(require_user_or_api_key),
):
    if user is None:
        raise HTTPException(status_code=401, detail="公司行为权益入账需要本人登录账户")
    _ensure_paper_account_access(account_id, user)
    from ashare.database import now_shanghai_naive
    from ashare.paper_trading.corporate_actions import (
        CorporateActionContractError,
        apply_confirmed_bonus_share_entitlements,
    )
    try:
        return apply_confirmed_bonus_share_entitlements(
            event_id, now_shanghai_naive().date(), account_id=account_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CorporateActionContractError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/v1/paper/accounts/{account_id}/orders", dependencies=[Depends(require_user_or_api_key)])
def submit_paper_order_api(account_id: str, payload: PaperLimitOrderRequest, user: dict | None = Depends(require_user_or_api_key)):
    _ensure_paper_account_access(account_id, user)
    from ashare.paper_trading.service import submit_limit_order

    try:
        return submit_limit_order(
            account_id=account_id,
            client_order_id=payload.client_order_id,
            code=_normalize_browser_stock_code(payload.code),
            side=payload.side,
            quantity=payload.quantity,
            limit_price=payload.limit_price,
            reason=payload.reason,
            expires_on=payload.expires_on,
            strategy_signal_id=payload.strategy_signal_id,
            strategy_signal_owner_id=str(user["id"]) if user is not None and payload.strategy_signal_id else None,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/paper/accounts/{account_id}/orders", dependencies=[Depends(require_user_or_api_key)])
def list_paper_orders_api(
    account_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    user: dict | None = Depends(require_user_or_api_key),
):
    _ensure_paper_account_access(account_id, user)
    from ashare.paper_trading.service import list_orders

    items = list_orders(account_id, limit=limit)
    if items is None:
        raise HTTPException(status_code=404, detail="Paper account not found.")
    return {"items": items}


@app.get("/api/v1/paper/orders/{order_id}", dependencies=[Depends(require_user_or_api_key)])
def get_paper_order_api(order_id: str, user: dict | None = Depends(require_user_or_api_key)):
    _ensure_paper_order_access(order_id, user)
    from ashare.paper_trading.service import get_order

    order = get_order(order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Paper order not found.")
    return order


@app.get("/api/v1/paper/accounts/{account_id}/fills", dependencies=[Depends(require_user_or_api_key)])
def list_paper_fills_api(
    account_id: str,
    order_id: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    user: dict | None = Depends(require_user_or_api_key),
):
    _ensure_paper_account_access(account_id, user)
    from ashare.paper_trading.service import list_fills

    items = list_fills(account_id, order_id=order_id, limit=limit)
    if items is None:
        raise HTTPException(status_code=404, detail="Paper account not found.")
    return {"items": items}


@app.post("/api/v1/paper/orders/{order_id}/cancel", dependencies=[Depends(require_user_or_api_key)])
def cancel_paper_order_api(order_id: str, user: dict | None = Depends(require_user_or_api_key)):
    _ensure_paper_order_access(order_id, user)
    from ashare.paper_trading.service import cancel_order

    try:
        order = cancel_order(order_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if order is None:
        raise HTTPException(status_code=404, detail="Paper order not found.")
    return order



@app.post("/api/v1/paper/orders/{order_id}/reject", dependencies=[Depends(require_user_or_api_key)])
def reject_paper_order_api(order_id: str, payload: PaperOrderRejectRequest, user: dict | None = Depends(require_user_or_api_key)):
    _ensure_paper_order_access(order_id, user)
    from ashare.paper_trading.service import reject_order

    try:
        order = reject_order(order_id, payload.reason)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if order is None:
        raise HTTPException(status_code=404, detail="Paper order not found.")
    return order


@app.post("/api/v1/paper/executions/daily", dependencies=[Depends(require_user_or_api_key)])
def execute_paper_orders_api(payload: PaperExecutionRequest, user: dict | None = Depends(require_user_or_api_key)):
    if payload.account_id is not None:
        _ensure_paper_account_access(payload.account_id, user)
    elif user is not None:
        raise HTTPException(status_code=422, detail='登录用户必须指定自己的模拟账户进行撮合。')
    from ashare.paper_trading.service import execute_paper_orders_for_day

    try:
        return execute_paper_orders_for_day(
            payload.trade_date,
            bar_source=payload.bar_source,
            limit_source=payload.limit_source,
            account_id=payload.account_id,
            max_participation_rate=payload.max_participation_rate,
            commission_rate=payload.commission_rate,
            min_commission=payload.min_commission,
            stamp_duty_rate=payload.stamp_duty_rate,
            transfer_fee_rate=payload.transfer_fee_rate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _bind_saved_strategy_version(config, request, user: dict | None) -> None:
    """Bind an immutable owner-scoped strategy snapshot into the run config."""
    definition_id = request.strategy_definition_id
    version_number = request.strategy_version_number
    if definition_id is None and version_number is None:
        return
    if not definition_id or version_number is None:
        raise HTTPException(
            status_code=422,
            detail="strategy_definition_id 与 strategy_version_number 必须同时提供。",
        )
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="保存策略版本需要登录账户。")
    from ashare.strategies.strategy_version_service import (
        StrategyVersionError, get_version,
    )
    try:
        snapshot = get_version(str(user["id"]), definition_id, version_number)
    except StrategyVersionError as exc:
        raise HTTPException(status_code=404, detail="保存的策略版本不存在或无权访问。") from exc
    if snapshot["strategy_key"] != config.strategy_name.strip().lower():
        raise HTTPException(status_code=422, detail="保存策略版本与回测策略类型不一致。")
    supplied = dict(config.strategy_params or {})
    if supplied and supplied != snapshot["params"]:
        raise HTTPException(status_code=422, detail="回测参数与所选不可变策略版本不一致。")
    config.strategy_params = dict(snapshot["params"])
    config.strategy_version_ref = {
        "strategy_definition_id": snapshot["id"],
        "strategy_version_number": int(snapshot["version_number"]),
        "strategy_key": snapshot["strategy_key"],
        "config_sha256": snapshot["config_sha256"],
    }


@app.post("/api/v1/backtests/runs", dependencies=[Depends(require_user_or_api_key)])
def execute_backtest_api(
    payload: BacktestExecutionRequest,
    user: dict | None = Depends(require_user_or_api_key),
    _compute_slot: None = Depends(require_compute_slot),
):
    """Execute a historical simulation; never connects to a broker or live account."""
    if payload.strategy_name.strip() == "ml_stock_pool":
        _assert_stock_pool_model_access(
            (payload.strategy_params or {}).get("pool_id"),
            (payload.strategy_params or {}).get("horizon", 5),
            user,
        )
    task_store_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
    if not task_store_dir:
        raise HTTPException(
            status_code=503,
            detail="Backtest task storage is not configured.",
        )
    try:
        config = payload.to_backtest_config()
        _bind_saved_strategy_version(config, payload, user)
        if config.strategy_name.strip() == "ml_stock_pool":
            # Never trust owner_id supplied in request parameters; bind the
            # strategy to the authenticated principal after model ownership passes.
            config.strategy_params = {
                **dict(config.strategy_params or {}),
                "owner_id": str(user["id"]),
            }
        run_id, checkpoint_path, output_dir = _allocate_backtest_artifacts(task_store_dir)
        from ashare.backtest.service import run_backtest_service

        result = run_backtest_service(
            config=config,
            task_store_dir=task_store_dir,
            run_id=run_id,
            checkpoint_path=checkpoint_path,
            output_dir=output_dir,
            checkpoint_every=payload.checkpoint_every,
            experiment_id=payload.experiment_id,
            tags=payload.tags,
            notes=payload.notes,
            owner_id=str(user["id"]) if isinstance(user, dict) and user.get("id") else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception(
            "backtest_api_execution_failed",
            extra={"error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=500,
            detail="Backtest execution failed; inspect the protected task diagnostics.",
        ) from exc

    return _json_safe({
        "run_id": result.metadata.get("run_id"),
        "status": "completed",
        "strategy_name": result.strategy_name,
        "start_date": result.start_date,
        "end_date": result.end_date,
        "initial_cash": result.initial_cash,
        "final_equity": result.final_equity,
        "total_return": result.total_return,
        "annualized_return": result.annualized_return,
        "max_drawdown": result.max_drawdown,
        "sharpe_ratio": result.sharpe_ratio,
        "win_rate": result.win_rate,
        "trade_count": len(result.trades),
        "warnings": result.warnings,
        "artifacts": _available_backtest_artifacts(Path(task_store_dir).expanduser().resolve(), run_id, str(output_dir)),
    })


@app.post("/api/v1/backtests/multi-strategy-runs", dependencies=[Depends(require_user_or_api_key)])
def execute_multi_strategy_backtest_api(
    payload: MultiStrategyExecutionRequest,
    user: dict | None = Depends(require_user_or_api_key),
    _compute_slot: None = Depends(require_compute_slot),
):
    """Execute a shared-account, multi-strategy historical simulation."""
    for spec in payload.strategies:
        if spec.name.strip() == "ml_stock_pool":
            _assert_stock_pool_model_access(
                spec.params.get("pool_id"),
                spec.params.get("horizon", 5),
                user,
            )
    task_store_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
    if not task_store_dir:
        raise HTTPException(
            status_code=503,
            detail="Backtest task storage is not configured.",
        )
    try:
        config, multi_config = payload.to_configs()
        if any(spec.name.strip() == "ml_stock_pool" for spec in multi_config.strategies):
            from ashare.backtest.multi_strategy import MultiStrategyConfig, StrategySpec
            # The base BacktestConfig is persisted with the run and its first
            # strategy identity is used by later ownership checks as well.
            if config.strategy_name.strip() == "ml_stock_pool":
                config.strategy_params = {
                    **dict(config.strategy_params or {}),
                    "owner_id": str(user["id"]),
                }
            multi_config = MultiStrategyConfig(
                [
                    StrategySpec(
                        name=spec.name,
                        weight=spec.weight,
                        params=(
                            {**dict(spec.params), "owner_id": str(user["id"])}
                            if spec.name.strip() == "ml_stock_pool" else spec.params
                        ),
                        stock_pool=spec.stock_pool,
                    )
                    for spec in multi_config.strategies
                ],
                conflict_policy=multi_config.conflict_policy,
                allocation_mode=multi_config.allocation_mode,
            )
        run_id, checkpoint_path, output_dir = _allocate_backtest_artifacts(task_store_dir)
        from ashare.backtest.service import run_multi_strategy_backtest_service

        result = run_multi_strategy_backtest_service(
            config=config,
            multi_strategy_config=multi_config,
            task_store_dir=task_store_dir,
            run_id=run_id,
            checkpoint_path=checkpoint_path,
            output_dir=output_dir,
            checkpoint_every=payload.backtest.checkpoint_every,
            experiment_id=payload.experiment_id,
            tags=payload.tags,
            notes=payload.notes,
            owner_id=str(user["id"]) if isinstance(user, dict) and user.get("id") else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception(
            "multi_strategy_backtest_api_execution_failed",
            extra={"error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=500,
            detail="Multi-strategy backtest failed; inspect protected task diagnostics.",
        ) from exc

    return _json_safe({
        "run_id": result.metadata.get("run_id"),
        "status": "completed",
        "strategies": [item.name for item in multi_config.strategies],
        "start_date": result.start_date,
        "end_date": result.end_date,
        "initial_cash": result.initial_cash,
        "final_equity": result.final_equity,
        "total_return": result.total_return,
        "annualized_return": result.annualized_return,
        "max_drawdown": result.max_drawdown,
        "sharpe_ratio": result.sharpe_ratio,
        "win_rate": result.win_rate,
        "trade_count": len(result.trades),
        "warnings": result.warnings,
        "artifacts": _available_backtest_artifacts(Path(task_store_dir).expanduser().resolve(), run_id, str(output_dir)),
    })


@app.post("/api/v1/backtests/runs/{run_id}/resume", dependencies=[Depends(require_user_or_api_key)])
def resume_backtest_api(
    run_id: str,
    user: dict | None = Depends(require_user_or_api_key),
    _compute_slot: None = Depends(require_compute_slot),
):
    """Resume a failed managed backtest from its server-owned checkpoint."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run_id):
        raise HTTPException(status_code=422, detail="Invalid backtest run ID.")
    task_store_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
    if not task_store_dir:
        raise HTTPException(status_code=503, detail="Backtest task storage is not configured.")

    from ashare.backtest.run_registry import BacktestRunRegistry

    root = Path(task_store_dir).expanduser().resolve()
    registry = BacktestRunRegistry(root)
    try:
        record = registry.get_run(run_id)
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="Backtest run not found.")
    _assert_backtest_run_owner(record, user)
    _assert_stock_pool_models_in_run_record(record, user)
    if record.get("status") != "failed":
        raise HTTPException(
            status_code=409,
            detail="Only failed backtest runs can be resumed through the API.",
        )
    stored_checkpoint = record.get("checkpoint_path")
    expected_checkpoint = root / "checkpoints" / f"{run_id}.json"
    if (
        not isinstance(stored_checkpoint, str)
        or expected_checkpoint.parent.is_symlink()
        or expected_checkpoint.is_symlink()
        or not expected_checkpoint.is_file()
    ):
        raise HTTPException(status_code=409, detail="A safe resumable checkpoint is unavailable.")
    try:
        if Path(stored_checkpoint).expanduser().resolve(strict=True) != expected_checkpoint.resolve(strict=True):
            raise HTTPException(status_code=409, detail="Checkpoint path does not match the managed run.")
        expected_checkpoint.resolve(strict=True).relative_to(root)
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(status_code=409, detail="Checkpoint path is outside the task store.")

    output_dir = _managed_report_directory(root, run_id, record.get("output_dir"))
    if output_dir is None:
        raise HTTPException(status_code=409, detail="A safe report directory is unavailable.")
    if output_dir.parent.is_symlink():
        raise HTTPException(status_code=409, detail="Report directory must not be a symlink.")
    output_dir.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    output_dir.parent.chmod(0o700)
    if output_dir.is_symlink():
        raise HTTPException(status_code=409, detail="Report directory must not be a symlink.")
    output_dir.mkdir(mode=0o700, exist_ok=True)
    output_dir.chmod(0o700)

    saved_config = record.get("config")
    if not isinstance(saved_config, dict):
        raise HTTPException(status_code=409, detail="Saved backtest configuration is invalid.")
    try:
        from ashare.backtest.models import BacktestConfig
        from ashare.backtest.service import run_backtest_service, run_multi_strategy_backtest_service

        if isinstance(saved_config.get("backtest"), dict) and isinstance(saved_config.get("multi_strategy"), dict):
            base_data = dict(saved_config["backtest"])
            base_data["start_date"] = date.fromisoformat(str(base_data["start_date"]))
            base_data["end_date"] = date.fromisoformat(str(base_data["end_date"]))
            config = BacktestConfig(**base_data)
            multi_data = saved_config["multi_strategy"]
            from ashare.backtest.multi_strategy import MultiStrategyConfig, StrategySpec
            specs = [StrategySpec(**item) for item in multi_data.get("strategies", [])]
            multi_config = MultiStrategyConfig(
                specs,
                conflict_policy=multi_data.get("conflict_policy", "sell_wins"),
                allocation_mode=multi_data.get("allocation_mode", "fixed_weight"),
            )
            result = run_multi_strategy_backtest_service(
                config=config,
                multi_strategy_config=multi_config,
                resume_from=expected_checkpoint,
                resume_expected_status="failed",
                checkpoint_path=expected_checkpoint,
                output_dir=output_dir,
                checkpoint_every=5,
                run_id=run_id,
                task_store_dir=root,
                experiment_id=record.get("experiment_id"),
                tags=record.get("tags", []),
                notes=record.get("notes", ""),
                owner_id=str(user["id"]),
            )
            strategy_names = [item.name for item in multi_config.strategies]
        else:
            config_data = dict(saved_config)
            config_data["start_date"] = date.fromisoformat(str(config_data["start_date"]))
            config_data["end_date"] = date.fromisoformat(str(config_data["end_date"]))
            config = BacktestConfig(**config_data)
            result = run_backtest_service(
                config=config,
                resume_from=expected_checkpoint,
                resume_expected_status="failed",
                checkpoint_path=expected_checkpoint,
                output_dir=output_dir,
                checkpoint_every=5,
                run_id=run_id,
                task_store_dir=root,
                experiment_id=record.get("experiment_id"),
                tags=record.get("tags", []),
                notes=record.get("notes", ""),
                owner_id=str(user["id"]),
            )
            strategy_names = None
    except HTTPException:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail="Saved backtest configuration cannot be resumed.") from exc
    except Exception as exc:
        logger.exception(
            "backtest_api_resume_failed",
            extra={"error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=500,
            detail="Backtest resume failed; inspect protected task diagnostics.",
        ) from exc

    response = {
        "run_id": result.metadata.get("run_id"),
        "status": "completed",
        "strategy_name": result.strategy_name,
        "start_date": result.start_date,
        "end_date": result.end_date,
        "initial_cash": result.initial_cash,
        "final_equity": result.final_equity,
        "total_return": result.total_return,
        "annualized_return": result.annualized_return,
        "max_drawdown": result.max_drawdown,
        "sharpe_ratio": result.sharpe_ratio,
        "win_rate": result.win_rate,
        "trade_count": len(result.trades),
        "warnings": result.warnings,
        "artifacts": _available_backtest_artifacts(root, run_id, str(output_dir)),
    }
    if strategy_names is not None:
        response["strategies"] = strategy_names
    return _json_safe(response)


@app.get("/api/v1/backtests/runs", dependencies=[Depends(require_user_or_api_key)])
def list_backtest_runs(
    status: str | None = Query(default=None, max_length=20),
    limit: int = Query(default=50, ge=1, le=200),
    user: dict | None = Depends(require_user_or_api_key),
):
    configured_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
    if not configured_dir:
        return {"items": [], "configured": False}
    root = Path(configured_dir).expanduser()
    runs_dir = root / "runs"
    if not runs_dir.is_dir():
        return {"items": [], "configured": True}
    from ashare.backtest.run_registry import BacktestRunRegistry

    registry = BacktestRunRegistry.__new__(BacktestRunRegistry)
    registry.root = root.resolve()
    registry.runs_dir = runs_dir
    registry.experiments_dir = root / "experiments"
    registry.optimization_batches_dir = root / "optimization_batches"
    rows = registry.list_runs(status=status)
    items = []
    for row in rows:
        try:
            _assert_backtest_run_owner(row, user)
            _assert_stock_pool_models_in_run_record(row, user)
        except HTTPException:
            # API-key-only automation and other accounts never see private
            # stock-pool run metadata in shared task storage.
            continue
        if len(items) >= limit:
            break
        result = row.get("result") if isinstance(row.get("result"), dict) else {}
        config = row.get("config") if isinstance(row.get("config"), dict) else {}
        strategy_name = config.get("strategy_name")
        if not strategy_name and isinstance(config.get("multi_strategy"), dict):
            names = [
                item.get("name")
                for item in config["multi_strategy"].get("strategies", [])
                if isinstance(item, dict) and isinstance(item.get("name"), str)
            ]
            strategy_name = ", ".join(names) if names else None
        items.append({
            "run_id": row.get("run_id"),
            "status": row.get("status"),
            "created_at": row.get("created_at"),
            "started_at": row.get("started_at"),
            "finished_at": row.get("finished_at"),
            "strategy_name": strategy_name,
            "total_return": result.get("total_return"),
            "annualized_return": result.get("annualized_return"),
            "max_drawdown": result.get("max_drawdown"),
            "annualized_volatility": result.get("annualized_volatility"),
            "sharpe_ratio": result.get("sharpe_ratio"),
            "calmar_ratio": result.get("calmar_ratio"),
            "turnover": result.get("turnover"),
            "total_trading_costs": result.get("total_trading_costs"),
            "benchmark_return": result.get("benchmark_return"),
            "excess_return": result.get("excess_return"),
            "trade_count": result.get("trade_count"),
        })
    return {"items": items, "configured": True}


@app.get("/api/v1/backtests/runs/{run_id}", dependencies=[Depends(require_user_or_api_key)])
def get_backtest_run_detail(run_id: str, user: dict | None = Depends(require_user_or_api_key)):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run_id):
        raise HTTPException(status_code=422, detail="Invalid backtest run ID.")
    configured_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
    if not configured_dir:
        raise HTTPException(status_code=404, detail="Backtest run registry is not configured.")
    root = Path(configured_dir).expanduser().resolve()
    runs_dir = root / "runs"
    if not runs_dir.is_dir():
        raise HTTPException(status_code=404, detail="Backtest run not found.")
    from ashare.backtest.run_registry import BacktestRunRegistry

    registry = BacktestRunRegistry.__new__(BacktestRunRegistry)
    registry.root = root
    registry.runs_dir = runs_dir
    registry.experiments_dir = root / "experiments"
    registry.optimization_batches_dir = root / "optimization_batches"
    try:
        row = registry.get_run(run_id)
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="Backtest run not found.")
    _assert_backtest_run_owner(row, user)
    _assert_stock_pool_models_in_run_record(row, user)
    config = row.get("config") if isinstance(row.get("config"), dict) else {}
    result = row.get("result") if isinstance(row.get("result"), dict) else {}
    metrics = {
        key: result.get(key)
        for key in (
            "total_return", "annualized_return", "max_drawdown",
            "annualized_volatility", "sharpe_ratio", "calmar_ratio",
            "turnover", "total_trading_costs",
            "win_rate", "profit_loss_ratio", "trade_count",
            "benchmark_return", "strategy_aligned_return", "excess_return",
            "benchmark_correlation", "benchmark_aligned_sessions",
        )
        if key in result
    }
    checkpoint_path = row.get("checkpoint_path")
    return {
        "run_id": row.get("run_id"),
        "status": row.get("status"),
        "experiment_id": row.get("experiment_id"),
        "tags": row.get("tags", []),
        "notes": row.get("notes", ""),
        "created_at": row.get("created_at"),
        "started_at": row.get("started_at"),
        "updated_at": row.get("updated_at"),
        "finished_at": row.get("finished_at"),
        "revision": row.get("revision"),
        "config": _json_safe({
            key: value for key, value in config.items()
            if key not in {"output_dir", "checkpoint_path", "task_store_dir", "data_path"}
        }),
        "metrics": _json_safe(metrics),
        # Includes strategy/engine source fingerprints and the immutable,
        # component-level data manifest produced by the completed run.
        "versions": _json_safe(row.get("versions", {})),
        "error": row.get("error"),
        "has_checkpoint": bool(checkpoint_path and Path(checkpoint_path).is_file()),
        "artifacts": (
            _available_backtest_artifacts(root, run_id, row.get("output_dir"))
            if row.get("status") == "completed" else []
        ),
    }


@app.get("/api/v1/backtests/runs/{run_id}/trade-preview", dependencies=[Depends(require_user_or_api_key)])
def preview_backtest_trades(
    run_id: str,
    artifact_name: Literal["trades.csv", "trade_attribution_by_industry.csv"] = "trades.csv",
    offset: int = Query(default=0, ge=0, le=1_000_000),
    limit: int = Query(default=50, ge=1, le=200),
    user: dict | None = Depends(require_user_or_api_key),
):
    """Read a bounded page from a completed, owner-authorized real backtest artifact."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run_id):
        raise HTTPException(status_code=422, detail="Invalid backtest run ID.")
    configured_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
    if not configured_dir:
        raise HTTPException(status_code=404, detail="Backtest task storage is not configured.")
    root = Path(configured_dir).expanduser().resolve()
    registry = _build_backtest_run_registry(root)
    try:
        record = registry.get_run(run_id)
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="Backtest run not found.")
    _assert_backtest_run_owner(record, user)
    _assert_stock_pool_models_in_run_record(record, user)
    if record.get("status") != "completed":
        raise HTTPException(status_code=409, detail="Trade details are available only for completed runs.")
    directory = _managed_report_directory(root, run_id, record.get("output_dir"))
    if directory is None or directory.is_symlink():
        raise HTTPException(status_code=404, detail="Backtest artifact not found.")
    target = directory / artifact_name
    if target.is_symlink() or not target.is_file():
        raise HTTPException(status_code=404, detail="Backtest artifact not found.")
    try:
        target.resolve(strict=True).relative_to(root)
        with target.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if not reader.fieldnames or len(reader.fieldnames) > 200:
                raise ValueError("CSV header is missing or too large")
            headers = list(reader.fieldnames)
            selected = list(islice(reader, offset, offset + limit + 1))
    except (OSError, UnicodeError, csv.Error, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Backtest trade artifact is unreadable.") from exc
    has_more = len(selected) > limit
    rows = selected[:limit]
    return {
        "run_id": run_id,
        "artifact": artifact_name,
        "offset": offset,
        "limit": limit,
        "headers": headers,
        "items": [{key: row.get(key, "") for key in headers} for row in rows],
        "has_more": has_more,
    }


@app.get("/api/v1/backtests/runs/{run_id}/artifacts/{artifact_name}", dependencies=[Depends(require_user_or_api_key)])
def download_backtest_artifact(run_id: str, artifact_name: str, user: dict | None = Depends(require_user_or_api_key)):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run_id):
        raise HTTPException(status_code=422, detail="Invalid backtest run ID.")
    if artifact_name not in BACKTEST_ARTIFACT_NAMES:
        raise HTTPException(status_code=404, detail="Backtest artifact not found.")
    configured_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
    if not configured_dir:
        raise HTTPException(status_code=404, detail="Backtest task storage is not configured.")
    root = Path(configured_dir).expanduser().resolve()
    from ashare.backtest.run_registry import BacktestRunRegistry

    registry = BacktestRunRegistry.__new__(BacktestRunRegistry)
    registry.root = root
    registry.runs_dir = root / "runs"
    registry.experiments_dir = root / "experiments"
    registry.optimization_batches_dir = root / "optimization_batches"
    try:
        record = registry.get_run(run_id)
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="Backtest run not found.")
    _assert_backtest_run_owner(record, user)
    _assert_stock_pool_models_in_run_record(record, user)
    if record.get("status") != "completed":
        raise HTTPException(status_code=404, detail="Backtest artifact not found.")
    directory = _managed_report_directory(root, run_id, record.get("output_dir"))
    if directory is None or directory.is_symlink():
        raise HTTPException(status_code=404, detail="Backtest artifact not found.")
    target = directory / artifact_name
    if target.is_symlink() or not target.is_file():
        raise HTTPException(status_code=404, detail="Backtest artifact not found.")
    try:
        target.resolve(strict=True).relative_to(root)
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(status_code=404, detail="Backtest artifact not found.")
    return FileResponse(target, filename=artifact_name)



@app.get("/api/v1/backtests/runs/{run_id}/replay-bundle", dependencies=[Depends(require_user_or_api_key)])
def export_backtest_replay_bundle_api(run_id: str, user: dict | None = Depends(require_user_or_api_key)):
    """Download a complete, owner-authorized replay envelope and verified input bundle."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run_id):
        raise HTTPException(status_code=422, detail="Invalid backtest run ID.")
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=404, detail="Backtest run not found.")
    task_store_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
    if not task_store_dir:
        raise HTTPException(status_code=503, detail="Backtest task storage is not configured.")
    root = Path(task_store_dir).expanduser().resolve()
    registry = _build_backtest_run_registry(root)
    try:
        record = registry.get_run(run_id)
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="Backtest run not found.")
    _assert_backtest_run_owner(record, user)
    if record.get("status") != "completed":
        raise HTTPException(status_code=409, detail="Only completed runs can be exported.")
    export_dir = root / "exports"
    if export_dir.is_symlink():
        raise HTTPException(status_code=503, detail="Replay export directory is unsafe.")
    export_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    export_dir.chmod(0o700)
    destination = export_dir / f"{run_id}-{uuid.uuid4().hex}.zip"
    try:
        from ashare.backtest.service import export_backtest_replay_bundle
        export_backtest_replay_bundle(run_id, destination, task_store_dir=root)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return FileResponse(
        destination, media_type="application/zip",
        filename=f"backtest-{run_id}-replay.zip",
        background=BackgroundTask(lambda: destination.unlink(missing_ok=True)),
    )


@app.post("/api/v1/backtests/replay/import", dependencies=[Depends(require_user_or_api_key)])
async def import_and_replay_backtest_api(
    request: Request,
    user: dict | None = Depends(require_user_or_api_key),
    _compute_slot: None = Depends(require_compute_slot),
):
    """Import a portable run envelope and actually execute it in the current environment."""
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="回测复现需要登录账户")
    task_store_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
    if not task_store_dir:
        raise HTTPException(status_code=503, detail="Backtest task storage is not configured.")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in {"application/zip", "application/octet-stream"}:
        raise HTTPException(status_code=415, detail="请上传 application/zip 格式的回测复现包")
    from ashare.backtest.portable_inputs import MAX_BUNDLE_BYTES, import_external_inputs
    root = Path(task_store_dir).expanduser().resolve()
    import_dir = root / "imports"
    if import_dir.is_symlink():
        raise HTTPException(status_code=503, detail="Replay import directory is unsafe.")
    import_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    import_dir.chmod(0o700)
    declared_size = request.headers.get("content-length")
    if declared_size:
        try:
            if int(declared_size) > MAX_BUNDLE_BYTES:
                raise HTTPException(status_code=413, detail="回测复现包超过大小限制")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Content-Length 无效") from exc
    descriptor, temporary_name = tempfile.mkstemp(prefix="replay-", suffix=".zip", dir=str(import_dir))
    total = 0
    try:
        with os.fdopen(descriptor, "wb") as stream:
            async for chunk in request.stream():
                total += len(chunk)
                if total > MAX_BUNDLE_BYTES:
                    raise HTTPException(status_code=413, detail="回测复现包超过大小限制")
                stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        imported = import_external_inputs(
            temporary_name, root / "artifacts", include_manifest=True,
        )
        manifest = imported["manifest"]
        envelope = manifest.get("replay_envelope") if manifest.get("schema_version") == 2 else None
        if not isinstance(envelope, dict):
            raise HTTPException(status_code=422, detail="归档仅包含外部输入，不包含完整回测复现封套")
        versions = envelope["versions"]
        source_runtime = versions.get("runtime")
        source_quality = envelope.get("quality_evidence")
        source_result = envelope.get("source_result")
        source_data = versions.get("data")
        pipeline_evidence = versions.get("pipeline_fingerprint")
        if (not isinstance(source_runtime, dict) or source_runtime.get("status") != "available"
                or not isinstance(source_quality, dict)
                or source_quality != versions.get("quality_evidence")
                or source_quality.get("status") not in {"available", "filtered_rows_only"}
                or not isinstance(source_data, dict)
                or not isinstance(source_data.get("manifest"), dict)
                or source_data.get("manifest_sha256") != source_result.get("data_fingerprint")
                or not isinstance(pipeline_evidence, dict)
                or pipeline_evidence.get("status") != "available"
                or pipeline_evidence.get("version") != envelope.get("pipeline_fingerprint")):
            raise HTTPException(status_code=409, detail="复现封套缺少可信构建、数据或质量证据，拒绝执行")
        from ashare.backtest.versioning import build_runtime_manifest, build_version_manifest
        from ashare.backtest.checkpoint import fingerprint_payload
        if fingerprint_payload(source_data["manifest"]) != source_data.get("manifest_sha256"):
            raise HTTPException(status_code=422, detail="来源行情数据清单摘要校验失败")
        current_runtime = build_runtime_manifest()
        runtime_keys = ("source_commit_sha", "python_version", "requirements_sha256", "packages")
        if (current_runtime.get("status") != "available"
                or any(current_runtime.get(key) != source_runtime.get(key) for key in runtime_keys)):
            raise HTTPException(status_code=409, detail="当前代码提交或运行依赖与来源封套不一致，拒绝宣称可复现")
        config_payload = dict(envelope["config"])
        multi_data = config_payload.get("multi_strategy")
        is_multi_strategy = isinstance(config_payload.get("backtest"), dict) and isinstance(multi_data, dict)
        if is_multi_strategy:
            base_data = dict(config_payload["backtest"])
            for field_name in ("start_date", "end_date"):
                try:
                    base_data[field_name] = date.fromisoformat(base_data[field_name])
                except (KeyError, TypeError, ValueError) as exc:
                    raise HTTPException(status_code=422, detail="复现封套中的回测日期无效") from exc
            from ashare.backtest.models import BacktestConfig
            config = BacktestConfig(**base_data)
            from ashare.backtest.multi_strategy import MultiStrategyConfig, StrategySpec
            specs_data = multi_data.get("strategies")
            if not isinstance(specs_data, list) or not 2 <= len(specs_data) <= 20:
                raise HTTPException(status_code=422, detail="复现封套中的多策略列表无效")
            try:
                multi_config = MultiStrategyConfig(
                    [StrategySpec(**item) for item in specs_data],
                    conflict_policy=multi_data.get("conflict_policy", "sell_wins"),
                    allocation_mode=multi_data.get("allocation_mode", "fixed_weight"),
                )
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="复现封套中的多策略配置无效") from exc
            version_config = {
                "backtest": config,
                "multi_strategy": {
                    "strategies": [
                        {"name": item.name, "weight": item.weight, "params": item.params,
                         "stock_pool": item.stock_pool}
                        for item in multi_config.strategies
                    ],
                    "conflict_policy": multi_config.conflict_policy,
                    "allocation_mode": multi_config.allocation_mode,
                },
            }
        else:
            for field_name in ("start_date", "end_date"):
                try:
                    config_payload[field_name] = date.fromisoformat(config_payload[field_name])
                except (KeyError, TypeError, ValueError) as exc:
                    raise HTTPException(status_code=422, detail="复现封套中的回测日期无效") from exc
            from ashare.backtest.models import BacktestConfig
            config = BacktestConfig(**config_payload)
            multi_config = None
            version_config = config
        from ashare.backtest.portable_inputs import apply_external_inputs_to_config
        if imported["paths"]:
            config = apply_external_inputs_to_config(config, imported["paths"])
            if is_multi_strategy:
                version_config["backtest"] = config
            else:
                version_config = config
        current_versions = build_version_manifest(version_config)
        for key in ("strategy_code", "execution_code", "parameters"):
            if (current_versions.get(key, {}).get("status") != "available"
                    or current_versions.get(key, {}).get("version") != versions.get(key, {}).get("version")):
                raise HTTPException(status_code=409, detail=f"当前{key}与来源封套不一致，拒绝复现")
        if is_multi_strategy:
            safe_specs = []
            for spec in multi_config.strategies:
                params = dict(spec.params or {})
                if spec.name.strip() == "ml_stock_pool":
                    _assert_stock_pool_model_access(
                        params.get("pool_id"), params.get("horizon", 5), user,
                    )
                    params["owner_id"] = str(user["id"])
                safe_specs.append(StrategySpec(
                    name=spec.name, weight=spec.weight, params=params,
                    stock_pool=spec.stock_pool,
                ))
            multi_config = MultiStrategyConfig(
                safe_specs, conflict_policy=multi_config.conflict_policy,
                allocation_mode=multi_config.allocation_mode,
            )
            run_id, checkpoint_path, output_dir = _allocate_backtest_artifacts(str(root))
            from ashare.backtest.service import run_multi_strategy_backtest_service
            result = run_multi_strategy_backtest_service(
                config=config, multi_strategy_config=multi_config,
                task_store_dir=root, run_id=run_id,
                checkpoint_path=checkpoint_path, output_dir=output_dir,
                owner_id=str(user["id"]), tags=["portable-replay"],
                notes=f"Replay of {manifest['source_run_id']}",
            )
        else:
            strategy_ref = config.strategy_version_ref
            if strategy_ref is not None:
                if not isinstance(strategy_ref, dict):
                    raise HTTPException(status_code=422, detail="策略版本引用格式无效")
                from ashare.strategies.strategy_version_service import StrategyVersionError, get_version
                try:
                    saved = get_version(
                        str(user["id"]), strategy_ref["strategy_definition_id"],
                        int(strategy_ref["strategy_version_number"]),
                    )
                except (KeyError, TypeError, ValueError, StrategyVersionError) as exc:
                    raise HTTPException(status_code=409, detail="来源策略版本不属于当前账户或已不存在") from exc
                if (saved.get("strategy_key") != config.strategy_name
                        or saved.get("config_sha256") != strategy_ref.get("config_sha256")
                        or saved.get("params") != config.strategy_params):
                    raise HTTPException(status_code=409, detail="来源不可变策略版本与复现配置不一致")
            if config.strategy_name.strip() == "ml_stock_pool":
                _assert_stock_pool_model_access(
                    (config.strategy_params or {}).get("pool_id"),
                    (config.strategy_params or {}).get("horizon", 5), user,
                )
                config.strategy_params = {
                    **dict(config.strategy_params or {}), "owner_id": str(user["id"]),
                }
            run_id, checkpoint_path, output_dir = _allocate_backtest_artifacts(str(root))
            from ashare.backtest.service import run_backtest_service
            result = run_backtest_service(
                config=config, task_store_dir=root, run_id=run_id,
                checkpoint_path=checkpoint_path, output_dir=output_dir,
                owner_id=str(user["id"]), tags=["portable-replay"],
                notes=f"Replay of {manifest['source_run_id']}",
            )
        replay_record = _build_backtest_run_registry(root).get_run(run_id)
        replay_result = replay_record.get("result") or {}
        metric_keys = (
            "final_equity", "total_return", "annualized_return", "max_drawdown",
            "annualized_volatility", "sharpe_ratio", "calmar_ratio", "turnover",
            "total_trading_costs", "benchmark_return", "strategy_aligned_return",
            "excess_return", "benchmark_correlation", "benchmark_aligned_sessions",
            "win_rate", "profit_loss_ratio", "trade_count",
        )
        metric_differences = {
            key: {"source": source_result.get(key), "replay": replay_result.get(key)}
            for key in metric_keys if source_result.get(key) != replay_result.get(key)
        }
        data_matches = source_result.get("data_fingerprint") == replay_result.get("data_fingerprint")
        quality_matches = envelope["quality_evidence"] == replay_record.get("versions", {}).get("quality_evidence")
        equivalence = "matched" if data_matches and quality_matches and not metric_differences else "mismatch"
        return {
            "source_run_id": manifest["source_run_id"], "replay_run_id": run_id,
            "status": "completed", "equivalence": equivalence,
            "data_fingerprint_matches": data_matches,
            "quality_evidence_matches": quality_matches,
            "metric_differences": metric_differences,
            "source_data_fingerprint": source_result.get("data_fingerprint"),
            "replay_data_fingerprint": replay_result.get("data_fingerprint"),
        }
    except HTTPException:
        raise
    except (ValueError, RuntimeError, TypeError, KeyError) as exc:
        raise HTTPException(status_code=422, detail=f"复现封套无效或无法执行：{str(exc)[:500]}") from exc
    except Exception as exc:
        logger.exception("backtest_replay_import_failed", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=500, detail="回测复现执行失败；请检查受保护的任务诊断") from exc
    finally:
        try:
            Path(temporary_name).unlink(missing_ok=True)
        except OSError:
            pass


@app.post("/api/v1/backtests/optimization-batches", dependencies=[Depends(require_user_or_api_key)])
def execute_backtest_optimization_api(
    payload: BacktestOptimizationRequest,
    user: dict | None = Depends(require_user_or_api_key),
    _compute_slot: None = Depends(require_compute_slot),
):
    """Run a bounded grid/holdout/walk-forward search and register its trials."""
    if payload.backtest.strategy_name.strip() == "ml_stock_pool":
        # pool_id and horizon select a private model artifact; they are model
        # identity, not tunable hyperparameters. Reject aliases after trimming
        # so whitespace cannot bypass this guard and later normalize to them.
        identity_parameters = {
            key.strip() for key in payload.parameter_space if isinstance(key, str)
        }
        if identity_parameters.intersection({"pool_id", "horizon", "owner_id"}):
            raise HTTPException(
                status_code=422,
                detail="股票池模型优化不得覆盖 pool_id、horizon 或 owner_id 模型身份字段",
            )
        _assert_stock_pool_model_access(
            (payload.backtest.strategy_params or {}).get("pool_id"),
            (payload.backtest.strategy_params or {}).get("horizon", 5),
            user,
        )
    task_store_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
    if not task_store_dir:
        raise HTTPException(status_code=503, detail="Backtest task storage is not configured.")
    try:
        config, parameter_space, options = payload.to_execution()
        _bind_saved_strategy_version(config, payload.backtest, user)
        if config.strategy_name.strip() == "ml_stock_pool":
            config.strategy_params = {
                **dict(config.strategy_params or {}),
                "owner_id": str(user["id"]),
            }
        from ashare.backtest.optimization_service import run_registered_optimization

        registered = run_registered_optimization(
            config,
            parameter_space,
            task_store_dir=task_store_dir,
            experiment_id=payload.experiment_id.strip(),
            method=payload.method,
            tags=payload.tags,
            notes=payload.notes,
            batch_id=payload.batch_id,
            resume_execution=payload.resume_execution,
            owner_id=str(user["id"]) if isinstance(user, dict) and user.get("id") else None,
            **options,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception(
            "backtest_optimization_api_failed",
            extra={"error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=500,
            detail="Backtest optimization failed; inspect protected task diagnostics.",
        ) from exc
    batch = registered["batch"]
    return _json_safe({
        "batch": batch,
        "result": registered["result"],
    })


@app.get("/api/v1/backtests/optimization-batches/{batch_id}", dependencies=[Depends(require_user_or_api_key)])
def get_backtest_optimization_batch(batch_id: str, user: dict | None = Depends(require_user_or_api_key)):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", batch_id):
        raise HTTPException(status_code=422, detail="Invalid optimization batch ID.")
    task_store_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
    if not task_store_dir:
        raise HTTPException(status_code=404, detail="Backtest task storage is not configured.")
    from ashare.backtest.run_registry import BacktestRunRegistry

    registry = BacktestRunRegistry(task_store_dir)
    try:
        payload = registry.get_optimization_batch(batch_id)
        _assert_stock_pool_optimization_batch_access(payload, registry, user)
        return _json_safe(payload)
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="Optimization batch not found.")


@app.post(
    "/api/v1/backtests/optimization-batches/{batch_id}/resume-registration",
    dependencies=[Depends(require_user_or_api_key)],
)
def resume_backtest_optimization_registration_api(
    batch_id: str,
    payload: BacktestOptimizationRegistrationResumeRequest,
    user: dict | None = Depends(require_user_or_api_key),
):
    """Resume only the durable registration phase; never rerun optimization trials."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", batch_id):
        raise HTTPException(status_code=422, detail="Invalid optimization batch ID.")
    task_store_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
    if not task_store_dir:
        raise HTTPException(status_code=503, detail="Backtest task storage is not configured.")
    from ashare.backtest.run_registry import BacktestRunRegistry

    registry = BacktestRunRegistry(task_store_dir)
    try:
        payload_record = registry.get_optimization_batch(batch_id)
        _assert_stock_pool_optimization_batch_access(payload_record, registry, user)
        strategy_name = payload.backtest.strategy_name.strip()
        strategy_params = dict(payload.backtest.strategy_params or {})
        is_stock_pool_model = strategy_name == "ml_stock_pool"
        batch = payload_record.get("batch") or {}
        batch_identity = batch.get("strategy_identity")
        if is_stock_pool_model:
            _assert_stock_pool_model_access(
                strategy_params.get("pool_id"),
                strategy_params.get("horizon", 5),
                user,
            )
            stored_name = (
                batch_identity.get("strategy_name")
                if isinstance(batch_identity, dict) else None
            )
            if (not isinstance(stored_name, str)
                    or stored_name.strip() != "ml_stock_pool"
                    or batch_identity.get("pool_id") != strategy_params.get("pool_id")
                    or batch_identity.get("horizon", 5) != strategy_params.get("horizon", 5)):
                raise HTTPException(status_code=404, detail="Optimization batch not found.")
        elif isinstance(batch_identity, dict):
            stored_name = batch_identity.get("strategy_name")
            if isinstance(stored_name, str) and stored_name.strip() == "ml_stock_pool":
                raise HTTPException(status_code=404, detail="Optimization batch not found.")
        result = payload_record.get("result")
        if batch.get("registration_status") == "completed":
            return _json_safe({"batch": batch, "resumed": False})
        if batch.get("registration_status") != "registering" or not isinstance(result, dict):
            raise HTTPException(status_code=409, detail="Optimization batch is not resumable.")
        base_config = payload.backtest.to_backtest_config()
        _bind_saved_strategy_version(base_config, payload.backtest, user)
        if is_stock_pool_model:
            base_config.strategy_params = {
                **dict(base_config.strategy_params or {}),
                "owner_id": str(user["id"]),
            }
        completed = registry.register_optimization_result(
            result=result,
            base_config=base_config,
            experiment_id=payload.experiment_id.strip(),
            batch_id=batch_id,
            tags=payload.tags,
            notes=payload.notes,
            owner_id=str(user["id"]),
        )
        return _json_safe({"batch": completed, "resumed": True})
    except HTTPException:
        raise
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Optimization batch not found.")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception(
            "backtest_optimization_registration_resume_failed",
            extra={"error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=409,
            detail="Optimization batch registration could not be resumed; inspect protected diagnostics.",
        ) from exc


@app.get("/api/v1/backtests/optimization-batches", dependencies=[Depends(require_user_or_api_key)])
def list_optimization_batches(
    experiment_id: str | None = Query(default=None, max_length=80),
    limit: int = Query(default=50, ge=1, le=200),
    user: dict | None = Depends(require_user_or_api_key),
):
    configured_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
    if not configured_dir:
        return {"items": [], "configured": False}
    root = Path(configured_dir).expanduser().resolve()
    batches_dir = root / "optimization_batches"
    if not batches_dir.is_dir():
        return {"items": [], "configured": True}
    from ashare.backtest.run_registry import BacktestRunRegistry

    registry = BacktestRunRegistry.__new__(BacktestRunRegistry)
    registry.root = root
    registry.runs_dir = root / "runs"
    registry.experiments_dir = root / "experiments"
    registry.optimization_batches_dir = batches_dir
    rows = registry.list_optimization_batches(experiment_id=experiment_id)
    items = []
    for row in rows:
        try:
            _assert_stock_pool_optimization_batch_access({"batch": row}, registry, user)
        except HTTPException:
            continue
        if len(items) >= limit:
            break
        items.append({
            "batch_id": row.get("batch_id"),
            "experiment_id": row.get("experiment_id"),
            "method": row.get("method"),
            "created_at": row.get("created_at"),
            "registration_status": row.get("registration_status"),
            "summary": row.get("summary", {}),
        })
    return {"items": items, "configured": True}


@app.get("/api/v1/backtests/experiments", dependencies=[Depends(require_user_or_api_key)])
def list_backtest_experiments(
    limit: int = Query(default=50, ge=1, le=200),
    user: dict | None = Depends(require_user_or_api_key),
):
    configured_dir = os.getenv("STOCK1_TASK_STORE_DIR", "").strip()
    if not configured_dir:
        return {"items": [], "configured": False}
    root = Path(configured_dir).expanduser().resolve()
    experiments_dir = root / "experiments"
    if not experiments_dir.is_dir():
        return {"items": [], "configured": True}
    from ashare.backtest.run_registry import BacktestRunRegistry

    registry = BacktestRunRegistry.__new__(BacktestRunRegistry)
    registry.root = root
    registry.runs_dir = root / "runs"
    registry.experiments_dir = experiments_dir
    registry.optimization_batches_dir = root / "optimization_batches"
    rows = registry.list_experiments()
    items = []
    for row in rows:
        accessible_run_count = 0
        for run_id in row.get("run_ids", []):
            try:
                run = registry.get_run(run_id)
                _assert_stock_pool_models_in_run_record(run, user)
                accessible_run_count += 1
            except (FileNotFoundError, ValueError, HTTPException):
                continue
        if not accessible_run_count:
            continue
        if len(items) >= limit:
            break
        items.append({
            "experiment_id": row.get("experiment_id"),
            "description": row.get("description"),
            "tags": row.get("tags", []),
            "run_count": accessible_run_count,
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
        })
    return {"items": items, "configured": True}


DASHBOARD_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Stock1 · A股量化研究控制台</title>
<style>
:root{color-scheme:dark;--bg:#10151d;--panel:#192230;--line:#2b394b;--muted:#9aabc0;--text:#edf3fa;--accent:#63b3ed}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:1100px;margin:36px auto;padding:0 20px}h1{font-size:25px;margin:0 0 6px}.muted{color:var(--muted)}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:18px;margin:16px 0}
input,button{font:inherit;border-radius:8px;border:1px solid var(--line);padding:10px 12px;background:#101923;color:var(--text)}
input,select{min-width:220px;max-width:100%}button{background:#1e4f75;border-color:#2b6b9b;cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#101923;padding:12px;border-radius:8px;max-height:420px;overflow:auto}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.metric{font-size:26px;font-weight:650}.label{color:var(--muted);font-size:13px}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:9px;border-bottom:1px solid var(--line)}th{color:var(--muted)}
.scroll{overflow:auto}.error{color:#ff9b9b}code{color:#a9d7ff}
</style>
</head>
<body><main>
<h1>Stock1 · A股量化研究控制台</h1>
<div class="muted">只读监控界面 · 不提供券商连接或实盘交易</div>
<section class="panel">
<label for="key">API Key（仅保存在当前页面内存中）</label><br>
<input id="key" type="password" autocomplete="off" placeholder="输入 STOCK1_API_KEY">
<button id="connect">连接并刷新</button>
<span id="message" class="muted"></span>
</section>
<section class="grid">
<div class="panel"><div class="label">服务存活</div><div class="metric" id="live">检查中</div></div>
<div class="panel"><div class="label">数据库就绪</div><div class="metric" id="ready">检查中</div></div>
<div class="panel"><div class="label">股票主数据（当前页）</div><div class="metric" id="stocks">—</div></div>
<div class="panel"><div class="label">采集任务（最近）</div><div class="metric" id="tasks">—</div></div>
<div class="panel"><div class="label">数据源登记</div><div class="metric" id="sources">—</div></div>
<div class="panel"><div class="label">回测任务（最近）</div><div class="metric" id="runs">—</div></div>
<div class="panel"><div class="label">质量异常（最近）</div><div class="metric" id="qualityFailures">—</div></div>
<div class="panel"><div class="label">最新行情日期</div><div class="metric" id="latestDate">—</div></div>
<div class="panel"><div class="label">运行环境 / 存储</div><div class="metric" id="runtimeStatus">—</div><div class="muted" id="runtimeDetail">连接 API 后加载</div></div>
<div class="panel"><div class="label">点时估值快照覆盖</div><div class="metric" id="valuationCoverage">—</div><div class="muted" id="valuationDetail">连接 API 后加载</div></div>
</section>
<section class="panel"><h2>股票主数据</h2><input id="stockQuery" type="search" placeholder="按股票代码或名称搜索"><button id="searchStocks">搜索</button><div class="scroll"><table><thead><tr><th>代码</th><th>名称</th><th>市场</th><th>板块</th><th>状态</th></tr></thead><tbody id="stockRows"><tr><td colspan="5">连接 API 后加载</td></tr></tbody></table></div></section>
<section class="panel"><h2>最近采集任务</h2><div class="scroll"><table><thead><tr><th>ID</th><th>类型</th><th>来源</th><th>状态</th><th>成功</th><th>失败</th><th>错误</th></tr></thead><tbody id="taskRows"><tr><td colspan="7">连接 API 后加载</td></tr></tbody></table></div></section>
<section class="panel"><h2>参数优化批次</h2><div class="scroll"><table><thead><tr><th>批次 ID</th><th>实验</th><th>方法</th><th>状态</th><th>摘要</th></tr></thead><tbody id="batchRows"><tr><td colspan="5">连接 API 后加载</td></tr></tbody></table></div></section>
<section class="panel"><h2>行情数据质量异常</h2><div class="scroll"><table><thead><tr><th>代码</th><th>交易日</th><th>来源</th><th>状态</th><th>问题</th></tr></thead><tbody id="qualityRows"><tr><td colspan="5">连接 API 后加载</td></tr></tbody></table></div></section>
<section class="panel"><h2>数据源状态</h2><div class="scroll"><table><thead><tr><th>来源</th><th>提供方</th><th>启用</th><th>状态</th><th>最近成功</th></tr></thead><tbody id="sourceRows"><tr><td colspan="5">连接 API 后加载</td></tr></tbody></table></div></section>
<section class="panel"><h2>最近回测</h2><div class="scroll"><table><thead><tr><th>任务 ID</th><th>策略</th><th>状态</th><th>总收益</th><th>最大回撤</th><th>夏普</th><th>交易数</th><th>详情</th></tr></thead><tbody id="runRows"><tr><td colspan="8">连接 API 后加载</td></tr></tbody></table></div><pre id="runDetail">选择一条回测记录查看安全摘要</pre></section>
<section class="panel"><h2>策略与因子目录</h2><div id="catalog" class="muted">连接 API 后加载</div></section>
<section class="panel">
<h2>策略信号研究（仅生成信号，不下单）</h2>
<select id="strategySelect"><option value="">连接 API 后加载策略</option></select>
<input id="signalDate" type="date" aria-label="信号日期">
<input id="executeDate" type="date" aria-label="执行日期（可选）">
<input id="signalCodes" type="text" placeholder="股票代码，逗号分隔，最多 50 只">
<input id="signalFactors" type="text" placeholder="可选因子名称，逗号分隔">
<button id="runStrategy">生成策略信号</button>
<pre id="signalResult">填写日期和股票代码后运行</pre>
</section>
<section class="panel">
<h2>因子计算（原始值/方向调整值）</h2>
<input id="factorDate" type="date" aria-label="因子日期">
<input id="factorCodes" type="text" placeholder="股票代码，逗号分隔">
<input id="factorNames" type="text" placeholder="因子名称，逗号分隔">
<button id="calculateFactors">计算因子</button>
<pre id="factorResult">填写日期、股票代码和因子名称</pre>
</section>
<section class="panel">
<h2>历史模型训练与智能选股</h2>
<div class="grid">
<div><label>训练开始日期</label><br><input id="modelStart" type="date" value="2020-01-01"></div>
<div><label>训练结束日期</label><br><input id="modelEnd" type="date"></div>
<div><label>预测周期（交易日）</label><br><select id="modelHorizon"><option value="5">5 日</option><option value="10">10 日</option><option value="20">20 日</option></select></div>
</div>
<button id="trainModel">训练/更新模型</button>
<button id="loadPredictions">刷新上涨概率排名</button>
<pre id="modelSummary">尚未读取模型</pre>
<div class="scroll"><table><thead><tr><th>排名</th><th>代码</th><th>名称</th><th>上涨概率</th><th>预测周期</th><th>风险波动</th><th>风险等级</th></tr></thead><tbody id="predictionRows"><tr><td colspan="7">训练模型后加载</td></tr></tbody></table></div>
<div class="muted">概率目标：未来指定交易日收盘价高于当前收盘价。模型结果为研究估计，不构成收益保证，未扣除交易成本。</div>
</section>
<section class="panel">
<h2>个股技术指标</h2>
<input id="indicatorCode" placeholder="股票代码，例如 600000">
<button id="loadIndicators">分析个股指标</button>
<pre id="indicatorResult">输入股票代码后查看指标</pre>
</section>
</main>
<script>
const el=id=>document.getElementById(id);
async function request(path){const key=el("key").value;const r=await fetch(path,{headers:{"X-API-Key":key}});if(!r.ok)throw new Error((await r.text()).slice(0,240));return r.json()}
async function post(path,payload){const r=await fetch(path,{method:"POST",headers:{"X-API-Key":el("key").value,"Content-Type":"application/json"},body:JSON.stringify(payload)});if(!r.ok)throw new Error((await r.text()).slice(0,400));return r.json()}
function csv(id){return el(id).value.split(",").map(x=>x.trim()).filter(Boolean)}
function cell(row,value){const td=document.createElement("td");td.textContent=value??"";row.appendChild(td)}
function formatBytes(value){if(value===null||value===undefined)return "未知";const units=["B","KB","MB","GB","TB"];let size=value,index=0;while(size>=1024&&index<units.length-1){size/=1024;index++}return size.toFixed(index?1:0)+" "+units[index]}
async function refresh(){
 el("message").textContent="正在连接…";el("message").className="muted";
 try{
  const [stocks,tasks,strategies,factors,sources,runs,experiments,batches,quality,latest,system,valuation]=await Promise.all([
   request("/api/v1/stocks?page=1&page_size=20"+(el("stockQuery").value.trim()?"&q="+encodeURIComponent(el("stockQuery").value.trim()):"")),
   request("/api/v1/collect/tasks?limit=20"),
   request("/api/v1/strategies"),request("/api/v1/factors"),
   request("/api/v1/data-sources"),request("/api/v1/backtests/runs?limit=20"),
   request("/api/v1/backtests/experiments?limit=20"),
   request("/api/v1/backtests/optimization-batches?limit=20"),
   request("/api/v1/data-quality?status=failed&limit=50"),
   request("/api/v1/market/latest-date"),
   request("/api/v1/system/status"),
   request("/api/v1/market/valuation-coverage?limit=120")]);
  el("stocks").textContent=stocks.total.toLocaleString();el("tasks").textContent=tasks.items.length;
  el("sources").textContent=sources.items.length;el("runs").textContent=runs.items.length;el("qualityFailures").textContent=quality.total;
  el("latestDate").textContent=latest.latest_trade_date||"无数据";
  el("runtimeStatus").textContent="DB "+(system.database.dialect||"unknown");
  el("runtimeDetail").textContent="数据库连接正常 · 调度器 "+(system.scheduler.configured?"已配置":"未配置")+" · Python "+system.runtime.python_version;
  el("valuationCoverage").textContent=valuation.days_available.toLocaleString()+" 个交易日";
  el("valuationDetail").textContent="最新 "+(valuation.latest_returned_date||"尚未回填")+" · 展示 "+valuation.days_returned+" 日"+(valuation.truncated?"（结果已截断）":"");
  if(latest.latest_trade_date){if(!el("signalDate").value)el("signalDate").value=latest.latest_trade_date;if(!el("factorDate").value)el("factorDate").value=latest.latest_trade_date;}
  const sr=el("stockRows");sr.replaceChildren();
  for(const item of stocks.items){const tr=document.createElement("tr");[item.code,item.name,item.market,item.board,item.listing_status].forEach(v=>cell(tr,v));sr.appendChild(tr)}
  const tr=el("taskRows");tr.replaceChildren();
  for(const item of tasks.items){const row=document.createElement("tr");[item.id,item.task_type,item.source,item.status,item.success_count,item.failed_count,item.error_message].forEach(v=>cell(row,v));tr.appendChild(row)}
  const br=el("batchRows");br.replaceChildren();
  for(const item of batches.items){const row=document.createElement("tr");[item.batch_id,item.experiment_id,item.method,item.registration_status,JSON.stringify(item.summary||{})].forEach(v=>cell(row,v));br.appendChild(row)}
  const qr=el("qualityRows");qr.replaceChildren();
  for(const item of quality.items){const row=document.createElement("tr");[item.code,item.trade_date,item.source,item.quality_status,(item.issues||[]).join("; ")].forEach(v=>cell(row,v));qr.appendChild(row)}
  const dr=el("sourceRows");dr.replaceChildren();
  for(const item of sources.items){const row=document.createElement("tr");[item.source,item.provider,item.enabled?"是":"否",item.status,item.last_success_at].forEach(v=>cell(row,v));dr.appendChild(row)}
  const rr=el("runRows");rr.replaceChildren();
  for(const item of runs.items){
   const row=document.createElement("tr");
   [item.run_id,item.strategy_name,item.status,item.total_return,item.max_drawdown,item.sharpe_ratio,item.trade_count].forEach(v=>cell(row,v));
   const action=document.createElement("td");const button=document.createElement("button");button.type="button";button.textContent="查看";
   button.addEventListener("click",async()=>{try{const detail=await request("/api/v1/backtests/runs/"+encodeURIComponent(item.run_id));el("runDetail").textContent=JSON.stringify(detail,null,2)}catch(e){el("runDetail").textContent=e.message}});
   action.appendChild(button);row.appendChild(action);rr.appendChild(row)
  }
  el("catalog").textContent="已登记策略 "+strategies.items.length+" 个；因子 "+factors.items.length+" 个；实验 "+experiments.items.length+" 个；优化批次 "+batches.items.length+" 个。";
  const selector=el("strategySelect");const selected=selector.value;selector.replaceChildren();
  for(const strategy of strategies.items){const option=document.createElement("option");option.value=strategy.name;option.textContent=strategy.name+" · "+strategy.category;selector.appendChild(option)}
  if(strategies.items.some(item=>item.name===selected))selector.value=selected;
  el("message").textContent="数据已刷新";el("message").className="muted";
 }catch(e){el("message").textContent=e.message;el("message").className="error"}
}
async function runStrategy(){
 try{
  const codes=csv("signalCodes");const factors=csv("signalFactors");
  if(!el("strategySelect").value||!el("signalDate").value||!codes.length)throw new Error("请先选择策略、信号日期并填写股票代码");
  const payload={strategy_name:el("strategySelect").value,signal_date:el("signalDate").value,execute_date:el("executeDate").value||null,codes,factors,lookback_days:365,apply_risk_filter:true};
  const result=await post("/api/v1/strategies/run",payload);
  el("signalResult").textContent=JSON.stringify(result,null,2);
 }catch(e){el("signalResult").textContent=e.message}
}
async function calculateFactors(){
 try{
  const codes=csv("factorCodes");const factors=csv("factorNames");
  if(!el("factorDate").value||!codes.length||!factors.length)throw new Error("请填写因子日期、股票代码和因子名称");
  const result=await post("/api/v1/analysis/factors/calculate",{codes,factors,signal_date:el("factorDate").value,lookback_days:365});
  el("factorResult").textContent=JSON.stringify(result,null,2);
 }catch(e){el("factorResult").textContent=e.message}
}
async function trainModel(){
 try{
  if(!el("modelEnd").value)throw new Error("请选择训练结束日期");
  el("modelSummary").textContent="正在训练，请稍候…";
  const result=await post("/api/v1/models/train",{start_date:el("modelStart").value,end_date:el("modelEnd").value,horizon:Number(el("modelHorizon").value),source:"baostock",adjust_type:"qfq"});
  el("modelSummary").textContent=JSON.stringify(result,null,2);
  await loadPredictions();
 }catch(e){el("modelSummary").textContent=e.message}
}
async function loadPredictions(){
 try{
  const result=await request("/api/v1/predictions?limit=50");
  const body=el("predictionRows");body.replaceChildren();
  result.items.forEach((item,index)=>{
   const row=document.createElement("tr");
   [index+1,item.code,item.name,(item.up_probability*100).toFixed(1)+"%",item.horizon+" 日",(item.risk_volatility_20d*100).toFixed(2)+"%",item.risk_level].forEach(v=>cell(row,v));
   body.appendChild(row);
  });
  el("modelSummary").textContent=JSON.stringify({model_version:result.model_version,target:result.target,note:result.note,count:result.items.length},null,2);
 }catch(e){el("modelSummary").textContent=e.message}
}
async function loadIndicators(){
 try{
  const code=el("indicatorCode").value.trim();if(!code)throw new Error("请填写股票代码");
  const result=await request("/api/v1/stocks/"+encodeURIComponent(code)+"/indicators");
  el("indicatorResult").textContent=JSON.stringify({code:result.code,trade_date:result.trade_date,indicators:result.indicators},null,2);
 }catch(e){el("indicatorResult").textContent=e.message}
}
async function health(){
 try{await fetch("/health/live").then(r=>{if(!r.ok)throw Error();});el("live").textContent="正常"}catch{el("live").textContent="异常"}
 try{await fetch("/health/ready").then(r=>{if(!r.ok)throw Error();});el("ready").textContent="正常"}catch{el("ready").textContent="不可用"}
}
el("connect").addEventListener("click",refresh);el("searchStocks").addEventListener("click",refresh);el("runStrategy").addEventListener("click",runStrategy);el("calculateFactors").addEventListener("click",calculateFactors);el("trainModel").addEventListener("click",trainModel);el("loadPredictions").addEventListener("click",loadPredictions);el("loadIndicators").addEventListener("click",loadIndicators);health();
</script></body></html>"""


from ashare.data.workspace_layout_api import build_router as build_workspace_layout_router
app.include_router(build_workspace_layout_router(require_user_or_api_key))


if __name__ == "__main__":
    import uvicorn

    # Pass the already-imported ASGI app object. Importing the module again
    # by string would execute its module-level Prometheus metric declarations
    # twice when launched with python -m ashare.web.
    uvicorn.run(
        app,
        host=os.getenv("STOCK1_API_HOST", "127.0.0.1"),
        port=int(os.getenv("STOCK1_API_PORT", "8000")),
        reload=False,
        access_log=False,
        log_level=os.getenv("STOCK1_LOG_LEVEL", "info").lower(),
        timeout_keep_alive=5,
        timeout_graceful_shutdown=30,
    )
