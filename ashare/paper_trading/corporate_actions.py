"""Trusted corporate-action contract assembly from append-only CNINFO reviews.

Only the narrowly supported bonus/capitalization share distribution contract is
assembled here. Cash dividends and rights issues are deliberately excluded
until their tax/settlement and subscription semantics are explicitly modeled.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import exists, select

from ashare.database import (
    SessionLocal,
    StockPublicEvent,
    StockPublicEventCandidateEvidence,
    StockPublicEventCandidateReview,
    StockPublicEventCorporateActionFact,
)


class CorporateActionContractError(ValueError):
    """The source facts cannot safely describe one executable action."""


_SUPPORTED_SHARE_FACTS = {
    "record_date",
    "new_shares_listing_date",
    "bonus_shares_per_10_shares",
    "capitalization_shares_per_10_shares",
}


def _positive_decimal(value: str, field_name: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise CorporateActionContractError(f"{field_name} 不是有效数值") from exc
    if not parsed.is_finite() or parsed <= 0:
        raise CorporateActionContractError(f"{field_name} 必须是有限正数")
    return parsed


def _iso_date(value: str, field_name: str) -> date:
    try:
        parsed = date.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise CorporateActionContractError(f"{field_name} 不是有效 ISO 日期") from exc
    return parsed


def get_confirmed_corporate_action_contract(event_id: str) -> dict:
    """Return one provenance-consistent, manually confirmed share-action contract.

    Candidate extraction alone is never trusted. Every consumed field must
    have a current confirmed review, a matching evidence fingerprint, and an
    append-only fact version. All fields must refer to the same document
    observation and document digest.
    """
    if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 64:
        raise CorporateActionContractError("event_id 无效")

    with SessionLocal() as session:
        event = session.get(StockPublicEvent, event_id)
        if event is None:
            raise LookupError("公开事件不存在")
        if event.event_type != "bonus_issue":
            raise CorporateActionContractError("当前仅支持经确认的送股/转增类事件")

        review = StockPublicEventCandidateReview
        fact = StockPublicEventCorporateActionFact
        evidence = StockPublicEventCandidateEvidence
        active_review = ~exists(
            select(1).where(review.supersedes_review_id == review.id)
        )
        active_fact = ~exists(
            select(1).where(fact.supersedes_fact_id == fact.id)
        )
        rows = session.execute(
            select(fact, review)
            .join(review, review.id == fact.review_id)
            .join(
                evidence,
                (evidence.event_id == fact.event_id)
                & (evidence.observation_id == fact.observation_id)
                & (evidence.candidate_fingerprint_sha256 == fact.candidate_fingerprint_sha256)
                & (evidence.field_name == fact.field_name),
            )
            .where(
                fact.event_id == event_id,
                review.event_id == event_id,
                review.decision == "confirmed_in_document",
                active_review,
                active_fact,
            )
            .order_by(fact.recorded_at, fact.id)
        ).all()

    selected = {}
    provenance = None
    for item, review_row in rows:
        if item.field_name not in _SUPPORTED_SHARE_FACTS:
            continue
        identity = (
            item.observation_id,
            item.document_sha256,
            item.code,
            item.source,
            item.source_event_id,
        )
        if provenance is None:
            provenance = identity
        elif provenance != identity:
            raise CorporateActionContractError("权益字段来自不同文档或观察记录，拒绝拼接")
        if (
            review_row.event_id != item.event_id
            or review_row.observation_id != item.observation_id
            or review_row.code != item.code
            or review_row.source != item.source
            or review_row.source_event_id != item.source_event_id
            or review_row.document_sha256 != item.document_sha256
            or review_row.candidate_fingerprint_sha256 != item.candidate_fingerprint_sha256
            or review_row.field_name != item.field_name
        ):
            raise CorporateActionContractError("人工确认记录与权益事实身份不一致")
        if item.code != event.code or item.source != event.source or item.source_event_id != event.source_event_id:
            raise CorporateActionContractError("权益事实与公开事件证券/来源身份不一致")
        if item.field_name in selected:
            raise CorporateActionContractError(f"存在多个当前有效的 {item.field_name} 确认事实")
        if item.normalized_value is None or not str(item.normalized_value).strip():
            raise CorporateActionContractError(f"{item.field_name} 缺少规范化值")
        selected[item.field_name] = {
            "value": str(item.normalized_value),
            "unit": item.unit,
            "basis": item.basis,
            "fact_id": item.id,
            "review_id": review_row.id,
            "reviewer_user_id": item.reviewer_user_id,
            "recorded_at": item.recorded_at.isoformat(),
        }

    required = {"record_date", "new_shares_listing_date"}
    if not required.issubset(selected):
        missing = sorted(required - set(selected))
        raise CorporateActionContractError("缺少已确认权益日期：" + ", ".join(missing))

    ratio_fields = [
        name for name in ("bonus_shares_per_10_shares", "capitalization_shares_per_10_shares")
        if name in selected
    ]
    if not ratio_fields:
        raise CorporateActionContractError("缺少已确认送股/转增比例")
    if selected["record_date"]["unit"] != "date" or selected["new_shares_listing_date"]["unit"] != "date":
        raise CorporateActionContractError("登记日和新增股份上市日必须是 date 单位")
    for name in ratio_fields:
        if selected[name]["unit"] != "share" or selected[name]["basis"] != "per_10_shares":
            raise CorporateActionContractError(f"{name} 的单位或计量基准不受支持")

    record_date = _iso_date(selected["record_date"]["value"], "record_date")
    listing_date = _iso_date(selected["new_shares_listing_date"]["value"], "new_shares_listing_date")
    if listing_date < record_date:
        raise CorporateActionContractError("新增股份上市日不得早于股权登记日")

    total_ratio = sum(
        (_positive_decimal(selected[name]["value"], name) for name in ratio_fields),
        Decimal("0"),
    )
    return {
        "event_id": event.id,
        "code": event.code,
        "event_type": event.event_type,
        "action_type": "bonus_or_capitalization_shares",
        "record_date": record_date,
        "effective_date": listing_date,
        "new_shares_per_10_existing_shares": total_ratio,
        "facts": {name: selected[name] for name in sorted(selected)},
        "observation_id": provenance[0],
        "document_sha256": provenance[1],
        "source": provenance[3],
        "source_event_id": provenance[4],
    }
