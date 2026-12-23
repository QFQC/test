from __future__ import annotations

import json
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import ashare.web as web
from ashare.database import Stock, SessionLocal, create_database_engine


API_KEY = "test-only-key-with-at-least-32-random-bytes"


def test_business_api_requires_valid_api_key(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)

    missing = client.get("/api/v1/stocks")
    invalid = client.get(
        "/api/v1/stocks",
        headers={"X-API-Key": "incorrect-key-with-at-least-32-bytes"},
    )
    valid = client.get(
        "/api/v1/stocks",
        headers={"X-API-Key": API_KEY},
    )

    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert valid.status_code == 200
    assert "items" in valid.json()


def test_metrics_requires_api_key(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)

    assert client.get("/metrics").status_code == 401

    response = client.get("/metrics", headers={"X-API-Key": API_KEY})
    assert response.status_code == 200
    assert "stock1_http_requests_total" in response.text
    assert response.headers["cache-control"] == "no-store"


def test_short_or_missing_api_key_fails_closed(monkeypatch):
    client = TestClient(web.app)

    monkeypatch.delenv("STOCK1_API_KEY", raising=False)
    missing = client.get("/api/v1/stocks", headers={"X-API-Key": API_KEY})
    assert missing.status_code == 503

    monkeypatch.setenv("STOCK1_API_KEY", "too-short")
    short = client.get(
        "/api/v1/stocks",
        headers={"X-API-Key": "too-short"},
    )
    assert short.status_code == 503


def test_liveness_and_dashboard_are_available_without_business_api_key(
    monkeypatch,
):
    monkeypatch.delenv("STOCK1_API_KEY", raising=False)
    client = TestClient(web.app)

    live = client.get("/health/live")
    dashboard = client.get("/")

    assert live.status_code == 200
    assert live.json() == {"status": "ok"}
    assert dashboard.status_code == 200
    assert "Stock1 账户登录" in dashboard.text
    assert "/register" in dashboard.text
    assert "/forgot-password" in dashboard.text


def test_json_safe_normalizes_non_finite_values():
    import math

    result = web._json_safe({
        "valid": 1.25,
        "nan": float("nan"),
        "positive_infinity": float("inf"),
        "negative_infinity": float("-inf"),
        "nested": [float("nan"), 3],
    })

    assert result["valid"] == 1.25
    assert result["nan"] is None
    assert result["positive_infinity"] is None
    assert result["negative_infinity"] is None
    assert result["nested"] == [None, 3]
    assert math.isfinite(result["valid"])



def test_application_startup_allows_browser_accounts_without_api_key(monkeypatch):
    monkeypatch.delenv("STOCK1_API_KEY", raising=False)
    monkeypatch.setattr(web, "assert_schema_migrated", lambda _engine: {"migration_count": 0})

    with TestClient(web.app) as client:
        response = client.get("/health/ready")
        assert response.status_code == 200
        assert response.json()["status"] == "ready"


def test_readiness_checks_mysql_foreign_key_enforcement(monkeypatch):
    from types import SimpleNamespace

    class Result:
        def scalar_one(self):
            return 1

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement):
            return Result()

        def exec_driver_sql(self, statement):
            assert statement == "SELECT @@foreign_key_checks"
            return Result()

    class Engine:
        dialect = SimpleNamespace(name="mysql")

        def connect(self):
            return Connection()

    monkeypatch.setattr(web, "engine", Engine())
    monkeypatch.setattr(
        web, "assert_schema_migrated", lambda _engine: {"migration_count": 12}
    )

    result = web.readiness()

    assert result["status"] == "ready"
    assert result["database_dialect"] == "mysql"
    assert result["mysql_foreign_key_checks"] is True
    assert result["migration_count"] == 12


def test_readiness_fails_closed_when_migrations_are_unavailable(monkeypatch):
    def reject_database(_engine):
        raise RuntimeError("migration registry missing")

    monkeypatch.setattr(web, "assert_schema_migrated", reject_database)
    response = TestClient(web.app).get("/health/ready")

    assert response.status_code == 503
    assert response.json()["detail"] == "database_unavailable: RuntimeError"



