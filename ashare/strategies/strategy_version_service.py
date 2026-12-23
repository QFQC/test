"""Immutable, owner-scoped strategy definitions and parameter snapshots."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from sqlalchemy import text

from ashare.database import SessionLocal, now_shanghai_naive


class StrategyVersionError(ValueError):
    pass


def _registry():
    from ashare.strategies import strategy_registry
    return strategy_registry


def _validate_config(strategy_key: str, params: Any) -> tuple[dict, str, str]:
    if not isinstance(strategy_key, str) or not strategy_key.strip():
        raise StrategyVersionError("策略类型不能为空")
    if not isinstance(params, dict):
        raise StrategyVersionError("策略参数必须是 JSON 对象")
    try:
        strategy_class = _registry().get_class(strategy_key)
    except KeyError as exc:
        raise StrategyVersionError("策略模板不存在") from exc
    unknown = sorted(set(params) - set(strategy_class.default_params))
    if unknown:
        raise StrategyVersionError("存在未知策略参数：" + ", ".join(unknown))
    try:
        encoded = json.dumps(params, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise StrategyVersionError("策略参数必须是有限且可序列化的 JSON") from exc
    if len(encoded.encode("utf-8")) > 32768:
        raise StrategyVersionError("策略参数超过 32 KB 限制")
    try:
        strategy = _registry().create(strategy_key, **params)
    except Exception as exc:
        raise StrategyVersionError(f"策略参数校验失败：{type(exc).__name__}") from exc
    canonical = json.dumps(strategy.params, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return strategy.params, canonical, digest


def _decode_and_verify_version(params_json: Any, expected_digest: str) -> dict:
    """Decode an immutable snapshot and reject any content/hash mismatch."""
    def reject_duplicate_keys(pairs):
        decoded = {}
        for key, value in pairs:
            if key in decoded:
                raise StrategyVersionError("策略版本参数快照包含重复 JSON 键，拒绝使用")
            decoded[key] = value
        return decoded

    if isinstance(params_json, str):
        try:
            encoded_size = len(params_json.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise StrategyVersionError("策略版本参数快照包含无效 Unicode，拒绝使用") from exc
        if encoded_size > 32768:
            raise StrategyVersionError("策略版本参数快照超过 32 KB 限制，拒绝使用")
    try:
        params = (
            json.loads(params_json, object_pairs_hook=reject_duplicate_keys)
            if isinstance(params_json, str) else params_json
        )
    except StrategyVersionError:
        raise
    except (TypeError, ValueError) as exc:
        raise StrategyVersionError("策略版本参数快照损坏，拒绝使用") from exc
    if not isinstance(params, dict):
        raise StrategyVersionError("策略版本参数快照格式无效，拒绝使用")
    try:
        canonical = json.dumps(
            params, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
        canonical_bytes = canonical.encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise StrategyVersionError("策略版本参数快照不可规范化，拒绝使用") from exc
    actual_digest = hashlib.sha256(canonical_bytes).hexdigest()
    if not isinstance(expected_digest, str) or actual_digest != expected_digest:
        raise StrategyVersionError("策略版本 SHA-256 校验失败，拒绝使用")
    return params


def list_templates() -> list[dict]:
    return _registry().list_strategies()


def list_user_strategies(owner_id: str) -> list[dict]:
    with SessionLocal() as session:
        rows = session.execute(text("""
            SELECT d.id,d.name,d.strategy_key,d.is_archived,d.created_at,d.updated_at,
                   v.version_number,v.params_json,v.change_note,v.config_sha256,v.created_at AS version_created_at
            FROM stock_strategy_definitions d
            LEFT JOIN stock_strategy_versions v
              ON v.strategy_id=d.id AND v.version_number=(
                SELECT MAX(v2.version_number) FROM stock_strategy_versions v2
                WHERE v2.strategy_id=d.id
              )
            WHERE d.owner_id=:owner
            ORDER BY d.is_archived,d.updated_at DESC,d.id
        """), {"owner": str(owner_id)}).mappings().all()
    items = []
    for row in rows:
        item = dict(row)
        if item.get("version_number") is not None:
            item["params"] = _decode_and_verify_version(
                item.pop("params_json"), item.get("config_sha256"),
            )
        items.append(item)
    return items


def create_strategy(owner_id: str, *, name: str, strategy_key: str,
                    params: dict, change_note: str = "初始版本") -> dict:
    import uuid
    clean_name = name.strip() if isinstance(name, str) else ""
    if not clean_name or len(clean_name) > 100:
        raise StrategyVersionError("策略名称长度必须为 1 至 100 个字符")
    if not isinstance(change_note, str) or len(change_note) > 500:
        raise StrategyVersionError("版本说明不能超过 500 个字符")
    normalized, canonical, digest = _validate_config(strategy_key, params)
    strategy_id = str(uuid.uuid4())
    now = now_shanghai_naive()
    with SessionLocal() as session:
        lock_suffix = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
        session.execute(text("SELECT id FROM app_users WHERE id=:owner" + lock_suffix),
                        {"owner": str(owner_id)}).scalar_one_or_none()
        if session.execute(text("SELECT id FROM app_users WHERE id=:owner"),
                           {"owner": str(owner_id)}).scalar_one_or_none() is None:
            raise StrategyVersionError("用户账户不存在或已失效")
        exists = session.execute(text("""
            SELECT id FROM stock_strategy_definitions
            WHERE owner_id=:owner AND LOWER(name)=LOWER(:name)
        """), {"owner": str(owner_id), "name": clean_name}).scalar_one_or_none()
        if exists is not None:
            raise StrategyVersionError("同一账户下策略名称已存在")
        session.execute(text("""
            INSERT INTO stock_strategy_definitions
              (id,owner_id,name,strategy_key,is_archived,created_at,updated_at)
            VALUES (:id,:owner,:name,:key,0,:now,:now)
        """), {"id": strategy_id, "owner": str(owner_id), "name": clean_name,
               "key": strategy_key.strip().lower(), "now": now})
        session.execute(text("""
            INSERT INTO stock_strategy_versions
              (strategy_id,version_number,params_json,change_note,config_sha256,created_at)
            VALUES (:id,1,:params,:note,:digest,:now)
        """), {"id": strategy_id, "params": canonical, "note": change_note,
               "digest": digest, "now": now})
        session.commit()
    return get_version(owner_id, strategy_id, 1)


def get_version(owner_id: str, strategy_id: str, version_number: int | None = None) -> dict:
    with SessionLocal() as session:
        if version_number is None:
            row = session.execute(text("""
                SELECT d.id,d.name,d.strategy_key,d.is_archived,v.version_number,
                       v.params_json,v.change_note,v.config_sha256,v.created_at
                FROM stock_strategy_definitions d
                JOIN stock_strategy_versions v ON v.strategy_id=d.id
                WHERE d.id=:id AND d.owner_id=:owner
                ORDER BY v.version_number DESC LIMIT 1
            """), {"id": strategy_id, "owner": str(owner_id)}).mappings().first()
        else:
            row = session.execute(text("""
                SELECT d.id,d.name,d.strategy_key,d.is_archived,v.version_number,
                       v.params_json,v.change_note,v.config_sha256,v.created_at
                FROM stock_strategy_definitions d
                JOIN stock_strategy_versions v ON v.strategy_id=d.id
                WHERE d.id=:id AND d.owner_id=:owner AND v.version_number=:version
            """), {"id": strategy_id, "owner": str(owner_id),
                   "version": version_number}).mappings().one_or_none()
    if row is None:
        raise StrategyVersionError("策略或版本不存在")
    result = dict(row)
    raw = result.pop("params_json")
    result["params"] = _decode_and_verify_version(raw, result.get("config_sha256"))
    return result


def create_version(owner_id: str, strategy_id: str, *, params: dict,
                   change_note: str) -> dict:
    if not isinstance(change_note, str) or not change_note.strip() or len(change_note) > 500:
        raise StrategyVersionError("版本变更说明必须为 1 至 500 个字符")
    current = get_version(owner_id, strategy_id)
    normalized, canonical, digest = _validate_config(current["strategy_key"], params)
    now = now_shanghai_naive()
    with SessionLocal() as session:
        lock_suffix = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
        locked = session.execute(text("""
            SELECT id FROM stock_strategy_definitions
            WHERE id=:id AND owner_id=:owner AND is_archived=0
        """ + lock_suffix), {"id": strategy_id, "owner": str(owner_id)}).scalar_one_or_none()
        if locked is None:
            raise StrategyVersionError("策略不存在或已归档")
        latest = int(session.execute(text("""
            SELECT COALESCE(MAX(version_number),0) FROM stock_strategy_versions
            WHERE strategy_id=:id
        """), {"id": strategy_id}).scalar_one())
        version_number = latest + 1
        session.execute(text("""
            INSERT INTO stock_strategy_versions
              (strategy_id,version_number,params_json,change_note,config_sha256,created_at)
            VALUES (:id,:version,:params,:note,:digest,:now)
        """), {"id": strategy_id, "version": version_number, "params": canonical,
               "note": change_note.strip(), "digest": digest, "now": now})
        session.execute(text("""
            UPDATE stock_strategy_definitions SET updated_at=:now
            WHERE id=:id AND owner_id=:owner
        """), {"now": now, "id": strategy_id, "owner": str(owner_id)})
        session.commit()
    return get_version(owner_id, strategy_id, version_number)


def list_versions(owner_id: str, strategy_id: str) -> list[dict]:
    with SessionLocal() as session:
        rows = session.execute(text("""
            SELECT v.version_number,v.params_json,v.change_note,v.config_sha256,v.created_at
            FROM stock_strategy_versions v
            JOIN stock_strategy_definitions d ON d.id=v.strategy_id
            WHERE d.id=:id AND d.owner_id=:owner
            ORDER BY v.version_number DESC
        """), {"id": strategy_id, "owner": str(owner_id)}).mappings().all()
    if not rows:
        raise StrategyVersionError("策略或版本不存在")
    return [{
        **dict(row),
        "params": _decode_and_verify_version(row["params_json"], row["config_sha256"]),
    } for row in rows]


def rename_strategy(owner_id: str, strategy_id: str, name: str) -> dict:
    clean_name = name.strip() if isinstance(name, str) else ""
    if not clean_name or len(clean_name) > 100:
        raise StrategyVersionError("策略名称长度必须为 1 至 100 个字符")
    try:
        clean_name.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise StrategyVersionError("策略名称包含无效 Unicode 字符") from exc
    if any(ord(char) < 32 or ord(char) == 127 for char in clean_name):
        raise StrategyVersionError("策略名称不能包含控制字符")
    with SessionLocal() as session:
        # Serialize all name mutations for one owner. The same owner-row lock is
        # used by create_strategy, preventing concurrent create/rename operations
        # from both passing the case-insensitive duplicate-name check.
        lock_suffix = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
        owner_exists = session.execute(
            text("SELECT id FROM app_users WHERE id=:owner" + lock_suffix),
            {"owner": str(owner_id)},
        ).scalar_one_or_none()
        if owner_exists is None:
            raise StrategyVersionError("用户账户不存在或已失效")
        duplicate = session.execute(text("""
            SELECT id FROM stock_strategy_definitions
            WHERE owner_id=:owner AND LOWER(name)=LOWER(:name) AND id<>:id
        """), {"owner": str(owner_id), "name": clean_name, "id": strategy_id}).scalar_one_or_none()
        if duplicate is not None:
            raise StrategyVersionError("同一账户下策略名称已存在")
        changed = session.execute(text("""
            UPDATE stock_strategy_definitions SET name=:name,updated_at=:now
            WHERE id=:id AND owner_id=:owner AND is_archived=0
        """), {"name": clean_name, "now": now_shanghai_naive(),
               "id": strategy_id, "owner": str(owner_id)})
        if changed.rowcount != 1:
            raise StrategyVersionError("策略不存在或已归档")
        session.commit()
    return get_version(owner_id, strategy_id)


def archive_strategy(owner_id: str, strategy_id: str) -> dict:
    with SessionLocal() as session:
        # Serialize archive with create/rename for the same owner. This keeps
        # name reuse and visibility transitions ordered on MySQL.
        lock_suffix = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
        owner_exists = session.execute(
            text("SELECT id FROM app_users WHERE id=:owner" + lock_suffix),
            {"owner": str(owner_id)},
        ).scalar_one_or_none()
        if owner_exists is None:
            raise StrategyVersionError("用户账户不存在或已失效")
        changed = session.execute(text("""
            UPDATE stock_strategy_definitions SET is_archived=1,updated_at=:now
            WHERE id=:id AND owner_id=:owner AND is_archived=0
        """), {"now": now_shanghai_naive(), "id": strategy_id,
               "owner": str(owner_id)})
        if changed.rowcount != 1:
            raise StrategyVersionError("策略不存在或已归档")
        session.commit()
    return {"id": strategy_id, "is_archived": True}


def copy_strategy(owner_id: str, strategy_id: str, *, name: str,
                  version_number: int | None = None) -> dict:
    source = get_version(owner_id, strategy_id, version_number)
    return create_strategy(owner_id, name=name, strategy_key=source["strategy_key"],
                           params=source["params"],
                           change_note=f"复制自 {source['name']} v{source['version_number']}")
