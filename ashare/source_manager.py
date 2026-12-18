
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ashare.database import (
    DataSource,
    CollectLog,
    SessionLocal,
)


TIMEZONE = ZoneInfo("Asia/Shanghai")


def now_shanghai():
    """统一使用北京时间，并转换为 SQLite 兼容的无时区时间。"""
    return datetime.now(TIMEZONE).replace(tzinfo=None)


# 默认数据源配置
DEFAULT_SOURCES = [
    {
        "source": "baostock",
        "provider": "Baostock",
        "enabled": 1,
        "notes": "沪深历史日线候选主数据源，已完成小样本测试。",
    },
    {
        "source": "sina_spot",
        "provider": "新浪行情",
        "enabled": 1,
        "notes": "用于股票列表及基础行情信息，正式使用前需验证数据。",
    },
    {
        "source": "eastmoney_em",
        "provider": "东方财富历史行情接口",
        "enabled": 0,
        "notes": "此前发生限流，暂时禁用，不主动请求。",
    },
]


def register_default_sources(session=None):
    """
    登记默认数据源。
    只新增不存在的数据源，不覆盖已有状态和配置。

    When a caller supplies a session, the caller owns its transaction. This
    allows leased workflows to fence the registry writes in the same
    transaction as their lease validation.
    """
    def _register(active_session):
        added = []
        for item in DEFAULT_SOURCES:
            existing = active_session.get(DataSource, item["source"])
            if existing is None:
                active_session.add(DataSource(
                    source=item["source"],
                    provider=item["provider"],
                    enabled=item["enabled"],
                    status="unknown" if item["enabled"] else "disabled",
                    notes=item["notes"],
                    updated_at=now_shanghai(),
                ))
                added.append(item["source"])
        return added

    if session is not None:
        return _register(session)

    with SessionLocal() as own_session:
        added = _register(own_session)
        own_session.commit()
        return added


def get_sources():
    """读取全部数据源状态。"""
    with SessionLocal() as session:
        rows = (
            session.query(DataSource)
            .order_by(DataSource.source)
            .all()
        )

        return [
            {
                "source": row.source,
                "provider": row.provider,
                "enabled": row.enabled,
                "status": row.status,
                "last_success_at": row.last_success_at,
                "cooldown_until": row.cooldown_until,
                "notes": row.notes,
            }
            for row in rows
        ]


def is_source_available(source_name):
    """判断数据源是否启用且不在冷却期。"""
    with SessionLocal() as session:
        source = session.get(DataSource, source_name)

        if source is None or source.enabled != 1:
            return False

        now = now_shanghai()

        if source.cooldown_until and source.cooldown_until > now:
            return False

        return True


def set_source_enabled(source_name, enabled):
    """启用或停用数据源。"""
    with SessionLocal() as session:
        source = session.get(DataSource, source_name)

        if source is None:
            raise ValueError(f"数据源不存在：{source_name}")

        source.enabled = 1 if enabled else 0
        source.status = "unknown" if enabled else "disabled"
        source.updated_at = now_shanghai()

        session.commit()


def mark_source_success(source_name, message="采集成功"):
    """记录成功状态，清除冷却时间。"""
    with SessionLocal() as session:
        source = session.get(DataSource, source_name)

        if source is None:
            raise ValueError(f"数据源不存在：{source_name}")

        now = now_shanghai()
        source.status = "healthy"
        source.last_success_at = now
        source.cooldown_until = None
        source.updated_at = now

        session.add(
            CollectLog(
                level="INFO",
                source=source_name,
                message=message,
                created_at=now,
            )
        )

        session.commit()


def mark_source_failure(
    source_name,
    error_message,
    cooldown_seconds=1800,
):
    """记录失败并进入冷却期，避免连续请求。"""
    if cooldown_seconds < 0:
        raise ValueError("冷却时间不能小于 0")

    with SessionLocal() as session:
        source = session.get(DataSource, source_name)

        if source is None:
            raise ValueError(f"数据源不存在：{source_name}")

        now = now_shanghai()
        source.status = "cooldown"
        source.cooldown_until = now + timedelta(
            seconds=cooldown_seconds
        )
        source.updated_at = now

        session.add(
            CollectLog(
                level="ERROR",
                source=source_name,
                message=str(error_message),
                created_at=now,
            )
        )

        session.commit()