def test_api_response_includes_security_headers_and_no_store(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    response = TestClient(web.app).get(
        "/api/v1/stocks",
        headers={"X-API-Key": API_KEY},
    )

    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"


def test_api_rejects_oversized_chunked_body_without_content_length(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)
    chunks = iter([
        b'{"codes":["sh600000"],"factors":["momentum_20"],"signal_date":"2026-12-16","padding":"',
        b"x" * (web.MAX_API_CONTENT_LENGTH + 1),
        b'"}',
    ])

    response = client.post(
        "/api/v1/analysis/factors/calculate",
        headers={
            "X-API-Key": API_KEY,
            "Transfer-Encoding": "chunked",
            "Content-Type": "application/json",
        },
        content=chunks,
    )

    assert response.status_code == 413


def test_api_rejects_oversized_and_invalid_content_length(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)

    oversized = client.get(
        "/api/v1/stocks",
        headers={"Content-Length": str(web.MAX_API_CONTENT_LENGTH + 1)},
    )
    invalid = client.get(
        "/api/v1/stocks",
        headers={"Content-Length": "not-a-number"},
    )

    assert oversized.status_code == 413
    assert invalid.status_code == 400



def test_factor_api_excludes_stale_symbols(monkeypatch):
    signal_date = pd.Timestamp("2026-12-16").date()
    market = pd.DataFrame([
        {"code": "sh600000", "trade_date": signal_date, "close": 10.0},
        {"code": "sz000001", "trade_date": pd.Timestamp("2026-12-15").date(), "close": 20.0},
    ])
    monkeypatch.setattr(
        web,
        "_load_market_frame",
        lambda *args: (["sh600000", "sz000001"], market.copy()),
    )
    monkeypatch.setattr(
        web,
        "_calculate_factor_frame",
        lambda frame, factors: frame.assign(momentum_20=1.5),
    )

    response = web.calculate_factor_api(web.FactorCalculationRequest(
        codes=["sh600000", "sz000001"],
        factors=["momentum_20"],
        signal_date=signal_date,
    ))

    assert [item["code"] for item in response["items"]] == ["sh600000"]
    assert response["excluded_stale_codes"] == ["sz000001"]
    assert response["data_coverage"] == {"sh600000": "2026-12-16"}
    assert response["data_coverage_summary"] == {
        "requested_symbols": 2,
        "included_symbols": 1,
        "excluded_symbols": 1,
        "coverage_rate": 0.5,
        "excluded_codes": ["sz000001"],
    }


def test_factor_api_rejects_when_all_symbols_are_stale(monkeypatch):
    signal_date = pd.Timestamp("2026-12-16").date()
    market = pd.DataFrame([
        {"code": "sh600000", "trade_date": pd.Timestamp("2026-12-15").date(), "close": 10.0},
    ])
    monkeypatch.setattr(
        web,
        "_load_market_frame",
        lambda *args: (["sh600000"], market.copy()),
    )

    with pytest.raises(web.HTTPException) as error:
        web.calculate_factor_api(web.FactorCalculationRequest(
            codes=["sh600000"],
            factors=["momentum_20"],
            signal_date=signal_date,
        ))

    assert error.value.status_code == 422
    assert error.value.detail["stale_or_missing_codes"] == ["sh600000"]





def test_system_status_reports_storage_without_exposing_database_path(
    monkeypatch, tmp_path
):
    database = tmp_path / "status.db"
    engine = create_database_engine(database)
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE status_probe (id INTEGER)")
        connection.exec_driver_sql("INSERT INTO status_probe VALUES (1)")

    monkeypatch.setattr(web, "engine", engine)
    monkeypatch.setenv("STOCK1_SCHEDULER_ENABLED", "true")
    monkeypatch.delenv("STOCK1_BACKUP_EXPORT_DIR", raising=False)

    try:
        result = web.system_status()
    finally:
        engine.dispose()

    assert result["service"]["name"] == "stock1"
    assert result["database"]["available"] is True
    assert result["database"]["dialect"] == "sqlite"
    assert result["scheduler"]["configured"] is True
    assert "backup" not in result
    assert "backup_export_configured" not in result["scheduler"]
    assert str(database) not in str(result)

def test_market_frame_preserves_historical_st_flag_without_current_name_override(
    monkeypatch,
):
    from datetime import date

    session = SessionLocal()
    try:
        session.add(Stock(
            code="sh600000",
            name="ST old current name",
            market="sh",
            industry="bank",
            board="沪市主板",
            listing_status="listed",
            source="baostock",
        ))
        session.commit()
    finally:
        session.close()

    captured = {}

    def fake_get_daily_bars(*args, **kwargs):
        captured.update(kwargs)
        return pd.DataFrame([{
            "code": "sh600000",
            "trade_date": date(2026, 12, 16),
            "close": 10.0,
            "pe_ttm": 8.0,
            "is_st": 0,
        }])

    monkeypatch.setattr(web, "get_daily_bars", fake_get_daily_bars)

    codes, market = web._load_market_frame(
        ["sh600000"],
        date(2026, 12, 16),
        365,
        "baostock",
        "qfq",
    )

    assert codes == ["sh600000"]
    assert captured["exclude_failed_quality"] is True
    assert market.loc[0, "is_st"] == 0
    assert "is_st_x" not in market.columns
    assert "is_st_y" not in market.columns


def test_factor_catalog_includes_point_in_time_market_valuation_factors():
    names = {
        item["name"] for item in web.list_factors(category=None)["items"]
    }

    assert {
        "market_pe_ttm",
        "market_pb_mrq",
        "market_ps_ttm",
        "market_pcf_ncf_ttm",
        "market_is_st",
    }.issubset(names)



def test_valuation_coverage_reports_only_unadjusted_snapshot_dates():
    from datetime import date

    session = SessionLocal()
    try:
        session.add_all([
            web.DailyBar(
                code="sh600000", trade_date=date(2026, 12, 15),
                open=10, high=11, low=9, close=10, volume=100, amount=1000,
                pe_ttm=8.0, source="baostock", adjust_type="none",
            ),
            web.DailyBar(
                code="sz000001", trade_date=date(2026, 12, 15),
                open=20, high=21, low=19, close=20, volume=200, amount=4000,
                pb_mrq=1.5, source="baostock", adjust_type="none",
            ),
            web.DailyBar(
                code="sh600000", trade_date=date(2026, 12, 16),
                open=10, high=11, low=9, close=10, volume=100, amount=1000,
                source="baostock", adjust_type="qfq",
            ),
        ])
        session.commit()
    finally:
        session.close()

    result = web.valuation_snapshot_coverage(limit=10)

    assert result["days_available"] == 1
    assert result["latest_returned_date"] == "2026-12-15"
    assert result["items"] == [
        {"trade_date": "2026-12-15", "row_count": 2}
    ]


def test_valuation_coverage_rejects_reversed_date_range():
    from datetime import date

    with pytest.raises(web.HTTPException) as error:
        web.valuation_snapshot_coverage(
            start_date=date(2026, 12, 16),
            end_date=date(2026, 12, 15),
        )
    assert error.value.status_code == 422



def test_every_business_api_route_declares_api_key_dependency():
    """Fail closed if a future /api/v1 route is added without authentication."""
    from fastapi.routing import APIRoute

    business_routes = [
        route
        for route in web.app.routes
        if isinstance(route, APIRoute)
        and route.path.startswith("/api/v1/")
    ]

    assert business_routes, "business API route inventory must not be empty"

    def dependency_calls(dependant):
        calls = set()
        for dependency in dependant.dependencies:
            calls.add(dependency.call)
            calls.update(dependency_calls(dependency))
        return calls

    public_account_routes = {
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/logout",
        "/api/v1/auth/request-password-reset",
        "/api/v1/auth/reset-password",
    }
    accepted_auth = {web.require_api_key, web.require_user_or_api_key, web._current_user}
    unprotected = [
        route.path
        for route in business_routes
        if route.path not in public_account_routes
        and not (accepted_auth & dependency_calls(route.dependant))
    ]

    assert unprotected == []


def test_only_explicit_health_and_dashboard_routes_are_public():
    """Keep public unauthenticated routes intentionally small and reviewable."""
    from fastapi.routing import APIRoute

    protected_dependencies = {web.require_api_key, web.require_user_or_api_key, web._current_user}
    public_routes = {
        route.path
        for route in web.app.routes
        if isinstance(route, APIRoute)
        and route.path not in {"/api/docs", "/api/redoc", "/openapi.json"}
        and not protected_dependencies.intersection(
            dependency.call for dependency in route.dependant.dependencies
        )
    }

    assert public_routes == {
        "/", "/health/live", "/health/ready",
        "/login", "/register", "/forgot-password", "/reset-password",
        "/paper",
        "/api/v1/auth/register", "/api/v1/auth/login", "/api/v1/auth/logout",
        "/api/v1/auth/request-password-reset", "/api/v1/auth/reset-password",
    }



def test_request_id_is_validated_and_returned(monkeypatch):
    monkeypatch.delenv("STOCK1_API_KEY", raising=False)
    client = TestClient(web.app)

    accepted = client.get(
        "/health/live",
        headers={"X-Request-ID": "ops-check_20261218.1"},
    )
    rejected = client.get(
        "/health/live",
        headers={"X-Request-ID": "bad request id"},
    )

    assert accepted.status_code == 200
    assert accepted.headers["x-request-id"] == "ops-check_20261218.1"
    assert rejected.status_code == 200
    assert rejected.headers["x-request-id"] != "bad request id"
    assert len(rejected.headers["x-request-id"]) == 32


def test_api_rejects_invalid_or_oversized_content_length_before_body_read(
    monkeypatch,
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)

    invalid = client.post(
        "/api/v1/analysis/factors/calculate",
        headers={
            "X-API-Key": API_KEY,
            "Content-Type": "application/json",
            "Content-Length": "not-a-number",
        },
        content=b"{}",
    )
    oversized = client.post(
        "/api/v1/analysis/factors/calculate",
        headers={
            "X-API-Key": API_KEY,
            "Content-Type": "application/json",
            "Content-Length": str(web.MAX_API_CONTENT_LENGTH + 1),
        },
        content=b"{}",
    )

    assert invalid.status_code == 400
    assert oversized.status_code == 413
    assert "x-request-id" in invalid.headers
    assert "x-request-id" in oversized.headers



@pytest.mark.parametrize(
    ("headers", "expected_status"),
    [
        ({"Content-Length": str(web.MAX_API_CONTENT_LENGTH + 1)}, 413),
        ({"Content-Length": "invalid"}, 400),
    ],
)
def test_early_request_rejections_keep_security_headers_and_no_store(
    monkeypatch, headers, expected_status
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    response = TestClient(web.app).get(
        "/api/v1/stocks",
        headers=headers,
    )

    assert response.status_code == expected_status
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"



def test_system_status_endpoint_requires_api_key_and_hides_storage_path(
    monkeypatch, tmp_path
):
    database = tmp_path / "private-status.db"
    engine = create_database_engine(database)
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE status_probe (id INTEGER)")
        connection.exec_driver_sql("INSERT INTO status_probe VALUES (1)")

    monkeypatch.setattr(web, "engine", engine)
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)
    try:
        unauthorized = client.get("/api/v1/system/status")
        authorized = client.get(
            "/api/v1/system/status",
            headers={"X-API-Key": API_KEY},
        )
    finally:
        engine.dispose()

    assert unauthorized.status_code == 401
    assert authorized.status_code == 200
    assert authorized.json()["database"]["available"] is True
    assert str(database) not in authorized.text







def test_strategy_api_coverage_summary_counts_excluded_stale_symbols(monkeypatch):
    from ashare.strategies.strategy_models import StrategyResult
    from ashare.strategies import strategy_service

    signal_date = pd.Timestamp("2026-12-16").date()
    market = pd.DataFrame([
        {"code": "sh600000", "trade_date": signal_date, "close": 10.0},
        {"code": "sz000001", "trade_date": pd.Timestamp("2026-12-15").date(), "close": 20.0},
    ])
    monkeypatch.setattr(
        web,
        "_load_market_frame",
        lambda *args: (["sh600000", "sz000001"], market.copy()),
    )
    from importlib import import_module
    strategy_registry_module = import_module("ashare.strategies.strategy_registry")
    monkeypatch.setattr(
        strategy_registry_module.strategy_registry, "contains", lambda name: True
    )
    monkeypatch.setattr(
        strategy_service,
        "run_strategy",
        lambda **kwargs: StrategyResult(
            strategy_name="coverage-test",
            signal_date=signal_date,
        ),
    )

    response = web.run_strategy_api(web.StrategyRunRequest(
        strategy_name="coverage-test",
        codes=["sh600000", "sz000001"],
        signal_date=signal_date,
        apply_risk_filter=False,
    ))

    assert response["data_coverage_summary"] == {
        "requested_symbols": 2,
        "included_symbols": 1,
        "excluded_symbols": 1,
        "coverage_rate": 0.5,
        "excluded_codes": ["sz000001"],
    }



def test_request_middleware_logs_exception_type_without_traceback(monkeypatch):
    secret_detail = "postgresql://operator:super-secret@db.internal/private"
    logged = []

    async def fail_request():
        raise RuntimeError(secret_detail)

    test_path = "/_test/request-log-redaction"
    web.app.add_api_route(test_path, fail_request, methods=["GET"])
    test_route = next(
        route for route in web.app.router.routes
        if getattr(route, "path", None) == test_path
    )
    monkeypatch.setattr(
        web.logger, "error",
        lambda message, extra=None: logged.append((message, extra or {})),
    )
    monkeypatch.setattr(
        web.logger, "exception",
        lambda *args, **kwargs: pytest.fail("request middleware must not log tracebacks"),
    )

    try:
        client = TestClient(web.app, raise_server_exceptions=False)
        response = client.get(test_path)
    finally:
        web.app.router.routes.remove(test_route)

    assert response.status_code == 500
    request_failures = [extra for message, extra in logged if message == "request_failed"]
    assert len(request_failures) == 1
    assert request_failures[0]["exception_type"] == "RuntimeError"
    assert secret_detail not in repr(logged)
    assert "super-secret" not in repr(logged)
    assert "db.internal" not in repr(logged)


def test_heavy_research_routes_require_bounded_compute_slot():
    guarded_paths = {
        "/api/v1/analysis/factors/calculate",
        "/api/v1/strategies/run",
    }
    routes = {
        route.path: route
        for route in web.app.routes
        if getattr(route, "path", None) in guarded_paths
    }

    assert set(routes) == guarded_paths
    for route in routes.values():
        dependency_calls = {
            dependency.call for dependency in route.dependant.dependencies
        }
        assert web.require_user_or_api_key in dependency_calls
        assert web.require_compute_slot in dependency_calls


def test_compute_slot_rejects_concurrent_heavy_request_and_releases():
    first = web.require_compute_slot()
    next(first)
    second = web.require_compute_slot()
    with pytest.raises(web.HTTPException) as rejected:
        next(second)

    assert rejected.value.status_code == 503
    assert rejected.value.headers["Retry-After"] == "5"

    first.close()
    third = web.require_compute_slot()
    next(third)
    third.close()


def test_dashboard_runtime_panel_does_not_expose_application_backup_controls():
    assert "system.backup.latest_export" not in web.DASHBOARD_HTML
    assert "local_backup_capacity_status" not in web.DASHBOARD_HTML
    assert "export_capacity_status" not in web.DASHBOARD_HTML

def test_backtest_execution_api_requires_authentication_and_task_store(
    monkeypatch, tmp_path,
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.delenv("STOCK1_TASK_STORE_DIR", raising=False)
    client = TestClient(web.app)
    payload = {
        "start_date": "2024-01-01",
        "end_date": "2024-12-31",
        "strategy_name": "momentum",
        "codes": ["sh600000"],
    }

    assert client.post("/api/v1/backtests/runs", json=payload).status_code == 401
    unavailable = client.post(
        "/api/v1/backtests/runs",
        headers={"X-API-Key": API_KEY},
        json=payload,
    )
    assert unavailable.status_code == 503


def test_backtest_execution_api_validates_and_registers_run(
    monkeypatch, tmp_path,
):
    from types import SimpleNamespace

    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    captured = {}

    def fake_run_backtest_service(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            metadata={"run_id": "run-123"},
            strategy_name=kwargs["config"].strategy_name,
            start_date=kwargs["config"].start_date,
            end_date=kwargs["config"].end_date,
            initial_cash=kwargs["config"].initial_cash,
            final_equity=1_050_000.0,
            total_return=0.05,
            annualized_return=0.05,
            max_drawdown=-0.02,
            sharpe_ratio=1.2,
            win_rate=0.6,
            trades=[{}, {}, {}],
            warnings=[],
        )

    monkeypatch.setattr(
        "ashare.backtest.service.run_backtest_service",
        fake_run_backtest_service,
        raising=False,
    )
    client = TestClient(web.app)
    response = client.post(
        "/api/v1/backtests/runs",
        headers={"X-API-Key": API_KEY},
        json={
            "start_date": "2024-01-01",
            "end_date": "2024-12-31",
            "strategy_name": "momentum",
            "codes": ["sh600000"],
            "initial_cash": 2_000_000,
            "experiment_id": "exp-1",
            "tags": ["smoke"],
        },
    )

    assert response.status_code == 200
    assert response.json()["run_id"] == "run-123"
    assert response.json()["status"] == "completed"
    assert captured["task_store_dir"] == str(tmp_path)
    assert captured["experiment_id"] == "exp-1"
    assert captured["config"].codes == ["sh600000"]
    assert captured["config"].initial_cash == 2_000_000
    assert captured["checkpoint_every"] == 5
    assert captured["run_id"]
    assert str(captured["checkpoint_path"]).startswith(str(tmp_path / "checkpoints"))


def test_backtest_execution_api_rejects_invalid_ranges_and_duplicate_codes(
    monkeypatch, tmp_path,
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    client = TestClient(web.app)
    headers = {"X-API-Key": API_KEY}

    invalid_range = client.post(
        "/api/v1/backtests/runs",
        headers=headers,
        json={
            "start_date": "2025-01-01",
            "end_date": "2024-01-01",
            "strategy_name": "momentum",
            "codes": ["sh600000"],
        },
    )
    duplicate_codes = client.post(
        "/api/v1/backtests/runs",
        headers=headers,
        json={
            "start_date": "2024-01-01",
            "end_date": "2024-12-31",
            "strategy_name": "momentum",
            "codes": ["sh600000", "sh600000"],
        },
    )

    assert invalid_range.status_code == 422
    assert duplicate_codes.status_code == 422



def test_multi_strategy_backtest_api_executes_shared_account_run(
    monkeypatch, tmp_path,
):
    from types import SimpleNamespace

    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    captured = {}

    def fake_multi_service(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            metadata={"run_id": "multi-run-1"},
            start_date=kwargs["config"].start_date,
            end_date=kwargs["config"].end_date,
            initial_cash=kwargs["config"].initial_cash,
            final_equity=1_080_000.0,
            total_return=0.08,
            annualized_return=0.08,
            max_drawdown=-0.03,
            sharpe_ratio=1.4,
            win_rate=0.62,
            trades=[{}, {}, {}, {}],
            warnings=[],
        )

    monkeypatch.setattr(
        "ashare.backtest.service.run_multi_strategy_backtest_service",
        fake_multi_service,
        raising=False,
    )
    response = TestClient(web.app).post(
        "/api/v1/backtests/multi-strategy-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "backtest": {
                "start_date": "2024-01-01",
                "end_date": "2024-12-31",
                "strategy_name": "ignored-base-name",
                "codes": ["sh600000"],
                "initial_cash": 3_000_000,
            },
            "strategies": [
                {"name": "momentum", "weight": 0.6},
                {"name": "value", "weight": 0.4, "stock_pool": ["sh600000"]},
            ],
            "conflict_policy": "sell_wins",
            "allocation_mode": "fixed_weight",
            "experiment_id": "multi-exp",
        },
    )

    assert response.status_code == 200
    assert response.json()["run_id"] == "multi-run-1"
    assert response.json()["strategies"] == ["momentum", "value"]
    assert response.json()["trade_count"] == 4
    assert captured["task_store_dir"] == str(tmp_path)
    assert captured["config"].strategy_name == "momentum"
    assert len(captured["multi_strategy_config"].strategies) == 2
    assert captured["checkpoint_every"] == 5
    assert captured["run_id"]
    assert str(captured["checkpoint_path"]).startswith(str(tmp_path / "checkpoints"))


def test_multi_strategy_backtest_api_rejects_single_strategy(
    monkeypatch, tmp_path,
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    response = TestClient(web.app).post(
        "/api/v1/backtests/multi-strategy-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "backtest": {
                "start_date": "2024-01-01",
                "end_date": "2024-12-31",
                "strategy_name": "momentum",
            },
            "strategies": [{"name": "momentum"}],
        },
    )
    assert response.status_code == 422


