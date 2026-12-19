"""HTTP contract tests for exchange-calendar market coverage."""

from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from ashare import database, web


def test_market_coverage_api_requires_authentication(monkeypatch):
    api_key = "market-coverage-test-" + "x" * 40
    monkeypatch.setenv("STOCK1_API_KEY", api_key)
    client = TestClient(web.app)
    params = {"start_date": "2026-12-01", "end_date": "2026-12-02"}

    unauthorized = client.get("/api/v1/market-data/coverage", params=params)
    authorized = client.get(
        "/api/v1/market-data/coverage",
        params=params,
        headers={"X-API-Key": api_key},
    )

    assert unauthorized.status_code == 401
    assert authorized.status_code == 200


def test_market_coverage_api_rejects_future_and_oversized_ranges(monkeypatch):
    api_key = "market-coverage-test-" + "y" * 40
    monkeypatch.setenv("STOCK1_API_KEY", api_key)
    monkeypatch.setattr(
        database, "now_shanghai_naive",
        lambda: datetime(2026, 12, 18, 9, 0, 0),
    )
    client = TestClient(web.app)
    headers = {"X-API-Key": api_key}
    future_date = (datetime(2026, 12, 18) + timedelta(days=1)).date().isoformat()

    future = client.get(
        "/api/v1/market-data/coverage",
        params={"start_date": future_date, "end_date": future_date},
        headers=headers,
    )
    oversized = client.get(
        "/api/v1/market-data/coverage",
        params={"start_date": "2025-12-17", "end_date": "2026-12-18"},
        headers=headers,
    )

    assert future.status_code == 422
    assert oversized.status_code == 422


def test_market_coverage_api_rejects_unsupported_market(monkeypatch):
    api_key = "market-coverage-test-" + "z" * 40
    monkeypatch.setenv("STOCK1_API_KEY", api_key)
    client = TestClient(web.app)

    response = client.get(
        "/api/v1/market-data/coverage",
        params={
            "start_date": "2026-12-01",
            "end_date": "2026-12-02",
            "market": "us",
        },
        headers={"X-API-Key": api_key},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "market must be cn or hk"
