"""CLI contract tests for market refresh operator options."""

from ashare.data import market_refresh_cli


def test_create_cli_forwards_current_trade_day_option(monkeypatch):
    captured = {}

    def fake_create(options):
        captured["options"] = options
        return {"task_id": 7, "worker_id": "worker", "lease_version": 1}

    def fake_run(task_id, worker_id, lease_version):
        captured["run"] = (task_id, worker_id, lease_version)
        return {"task_id": task_id, "status": "completed"}

    monkeypatch.setattr(market_refresh_cli, "create_market_refresh", fake_create)
    monkeypatch.setattr(market_refresh_cli, "run_market_refresh", fake_run)

    result = market_refresh_cli.main([
        "create", "--scope", "codes", "--codes", "sh600000",
        "--include-current-trade-day",
    ])

    assert result == 0
    assert captured["options"]["include_current_trade_day"] is True
    assert captured["options"]["mode"] == "incremental"
    assert captured["run"] == (7, "worker", 1)


def test_create_cli_defaults_current_trade_day_option_to_false(monkeypatch):
    captured = {}

    def fake_create(options):
        captured["options"] = options
        return {"task_id": 7, "worker_id": "worker", "lease_version": 1}

    monkeypatch.setattr(market_refresh_cli, "create_market_refresh", fake_create)
    monkeypatch.setattr(
        market_refresh_cli, "run_market_refresh",
        lambda *args: {"task_id": 7, "status": "completed"},
    )

    result = market_refresh_cli.main(["create"])

    assert result == 0
    assert captured["options"]["include_current_trade_day"] is False

def test_cli_redacts_exception_details_when_service_fails(monkeypatch, capsys):
    secret_detail = "postgresql://operator:super-secret@db.internal/private"

    def fail_create(_options):
        raise RuntimeError(secret_detail)

    monkeypatch.setattr(market_refresh_cli, "create_market_refresh", fail_create)

    result = market_refresh_cli.main(["create"])

    captured = capsys.readouterr()
    assert result == 1
    assert "执行失败（RuntimeError）" in captured.err
    assert "详细错误信息已隐藏" in captured.err
    assert secret_detail not in captured.err
    assert "super-secret" not in captured.err
    assert "db.internal" not in captured.err
    assert "Traceback (most recent call last)" not in captured.err