def test_backtest_checkpoint_allocator_rejects_symlink_directory(tmp_path):
    task_store = tmp_path / "task-store"
    task_store.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (task_store / "checkpoints").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="符号链接"):
        web._allocate_backtest_artifacts(str(task_store))



def test_backtest_resume_api_requires_failed_run_and_safe_checkpoint(
    monkeypatch, tmp_path,
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))

    class FakeRegistry:
        def __init__(self, root):
            assert root == tmp_path.resolve()

        def get_run(self, run_id):
            return {
                "run_id": run_id,
                "metadata": {"owner_id": "owner-1"},
                "status": "completed",
                "checkpoint_path": None,
                "config": {"strategy_name": "momentum", "strategy_params": {}},
            }

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
        raising=False,
    )
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-1"}
    try:
        response = TestClient(web.app).post(
            "/api/v1/backtests/runs/run-123/resume",
            headers={"X-API-Key": API_KEY},
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
    assert response.status_code == 409


def test_backtest_resume_api_rejects_checkpoint_symlink(
    monkeypatch, tmp_path,
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    checkpoint_dir = tmp_path / "checkpoints"
    checkpoint_dir.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text('{"run_id":"run-123"}', encoding="utf-8")
    checkpoint = checkpoint_dir / "run-123.json"
    checkpoint.symlink_to(outside)

    class FakeRegistry:
        def __init__(self, root):
            pass

        def get_run(self, run_id):
            return {
                "run_id": run_id,
                "metadata": {"owner_id": "owner-1"},
                "status": "failed",
                "checkpoint_path": str(checkpoint),
                "config": {"strategy_name": "momentum", "strategy_params": {}},
            }

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
        raising=False,
    )
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-1"}
    try:
        response = TestClient(web.app).post(
            "/api/v1/backtests/runs/run-123/resume",
            headers={"X-API-Key": API_KEY},
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)
    assert response.status_code == 409



def test_backtest_resume_api_reconstructs_saved_config_and_resumes(
    monkeypatch, tmp_path,
):
    from datetime import date
    from types import SimpleNamespace

    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    checkpoint_dir = tmp_path / "checkpoints"
    checkpoint_dir.mkdir()
    checkpoint = checkpoint_dir / "resume-123.json"
    checkpoint.write_text('{"run_id":"resume-123"}', encoding="utf-8")
    captured = {}

    class FakeRegistry:
        def __init__(self, root):
            assert root == tmp_path.resolve()

        def get_run(self, run_id):
            return {
                "run_id": run_id,
                "metadata": {"owner_id": "owner-1"},
                "status": "failed",
                "checkpoint_path": str(checkpoint),
                "config": {
                    "start_date": "2024-01-01",
                    "end_date": "2024-12-31",
                    "strategy_name": "momentum",
                    "codes": ["sh600000"],
                },
                "experiment_id": "exp-resume",
                "tags": ["retry"],
                "notes": "resume test",
            }

    def fake_run_backtest_service(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            metadata={"run_id": "resume-123"},
            strategy_name=kwargs["config"].strategy_name,
            start_date=kwargs["config"].start_date,
            end_date=kwargs["config"].end_date,
            initial_cash=kwargs["config"].initial_cash,
            final_equity=1_010_000.0,
            total_return=0.01,
            annualized_return=0.01,
            max_drawdown=-0.01,
            sharpe_ratio=0.8,
            win_rate=0.5,
            trades=[{}],
            warnings=[],
        )

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
        raising=False,
    )
    monkeypatch.setattr(
        "ashare.backtest.service.run_backtest_service",
        fake_run_backtest_service,
        raising=False,
    )
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-1"}
    try:
        web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-1"}
        response = TestClient(web.app).post(
            "/api/v1/backtests/runs/resume-123/resume",
            headers={"X-API-Key": API_KEY},
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)

    assert response.status_code == 200
    assert response.json()["run_id"] == "resume-123"
    assert captured["config"].start_date == date(2024, 1, 1)
    assert captured["config"].codes == ["sh600000"]
    assert captured["resume_from"] == checkpoint
    assert captured["experiment_id"] == "exp-resume"
    assert captured["tags"] == ["retry"]



