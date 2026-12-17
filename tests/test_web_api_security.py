from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import ashare.web as web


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
    assert "A股量化研究控制台" in dashboard.text
    assert "不提供券商连接或实盘交易" in dashboard.text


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



def test_application_startup_rejects_missing_api_key(monkeypatch):
    monkeypatch.delenv("STOCK1_API_KEY", raising=False)
    monkeypatch.setattr(web, "assert_schema_migrated", lambda _engine: {})

    with pytest.raises(RuntimeError, match="STOCK1_API_KEY"):
        with TestClient(web.app):
            pass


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
