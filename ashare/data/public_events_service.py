"""Validated persistence boundary for source-backed public market events.

This module deliberately does not fetch data or assert provider completeness.
Provider adapters must supply explicit publication/availability timestamps and
source URLs. Newly ingested records remain unverified until a separate trusted
quality process can establish their provenance and coverage.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from urllib.parse import unquote, urlsplit

from sqlalchemy import select

from ashare.database import SessionLocal, StockPublicEvent, now_shanghai_naive
from ashare.data.stock_service import normalize_stock_code

EVENT_TYPES = {
    "announcement", "dividend", "bonus_issue", "rights_issue", "split",
    "consolidation", "suspension", "resumption", "delisting", "regulatory",
    "risk_notice", "other",
}
MAX_BATCH = 1000
MAX_PAYLOAD_BYTES = 65536


def _valid_text(value, field, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"{field} 必须是 1 至 {maximum} 字符的非空文本")
    if any(ord(char) < 32 and char not in "\t\n\r" for char in value):
        raise ValueError(f"{field} 包含控制字符")
    return value.strip()


def _valid_timestamp(value, field):
    if not isinstance(value, datetime) or value.tzinfo is not None:
        raise ValueError(f"{field} 必须是无时区的上海本地 datetime")
    return value


def _prepare(row):
    if not isinstance(row, dict):
        raise ValueError("公开事件记录必须是对象")
    source = _valid_text(row.get("source"), "source", 50)
    source_event_id = _valid_text(row.get("source_event_id"), "source_event_id", 128)
    code = normalize_stock_code(row.get("code"))
    event_type = row.get("event_type")
    if event_type not in EVENT_TYPES:
        raise ValueError("event_type 不在允许列表")
    title = _valid_text(row.get("title"), "title", 300)
    summary = row.get("summary")
    if summary is not None:
        summary = _valid_text(summary, "summary", 4000)
    published_at = _valid_timestamp(row.get("published_at"), "published_at")
    available_at = _valid_timestamp(row.get("available_at"), "available_at")
    effective_at = row.get("effective_at")
    if effective_at is not None:
        effective_at = _valid_timestamp(effective_at, "effective_at")
    collected_at = row.get("collected_at")
    if collected_at is None:
        collected_at = now_shanghai_naive()
    else:
        collected_at = _valid_timestamp(collected_at, "collected_at")
    if available_at < published_at:
        raise ValueError("available_at 不得早于 published_at，避免 PIT 未来信息泄漏")
    if collected_at < available_at:
        raise ValueError("collected_at 不得早于 available_at，采集时间必须反映可用记录已被实际接收")
    source_url = _valid_text(row.get("source_url"), "source_url", 1000)
    if (
        any(char.isspace() or ord(char) < 32 for char in source_url)
        or "\\" in source_url
    ):
        raise ValueError("source_url 不能包含空白、控制字符或反斜杠")
    try:
        parsed = urlsplit(source_url)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError as exc:
        raise ValueError("source_url 主机名或端口无效") from exc
    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
        or parsed.fragment
    ):
        raise ValueError("source_url 必须是无凭据的标准 HTTPS 来源链接")
    if source == "cninfo_public" and hostname not in {
        "www.cninfo.com.cn", "static.cninfo.com.cn"
    }:
        raise ValueError("CNINFO 来源链接必须使用官方 cninfo.com.cn 域名")
    payload = row.get("payload", {})
    if not isinstance(payload, dict):
        raise ValueError("payload 必须是 JSON 对象")
    document_url = payload.get("document_url")
    if document_url is not None:
        if source != "cninfo_public" or not isinstance(document_url, str):
            raise ValueError("document_url 仅允许 CNINFO 来源提供")
        if (
            any(char.isspace() or ord(char) < 32 for char in document_url)
            or "\\" in document_url
        ):
            raise ValueError("document_url 不能包含空白、控制字符或反斜杠")
        try:
            document = urlsplit(document_url)
            document_host = (document.hostname or "").lower().rstrip(".")
            document_port = document.port
        except ValueError as exc:
            raise ValueError("document_url 主机名或端口无效") from exc
        if (
            document.scheme.lower() != "https"
            or document_host != "static.cninfo.com.cn"
            or document.username is not None
            or document.password is not None
            or document_port not in (None, 443)
            or document.query
            or document.fragment
            or not document.path.lower().endswith(".pdf")
        ):
            raise ValueError("document_url 必须是 CNINFO 官方 HTTPS PDF 地址")
        decoded_path = document.path
        for _ in range(4):
            if (
                "\\" in decoded_path
                or any(part in {".", ".."} for part in decoded_path.split("/"))
                or any(ord(char) < 32 for char in decoded_path)
                or "?" in decoded_path
                or "#" in decoded_path
            ):
                raise ValueError("document_url 包含不安全路径")
            next_path = unquote(decoded_path)
            if next_path == decoded_path:
                break
            decoded_path = next_path
        else:
            raise ValueError("document_url 编码层数异常")
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(payload_json.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ValueError("payload 超过 64 KiB 限制")
    canonical = json.dumps({
        "source": source, "source_event_id": source_event_id, "code": code,
        "event_type": event_type, "title": title, "summary": summary,
        "published_at": published_at.isoformat(), "available_at": available_at.isoformat(),
        "effective_at": effective_at.isoformat() if effective_at else None,
        "source_url": source_url, "payload": payload,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    content_sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    event_id = hashlib.sha256(f"{source}\0{source_event_id}\0{code}".encode("utf-8")).hexdigest()
    return {
        "id": event_id, "source": source, "source_event_id": source_event_id,
        "code": code, "event_type": event_type, "title": title, "summary": summary,
        "published_at": published_at, "available_at": available_at, "effective_at": effective_at,
        "source_url": source_url, "content_sha256": content_sha256,
        "payload_json": payload_json, "quality_status": "unverified",
        "collected_at": collected_at,
    }


def upsert_public_events(rows: list[dict], *, session=None) -> int:
    """Idempotently persist immutable provider events; never mark them trusted."""
    if not isinstance(rows, list) or len(rows) > MAX_BATCH:
        raise ValueError("公开事件批次必须是数组且最多包含 1000 条")
    prepared = [_prepare(row) for row in rows]
    # A provider event can apply to multiple securities. Persist one immutable
    # security-scoped record per (source, source event ID, security code).
    identities = [(item["source"], item["source_event_id"], item["code"]) for item in prepared]
    if len(identities) != len(set(identities)):
        raise ValueError("同一批次包含重复来源事件与证券组合")

    owns_session = session is None
    db = session or SessionLocal()
    try:
        inserted = 0
        for item in prepared:
            existing = db.scalar(select(StockPublicEvent).where(
                StockPublicEvent.source == item["source"],
                StockPublicEvent.source_event_id == item["source_event_id"],
                StockPublicEvent.code == item["code"],
            ))
            if existing is not None:
                if existing.content_sha256 != item["content_sha256"]:
                    raise ValueError("不可变公开事件内容发生变化；拒绝覆盖既有来源记录")
                continue
            db.add(StockPublicEvent(**item))
            inserted += 1
        if owns_session:
            db.commit()
        return inserted
    except Exception:
        if owns_session:
            db.rollback()
        raise
    finally:
        if owns_session:
            db.close()