def test_backtest_resume_api_reconstructs_saved_multi_strategy_config(
    monkeypatch, tmp_path,
):
    from datetime import date
    from types import SimpleNamespace

    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    checkpoint_dir = tmp_path / "checkpoints"
    checkpoint_dir.mkdir()
    checkpoint = checkpoint_dir / "resume-multi-123.json"
    checkpoint.write_text('{"run_id":"resume-multi-123"}', encoding="utf-8")
    captured = {}

    class FakeRegistry:
        def __init__(self, root):
            assert root == tmp_path.resolve()

        def get_run(self, run_id):
            return {
                "run_id": run_id,
                "metadata": {"owner_id": "owner-1"},
                "status": "failed",
                "checkpoint_path": str(checkpoint),
                "config": {
                    "backtest": {
                        "start_date": "2024-01-01",
                        "end_date": "2024-12-31",
                        "strategy_name": "momentum",
                        "codes": ["sh600000"],
                    },
                    "multi_strategy": {
                        "allocation_mode": "equal_weight",
                        "conflict_policy": "weighted_vote",
                        "strategies": [
                            {"name": "momentum", "weight": 2.0,
                             "params": {"lookback": 20},
                             "stock_pool": ["sh600000"]},
                            {"name": "value", "weight": 1.0,
                             "params": {"period": 60},
                             "stock_pool": None},
                        ],
                    },
                },
                "experiment_id": "exp-multi-resume",
                "tags": ["multi", "retry"],
                "notes": "resume shared-account run",
            }

    def fake_run_multi_strategy_service(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            metadata={"run_id": "resume-multi-123"},
            strategy_name="multi_strategy",
            start_date=kwargs["config"].start_date,
            end_date=kwargs["config"].end_date,
            initial_cash=kwargs["config"].initial_cash,
            final_equity=1_020_000.0,
            total_return=0.02,
            annualized_return=0.02,
            max_drawdown=-0.01,
            sharpe_ratio=1.1,
            win_rate=0.6,
            trades=[{}, {}],
            warnings=[],
        )

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
        raising=False,
    )
    monkeypatch.setattr(
        "ashare.backtest.service.run_multi_strategy_backtest_service",
        fake_run_multi_strategy_service,
        raising=False,
    )
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-1"}
    try:
        web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-1"}
        response = TestClient(web.app).post(
            "/api/v1/backtests/runs/resume-multi-123/resume",
            headers={"X-API-Key": API_KEY},
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)

    assert response.status_code == 200
    assert response.json()["run_id"] == "resume-multi-123"
    assert response.json()["strategies"] == ["momentum", "value"]
    assert captured["config"].start_date == date(2024, 1, 1)
    assert captured["resume_from"] == checkpoint
    assert captured["resume_expected_status"] == "failed"
    assert captured["experiment_id"] == "exp-multi-resume"
    assert captured["tags"] == ["multi", "retry"]
    multi_config = captured["multi_strategy_config"]
    assert multi_config.allocation_mode == "equal_weight"
    assert multi_config.conflict_policy == "weighted_vote"
    assert [item.name for item in multi_config.strategies] == ["momentum", "value"]
    assert multi_config.strategies[0].params == {"lookback": 20}
    assert multi_config.strategies[0].stock_pool == ("sh600000",)


