"""CLI contract tests for safe market refresh diagnostics."""

from ashare.data import market_refresh_cli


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
