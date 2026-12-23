"""Owner-authenticated, evidence-backed stock risk information API.

Only persisted stock-master, unadjusted daily-bar and DataQuality records are
used. Unsupported risk categories are reported explicitly rather than inferred.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
import unicodedata
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from ashare.database import (
    DataQuality, DailyBar, SessionLocal, Stock, StockPublicEvent,
    StockPublicEventDocumentObservation, StockPublicEventCandidateEvidence, StockPublicEventCandidateReview,
    StockPublicEventCorporateActionFact, now_shanghai_naive,
)
from ashare.data.stock_service import normalize_stock_code
from ashare.data.cninfo_public_events_provider import extract_cninfo_pdf_text


def _binary_flag(value):
    """Return a persisted 0/1 flag only for exact integer values."""
    return value if type(value) is int and value in (0, 1) else None


def _valid_provider_source(value) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    return not any(
        unicodedata.category(char) == "Cc"
        or unicodedata.bidirectional(char) in {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}
        for char in value
    )


def _valid_ohlc(bar) -> bool:
    try:
        open_price = Decimal(str(bar.open))
        high_price = Decimal(str(bar.high))
        low_price = Decimal(str(bar.low))
        close_price = Decimal(str(bar.close))
        volume = Decimal(str(bar.volume))
        amount = Decimal(str(bar.amount))
    except Exception:
        return False
    prices = (open_price, high_price, low_price, close_price)
    activity = (volume, amount)
    return (
        all(value.is_finite() and value > 0 for value in prices)
        and all(value.is_finite() and value >= 0 for value in activity)
        and high_price >= max(open_price, close_price)
        and low_price <= min(open_price, close_price)
        and high_price >= low_price
    )


def build_router(current_user_dependency):
    router = APIRouter()

    @router.get("/api/v1/stocks/{code}/risk-information", tags=["research"])
    def get_stock_risk_information(
        code: str,
        as_of: datetime | None = None,
        user: dict = Depends(current_user_dependency),
    ):
        if not user or not user.get("id"):
            raise HTTPException(status_code=401, detail="请先登录")
        try:
            normalized = normalize_stock_code(code)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="股票代码格式无效") from exc

        now = now_shanghai_naive()
        request_as_of = as_of or now
        if request_as_of.tzinfo is not None:
            raise HTTPException(status_code=422, detail="as_of 必须使用无时区的上海本地时间")
        if request_as_of > now:
            raise HTTPException(status_code=422, detail="as_of 不得晚于当前时间")
        as_of_date = request_as_of.date()
        session = SessionLocal()
        try:
            stock = session.query(Stock).filter(Stock.code == normalized).one_or_none()
            if stock is None:
                raise HTTPException(status_code=404, detail="股票不存在")

            latest_bar_date = (
                session.query(DailyBar.trade_date)
                .filter(
                    DailyBar.code == normalized,
                    DailyBar.adjust_type == "none",
                    DailyBar.trade_date <= as_of_date,
                    DailyBar.collected_at.is_not(None),
                    DailyBar.collected_at <= request_as_of,
                )
                .order_by(DailyBar.trade_date.desc())
                .first()
            )
            latest_bars = []
            if latest_bar_date is not None:
                latest_bars = (
                    session.query(DailyBar)
                    .filter(
                        DailyBar.code == normalized,
                        DailyBar.adjust_type == "none",
                        DailyBar.trade_date == latest_bar_date[0],
                        DailyBar.trade_date <= as_of_date,
                        DailyBar.collected_at.is_not(None),
                        DailyBar.collected_at <= request_as_of,
                    )
                    .order_by(DailyBar.id.asc())
                    .all()
                )
            # Multiple same-day provider rows are ambiguous; never select one by ID.
            bar = latest_bars[0] if len(latest_bars) == 1 else None
            quality_row = None
            if bar is not None:
                quality_row = (
                    session.query(DataQuality)
                    .filter(
                        DataQuality.code == normalized,
                        DataQuality.trade_date == bar.trade_date,
                        DataQuality.source == bar.source,
                        DataQuality.adjust_type == "none",
                        DataQuality.checked_at <= request_as_of,
                    )
                    .order_by(DataQuality.checked_at.desc(), DataQuality.id.desc())
                    .first()
                )
            quality_passed = bool(
                bar is not None
                and _valid_provider_source(bar.source)
                and quality_row is not None
                and quality_row.quality_status == "passed"
            )
            if quality_row is None:
                quality_status = "ambiguous" if len(latest_bars) > 1 else "missing"
            elif quality_row.quality_status in {"passed", "failed"}:
                source_valid = isinstance(bar.source, str) and bool(bar.source.strip())
                quality_status = quality_row.quality_status if source_valid else "invalid"
            else:
                quality_status = "invalid"

            risks = []
            status = str(stock.listing_status or "unknown").strip().lower()
            if status in {"delisted", "terminated", "退市"}:
                risks.append({"code": "delisted", "severity": "critical",
                              "status": "present", "source": "stocks.listing_status"})
            elif status in {"active", "listed", "上市"}:
                risks.append({"code": "listing_status", "severity": "info",
                              "status": "listed", "source": "stocks.listing_status"})
            else:
                risks.append({"code": "listing_status", "severity": "unknown",
                              "status": "unknown", "source": "stocks.listing_status"})

            if (bar is None or not quality_passed or bar.quality_status != "passed"
                    or not _valid_ohlc(bar)):
                risks.append({"code": "market_data_quality", "severity": "high",
                              "status": "ambiguous" if len(latest_bars) > 1 else "unverified",
                              "source": "daily_bars/data_quality"})
            else:
                st_flag = _binary_flag(bar.is_st)
                trading_flag = _binary_flag(bar.tradestatus)
                if st_flag == 1:
                    risks.append({"code": "st", "severity": "high", "status": "present",
                                  "source": "daily_bars.is_st", "trade_date": bar.trade_date.isoformat()})
                elif st_flag == 0:
                    risks.append({"code": "st", "severity": "info", "status": "not_flagged",
                                  "source": "daily_bars.is_st", "trade_date": bar.trade_date.isoformat()})
                else:
                    risks.append({"code": "st", "severity": "unknown", "status": "unknown",
                                  "source": "daily_bars.is_st", "trade_date": bar.trade_date.isoformat()})
                if trading_flag == 0:
                    risks.append({"code": "suspension", "severity": "high", "status": "present",
                                  "source": "daily_bars.tradestatus", "trade_date": bar.trade_date.isoformat()})
                elif trading_flag == 1:
                    risks.append({"code": "suspension", "severity": "info", "status": "not_flagged",
                                  "source": "daily_bars.tradestatus", "trade_date": bar.trade_date.isoformat()})
                else:
                    risks.append({"code": "suspension", "severity": "unknown", "status": "unknown",
                                  "source": "daily_bars.tradestatus", "trade_date": bar.trade_date.isoformat()})

            public_events = (
                session.query(StockPublicEvent)
                .filter(
                    StockPublicEvent.code == normalized,
                    StockPublicEvent.available_at <= request_as_of,
                    StockPublicEvent.published_at <= request_as_of,
                    StockPublicEvent.collected_at.is_not(None),
                    StockPublicEvent.collected_at <= request_as_of,
                )
                .order_by(StockPublicEvent.published_at.desc(), StockPublicEvent.id.asc())
                .limit(20)
                .all()
            )
            # Event presence is not proof of complete market/provider coverage.
            # Keep the category incomplete even when individual source records exist.
            risks.append({
                "code": "major_abnormal_events",
                "severity": "unknown",
                "status": "no_records" if not public_events else "partial_unverified",
                "detail": (
                    "未发现已持久化的可用公告/公司行为记录；不能据此判断不存在风险。"
                    if not public_events else
                    "已读取部分公告/公司行为记录，但尚无可信来源覆盖证明，不能据此认定风险信息完整。"
                ),
                "known_events": [{
                    "event_type": item.event_type,
                    "title": item.title,
                    "summary": item.summary,
                    "published_at": item.published_at.isoformat(),
                    "available_at": item.available_at.isoformat(),
                    "collected_at": item.collected_at.isoformat() if item.collected_at else None,
                    "effective_at": item.effective_at.isoformat() if item.effective_at else None,
                    "source": item.source,
                    "source_url": item.source_url,
                    "document_url": (
                        item.payload.get("document_url")
                        if isinstance(item.payload, dict)
                        and isinstance(item.payload.get("document_url"), str)
                        and item.payload.get("document_url", "").startswith("https://static.cninfo.com.cn/")
                        else None
                    ),
                    "quality_status": item.quality_status,
                    "content_sha256": item.content_sha256,
                } for item in public_events],
            })
            return {
                "code": stock.code,
                "name": stock.name,
                "as_of": request_as_of.isoformat(),
                "listing_status_temporal_scope": "current_stock_master_snapshot_not_historical",
                "latest_market_trade_date": (
                    latest_bar_date[0].isoformat() if latest_bar_date is not None else None
                ),
                "data_source": bar.source if bar is not None else None,
                "quality_status": quality_status,
                "risks": risks,
                "complete": all(item["severity"] not in {"unknown"} for item in risks),
                "disclaimer": "仅展示系统已持久化且可追溯的信息；unsupported/unknown 不代表不存在风险。",
            }
        finally:
            session.close()


    @router.get("/api/v1/stocks/{code}/public-events", tags=["research"])
    def get_stock_public_events(
        code: str,
        event_type: str | None = Query(default=None, max_length=32),
        quality_status: str | None = Query(default=None, pattern="^(unverified|passed|failed)$"),
        as_of: datetime | None = None,
        limit: int = Query(default=50, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=100000),
        user: dict = Depends(current_user_dependency),
    ):
        """Return persisted source events visible at the requested PIT timestamp.

        The endpoint intentionally reports coverage as unattested: persisted
        rows, including quality-passed rows, do not prove provider completeness.
        """
        if not user or not user.get("id"):
            raise HTTPException(status_code=401, detail="请先登录")
        try:
            normalized = normalize_stock_code(code)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="股票代码格式无效") from exc

        request_as_of = as_of or now_shanghai_naive()
        if request_as_of.tzinfo is not None:
            raise HTTPException(status_code=422, detail="as_of 必须使用无时区的上海本地时间")
        if request_as_of > now_shanghai_naive():
            raise HTTPException(status_code=422, detail="as_of 不得晚于当前时间")

        session = SessionLocal()
        try:
            stock = session.query(Stock).filter(Stock.code == normalized).one_or_none()
            if stock is None:
                raise HTTPException(status_code=404, detail="股票不存在")

            query = session.query(StockPublicEvent).filter(
                StockPublicEvent.code == normalized,
                StockPublicEvent.published_at <= request_as_of,
                StockPublicEvent.available_at <= request_as_of,
                StockPublicEvent.collected_at.is_not(None),
                StockPublicEvent.collected_at <= request_as_of,
            )
            if event_type:
                if event_type not in {
                    "announcement", "dividend", "bonus_issue", "rights_issue",
                    "split", "consolidation", "suspension", "resumption",
                    "delisting", "regulatory", "risk_notice", "other",
                }:
                    raise HTTPException(status_code=422, detail="事件类型无效")
                query = query.filter(StockPublicEvent.event_type == event_type)
            if quality_status:
                query = query.filter(StockPublicEvent.quality_status == quality_status)

            total = query.count()
            rows = query.order_by(
                StockPublicEvent.published_at.desc(),
                StockPublicEvent.id.asc(),
            ).offset(offset).limit(limit).all()
            return {
                "code": stock.code,
                "name": stock.name,
                "as_of": request_as_of.isoformat(),
                "coverage_status": "unattested",
                "coverage_complete": False,
                "total_records": total,
                "returned_records": len(rows),
                "limit": limit,
                "offset": offset,
                "next_offset": offset + len(rows) if offset + len(rows) < total else None,
                "items": [{
                    "id": item.id,
                    "event_type": item.event_type,
                    "title": item.title,
                    "summary": item.summary,
                    "published_at": item.published_at.isoformat(),
                    "available_at": item.available_at.isoformat(),
                    "collected_at": item.collected_at.isoformat() if item.collected_at else None,
                    "effective_at": item.effective_at.isoformat() if item.effective_at else None,
                    "source": item.source,
                    "source_event_id": item.source_event_id,
                    "source_url": item.source_url,
                    "document_url": (
                        item.payload.get("document_url")
                        if isinstance(item.payload, dict)
                        and isinstance(item.payload.get("document_url"), str)
                        and item.payload.get("document_url", "").startswith("https://static.cninfo.com.cn/")
                        else None
                    ),
                    "quality_status": item.quality_status,
                    "content_sha256": item.content_sha256,
                } for item in rows],
                "disclaimer": (
                    "仅返回截至 as_of 已发布且已可用的持久化记录；记录存在或质量状态为 passed "
                    "均不代表来源覆盖完整，也不能据此认定未列出的事件不存在。"
                ),
            }
        finally:
            session.close()

    @router.get("/api/v1/stocks/{code}/public-events/{event_id}/corporate-action-facts", tags=["research"])
    def get_public_event_corporate_action_facts(
        code: str,
        event_id: str,
        max_pages: int = Query(default=10, ge=1, le=30),
        user: dict = Depends(current_user_dependency),
    ):
        """Explicitly extract bounded CNINFO PDF facts in memory; never persist PDF/text."""
        if not user or not user.get("id"):
            raise HTTPException(status_code=401, detail="请先登录")
        try:
            normalized = normalize_stock_code(code)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
        session = SessionLocal()
        try:
            stock = session.query(Stock).filter(Stock.code == normalized).one_or_none()
            if stock is None:
                raise HTTPException(status_code=404, detail="股票不存在")
            event = session.query(StockPublicEvent).filter(
                StockPublicEvent.id == event_id,
                StockPublicEvent.code == normalized,
            ).one_or_none()
            if event is None:
                raise HTTPException(status_code=404, detail="公告记录不存在")
            if event.source != "cninfo_public" or not isinstance(event.payload, dict):
                raise HTTPException(status_code=422, detail="该公告不支持 CNINFO PDF 解析")
            document_url = event.payload.get("document_url")
            if not isinstance(document_url, str) or not document_url.startswith("https://static.cninfo.com.cn/"):
                raise HTTPException(status_code=404, detail="该公告没有可解析的官方 PDF 附件")
            title = event.title
            source_url = event.source_url
            source_event_id = event.source_event_id
        finally:
            session.close()
        try:
            extracted = extract_cninfo_pdf_text(
                document_url, max_pages=max_pages, title=title,
                source_event_id=source_event_id, source_url=source_url,
            )
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(status_code=502, detail="官方公告 PDF 暂时无法解析；未保存文件或提取文本") from exc
        structured = extracted.get("structured_facts") or {}
        # Candidate fingerprints bind the in-memory evidence coordinates to this exact
        # retrieved document without persisting any PDF bytes, text, quote, or candidate.
        pit_eligibility_reasons = [
            "historical_document_snapshot_missing",
            "candidate_not_independently_verified",
            "source_coverage_unattested",
        ]
        for candidate in structured.get("fact_candidates", []):
            fingerprint_payload = {
                "event_id": event_id,
                "source_event_id": source_event_id,
                "document_sha256": extracted.get("document_sha256"),
                "normalization_schema": structured.get("normalization_schema"),
                "field_name": candidate.get("field_name"),
                "raw_value": candidate.get("raw_value"),
                "normalized_value": candidate.get("normalized_value"),
                "unit": candidate.get("unit"),
                "basis": candidate.get("basis"),
                "page_number": candidate.get("page_number"),
                "character_start": candidate.get("character_start"),
                "character_end": candidate.get("character_end"),
                "page_text_sha256": candidate.get("page_text_sha256"),
                "evidence_quote_sha256": candidate.get("evidence_quote_sha256"),
            }
            canonical_fingerprint = json.dumps(
                fingerprint_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
            candidate["candidate_fingerprint_sha256"] = hashlib.sha256(
                canonical_fingerprint.encode("utf-8")
            ).hexdigest()
            candidate["review_status"] = "requires_human_review"
            candidate["pit_fact_eligibility"] = "not_eligible"
            candidate["pit_eligibility_reasons"] = pit_eligibility_reasons
        structured["pit_fact_eligibility"] = "not_eligible"
        structured["pit_eligibility_reasons"] = pit_eligibility_reasons
        structured["historical_document_snapshot_available"] = False
        document_parse_completed_at = now_shanghai_naive()
        document_retrieved_at = datetime.fromisoformat(extracted["document_fetched_at"])
        observation_id = str(uuid.uuid4())
        previous_document_sha256 = None
        observation_persisted = False
        observation_session = SessionLocal()
        try:
            previous_observation = observation_session.query(
                StockPublicEventDocumentObservation
            ).filter(
                StockPublicEventDocumentObservation.event_id == event_id,
            ).order_by(
                StockPublicEventDocumentObservation.document_retrieved_at.desc(),
                StockPublicEventDocumentObservation.id.desc(),
            ).first()
            previous_document_sha256 = (
                previous_observation.document_sha256
                if previous_observation is not None else None
            )
            observation_session.add(StockPublicEventDocumentObservation(
                id=observation_id,
                event_id=event_id,
                code=normalized,
                source="cninfo_public",
                source_event_id=source_event_id,
                document_url=document_url,
                document_sha256=extracted["document_sha256"],
                document_retrieved_at=document_retrieved_at,
                parse_completed_at=document_parse_completed_at,
                page_count=extracted["page_count"],
                pages_extracted=extracted["pages_extracted"],
                max_pages=max_pages,
                text_characters=extracted["text_characters"],
                text_extraction_status=extracted["text_extraction_status"],
                extractor=extracted["extractor"],
                extractor_evidence_schema=extracted["extractor_evidence_schema"],
            ))
            candidate_evidence_rows = []
            for candidate in structured.get("fact_candidates", []):
                candidate_evidence_rows.append(StockPublicEventCandidateEvidence(
                    id=str(uuid.uuid4()),
                    event_id=event_id,
                    observation_id=observation_id,
                    code=normalized,
                    source="cninfo_public",
                    source_event_id=source_event_id,
                    document_sha256=extracted["document_sha256"],
                    candidate_fingerprint_sha256=candidate["candidate_fingerprint_sha256"],
                    field_name=candidate["field_name"],
                    page_number=candidate.get("page_number"),
                    character_start=candidate.get("character_start"),
                    character_end=candidate.get("character_end"),
                    page_text_sha256=candidate.get("page_text_sha256"),
                    evidence_quote_sha256=candidate.get("evidence_quote_sha256"),
                    normalization_schema=structured.get("normalization_schema"),
                    normalization_status=candidate.get("normalization_status"),
                    recorded_at=document_parse_completed_at,
                ))
            observation_session.add_all(candidate_evidence_rows)
            observation_session.commit()
            observation_persisted = True
        except Exception:
            observation_session.rollback()
        finally:
            observation_session.close()
        document_changed_since_previous_observation = (
            None if previous_document_sha256 is None
            else previous_document_sha256 != extracted["document_sha256"]
        )
        return {
            "code": normalized,
            "event_id": event_id,
            "source": event.source,
            "source_event_id": source_event_id,
            "title": title,
            "published_at": event.published_at.isoformat(),
            "available_at": event.available_at.isoformat(),
            "collected_at": event.collected_at.isoformat() if event.collected_at else None,
            "document_fetch_started_at": extracted.get("document_fetch_started_at"),
            "document_fetched_at": extracted.get("document_fetched_at"),
            "document_retrieved_at": extracted.get("document_fetched_at"),
            "document_parse_completed_at": document_parse_completed_at.isoformat(),
            "document_observation_id": observation_id if observation_persisted else None,
            "document_observation_persisted": observation_persisted,
            "previous_document_sha256": previous_document_sha256,
            "document_changed_since_previous_observation": document_changed_since_previous_observation,
            "historical_document_snapshot_available": False,
            "pit_fact_eligibility": "not_eligible",
            "pit_eligibility_reasons": pit_eligibility_reasons,
            "source_url": source_url,
            "document_url": document_url,
            "document_sha256": extracted.get("document_sha256"),
            "text_extraction_status": extracted.get("text_extraction_status"),
            "page_count": extracted.get("page_count"),
            "pages_extracted": extracted.get("pages_extracted"),
            "structured_facts": structured,
            "verification_status": "unverified_source_text",
            "persistence": (
                "metadata_only" if observation_persisted else "memory_only_observation_write_failed"
            ),
            "persisted_content": "metadata_and_sha256_only_no_pdf_or_text",
            "coverage_status": "unattested",
            "coverage_complete": False,
            "disclaimer": "本接口仅在用户显式请求时读取当前可访问的官方 PDF 并在内存中提取候选；仅持久化 URL、SHA-256、时间和解析元数据，不保存 PDF/全文/候选。哈希历史只能检测后续获取内容是否变化，不能重建旧文档或证明历史事实；当前读取内容不是历史时点文档快照，不可直接作为历史回测/训练 PIT 事实，也不构成事实核验或来源覆盖证明。",
        }

    @router.post("/api/v1/stocks/{code}/public-events/{event_id}/candidate-reviews", tags=["research"])
    def create_public_event_candidate_review(
        code: str,
        event_id: str,
        observation_id: str = Body(..., embed=True, min_length=36, max_length=36),
        document_sha256: str = Body(..., embed=True, min_length=64, max_length=64),
        candidate_fingerprint_sha256: str = Body(..., embed=True, min_length=64, max_length=64),
        field_name: str = Body(..., embed=True, min_length=1, max_length=64),
        decision: str = Body(..., embed=True),
        reason_code: str = Body(..., embed=True),
        supersedes_review_id: str | None = Body(default=None, embed=True, min_length=36, max_length=36),
        user: dict = Depends(current_user_dependency),
    ):
        """Append an operator attestation for an exact observed candidate fingerprint."""
        if not user or not user.get("id"):
            raise HTTPException(status_code=401, detail="请先登录")
        try:
            normalized = normalize_stock_code(code)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
        if any(
            not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)
            for value in (document_sha256, candidate_fingerprint_sha256)
        ):
            raise HTTPException(status_code=422, detail="文档或候选 SHA-256 格式无效")
        allowed_fields = {
            "record_date", "ex_dividend_date", "payment_date",
            "implementation_date", "new_shares_listing_date",
            "cash_dividend_per_10_shares", "cash_dividend_per_share",
            "bonus_shares_per_10_shares", "capitalization_shares_per_10_shares",
            "rights_shares_per_10_shares", "rights_issue_price_per_share",
        }
        allowed_decisions = {"confirmed_in_document", "rejected_in_document", "ambiguous"}
        allowed_reasons = {
            "source_text_supports_candidate", "source_text_contradicts_candidate",
            "insufficient_context", "conflicting_source_text", "document_truncated",
            "document_has_no_embedded_text", "other_manual_reason",
        }
        if field_name not in allowed_fields:
            raise HTTPException(status_code=422, detail="不支持的公司行为字段")
        if decision not in allowed_decisions or reason_code not in allowed_reasons:
            raise HTTPException(status_code=422, detail="人工核验结论或原因代码无效")
        reviewer_id = str(user["id"])
        if not reviewer_id or len(reviewer_id) > 64:
            raise HTTPException(status_code=401, detail="当前用户身份无效")
        session = SessionLocal()
        review_id = str(uuid.uuid4())
        reviewed_at = now_shanghai_naive()
        try:
            event = session.query(StockPublicEvent).filter(
                StockPublicEvent.id == event_id,
                StockPublicEvent.code == normalized,
                StockPublicEvent.source == "cninfo_public",
            ).one_or_none()
            if event is None:
                raise HTTPException(status_code=404, detail="CNINFO 公告记录不存在")
            observation = session.query(StockPublicEventDocumentObservation).filter(
                StockPublicEventDocumentObservation.id == observation_id,
                StockPublicEventDocumentObservation.event_id == event_id,
                StockPublicEventDocumentObservation.code == normalized,
                StockPublicEventDocumentObservation.source == "cninfo_public",
                StockPublicEventDocumentObservation.document_sha256 == document_sha256,
            ).one_or_none()
            if observation is None:
                raise HTTPException(status_code=409, detail="文档观察不存在或 SHA-256 不匹配")
            candidate_evidence = session.query(StockPublicEventCandidateEvidence).filter(
                StockPublicEventCandidateEvidence.event_id == event_id,
                StockPublicEventCandidateEvidence.observation_id == observation_id,
                StockPublicEventCandidateEvidence.code == normalized,
                StockPublicEventCandidateEvidence.source == "cninfo_public",
                StockPublicEventCandidateEvidence.document_sha256 == document_sha256,
                StockPublicEventCandidateEvidence.candidate_fingerprint_sha256 == candidate_fingerprint_sha256,
                StockPublicEventCandidateEvidence.field_name == field_name,
            ).one_or_none()
            if candidate_evidence is None:
                raise HTTPException(status_code=409, detail="候选指纹未在该文档观察中登记，不能提交核验意见")
            if supersedes_review_id is not None:
                prior_review = session.query(StockPublicEventCandidateReview).filter(
                    StockPublicEventCandidateReview.id == supersedes_review_id,
                    StockPublicEventCandidateReview.event_id == event_id,
                    StockPublicEventCandidateReview.code == normalized,
                    StockPublicEventCandidateReview.observation_id == observation_id,
                    StockPublicEventCandidateReview.document_sha256 == document_sha256,
                    StockPublicEventCandidateReview.candidate_fingerprint_sha256 == candidate_fingerprint_sha256,
                    StockPublicEventCandidateReview.field_name == field_name,
                    StockPublicEventCandidateReview.reviewer_user_id == reviewer_id,
                ).one_or_none()
                if prior_review is None:
                    raise HTTPException(status_code=409, detail="只能更正本人针对同一候选证据提交的核验记录")
                if session.query(StockPublicEventCandidateReview).filter(
                    StockPublicEventCandidateReview.supersedes_review_id == supersedes_review_id
                ).first() is not None:
                    raise HTTPException(status_code=409, detail="该核验记录已被后续记录更正")
            session.add(StockPublicEventCandidateReview(
                id=review_id,
                event_id=event_id,
                observation_id=observation_id,
                code=normalized,
                source="cninfo_public",
                source_event_id=event.source_event_id,
                document_sha256=document_sha256,
                candidate_fingerprint_sha256=candidate_fingerprint_sha256,
                field_name=field_name,
                decision=decision,
                reason_code=reason_code,
                reviewer_user_id=reviewer_id,
                reviewed_at=reviewed_at,
                supersedes_review_id=supersedes_review_id,
            ))
            session.commit()
            return {
                "id": review_id,
                "event_id": event_id,
                "observation_id": observation_id,
                "document_sha256": document_sha256,
                "candidate_fingerprint_sha256": candidate_fingerprint_sha256,
                "field_name": field_name,
                "decision": decision,
                "reason_code": reason_code,
                "reviewer_user_id": reviewer_id,
                "reviewed_at": reviewed_at.isoformat(),
                "supersedes_review_id": supersedes_review_id,
                "review_record_status": (
                    "persisted_correction_attestation" if supersedes_review_id
                    else "persisted_operator_attestation"
                ),
                "fact_verification_status": "human_review_recorded_not_system_verified",
                "pit_fact_eligibility": "not_eligible",
                "pit_eligibility_reasons": [
                    "historical_document_snapshot_missing",
                    "fact_not_independently_verified",
                    "source_coverage_unattested",
                ],
                "note": "本记录仅表示登录用户对指定文档摘要和候选指纹作出的人工意见；不保存候选值/引文，不修改公告质量状态，不自动建立已核验事实，也不解除 PIT 限制。",
            }
        except HTTPException:
            session.rollback()
            raise
        except IntegrityError as exc:
            session.rollback()
            original_error = getattr(exc, "orig", None)
            original_args = getattr(original_error, "args", ())
            mysql_error_code = (
                getattr(original_error, "errno", None)
                or (original_args[0] if original_args else None)
            )
            if supersedes_review_id is not None and mysql_error_code == 1062:
                raise HTTPException(
                    status_code=409,
                    detail="该核验记录已被并发更正；请刷新意见历史后重试",
                ) from exc
            raise
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @router.post("/api/v1/stocks/{code}/public-events/{event_id}/corporate-action-facts", tags=["research"])
    def create_public_event_corporate_action_fact(
        code: str,
        event_id: str,
        confirmed_review_id: str = Body(..., embed=True, min_length=36, max_length=36),
        normalized_value: str = Body(..., embed=True, min_length=1, max_length=128),
        effective_date: date = Body(..., embed=True),
        unit: str | None = Body(default=None, embed=True, max_length=32),
        basis: str | None = Body(default=None, embed=True, max_length=32),
        supersedes_fact_id: str | None = Body(default=None, embed=True, min_length=36, max_length=36),
        user: dict = Depends(current_user_dependency),
    ):
        """Append a manually confirmed, versioned corporate-action fact."""
        if not user or not user.get("id"):
            raise HTTPException(status_code=401, detail="请先登录")
        try:
            normalized = normalize_stock_code(code)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
        if not isinstance(normalized_value, str) or not normalized_value.strip() or any(
            unicodedata.category(char) == "Cc" for char in normalized_value
        ):
            raise HTTPException(status_code=422, detail="规范化事实值不能为空或包含控制字符")
        normalized_value = normalized_value.strip()
        for label, value in (("单位", unit), ("基准", basis)):
            if value is not None and (
                not value.strip() or any(unicodedata.category(char) == "Cc" for char in value)
            ):
                raise HTTPException(status_code=422, detail=f"事实{label}格式无效")
        session = SessionLocal()
        fact_id = str(uuid.uuid4())
        recorded_at = now_shanghai_naive()
        try:
            event = session.query(StockPublicEvent).filter(
                StockPublicEvent.id == event_id,
                StockPublicEvent.code == normalized,
                StockPublicEvent.source == "cninfo_public",
            ).one_or_none()
            if event is None:
                raise HTTPException(status_code=404, detail="CNINFO 公告记录不存在")
            review = session.query(StockPublicEventCandidateReview).filter(
                StockPublicEventCandidateReview.id == confirmed_review_id,
                StockPublicEventCandidateReview.event_id == event_id,
                StockPublicEventCandidateReview.code == normalized,
                StockPublicEventCandidateReview.source == "cninfo_public",
                StockPublicEventCandidateReview.reviewer_user_id == str(user["id"]),
                StockPublicEventCandidateReview.decision == "confirmed_in_document",
            ).one_or_none()
            if review is None:
                raise HTTPException(status_code=409, detail="必须使用本人针对该公告提交的 confirmed_in_document 核验意见")
            if session.query(StockPublicEventCandidateReview).filter(
                StockPublicEventCandidateReview.supersedes_review_id == review.id
            ).first() is not None:
                raise HTTPException(status_code=409, detail="该核验意见已被更正，不能创建新事实")
            if session.query(StockPublicEventCorporateActionFact).filter(
                StockPublicEventCorporateActionFact.confirmed_review_id == review.id
            ).first() is not None:
                raise HTTPException(status_code=409, detail="该核验意见已登记正式事实")
            if supersedes_fact_id is not None:
                prior = session.query(StockPublicEventCorporateActionFact).filter(
                    StockPublicEventCorporateActionFact.id == supersedes_fact_id,
                    StockPublicEventCorporateActionFact.event_id == event_id,
                    StockPublicEventCorporateActionFact.code == normalized,
                    StockPublicEventCorporateActionFact.field_name == review.field_name,
                ).one_or_none()
                if prior is None:
                    raise HTTPException(status_code=409, detail="被更正事实不存在或字段/公告不匹配")
                if session.query(StockPublicEventCorporateActionFact).filter(
                    StockPublicEventCorporateActionFact.supersedes_fact_id == prior.id
                ).first() is not None:
                    raise HTTPException(status_code=409, detail="该事实版本已存在后继版本")
            session.add(StockPublicEventCorporateActionFact(
                id=fact_id,
                event_id=event_id,
                observation_id=review.observation_id,
                review_id=review.id,
                code=normalized,
                source="cninfo_public",
                source_event_id=event.source_event_id,
                document_sha256=review.document_sha256,
                candidate_fingerprint_sha256=review.candidate_fingerprint_sha256,
                field_name=review.field_name,
                normalized_value=normalized_value,
                unit=unit.strip() if unit else None,
                basis=basis.strip() if basis else None,
                effective_date=effective_date,
                recorded_at=recorded_at,
                reviewer_user_id=str(user["id"]),
                supersedes_fact_id=supersedes_fact_id,
            ))
            session.commit()
            return {
                "id": fact_id,
                "event_id": event_id,
                "code": normalized,
                "source": "cninfo_public",
                "source_event_id": event.source_event_id,
                "observation_id": review.observation_id,
                "document_sha256": review.document_sha256,
                "candidate_fingerprint_sha256": review.candidate_fingerprint_sha256,
                "field_name": review.field_name,
                "normalized_value": normalized_value,
                "unit": unit.strip() if unit else None,
                "basis": basis.strip() if basis else None,
                "effective_date": effective_date.isoformat(),
                "recorded_at": recorded_at.isoformat(),
                "review_id": review.id,
                "reviewer_user_id": str(user["id"]),
                "supersedes_fact_id": supersedes_fact_id,
                "fact_status": "manually_confirmed_versioned_fact",
                "quality_status": "unverified",
                "pit_fact_eligibility": "not_eligible",
                "pit_eligibility_reasons": [
                    "historical_document_snapshot_missing",
                    "fact_not_independently_verified",
                    "source_coverage_unattested",
                ],
                "note": "正式事实值由登录用户在 confirmed_in_document 意见后显式提交，并绑定原始文档观察与候选指纹；该登记不等于独立来源核验，不改变公告质量状态，也不取得 PIT 资格。",
            }
        except HTTPException:
            session.rollback()
            raise
        except IntegrityError as exc:
            session.rollback()
            raise HTTPException(status_code=409, detail="事实版本已被登记或并发更正，请刷新事实历史") from exc
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @router.get("/api/v1/stocks/{code}/public-events/{event_id}/corporate-action-facts/versions", tags=["research"])
    def list_public_event_corporate_action_fact_versions(
        code: str,
        event_id: str,
        field_name: str | None = Query(default=None, max_length=64),
        offset: int = Query(default=0, ge=0, le=1000000),
        limit: int = Query(default=50, ge=1, le=100),
        user: dict = Depends(current_user_dependency),
    ):
        """List immutable corporate-action fact versions and correction lineage."""
        if not user or not user.get("id"):
            raise HTTPException(status_code=401, detail="请先登录")
        try:
            normalized = normalize_stock_code(code)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
        session = SessionLocal()
        try:
            event = session.query(StockPublicEvent).filter(
                StockPublicEvent.id == event_id,
                StockPublicEvent.code == normalized,
                StockPublicEvent.source == "cninfo_public",
            ).one_or_none()
            if event is None:
                raise HTTPException(status_code=404, detail="CNINFO 公告记录不存在")
            query = session.query(StockPublicEventCorporateActionFact).filter(
                StockPublicEventCorporateActionFact.event_id == event_id,
                StockPublicEventCorporateActionFact.code == normalized,
            )
            if field_name:
                query = query.filter(StockPublicEventCorporateActionFact.field_name == field_name)
            total = query.count()
            rows = query.order_by(
                StockPublicEventCorporateActionFact.recorded_at.desc(),
                StockPublicEventCorporateActionFact.id.desc(),
            ).offset(offset).limit(limit).all()
            successor_rows = session.query(
                StockPublicEventCorporateActionFact.supersedes_fact_id,
                StockPublicEventCorporateActionFact.id,
            ).filter(
                StockPublicEventCorporateActionFact.event_id == event_id,
                StockPublicEventCorporateActionFact.supersedes_fact_id.isnot(None),
            ).all()
            superseded_ids = {prior_id for prior_id, _ in successor_rows}
            return {
                "event_id": event_id,
                "code": normalized,
                "pagination": {
                    "offset": offset,
                    "limit": limit,
                    "total": total,
                    "next_offset": offset + len(rows) if offset + len(rows) < total else None,
                },
                "pit_fact_eligibility": "not_eligible",
                "pit_eligibility_reasons": [
                    "historical_document_snapshot_missing",
                    "fact_not_independently_verified",
                    "source_coverage_unattested",
                ],
                "items": [{
                    "id": row.id,
                    "field_name": row.field_name,
                    "normalized_value": row.normalized_value,
                    "unit": row.unit,
                    "basis": row.basis,
                    "effective_date": row.effective_date.isoformat(),
                    "recorded_at": row.recorded_at.isoformat(),
                    "review_id": row.review_id,
                    "reviewer_user_id": row.reviewer_user_id,
                    "observation_id": row.observation_id,
                    "document_sha256": row.document_sha256,
                    "candidate_fingerprint_sha256": row.candidate_fingerprint_sha256,
                    "supersedes_fact_id": row.supersedes_fact_id,
                    "is_current_version": row.id not in superseded_ids,
                    "quality_status": "unverified",
                    "pit_fact_eligibility": "not_eligible",
                } for row in rows],
            }
        finally:
            session.close()

    @router.get("/api/v1/stocks/{code}/public-events/{event_id}/candidate-reviews", tags=["research"])
    def list_public_event_candidate_reviews(
        code: str,
        event_id: str,
        candidate_fingerprint_sha256: str | None = Query(default=None, min_length=64, max_length=64),
        offset: int = Query(default=0, ge=0, le=1000000),
        limit: int = Query(default=50, ge=1, le=100),
        user: dict = Depends(current_user_dependency),
    ):
        """List append-only human review attestations without exposing candidate content."""
        if not user or not user.get("id"):
            raise HTTPException(status_code=401, detail="请先登录")
        try:
            normalized = normalize_stock_code(code)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
        if candidate_fingerprint_sha256 is not None and (
            any(char not in "0123456789abcdef" for char in candidate_fingerprint_sha256)
        ):
            raise HTTPException(status_code=422, detail="候选 SHA-256 格式无效")
        session = SessionLocal()
        try:
            event = session.query(StockPublicEvent).filter(
                StockPublicEvent.id == event_id,
                StockPublicEvent.code == normalized,
                StockPublicEvent.source == "cninfo_public",
            ).one_or_none()
            if event is None:
                raise HTTPException(status_code=404, detail="CNINFO 公告记录不存在")
            superseded_ids = session.query(
                StockPublicEventCandidateReview.supersedes_review_id
            ).filter(
                StockPublicEventCandidateReview.supersedes_review_id.isnot(None)
            )
            query = session.query(StockPublicEventCandidateReview).filter(
                StockPublicEventCandidateReview.event_id == event_id,
                StockPublicEventCandidateReview.code == normalized,
            )
            if candidate_fingerprint_sha256 is not None:
                query = query.filter(
                    StockPublicEventCandidateReview.candidate_fingerprint_sha256
                    == candidate_fingerprint_sha256
                )
            total = query.count()
            rows = query.order_by(
                StockPublicEventCandidateReview.reviewed_at.desc(),
                StockPublicEventCandidateReview.id.desc(),
            ).offset(offset).limit(limit).all()
            successor_rows = session.query(
                StockPublicEventCandidateReview.supersedes_review_id,
                StockPublicEventCandidateReview.id,
            ).filter(
                StockPublicEventCandidateReview.event_id == event_id,
                StockPublicEventCandidateReview.code == normalized,
                StockPublicEventCandidateReview.supersedes_review_id.in_(
                    [row.id for row in rows]
                ),
            ).all() if rows else []
            successor_by_review_id = {
                prior_id: successor_id for prior_id, successor_id in successor_rows
            }

            # Aggregate only current, non-superseded opinions independently of
            # the page; the detailed list above retains the full immutable history.
            summary_query = session.query(
                StockPublicEventCandidateReview.candidate_fingerprint_sha256,
                StockPublicEventCandidateReview.field_name,
                StockPublicEventCandidateReview.document_sha256,
                StockPublicEventCandidateReview.decision,
                func.count(StockPublicEventCandidateReview.id),
            ).filter(
                StockPublicEventCandidateReview.event_id == event_id,
                StockPublicEventCandidateReview.code == normalized,
                ~StockPublicEventCandidateReview.id.in_(superseded_ids),
            )
            reviewer_query = session.query(
                StockPublicEventCandidateReview.candidate_fingerprint_sha256,
                func.count(func.distinct(
                    StockPublicEventCandidateReview.reviewer_user_id
                )),
            ).filter(
                StockPublicEventCandidateReview.event_id == event_id,
                StockPublicEventCandidateReview.code == normalized,
                ~StockPublicEventCandidateReview.id.in_(superseded_ids),
            )
            latest_query = session.query(
                StockPublicEventCandidateReview.candidate_fingerprint_sha256,
                func.max(StockPublicEventCandidateReview.reviewed_at),
            ).filter(
                StockPublicEventCandidateReview.event_id == event_id,
                StockPublicEventCandidateReview.code == normalized,
                ~StockPublicEventCandidateReview.id.in_(superseded_ids),
            )
            if candidate_fingerprint_sha256 is not None:
                summary_query = summary_query.filter(
                    StockPublicEventCandidateReview.candidate_fingerprint_sha256
                    == candidate_fingerprint_sha256
                )
                reviewer_query = reviewer_query.filter(
                    StockPublicEventCandidateReview.candidate_fingerprint_sha256
                    == candidate_fingerprint_sha256
                )
                latest_query = latest_query.filter(
                    StockPublicEventCandidateReview.candidate_fingerprint_sha256
                    == candidate_fingerprint_sha256
                )
            decision_rows = summary_query.group_by(
                StockPublicEventCandidateReview.candidate_fingerprint_sha256,
                StockPublicEventCandidateReview.field_name,
                StockPublicEventCandidateReview.document_sha256,
                StockPublicEventCandidateReview.decision,
            ).all()
            reviewer_rows = reviewer_query.group_by(
                StockPublicEventCandidateReview.candidate_fingerprint_sha256
            ).all()
            latest_rows = latest_query.group_by(
                StockPublicEventCandidateReview.candidate_fingerprint_sha256
            ).all()

            summaries = {}
            for fingerprint, field_name, document_sha256, decision, count in decision_rows:
                item = summaries.setdefault(fingerprint, {
                    "candidate_fingerprint_sha256": fingerprint,
                    "field_name": field_name,
                    "document_sha256": document_sha256,
                    "decision_counts": {
                        "confirmed_in_document": 0,
                        "rejected_in_document": 0,
                        "ambiguous": 0,
                    },
                    "review_count": 0,
                    "distinct_reviewer_count": 0,
                    "latest_reviewed_at": None,
                })
                item["decision_counts"][decision] = int(count)
                item["review_count"] += int(count)
            for fingerprint, reviewer_count in reviewer_rows:
                if fingerprint in summaries:
                    summaries[fingerprint]["distinct_reviewer_count"] = int(reviewer_count)
            for fingerprint, latest_reviewed_at in latest_rows:
                if fingerprint in summaries and latest_reviewed_at is not None:
                    summaries[fingerprint]["latest_reviewed_at"] = latest_reviewed_at.isoformat()
            for item in summaries.values():
                counts = item["decision_counts"]
                has_confirmed = counts["confirmed_in_document"] > 0
                has_rejected = counts["rejected_in_document"] > 0
                has_ambiguous = counts["ambiguous"] > 0
                if has_confirmed and has_rejected:
                    status = "mixed_confirmed_and_rejected"
                elif has_confirmed and has_ambiguous:
                    status = "confirmed_with_ambiguous"
                elif has_rejected and has_ambiguous:
                    status = "rejected_with_ambiguous"
                elif has_confirmed:
                    status = "confirmed_only"
                elif has_rejected:
                    status = "rejected_only"
                else:
                    status = "ambiguous_only"
                item["recorded_decision_pattern"] = status
                item["is_system_verified"] = False
                item["pit_fact_eligibility"] = "not_eligible"

            return {
                "code": normalized,
                "event_id": event_id,
                "total_reviews": total,
                "offset": offset,
                "limit": limit,
                "next_offset": offset + len(rows) if offset + len(rows) < total else None,
                "fact_verification_status": "human_review_records_only_not_system_verified",
                "pit_fact_eligibility": "not_eligible",
                "candidate_review_summaries": [
                    summaries[key] for key in sorted(summaries)
                ],
                "reviews": [{
                    "id": row.id,
                    "observation_id": row.observation_id,
                    "document_sha256": row.document_sha256,
                    "candidate_fingerprint_sha256": row.candidate_fingerprint_sha256,
                    "field_name": row.field_name,
                    "decision": row.decision,
                    "reason_code": row.reason_code,
                    "reviewer_user_id": row.reviewer_user_id,
                    "reviewed_at": row.reviewed_at.isoformat(),
                    "supersedes_review_id": row.supersedes_review_id,
                    "superseded_by_review_id": successor_by_review_id.get(row.id),
                } for row in rows],
                "note": "汇总统计指定公告下各候选指纹的全部追加式历史意见，不受当前记录分页影响；同一操作者可追加多条意见，决策分布不等于独立多数表决或最终事实结论。这里只保存指纹和核验元数据，不保存候选值/引文，不自动升级为系统已核验事实；历史文档快照缺失、来源覆盖未证明，PIT 继续 not_eligible。",
            }
        finally:
            session.close()

    @router.get("/api/v1/stocks/{code}/public-events/{event_id}/document-observations", tags=["research"])
    def get_public_event_document_observations(
        code: str,
        event_id: str,
        offset: int = Query(default=0, ge=0, le=1000000),
        limit: int = Query(default=50, ge=1, le=100),
        user: dict = Depends(current_user_dependency),
    ):
        """List metadata-only observations of explicitly retrieved official documents."""
        if not user or not user.get("id"):
            raise HTTPException(status_code=401, detail="请先登录")
        try:
            normalized = normalize_stock_code(code)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="股票代码格式无效") from exc
        session = SessionLocal()
        try:
            event = session.query(StockPublicEvent).filter(
                StockPublicEvent.id == event_id,
                StockPublicEvent.code == normalized,
            ).one_or_none()
            if event is None:
                raise HTTPException(status_code=404, detail="公告记录不存在")
            query = session.query(StockPublicEventDocumentObservation).filter(
                StockPublicEventDocumentObservation.event_id == event_id,
                StockPublicEventDocumentObservation.code == normalized,
            )
            total = query.count()
            observation_page = query.order_by(
                StockPublicEventDocumentObservation.document_retrieved_at.desc(),
                StockPublicEventDocumentObservation.id.desc(),
            ).offset(offset).limit(limit + 1).all()
            rows = observation_page[:limit]
            return {
                "code": normalized,
                "event_id": event_id,
                "source": event.source,
                "source_event_id": event.source_event_id,
                "total_observations": total,
                "offset": offset,
                "limit": limit,
                "next_offset": offset + len(rows) if offset + len(rows) < total else None,
                "historical_document_snapshot_available": False,
                "pit_fact_eligibility": "not_attested",
                "observations": [{
                    "id": row.id,
                    "document_url": row.document_url,
                    "document_sha256": row.document_sha256,
                    "previous_document_sha256": (
                        observation_page[index + 1].document_sha256
                        if index + 1 < len(observation_page) else None
                    ),
                    "changed_since_previous_observation": (
                        row.document_sha256 != observation_page[index + 1].document_sha256
                        if index + 1 < len(observation_page) else None
                    ),
                    "document_retrieved_at": row.document_retrieved_at.isoformat(),
                    "parse_completed_at": row.parse_completed_at.isoformat(),
                    "page_count": row.page_count,
                    "pages_extracted": row.pages_extracted,
                    "max_pages": row.max_pages,
                    "text_characters": row.text_characters,
                    "text_extraction_status": row.text_extraction_status,
                    "extractor": row.extractor,
                    "extractor_evidence_schema": row.extractor_evidence_schema,
                    "created_at": row.created_at.isoformat(),
                } for index, row in enumerate(rows)],
                "disclaimer": (
                    "这里只保存并展示文档获取元数据与 SHA-256；不保存 PDF/全文/候选，"
                    "哈希不能重建历史文档，也不能单独证明历史 PIT 事实。"
                ),
            }
        finally:
            session.close()

    return router