def test_backtest_optimization_api_registers_bounded_grid_search(
    monkeypatch, tmp_path,
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    captured = {}

    def fake_optimization(base_config, parameter_space, **kwargs):
        captured.update({
            "config": base_config,
            "parameter_space": parameter_space,
            **kwargs,
        })
        return {
            "batch": {
                "batch_id": "batch-123",
                "experiment_id": kwargs["experiment_id"] if "experiment_id" in kwargs else "exp-1",
                "method": "grid_search",
                "registration_status": "completed",
                "summary": {"total_combinations": 2, "successful_runs": 2},
            },
            "result": {
                "method": "grid_search",
                "objective": "sharpe_ratio",
                "total_combinations": 2,
                "successful_runs": 2,
                "results": [],
            },
        }

    monkeypatch.setattr(
        "ashare.backtest.optimization_service.run_registered_optimization",
        fake_optimization,
        raising=False,
    )
    response = TestClient(web.app).post(
        "/api/v1/backtests/optimization-batches",
        headers={"X-API-Key": API_KEY},
        json={
            "backtest": {
                "start_date": "2024-01-01",
                "end_date": "2024-12-31",
                "strategy_name": "momentum",
                "codes": ["sh600000"],
            },
            "experiment_id": "exp-1",
            "parameter_space": {"lookback": [10, 20]},
            "method": "grid_search",
            "max_combinations": 10,
        },
    )

    assert response.status_code == 200
    assert response.json()["batch"]["batch_id"] == "batch-123"
    assert captured["config"].codes == ["sh600000"]
    assert captured["parameter_space"] == {"lookback": [10, 20]}
    assert captured["method"] == "grid_search"
    assert captured["max_combinations"] == 10


def test_backtest_optimization_api_requires_holdout_train_end(
    monkeypatch, tmp_path,
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    response = TestClient(web.app).post(
        "/api/v1/backtests/optimization-batches",
        headers={"X-API-Key": API_KEY},
        json={
            "backtest": {
                "start_date": "2024-01-01",
                "end_date": "2024-12-31",
                "strategy_name": "momentum",
                "codes": ["sh600000"],
            },
            "experiment_id": "exp-1",
            "parameter_space": {"lookback": [10, 20]},
            "method": "holdout",
        },
    )
    assert response.status_code == 422


def test_backtest_optimization_batch_detail_is_authenticated(
    monkeypatch, tmp_path,
):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))

    class FakeRegistry:
        def __init__(self, root):
            assert str(root) == str(tmp_path)

        def get_optimization_batch(self, batch_id):
            return {
                "batch": {
                    "batch_id": batch_id,
                    "strategy_identity": {"strategy_name": "momentum"},
                },
                "result": {"results": []},
            }

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
        raising=False,
    )
    client = TestClient(web.app)
    denied = client.get("/api/v1/backtests/optimization-batches/batch-123")
    allowed = client.get(
        "/api/v1/backtests/optimization-batches/batch-123",
        headers={"X-API-Key": API_KEY},
    )
    assert denied.status_code == 401
    assert allowed.status_code == 200
    assert allowed.json()["batch"]["batch_id"] == "batch-123"


