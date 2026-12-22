from fastapi.testclient import TestClient

from ashare import web


def test_stock_universe_api_requires_authentication(monkeypatch):
    monkeypatch.delenv("STOCK1_API_KEY", raising=False)
    response = TestClient(web.app).get("/api/v1/research/universe")
    assert response.status_code == 401


def test_stock_universe_router_exposes_paged_filtered_endpoint():
    from ashare.data.stock_universe_api import build_router

    router = build_router(lambda: {"id": "test-user", "role": "user"})
    route = next(
        item for item in router.routes
        if getattr(item, "path", None) == "/api/v1/research/universe"
    )
    assert "GET" in route.methods
    assert route.endpoint.__name__ == "list_research_universe"
