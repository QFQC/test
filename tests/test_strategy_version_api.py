from fastapi import HTTPException
import pytest

from ashare.strategies import strategy_version_service as service
from ashare.strategies.strategy_version_api import build_router


def test_strategy_config_is_normalized_and_fingerprinted():
    params, canonical, digest = service._validate_config(
        "short_momentum_breakout",
        {"lookback": 30, "volume_period": 5, "min_volume_ratio": 1.2,
         "top_n": 10, "min_breakout_pct": 0.01},
    )
    assert params["lookback"] == 30
    assert '"lookback":30' in canonical
    assert len(digest) == 64


@pytest.mark.parametrize("params", [
    {"lookback": True},
    {"lookback": -1},
    {"min_volume_ratio": float("nan")},
    {"unknown_parameter": 1},
])
def test_strategy_config_rejects_invalid_or_nonfinite_parameters(params):
    with pytest.raises(service.StrategyVersionError):
        service._validate_config("short_momentum_breakout", params)


def test_strategy_config_rejects_unknown_template():
    with pytest.raises(service.StrategyVersionError, match="模板不存在"):
        service._validate_config("not_registered", {})


def test_strategy_config_rejects_oversized_payload():
    with pytest.raises(service.StrategyVersionError):
        service._validate_config("short_momentum_breakout", {"min_breakout_pct": "x" * 33000})


def test_strategy_api_exposes_owner_scoped_editor_and_version_routes():
    router = build_router(lambda: {"id": "owner-a"})
    paths = {(route.path, tuple(sorted(route.methods or []))) for route in router.routes}
    assert ("/api/v1/strategies/templates", ("GET",)) in paths
    assert ("/api/v1/strategies/mine", ("GET",)) in paths
    assert ("/api/v1/strategies", ("POST",)) in paths
    assert ("/api/v1/strategies/{strategy_id}/versions", ("GET",)) in paths
    assert ("/api/v1/strategies/{strategy_id}/versions", ("POST",)) in paths
    assert ("/api/v1/strategies/{strategy_id}/versions/{version_number}", ("GET",)) in paths
    assert ("/api/v1/strategies/{strategy_id}/copy", ("POST",)) in paths
    assert ("/api/v1/strategies/{strategy_id}", ("PATCH",)) in paths
    assert ("/api/v1/strategies/{strategy_id}", ("DELETE",)) in paths


def test_strategy_api_rejects_unknown_payload_fields():
    from pydantic import ValidationError
    from ashare.strategies.strategy_version_api import StrategyCreate
    with pytest.raises(ValidationError):
        StrategyCreate(name="My strategy", strategy_key="short_momentum_breakout",
                       params={}, unexpected=True)


def test_strategy_version_read_verifies_canonical_snapshot_hash():
    import hashlib
    import json

    params = {"lookback": 30, "volume_period": 5}
    canonical = json.dumps(params, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    assert service._decode_and_verify_version(canonical, digest) == params


@pytest.mark.parametrize("raw,digest", [
    ('{"lookback":31}', "0" * 64),
    ("not-json", "0" * 64),
    ("[]", "0" * 64),
    ('{"lookback":NaN}', "0" * 64),
])
def test_strategy_version_read_rejects_corrupt_or_tampered_snapshot(raw, digest):
    with pytest.raises(service.StrategyVersionError, match="快照|SHA-256"):
        service._decode_and_verify_version(raw, digest)


def test_strategy_version_read_rejects_non_string_digest():
    with pytest.raises(service.StrategyVersionError, match="SHA-256"):
        service._decode_and_verify_version('{"lookback":30}', None)


def test_strategy_version_read_rejects_duplicate_json_keys():
    with pytest.raises(service.StrategyVersionError, match="重复 JSON 键"):
        service._decode_and_verify_version(
            '{"lookback":30,"lookback":31}', "0" * 64,
        )


def test_strategy_version_read_rejects_oversized_persisted_snapshot_before_decode():
    oversized = '{"payload":"' + ("x" * 32768) + '"}'
    with pytest.raises(service.StrategyVersionError, match="超过 32 KB"):
        service._decode_and_verify_version(oversized, "0" * 64)


def test_strategy_rename_locks_owner_before_case_insensitive_duplicate_check(monkeypatch):
    statements = []

    class Result:
        rowcount = 1
        def __init__(self, value=None):
            self.value = value
        def scalar_one_or_none(self):
            return self.value

    class Dialect:
        name = "mysql"

    class Bind:
        dialect = Dialect()

    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def get_bind(self):
            return Bind()
        def execute(self, statement, params=None):
            sql = str(statement)
            statements.append(sql)
            if "SELECT id FROM app_users" in sql:
                return Result("owner-a")
            if "SELECT id FROM stock_strategy_definitions" in sql:
                return Result(None)
            return Result()
        def commit(self):
            pass

    monkeypatch.setattr(service, "SessionLocal", Session)
    monkeypatch.setattr(service, "get_version", lambda *_args, **_kwargs: {"id": "strategy-a"})

    result = service.rename_strategy("owner-a", "strategy-a", "Renamed")

    assert result == {"id": "strategy-a"}
    assert "FOR UPDATE" in statements[0]
    assert "app_users" in statements[0]
    assert "LOWER(name)=LOWER(:name)" in statements[1]


def test_strategy_archive_locks_owner_before_mutation(monkeypatch):
    statements = []

    class Result:
        rowcount = 1
        def __init__(self, value=None): self.value = value
        def scalar_one_or_none(self): return self.value

    class Dialect:
        name = "mysql"

    class Bind:
        dialect = Dialect()

    class Session:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def get_bind(self): return Bind()
        def execute(self, statement, params=None):
            sql = str(statement)
            statements.append(sql)
            return Result("owner-a") if "SELECT id FROM app_users" in sql else Result()
        def commit(self): pass

    monkeypatch.setattr(service, "SessionLocal", Session)
    result = service.archive_strategy("owner-a", "strategy-a")

    assert result == {"id": "strategy-a", "is_archived": True}
    assert "FOR UPDATE" in statements[0]
    assert "app_users" in statements[0]
    assert "UPDATE stock_strategy_definitions" in statements[1]


@pytest.mark.parametrize("name", ["invalid\ud800name", "line\nfeed", "tab\tname", "delete\x7fname"])
def test_strategy_rename_rejects_invalid_unicode_and_control_characters_before_database(
    name, monkeypatch,
):
    monkeypatch.setattr(
        service, "SessionLocal",
        lambda: pytest.fail("invalid strategy name must be rejected before database access"),
    )
    with pytest.raises(service.StrategyVersionError):
        service.rename_strategy("owner-a", "strategy-a", name)


@pytest.mark.parametrize("raw", [
    '{"value":"\\ud800"}',
    '{"value":"' + chr(0xD800) + '"}',
])
def test_strategy_version_read_rejects_invalid_unicode_snapshot(raw):
    with pytest.raises(service.StrategyVersionError, match="无效 Unicode|不可规范化"):
        service._decode_and_verify_version(raw, "0" * 64)