def test_paper_execution_api_passes_explicit_fee_policy(monkeypatch):
    from ashare.paper_trading import service

    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    captured = {}

    def fake_execute(trade_date, **kwargs):
        captured["trade_date"] = trade_date
        captured.update(kwargs)
        return {"processed": 0, "orders": []}

    monkeypatch.setattr(service, "execute_paper_orders_for_day", fake_execute)
    client = TestClient(web.app)
    response = client.post(
        "/api/v1/paper/executions/daily",
        headers={"X-API-Key": API_KEY},
        json={
            "trade_date": "2026-12-18",
            "bar_source": "baostock",
            "limit_source": "tushare_stk_limit",
            "commission_rate": "0.00025",
            "min_commission": "4",
            "stamp_duty_rate": "0.0005",
            "transfer_fee_rate": "0.00001",
        },
    )
    assert response.status_code == 200
    assert captured["trade_date"].isoformat() == "2026-12-18"
    assert str(captured["commission_rate"]) == "0.00025"
    assert str(captured["min_commission"]) == "4"
    assert str(captured["stamp_duty_rate"]) == "0.0005"
    assert str(captured["transfer_fee_rate"]) == "0.00001"


def test_paper_execution_api_rejects_out_of_range_fee_policy(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)
    response = client.post(
        "/api/v1/paper/executions/daily",
        headers={"X-API-Key": API_KEY},
        json={
            "trade_date": "2026-12-18",
            "bar_source": "baostock",
            "limit_source": "tushare_stk_limit",
            "commission_rate": "1",
        },
    )
    assert response.status_code == 422



def test_paper_account_reconciliation_api_requires_authentication(monkeypatch):
    from fastapi.testclient import TestClient
    import ashare.web as web

    monkeypatch.setenv("STOCK1_API_KEY", "x" * 40)
    monkeypatch.setattr(
        "ashare.paper_trading.service.reconcile_paper_account",
        lambda account_id: {
            "account_id": account_id,
            "status": "consistent",
            "discrepancy_count": 0,
            "discrepancies": [],
            "read_only": True,
        },
    )
    client = TestClient(web.app)
    assert client.get(
        "/api/v1/paper/accounts/account-123/reconciliation"
    ).status_code == 401
    response = client.get(
        "/api/v1/paper/accounts/account-123/reconciliation",
        headers={"X-API-Key": "x" * 40},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "consistent"



def test_paper_account_status_api_requires_authentication(monkeypatch):
    from fastapi.testclient import TestClient
    import ashare.web as web

    monkeypatch.setenv("STOCK1_API_KEY", "x" * 40)
    monkeypatch.setattr(
        "ashare.paper_trading.service.set_account_enabled",
        lambda account_id, enabled: {
            "id": account_id, "status": "active" if enabled else "disabled",
        },
    )
    client = TestClient(web.app)
    path = "/api/v1/paper/accounts/account-123/status"
    assert client.post(path, json={"enabled": False}).status_code == 401
    response = client.post(
        path, headers={"X-API-Key": "x" * 40}, json={"enabled": False},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "disabled"


def test_factor_catalog_is_authenticated_and_deduplicates_aliases(monkeypatch):
    from types import SimpleNamespace
    from ashare.analysis.factor_registry import factor_registry

    momentum = SimpleNamespace(
        name="momentum_20",
        category="technical",
        direction=1,
        description="20-session momentum",
        requires=("close",),
    )
    roe = SimpleNamespace(
        name="roe",
        category="fundamental",
        direction=1,
        description="Return on equity",
        requires=("roe",),
    )
    monkeypatch.setattr(
        factor_registry,
        "definitions",
        lambda: {
            "momentum_20": momentum,
            "mom20": momentum,
            "roe": roe,
        },
    )
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)

    assert client.get("/api/v1/factors").status_code == 401
    response = client.get(
        "/api/v1/factors?category=technical",
        headers={"X-API-Key": API_KEY},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 1
    assert payload["category"] == "technical"
    assert payload["items"] == [{
        "name": "momentum_20",
        "category": "technical",
        "direction": 1,
        "description": "20-session momentum",
        "requires": ["close"],
    }]


def test_strategy_catalog_is_authenticated_and_returns_sorted_metadata(monkeypatch):
    import ashare.strategies  # noqa: F401
    from ashare.strategies.strategy_registry import strategy_registry

    monkeypatch.setattr(
        strategy_registry,
        "list_strategies",
        lambda category=None: [
            {
                "name": "z_strategy",
                "description": "Z strategy",
                "category": "short",
                "default_params": {},
            },
            {
                "name": "a_strategy",
                "description": "A strategy",
                "category": "short",
                "default_params": {"window": 20},
            },
        ],
    )
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)

    assert client.get("/api/v1/strategies").status_code == 401
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-1"}
    try:
        response = client.get(
            "/api/v1/strategies?category=short",
            headers={"X-API-Key": API_KEY},
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)

    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 2
    assert payload["category"] == "short"
    assert [item["name"] for item in payload["items"]] == [
        "a_strategy", "z_strategy"
    ]


def test_paper_order_api_accepts_and_forwards_expiry_date(monkeypatch):
    from datetime import date
    import ashare.paper_trading.service as service

    captured = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {"order_id": "paper-order-expiry-api", "expires_on": kwargs["expires_on"].isoformat()}

    monkeypatch.setattr(service, "submit_limit_order", fake_submit)
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)
    payload = {
        "client_order_id": "expiry-api-001",
        "code": "sh600000",
        "side": "buy",
        "quantity": 100,
        "limit_price": "10.00",
        "expires_on": "2026-12-31",
    }

    unauthorized = client.post(
        "/api/v1/paper/accounts/account-123/orders", json=payload,
    )
    response = client.post(
        "/api/v1/paper/accounts/account-123/orders",
        headers={"X-API-Key": API_KEY},
        json=payload,
    )

    assert unauthorized.status_code == 401
    assert response.status_code == 200
    assert captured["expires_on"] == date(2026, 12, 31)
    assert response.json()["expires_on"] == "2026-12-31"


