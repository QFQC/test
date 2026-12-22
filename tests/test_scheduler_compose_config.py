"""Keep scheduler feature flags wired through the production Compose service."""

from pathlib import Path

import yaml
import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_scheduler_compose_passes_refresh_flags_and_provider_settings():
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    scheduler = compose["services"]["scheduler"]
    environment = scheduler["environment"]

    expected = {
        "STOCK1_SCHEDULER_ENABLED": "true",
        "STOCK1_PRICE_LIMIT_REFRESH_ENABLED": "${STOCK1_PRICE_LIMIT_REFRESH_ENABLED:-false}",
        "STOCK1_PRICE_ALERT_EVALUATION_ENABLED": "${STOCK1_PRICE_ALERT_EVALUATION_ENABLED:-true}",
        "STOCK1_PRICE_ALERT_EVALUATION_SECONDS": "${STOCK1_PRICE_ALERT_EVALUATION_SECONDS:-300}",
        "STOCK1_PRICE_LIMIT_PROVIDER": "${STOCK1_PRICE_LIMIT_PROVIDER:-baostock}",
        "STOCK1_PRICE_LIMIT_HOUR": "${STOCK1_PRICE_LIMIT_HOUR:-17}",
        "STOCK1_PRICE_LIMIT_MINUTE": "${STOCK1_PRICE_LIMIT_MINUTE:-15}",
        "STOCK1_PRICE_LIMIT_BAR_SOURCE": "${STOCK1_PRICE_LIMIT_BAR_SOURCE:-baostock}",
        "STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED": "${STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED:-false}",
        "STOCK1_MODEL_ROLLOUT_EXECUTION_HOUR": "${STOCK1_MODEL_ROLLOUT_EXECUTION_HOUR:-17}",
        "STOCK1_MODEL_ROLLOUT_EXECUTION_MINUTE": "${STOCK1_MODEL_ROLLOUT_EXECUTION_MINUTE:-45}",
        "STOCK1_MODEL_LIFECYCLE_MONITOR_SECONDS": "${STOCK1_MODEL_LIFECYCLE_MONITOR_SECONDS:-300}",
        "STOCK1_FUNDAMENTAL_REFRESH_ENABLED": "${STOCK1_FUNDAMENTAL_REFRESH_ENABLED:-false}",
        "STOCK1_FUNDAMENTAL_REFRESH_HOUR": "${STOCK1_FUNDAMENTAL_REFRESH_HOUR:-19}",
        "STOCK1_FUNDAMENTAL_REFRESH_MINUTE": "${STOCK1_FUNDAMENTAL_REFRESH_MINUTE:-0}",
    }
    for key, value in expected.items():
        assert environment[key] == value


def test_scheduler_and_api_share_mysql_requirement_and_persistent_data_volume():
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    api = compose["services"]["stock1"]
    scheduler = compose["services"]["scheduler"]

    assert api["environment"]["STOCK1_REQUIRE_MYSQL"] == "true"
    assert scheduler["environment"]["STOCK1_REQUIRE_MYSQL"] == "true"
    assert api["environment"]["STOCK1_DATABASE_URL"] == scheduler["environment"]["STOCK1_DATABASE_URL"]
    assert api["volumes"] == scheduler["volumes"]


def test_npm_overlay_network_matches_documented_env_example():
    overlay = yaml.safe_load((ROOT / "compose.npm.yaml").read_text(encoding="utf-8"))
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")

    assert overlay["networks"]["npm-proxy"]["external"] is True
    assert overlay["networks"]["npm-proxy"]["name"] == "${STOCK1_PROXY_NETWORK:-nginx-pm_npm-network}"
    assert "STOCK1_PROXY_NETWORK=nginx-pm_npm-network" in env_example


def test_scheduler_rejects_mismatched_price_limit_and_bar_sources(monkeypatch):
    from ashare.scheduler import build_scheduler

    monkeypatch.setenv("STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED", "true")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_REFRESH_ENABLED", "true")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_PROVIDER", "tushare")
    monkeypatch.setenv("STOCK1_PRICE_LIMIT_BAR_SOURCE", "baostock")

    with pytest.raises(ValueError, match="数据源与行情数据源一致"):
        build_scheduler()


def test_v121_paper_execution_is_opt_in_and_documented_with_safe_schedule():
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    deployment_guide = (ROOT / "deploy" / "README.md").read_text(encoding="utf-8")

    assert "STOCK1_VERSION=1.2.1" in env_example
    assert "STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED=false" in env_example
    assert "STOCK1_PRICE_LIMIT_REFRESH_ENABLED=false" in env_example
    assert "STOCK1_MODEL_ROLLOUT_AUTO_EXECUTION_ENABLED=true" in deployment_guide
    assert "STOCK1_PRICE_LIMIT_PROVIDER=baostock" in deployment_guide
    assert "STOCK1_PRICE_LIMIT_BAR_SOURCE=baostock" in deployment_guide
    assert "later than the daily market refresh and price-limit refresh" in deployment_guide
    assert "later than that job" in deployment_guide
    assert "isolated paper accounts" in deployment_guide
    assert "real-money orders" in deployment_guide
    assert "remaining four migrations" in deployment_guide