def test_paper_order_rejection_api_requires_authentication_and_forwards_reason(monkeypatch):
    import ashare.paper_trading.service as service

    captured = {}

    def fake_reject(order_id, reason):
        captured.update({"order_id": order_id, "reason": reason})
        return {
            "order_id": order_id,
            "status": "rejected",
            "reject_reason": reason,
        }

    monkeypatch.setattr(service, "reject_order", fake_reject)
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)
    path = "/api/v1/paper/orders/order-123/reject"
    payload = {"reason": "simulation risk rejection"}

    unauthorized = client.post(path, json=payload)
    response = client.post(
        path, headers={"X-API-Key": API_KEY}, json=payload,
    )

    assert unauthorized.status_code == 401
    assert response.status_code == 200
    assert captured == {
        "order_id": "order-123",
        "reason": "simulation risk rejection",
    }
    assert response.json()["status"] == "rejected"



def test_admin_password_reset_api_requires_admin_and_calls_service(monkeypatch):
    from ashare.auth import service

    captured = {}
    monkeypatch.setattr(
        service,
        "admin_reset_user_password",
        lambda **kwargs: captured.update(kwargs) or {
            "id": "user-1", "username": "alice", "email": "alice@example.test",
        },
    )
    web.app.dependency_overrides[web._current_user] = lambda: {
        "id": "admin-1", "role": "admin",
    }
    try:
        response = TestClient(web.app).post(
            "/api/v1/admin/users/reset-password",
            json={
                "target_account": "alice",
                "temporary_password": "temporary-password-123",
            },
        )
    finally:
        web.app.dependency_overrides.pop(web._current_user, None)

    assert response.status_code == 200
    assert captured == {
        "admin_user_id": "admin-1",
        "target_account": "alice",
        "temporary_password": "temporary-password-123",
    }
    assert response.json()["target"]["username"] == "alice"


def test_non_admin_cannot_call_admin_password_reset_api(monkeypatch):
    web.app.dependency_overrides[web._current_user] = lambda: {
        "id": "user-1", "role": "user",
    }
    try:
        response = TestClient(web.app).post(
            "/api/v1/admin/users/reset-password",
            json={
                "target_account": "alice",
                "temporary_password": "temporary-password-123",
            },
        )
    finally:
        web.app.dependency_overrides.pop(web._current_user, None)

    assert response.status_code == 403


def test_email_password_recovery_endpoints_are_disabled():
    client = TestClient(web.app)
    assert "联系系统管理员" in client.get("/forgot-password").text
    assert client.post(
        "/api/v1/auth/request-password-reset",
        json={"email": "alice@example.test"},
    ).status_code == 410
    assert client.post(
        "/api/v1/auth/reset-password",
        json={"token": "x" * 40, "new_password": "temporary-password-123"},
    ).status_code == 410



def test_admin_reset_page_and_action_require_admin_session():
    client = TestClient(web.app)
    page = client.get("/admin/users")
    assert page.status_code == 401

    response = client.post(
        "/api/v1/admin/users/reset-password",
        json={
            "target_account": "alice",
            "temporary_password": "temporary-password-123",
        },
    )
    assert response.status_code == 401



def test_paper_execution_request_defaults_to_free_baostock_sources():
    from datetime import date

    payload = web.PaperExecutionRequest(trade_date=date(2026, 12, 18))
    assert payload.bar_source == "baostock"
    assert payload.limit_source == "baostock_rule_v1"



def test_stock_pool_model_training_requires_an_authenticated_user_session(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)
    response = client.post(
        "/api/v1/models/stock-pool/train",
        headers={"X-API-Key": API_KEY},
        json={"codes": ["600000"], "start_date": "2020-01-01", "end_date": "2026-12-18"},
    )
    assert response.status_code == 401


def test_research_page_exposes_watchlist_backed_stock_pool_model_workflow():
    client = TestClient(web.app)
    assert client.get("/research").status_code == 401

    web.app.dependency_overrides[web._current_user] = lambda: {"id": 1, "username": "research-test"}
    try:
        page = client.get("/research")
    finally:
        web.app.dependency_overrides.pop(web._current_user, None)

    assert page.status_code == 200
    assert "poolFromWatchlist" in page.text
    assert "/api/v1/models/stock-pool/train" in page.text
    assert "/api/v1/predictions/stock-pool" in page.text
    assert "poolLifecyclePoolId" in page.text
    assert "poolLifecycleRefresh" in page.text
    assert "/api/v1/models/stock-pool/lifecycle" in page.text



def test_stock_pool_walk_forward_optimization_requires_an_authenticated_user_session(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)
    response = client.post(
        "/api/v1/models/stock-pool/optimize",
        headers={"X-API-Key": API_KEY},
        json={
            "pool_id": "a" * 16,
            "start_date": "2023-01-01",
            "end_date": "2026-12-20",
        },
    )
    assert response.status_code == 401



def test_browser_watchlist_code_normalization_supports_new_beijing_codes():
    assert web._normalize_browser_stock_code("920002") == "bj920002"


def test_stock_pool_backtest_requires_owner_session_even_with_api_key(monkeypatch):
    monkeypatch.setenv("STOCK1_API_KEY", API_KEY)
    client = TestClient(web.app)
    response = client.post(
        "/api/v1/backtests/runs",
        headers={"X-API-Key": API_KEY},
        json={
            "start_date": "2024-01-01",
            "end_date": "2024-12-31",
            "strategy_name": "ml_stock_pool",
            "strategy_params": {"pool_id": "a" * 16, "horizon": 5},
            "codes": ["sh600000"],
        },
    )
    assert response.status_code == 401


def test_stock_pool_backtest_owner_check_hides_other_users_model(monkeypatch, tmp_path):
    model_path = tmp_path / "pool-model.json"
    model_path.write_text(
        __import__("json").dumps({
            "stock_pool_id": "a" * 16,
            "owner_id": "owner-1",
            "universe_scope": "user_selected_stock_pool",
        }),
        encoding="utf-8",
    )
    from ashare.ml import api as ml_api
    monkeypatch.setattr(ml_api, "_stock_pool_model_path", lambda pool_id, horizon: model_path)

    with pytest.raises(web.HTTPException) as error:
        web._assert_stock_pool_model_access(
            "a" * 16, 5, {"id": "different-user", "role": "user"}
        )
    assert error.value.status_code == 404


def test_stock_pool_backtest_owner_check_accepts_model_owner(monkeypatch, tmp_path):
    model_path = tmp_path / "pool-model.json"
    model_path.write_text(
        __import__("json").dumps({
            "stock_pool_id": "a" * 16,
            "owner_id": "owner-1",
            "universe_scope": "user_selected_stock_pool",
        }),
        encoding="utf-8",
    )
    from ashare.ml import api as ml_api
    monkeypatch.setattr(ml_api, "_stock_pool_model_path", lambda pool_id, horizon: model_path)

    assert web._assert_stock_pool_model_access(
        "a" * 16, 5, {"id": "owner-1", "role": "user"}
    ) is None



def test_stored_single_and_multi_strategy_runs_recheck_stock_pool_ownership(monkeypatch):
    checked = []

    def record_check(pool_id, horizon, user):
        checked.append((pool_id, horizon, user))

    monkeypatch.setattr(web, "_assert_stock_pool_model_access", record_check)
    user = {"id": "owner-1"}

    web._assert_stock_pool_models_in_run_record({
        "config": {
            "strategy_name": "ml_stock_pool",
            "strategy_params": {"pool_id": "a" * 16, "horizon": 5},
        }
    }, user)
    web._assert_stock_pool_models_in_run_record({
        "config": {
            "backtest": {"strategy_name": "buy_hold", "strategy_params": {}},
            "multi_strategy": {"strategies": [
                {"name": "buy_hold", "params": {}},
                {"name": "ml_stock_pool", "params": {"pool_id": "b" * 16, "horizon": 10}},
            ]},
        }
    }, user)

    assert checked == [
        ("a" * 16, 5, user),
        ("b" * 16, 10, user),
    ]


def test_optimization_batch_ownership_identity_fails_closed_for_api_key_only(monkeypatch):
    batch = {
        "batch": {
            "strategy_identity": {
                "strategy_name": "ml_stock_pool",
                "pool_id": "c" * 16,
                "horizon": 5,
            },
            "trial_records": [],
        }
    }
    with pytest.raises(web.HTTPException) as denied:
        web._assert_stock_pool_optimization_batch_access(batch, object(), None)
    assert denied.value.status_code == 401

    checked = []
    monkeypatch.setattr(
        web, "_assert_stock_pool_model_access",
        lambda pool_id, horizon, user: checked.append((pool_id, horizon, user)),
    )
    owner = {"id": "owner-1"}
    web._assert_stock_pool_optimization_batch_access(batch, object(), owner)
    assert checked == [("c" * 16, 5, owner)]


def test_legacy_optimization_batch_without_identity_or_trials_is_hidden():
    with pytest.raises(web.HTTPException) as missing_identity:
        web._assert_stock_pool_optimization_batch_access(
            {"batch": {"batch_id": "legacy-batch", "trial_records": []}},
            object(),
            {"id": "owner-1"},
        )
    assert missing_identity.value.status_code == 404



def test_stock_pool_run_detail_resume_and_artifact_reject_cross_account_access(
    monkeypatch, tmp_path,
):
    from ashare.ml import api as ml_api

    pool_id = "d" * 16
    model_path = tmp_path / "private-model.json"
    model_path.write_text(json.dumps({
        "stock_pool_id": pool_id,
        "owner_id": "owner-1",
        "universe_scope": "user_selected_stock_pool",
    }), encoding="utf-8")
    monkeypatch.setattr(ml_api, "_stock_pool_model_path", lambda _pool, _horizon: model_path)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    (tmp_path / "runs").mkdir()

    report_dir = tmp_path / "reports" / "private-run"
    report_dir.mkdir(parents=True)
    (report_dir / web.BACKTEST_ARTIFACT_NAMES[0]).write_text("private report", encoding="utf-8")
    record = {
        "run_id": "private-run",
        "status": "completed",
        "config": {
            "strategy_name": "ml_stock_pool",
            "strategy_params": {"pool_id": pool_id, "horizon": 5},
        },
        "checkpoint_path": None,
        "output_dir": str(report_dir),
    }

    class FakeRegistry:
        def __init__(self, *_args, **_kwargs):
            pass

        def get_run(self, run_id):
            assert run_id == "private-run"
            return record

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
        raising=False,
    )
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-2"}
    try:
        client = TestClient(web.app)
        detail = client.get("/api/v1/backtests/runs/private-run")
        resume = client.post("/api/v1/backtests/runs/private-run/resume")
        artifact = client.get(
            f"/api/v1/backtests/runs/private-run/artifacts/{web.BACKTEST_ARTIFACT_NAMES[0]}"
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)

    assert detail.status_code == 404
    assert resume.status_code == 404
    assert artifact.status_code == 404
    assert "owner-1" not in detail.text + resume.text + artifact.text


def test_stock_pool_optimization_batch_detail_and_resume_reject_cross_account_access(
    monkeypatch, tmp_path,
):
    from ashare.ml import api as ml_api

    pool_id = "e" * 16
    model_path = tmp_path / "private-model.json"
    model_path.write_text(json.dumps({
        "stock_pool_id": pool_id,
        "owner_id": "owner-1",
        "universe_scope": "user_selected_stock_pool",
    }), encoding="utf-8")
    monkeypatch.setattr(ml_api, "_stock_pool_model_path", lambda _pool, _horizon: model_path)
    monkeypatch.setenv("STOCK1_TASK_STORE_DIR", str(tmp_path))
    batch_payload = {
        "batch": {
            "batch_id": "private-batch",
            "registration_status": "registering",
            "strategy_identity": {
                "strategy_name": "ml_stock_pool",
                "pool_id": pool_id,
                "horizon": 5,
            },
            "trial_records": [],
        },
        "result": {"method": "grid_search", "results": []},
    }

    class FakeRegistry:
        def __init__(self, *_args, **_kwargs):
            pass

        def get_optimization_batch(self, batch_id):
            assert batch_id == "private-batch"
            return batch_payload

        def register_optimization_result(self, **_kwargs):
            raise AssertionError("cross-account registration resume must be rejected first")

    monkeypatch.setattr(
        "ashare.backtest.run_registry.BacktestRunRegistry",
        FakeRegistry,
        raising=False,
    )
    web.app.dependency_overrides[web.require_user_or_api_key] = lambda: {"id": "owner-2"}
    try:
        client = TestClient(web.app)
        detail = client.get("/api/v1/backtests/optimization-batches/private-batch")
        resume = client.post(
            "/api/v1/backtests/optimization-batches/private-batch/resume-registration",
            json={
                "backtest": {
                    "start_date": "2024-01-01",
                    "end_date": "2024-12-31",
                    "strategy_name": "ml_stock_pool",
                    "strategy_params": {"pool_id": pool_id, "horizon": 5},
                    "codes": ["sh600000"],
                },
                "experiment_id": "private-exp",
            },
        )
    finally:
        web.app.dependency_overrides.pop(web.require_user_or_api_key, None)

    assert detail.status_code == 404
    assert resume.status_code == 404
    assert "owner-1" not in detail.text + resume.text
