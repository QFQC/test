"""Trusted corporate-action contracts and paper-account accounting.

Confirmed bonus/capitalization shares, gross cash dividends with FIFO tax
withholding, and explicitly subscribed rights issues with confirmed allotment
are supported through source-bound, idempotent ledger transactions.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
import json
from uuid import uuid4

from sqlalchemy import select

from sqlalchemy import exists, select

from ashare.database import (
    SessionLocal,
    StockPublicEvent,
    StockPublicEventCandidateEvidence,
    StockPublicEventCandidateReview,
    StockPublicEventCorporateActionFact,
    PaperAccount,
    PaperCorporateActionApplication,
    PaperFill,
    PaperPosition,
    PaperLedgerEntry,
    PaperRightsIssueSubscription,
    PaperCashDividendApplication,
    PaperDividendTaxLot,
    PaperDividendTaxAllocation,
    now_shanghai_naive,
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



def apply_confirmed_bonus_share_entitlements(
    event_id: str, as_of_date: date, *, account_id: str
) -> dict:
    """Apply whole-share bonus/capitalization entitlements once the listing date arrives.

    Fractional entitlements are rejected rather than rounded. The account/event
    unique key and row locks make retries idempotent. This operation changes
    positions only; it never fabricates a cash ledger entry.
    """
    if type(as_of_date) is not date:
        raise CorporateActionContractError("as_of_date 必须是纯 date")
    if not isinstance(account_id, str) or not account_id.strip() or len(account_id) > 36:
        raise CorporateActionContractError("account_id 无效")
    contract = get_confirmed_corporate_action_contract(event_id)
    if as_of_date < contract["effective_date"]:
        return {
            "event_id": event_id, "status": "not_effective",
            "effective_date": contract["effective_date"].isoformat(),
            "applied_accounts": 0,
        }

    canonical = json.dumps({
        "event_id": contract["event_id"],
        "code": contract["code"],
        "record_date": contract["record_date"].isoformat(),
        "effective_date": contract["effective_date"].isoformat(),
        "shares_per_10": str(contract["new_shares_per_10_existing_shares"]),
        "document_sha256": contract["document_sha256"],
        "facts": {
            key: {
                "fact_id": value["fact_id"],
                "review_id": value["review_id"],
                "value": value["value"],
            }
            for key, value in sorted(contract["facts"].items())
        },
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    contract_sha256 = sha256(canonical.encode("utf-8")).hexdigest()
    record_date = contract["record_date"]
    effective_date = contract["effective_date"]
    code = contract["code"]
    ratio = contract["new_shares_per_10_existing_shares"]

    with SessionLocal() as session:
        event_lock = session.execute(
            select(StockPublicEvent).where(StockPublicEvent.id == event_id).with_for_update()
        ).scalar_one_or_none()
        if event_lock is None:
            raise LookupError("公开事件不存在")
        fill_account_ids = session.execute(
            select(PaperFill.account_id)
            .where(
                PaperFill.account_id == account_id,
                PaperFill.code == code,
                PaperFill.trade_date <= record_date,
            )
            .distinct()
        ).scalars().all()
        prior_application_account_ids = session.execute(
            select(PaperCorporateActionApplication.account_id)
            .where(
                PaperCorporateActionApplication.account_id == account_id,
                PaperCorporateActionApplication.code == code,
                PaperCorporateActionApplication.effective_date <= record_date,
            )
            .distinct()
        ).scalars().all()
        account_ids = sorted(set(fill_account_ids) | set(prior_application_account_ids))
        applied = []
        for target_account_id in sorted(set(account_ids)):
            account = session.execute(
                select(PaperAccount).where(PaperAccount.id == target_account_id).with_for_update()
            ).scalar_one_or_none()
            if account is None:
                continue
            existing = session.execute(
                select(PaperCorporateActionApplication).where(
                    PaperCorporateActionApplication.account_id == target_account_id,
                    PaperCorporateActionApplication.event_id == event_id,
                ).with_for_update()
            ).scalar_one_or_none()
            if existing is not None:
                if (existing.contract_sha256 != contract_sha256
                        or existing.document_sha256 != contract["document_sha256"]):
                    raise CorporateActionContractError(
                        "已入账公司行为的确认事实发生变化；禁止静默重算或覆盖历史入账"
                    )
                applied.append(existing.entitlement_quantity)
                continue

            later_application = session.execute(
                select(PaperCorporateActionApplication.id).where(
                    PaperCorporateActionApplication.account_id == target_account_id,
                    PaperCorporateActionApplication.code == code,
                    PaperCorporateActionApplication.effective_date > effective_date,
                ).limit(1)
            ).scalar_one_or_none()
            if later_application is not None:
                raise CorporateActionContractError(
                    "该账户已应用更晚生效的公司行为，拒绝倒序补录以免破坏持仓成本及权益链"
                )

            later_fills = session.scalar(
                select(PaperFill.id).where(
                    PaperFill.account_id == target_account_id,
                    PaperFill.code == code,
                    PaperFill.trade_date >= effective_date,
                ).limit(1)
            )
            if later_fills is not None:
                raise CorporateActionContractError(
                    "公司行为尚未在上市生效日撮合前入账，且之后已有成交；为避免错误重算成本/可卖数量，拒绝迟到应用"
                )

            fills = session.execute(
                select(PaperFill.side, PaperFill.quantity).where(
                    PaperFill.account_id == target_account_id,
                    PaperFill.code == code,
                    PaperFill.trade_date <= record_date,
                )
            ).all()
            record_quantity = sum(
                int(quantity) if side == "buy" else -int(quantity)
                for side, quantity in fills
            )
            prior_entitlements = session.execute(
                select(PaperCorporateActionApplication.entitlement_quantity).where(
                    PaperCorporateActionApplication.account_id == target_account_id,
                    PaperCorporateActionApplication.code == code,
                    PaperCorporateActionApplication.effective_date <= record_date,
                )
            ).scalars().all()
            record_quantity += sum(int(value) for value in prior_entitlements)
            if record_quantity <= 0:
                continue
            raw_entitlement = Decimal(record_quantity) * ratio / Decimal("10")
            if raw_entitlement != raw_entitlement.to_integral_value():
                raise CorporateActionContractError(
                    f"账户 {target_account_id} 的权益数量为非整数股，缺少经批准的零股处理规则，拒绝入账"
                )
            entitlement = int(raw_entitlement)
            if entitlement <= 0:
                continue

            position = session.execute(
                select(PaperPosition).where(
                    PaperPosition.account_id == target_account_id,
                    PaperPosition.code == code,
                ).with_for_update()
            ).scalar_one_or_none()
            if position is None:
                current_quantity = 0
                current_sellable = 0
                current_cost = Decimal("0")
            else:
                current_quantity = int(position.quantity)
                current_sellable = int(position.sellable_quantity)
                current_cost = Decimal(str(position.average_cost))

            all_fills = session.execute(
                select(PaperFill.side, PaperFill.quantity).where(
                    PaperFill.account_id == target_account_id,
                    PaperFill.code == code,
                )
            ).all()
            prior_applications = session.execute(
                select(PaperCorporateActionApplication.entitlement_quantity).where(
                    PaperCorporateActionApplication.account_id == target_account_id,
                    PaperCorporateActionApplication.code == code,
                )
            ).scalars().all()
            expected_current_quantity = sum(
                int(quantity) if side == "buy" else -int(quantity)
                for side, quantity in all_fills
            ) + sum(int(value) for value in prior_applications)
            if current_quantity != expected_current_quantity:
                raise CorporateActionContractError(
                    "当前持仓与成交/既有权益应用重建数量不一致，拒绝叠加公司行为"
                )
            if position is None:
                position = PaperPosition(
                    account_id=target_account_id, code=code, quantity=0,
                    sellable_quantity=0, average_cost=Decimal("0"),
                    version=1, updated_at=now_shanghai_naive(),
                )
                session.add(position)
            new_quantity = current_quantity + entitlement
            if new_quantity <= 0 or current_sellable + entitlement > new_quantity:
                raise CorporateActionContractError("公司行为入账将产生非法持仓或可卖数量")
            total_cost = current_cost * current_quantity
            position.quantity = new_quantity
            position.sellable_quantity = current_sellable + entitlement
            position.average_cost = (
                (total_cost / Decimal(new_quantity)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                if new_quantity else Decimal("0")
            )
            position.version += 1
            position.updated_at = now_shanghai_naive()
            application = PaperCorporateActionApplication(
                id=str(uuid4()), account_id=target_account_id, event_id=event_id,
                code=code, record_date=record_date, effective_date=effective_date,
                record_date_quantity=record_quantity,
                entitlement_quantity=entitlement, shares_per_10=ratio,
                document_sha256=contract["document_sha256"],
                contract_sha256=contract_sha256, applied_at=now_shanghai_naive(),
            )
            session.add(application)
            session.flush()
            applied.append(entitlement)
        session.commit()

    return {
        "event_id": event_id,
        "status": "applied",
        "effective_date": effective_date.isoformat(),
        "applied_accounts": len(applied),
        "total_entitlement_shares": sum(applied),
        "contract_sha256": contract_sha256,
    }


_SUPPORTED_CASH_DIVIDEND_FACTS = {
    "record_date", "ex_dividend_date", "payment_date", "cash_dividend_per_10_shares", "cash_dividend_per_share",
}
_SUPPORTED_RIGHTS_ISSUE_FACTS = {
    "record_date", "subscription_start_date", "subscription_end_date",
    "new_shares_listing_date", "rights_shares_per_10_shares", "rights_issue_price_per_share",
}


def _load_confirmed_action_facts(event_id: str, expected_event_type: str, allowed_fields: set[str]):
    """Load one coherent set of current manually confirmed facts for an action."""
    if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 64:
        raise CorporateActionContractError("event_id 无效")
    with SessionLocal() as session:
        event = session.get(StockPublicEvent, event_id)
        if event is None:
            raise LookupError("公开事件不存在")
        if event.event_type != expected_event_type:
            raise CorporateActionContractError(f"事件类型必须为 {expected_event_type}")
        review = StockPublicEventCandidateReview
        fact = StockPublicEventCorporateActionFact
        evidence = StockPublicEventCandidateEvidence
        active_review = ~exists(select(1).where(review.supersedes_review_id == review.id))
        active_fact = ~exists(select(1).where(fact.supersedes_fact_id == fact.id))
        rows = session.execute(
            select(fact, review).join(review, review.id == fact.review_id).join(
                evidence,
                (evidence.event_id == fact.event_id)
                & (evidence.observation_id == fact.observation_id)
                & (evidence.candidate_fingerprint_sha256 == fact.candidate_fingerprint_sha256)
                & (evidence.field_name == fact.field_name),
            ).where(
                fact.event_id == event_id, review.event_id == event_id,
                review.decision == "confirmed_in_document", active_review, active_fact,
            ).order_by(fact.recorded_at, fact.id)
        ).all()
    selected, provenance = {}, None
    for item, review_row in rows:
        if item.field_name not in allowed_fields:
            continue
        identity = (item.observation_id, item.document_sha256, item.code, item.source, item.source_event_id)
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
            or item.code != event.code
            or item.source != event.source
            or item.source_event_id != event.source_event_id
        ):
            raise CorporateActionContractError("人工确认事实与公开事件身份不一致")
        if item.field_name in selected:
            raise CorporateActionContractError(f"存在多个当前有效的 {item.field_name} 确认事实")
        if not str(item.normalized_value or "").strip():
            raise CorporateActionContractError(f"{item.field_name} 缺少规范化值")
        selected[item.field_name] = {
            "value": str(item.normalized_value), "unit": item.unit, "basis": item.basis,
            "fact_id": item.id, "review_id": review_row.id,
            "reviewer_user_id": item.reviewer_user_id, "recorded_at": item.recorded_at.isoformat(),
        }
    if not selected or provenance is None:
        raise CorporateActionContractError("没有完整的人工确认权益事实")
    return event, selected, provenance


def get_confirmed_cash_dividend_contract(event_id: str) -> dict:
    """Assemble a provenance-checked dividend contract without posting cash or tax."""
    event, facts, provenance = _load_confirmed_action_facts(
        event_id, "dividend", _SUPPORTED_CASH_DIVIDEND_FACTS
    )
    required = {"record_date", "payment_date"}
    missing = sorted(required - set(facts))
    amount_fields = {"cash_dividend_per_10_shares", "cash_dividend_per_share"} & set(facts)
    if missing or not amount_fields:
        details = missing + ([] if amount_fields else ["cash_dividend_per_10_shares 或 cash_dividend_per_share"])
        raise CorporateActionContractError("缺少已确认现金分红事实：" + ", ".join(details))
    if len(amount_fields) != 1:
        raise CorporateActionContractError("现金分红同时存在每股和每十股金额，拒绝自行选择")
    for name in ("record_date", "payment_date"):
        if facts[name]["unit"] != "date":
            raise CorporateActionContractError(f"{name} 必须是 date 单位")
    amount_field = next(iter(amount_fields))
    amount = facts[amount_field]
    expected_basis = "per_10_shares" if amount_field == "cash_dividend_per_10_shares" else "per_share"
    if amount["unit"] != "CNY" or amount["basis"] != expected_basis:
        raise CorporateActionContractError("现金分红金额单位或计量基准不受支持")
    cash_per_10 = _positive_decimal(amount["value"], amount_field)
    if amount_field == "cash_dividend_per_share":
        cash_per_10 *= Decimal("10")
    record_date = _iso_date(facts["record_date"]["value"], "record_date")
    payment_date = _iso_date(facts["payment_date"]["value"], "payment_date")
    ex_date = None
    if "ex_dividend_date" in facts:
        if facts["ex_dividend_date"]["unit"] != "date":
            raise CorporateActionContractError("ex_dividend_date 必须是 date 单位")
        ex_date = _iso_date(facts["ex_dividend_date"]["value"], "ex_dividend_date")
        if ex_date < record_date:
            raise CorporateActionContractError("除息日不得早于股权登记日")
    if payment_date < record_date:
        raise CorporateActionContractError("派息日不得早于股权登记日")
    return {
        "event_id": event.id, "code": event.code, "event_type": event.event_type,
        "action_type": "cash_dividend", "record_date": record_date,
        "ex_dividend_date": ex_date, "payment_date": payment_date,
        "cash_cny_per_10_shares": cash_per_10,
        "tax_policy": "cn_a_share_individual_fifo_withholding_20_10_0",
        "facts": facts, "observation_id": provenance[0], "document_sha256": provenance[1],
        "source": provenance[3], "source_event_id": provenance[4],
    }


def get_confirmed_rights_issue_contract(event_id: str) -> dict:
    """Assemble a provenance-checked rights contract without subscribing or debiting cash."""
    event, facts, provenance = _load_confirmed_action_facts(
        event_id, "rights_issue", _SUPPORTED_RIGHTS_ISSUE_FACTS
    )
    required = {
        "record_date", "subscription_start_date", "subscription_end_date",
        "new_shares_listing_date", "rights_shares_per_10_shares", "rights_issue_price_per_share",
    }
    missing = sorted(required - set(facts))
    if missing:
        raise CorporateActionContractError("缺少已确认配股事实：" + ", ".join(missing))
    for name in ("record_date", "subscription_start_date", "subscription_end_date", "new_shares_listing_date"):
        if facts[name]["unit"] != "date":
            raise CorporateActionContractError(f"{name} 必须是 date 单位")
    ratio, price = facts["rights_shares_per_10_shares"], facts["rights_issue_price_per_share"]
    if ratio["unit"] != "share" or ratio["basis"] != "per_10_shares":
        raise CorporateActionContractError("配股比例必须明确为股/每十股")
    if price["unit"] != "CNY_per_share" or price["basis"] != "per_share":
        raise CorporateActionContractError("配股价格必须明确为 CNY/股")
    record_date = _iso_date(facts["record_date"]["value"], "record_date")
    start_date = _iso_date(facts["subscription_start_date"]["value"], "subscription_start_date")
    end_date = _iso_date(facts["subscription_end_date"]["value"], "subscription_end_date")
    listing_date = _iso_date(facts["new_shares_listing_date"]["value"], "new_shares_listing_date")
    if not record_date <= start_date <= end_date <= listing_date:
        raise CorporateActionContractError("配股登记日、认购期和新增股份上市日顺序无效")
    return {
        "event_id": event.id, "code": event.code, "event_type": event.event_type,
        "action_type": "rights_issue", "record_date": record_date,
        "subscription_start_date": start_date, "subscription_end_date": end_date,
        "new_shares_listing_date": listing_date,
        "rights_shares_per_10_existing_shares": _positive_decimal(ratio["value"], "rights_shares_per_10_shares"),
        "subscription_price_cny": _positive_decimal(price["value"], "rights_issue_price_per_share"),
        "default_decision": "waive_unless_explicitly_subscribed",
        "facts": facts, "observation_id": provenance[0], "document_sha256": provenance[1],
        "source": provenance[3], "source_event_id": provenance[4],
    }


def _anniversary(value: date, *, months: int = 0, years: int = 0) -> date:
    import calendar
    month_index = value.month - 1 + months + years * 12
    year, month = value.year + month_index // 12, month_index % 12 + 1
    return date(year, month, min(value.day, calendar.monthrange(year, month)[1]))


def _dividend_tax_rate(acquisition_date: date, sale_date: date) -> Decimal:
    if sale_date < acquisition_date:
        raise CorporateActionContractError("卖出日期早于原始取得日期，拒绝计税")
    if sale_date <= _anniversary(acquisition_date, months=1):
        return Decimal("0.2")
    if sale_date <= _anniversary(acquisition_date, years=1):
        return Decimal("0.1")
    return Decimal("0")


def _build_dividend_tax_lots(session, *, account_id: str, application, code: str,
                             record_date: date, cash_per_share: Decimal) -> list:
    prior_bonus = session.scalar(select(PaperCorporateActionApplication.id).where(
        PaperCorporateActionApplication.account_id == account_id,
        PaperCorporateActionApplication.code == code,
        PaperCorporateActionApplication.effective_date <= record_date,
    ).limit(1))
    if prior_bonus is not None:
        raise CorporateActionContractError("登记日前存在送转股，缺少原始批次继承关系，拒绝估算分红税")
    fills = session.scalars(select(PaperFill).where(
        PaperFill.account_id == account_id, PaperFill.code == code,
        PaperFill.trade_date <= record_date,
    ).order_by(PaperFill.trade_date, PaperFill.created_at, PaperFill.id)).all()
    rights = session.scalars(select(PaperRightsIssueSubscription).where(
        PaperRightsIssueSubscription.account_id == account_id,
        PaperRightsIssueSubscription.code == code,
        PaperRightsIssueSubscription.status != "pending_allotment",
        PaperRightsIssueSubscription.new_shares_listing_date <= record_date,
    ).order_by(PaperRightsIssueSubscription.new_shares_listing_date,
               PaperRightsIssueSubscription.settled_at, PaperRightsIssueSubscription.id)).all()
    if any(item.settled_at is None or item.allotted_quantity is None
           or item.allotted_quantity < 0 for item in rights):
        raise CorporateActionContractError("登记日前配股批次缺少可信结算数量或结算时间，拒绝计税")
    events = [(x.trade_date, 2 if x.side == "buy" else 1, x.created_at, x.id, "fill", x) for x in fills]
    events += [(x.new_shares_listing_date, 0, x.settled_at, x.id, "rights", x)
               for x in rights if x.allotted_quantity and x.allotted_quantity > 0]
    events.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
    lots = []
    for _, _, _, _, kind, item in events:
        if kind == "rights":
            lots.append({"date": item.new_shares_listing_date, "fill_id": None,
                         "rights_id": item.id, "quantity": int(item.allotted_quantity)})
        elif item.side == "sell":
            remaining = int(item.quantity)
            for lot in lots:
                used = min(remaining, lot["quantity"])
                lot["quantity"] -= used
                remaining -= used
                if not remaining:
                    break
            if remaining:
                raise CorporateActionContractError("登记日前卖出数量超过可追踪批次，拒绝计税")
        else:
            lots.append({"date": item.trade_date, "fill_id": item.id,
                         "rights_id": None, "quantity": int(item.quantity)})
    lots = [x for x in lots if x["quantity"] > 0]
    if sum(x["quantity"] for x in lots) != int(application.eligible_quantity):
        raise CorporateActionContractError("分红登记日可追踪批次数量与权益数量不一致，拒绝计税")
    created = []
    for item in lots:
        lot = PaperDividendTaxLot(
            id=str(uuid4()), account_id=account_id, application_id=application.id,
            code=code, acquisition_date=item["date"], source_fill_id=item["fill_id"],
            source_rights_subscription_id=item["rights_id"],
            original_quantity=item["quantity"], remaining_quantity=item["quantity"],
            cash_per_share=cash_per_share, created_at=now_shanghai_naive())
        session.add(lot)
        created.append(lot)
    session.flush()
    return created


def _allocate_dividend_tax_for_sale(session, *, account_id: str, fill, application,
                                    lots: list | None = None) -> list:
    if fill.side != "sell" or fill.trade_date <= application.record_date:
        return []
    existing = session.scalars(select(PaperDividendTaxAllocation).where(
        PaperDividendTaxAllocation.account_id == account_id,
        PaperDividendTaxAllocation.application_id == application.id,
        PaperDividendTaxAllocation.fill_id == fill.id)).all()
    if existing:
        return existing
    if lots is None:
        lots = session.scalars(select(PaperDividendTaxLot).where(
            PaperDividendTaxLot.account_id == account_id,
            PaperDividendTaxLot.application_id == application.id,
            PaperDividendTaxLot.remaining_quantity > 0).order_by(
                PaperDividendTaxLot.acquisition_date, PaperDividendTaxLot.id).with_for_update()).all()
    remaining, allocations = int(fill.quantity), []
    for lot in lots:
        if remaining <= 0:
            break
        used = min(remaining, int(lot.remaining_quantity))
        if used <= 0:
            continue
        rate = _dividend_tax_rate(lot.acquisition_date, fill.trade_date)
        amount = (Decimal(str(lot.cash_per_share)) * used * rate).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP)
        allocation = PaperDividendTaxAllocation(
            id=str(uuid4()), account_id=account_id, application_id=application.id,
            tax_lot_id=lot.id, fill_id=fill.id, sale_date=fill.trade_date,
            sold_quantity=used, tax_rate=rate, tax_amount=amount,
            created_at=now_shanghai_naive())
        session.add(allocation)
        lot.remaining_quantity -= used
        allocations.append(allocation)
        remaining -= used
    session.flush()
    return allocations


def _post_dividend_tax_allocations(session, *, account, allocations, now) -> Decimal:
    session.flush()
    latest_ledger_at = session.scalars(select(PaperLedgerEntry.created_at).where(
        PaperLedgerEntry.account_id == account.id,
    ).order_by(PaperLedgerEntry.created_at.desc(), PaperLedgerEntry.id.desc()).limit(1)).first()
    ledger_time = now
    if latest_ledger_at is not None and ledger_time <= latest_ledger_at:
        ledger_time = latest_ledger_at + timedelta(microseconds=1)
    total = Decimal("0")
    for index, allocation in enumerate(allocations):
        amount = Decimal(str(allocation.tax_amount)).quantize(Decimal("0.0001"))
        if amount <= 0:
            continue
        key = f"cash-dividend-tax:{allocation.id}"
        existing = session.scalar(select(PaperLedgerEntry).where(
            PaperLedgerEntry.account_id == account.id,
            PaperLedgerEntry.idempotency_key == key))
        if existing is not None:
            if existing.reference_id != allocation.id or Decimal(str(existing.amount)) != -amount:
                raise CorporateActionContractError("分红税款账本与 FIFO 分摊记录不一致")
            continue
        if account.cash_balance < amount:
            raise CorporateActionContractError("现金余额不足以扣缴分红税款，拒绝形成负现金")
        account.cash_balance = (Decimal(str(account.cash_balance)) - amount).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP)
        session.add(PaperLedgerEntry(
            id=str(uuid4()), account_id=account.id, idempotency_key=key,
            event_type="corporate_action", reference_id=allocation.id,
            amount=-amount, balance_after=account.cash_balance,
            created_at=ledger_time + timedelta(microseconds=index)))
        total += amount
    return total


def apply_dividend_tax_to_sell_fill(session, *, account, fill) -> Decimal:
    applications = session.scalars(select(PaperCashDividendApplication).where(
        PaperCashDividendApplication.account_id == account.id,
        PaperCashDividendApplication.code == fill.code,
        PaperCashDividendApplication.record_date < fill.trade_date,
        PaperCashDividendApplication.applied_at <= fill.created_at).order_by(
            PaperCashDividendApplication.record_date, PaperCashDividendApplication.id)).all()
    total = Decimal("0")
    for application in applications:
        if not application.tax_lots_initialized:
            lots = _build_dividend_tax_lots(
                session, account_id=account.id, application=application,
                code=application.code, record_date=application.record_date,
                cash_per_share=application.cash_per_share)
            application.tax_lots_initialized = True
            historical_sales = session.scalars(select(PaperFill).where(
                PaperFill.account_id == account.id,
                PaperFill.code == application.code,
                PaperFill.side == "sell",
                PaperFill.trade_date > application.record_date,
                PaperFill.trade_date <= fill.trade_date,
            ).order_by(PaperFill.trade_date, PaperFill.created_at, PaperFill.id)).all()
            allocations = []
            for historical_fill in historical_sales:
                allocations.extend(_allocate_dividend_tax_for_sale(
                    session, account_id=account.id, fill=historical_fill,
                    application=application, lots=lots))
        else:
            allocations = _allocate_dividend_tax_for_sale(
                session, account_id=account.id, fill=fill, application=application)
        total += _post_dividend_tax_allocations(
            session, account=account, allocations=allocations, now=fill.created_at)
    if total:
        account.version += 1
        account.updated_at = fill.created_at
    return total


def apply_confirmed_cash_dividend(event_id: str, as_of_date: date, *, account_id: str) -> dict:
    """Credit gross dividend cash on/after payment date; withholding occurs on disposal."""
    if type(as_of_date) is not date:
        raise CorporateActionContractError("as_of_date 必须是纯 date")
    if not isinstance(account_id, str) or not account_id.strip() or len(account_id) > 36:
        raise CorporateActionContractError("account_id 无效")
    contract = get_confirmed_cash_dividend_contract(event_id)
    if as_of_date < contract["payment_date"]:
        return {"event_id": event_id, "status": "not_payable",
                "payment_date": contract["payment_date"].isoformat(), "applied_accounts": 0}
    from ashare.database import PaperCashDividendApplication, PaperLedgerEntry
    from decimal import ROUND_HALF_UP
    cash_per_share = contract["cash_cny_per_10_shares"] / Decimal("10")
    canonical = json.dumps({
        "event_id": contract["event_id"], "code": contract["code"],
        "record_date": contract["record_date"].isoformat(),
        "payment_date": contract["payment_date"].isoformat(),
        "cash_per_10": str(contract["cash_cny_per_10_shares"]),
        "document_sha256": contract["document_sha256"],
        "facts": {k: {"fact_id": v["fact_id"], "review_id": v["review_id"], "value": v["value"]}
                  for k, v in sorted(contract["facts"].items())},
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    contract_sha256 = sha256(canonical.encode("utf-8")).hexdigest()
    code, record_date = contract["code"], contract["record_date"]
    with SessionLocal() as session:
        session.execute(select(StockPublicEvent).where(StockPublicEvent.id == event_id).with_for_update()).scalar_one()
        account = session.execute(select(PaperAccount).where(PaperAccount.id == account_id).with_for_update()).scalar_one_or_none()
        if account is None:
            raise LookupError("模拟账户不存在")
        existing = session.execute(select(PaperCashDividendApplication).where(
            PaperCashDividendApplication.account_id == account_id,
            PaperCashDividendApplication.event_id == event_id,
        ).with_for_update()).scalar_one_or_none()
        if existing is not None:
            if existing.contract_sha256 != contract_sha256 or existing.document_sha256 != contract["document_sha256"]:
                raise CorporateActionContractError("已入账现金分红确认事实发生变化，拒绝覆盖历史入账")
            return {"event_id": event_id, "status": "already_applied",
                    "application_id": existing.id, "gross_amount": str(existing.gross_amount),
                    "eligible_quantity": existing.eligible_quantity}
        fills = session.execute(select(PaperFill.side, PaperFill.quantity).where(
            PaperFill.account_id == account_id, PaperFill.code == code,
            PaperFill.trade_date <= record_date,
        )).all()
        prior = session.execute(select(PaperCorporateActionApplication.entitlement_quantity).where(
            PaperCorporateActionApplication.account_id == account_id,
            PaperCorporateActionApplication.code == code,
            PaperCorporateActionApplication.effective_date <= record_date,
        )).scalars().all()
        rights_prior = session.scalars(select(PaperRightsIssueSubscription).where(
            PaperRightsIssueSubscription.account_id == account_id,
            PaperRightsIssueSubscription.code == code,
            PaperRightsIssueSubscription.status != "pending_allotment",
            PaperRightsIssueSubscription.new_shares_listing_date <= record_date)).all()
        if any(item.settled_at is None or item.allotted_quantity is None
               or item.allotted_quantity < 0 for item in rights_prior):
            raise CorporateActionContractError("登记日前配股批次缺少可信结算数量或结算时间，拒绝计税")
        eligible_quantity = sum(int(q) if side == "buy" else -int(q) for side, q in fills)
        eligible_quantity += sum(int(q) for q in prior)
        eligible_quantity += sum(int(item.allotted_quantity or 0) for item in rights_prior)
        if eligible_quantity <= 0:
            return {"event_id": event_id, "status": "no_entitlement", "eligible_quantity": 0}
        gross_amount = (cash_per_share * eligible_quantity).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if gross_amount <= 0:
            raise CorporateActionContractError("现金分红金额舍入后为零，拒绝入账")
        now, application_id = now_shanghai_naive(), str(uuid4())
        application = PaperCashDividendApplication(
            id=application_id, account_id=account_id, event_id=event_id, code=code,
            record_date=record_date, payment_date=contract["payment_date"],
            eligible_quantity=eligible_quantity, cash_per_share=cash_per_share,
            gross_amount=gross_amount, document_sha256=contract["document_sha256"],
            contract_sha256=contract_sha256, applied_at=now,
        )
        session.add(application)
        session.flush()
        lots = _build_dividend_tax_lots(session, account_id=account_id,
            application=application, code=code, record_date=record_date,
            cash_per_share=cash_per_share)
        application.tax_lots_initialized = True
        prior_sales = session.scalars(select(PaperFill).where(
            PaperFill.account_id == account_id, PaperFill.code == code,
            PaperFill.side == "sell", PaperFill.trade_date > record_date,
            PaperFill.trade_date <= as_of_date).order_by(
                PaperFill.trade_date, PaperFill.created_at, PaperFill.id)).all()
        allocations = []
        for fill in prior_sales:
            allocations.extend(_allocate_dividend_tax_for_sale(
                session, account_id=account_id, fill=fill,
                application=application, lots=lots))
        account.cash_balance = (Decimal(str(account.cash_balance)) + gross_amount).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP)
        account.version += 1
        account.updated_at = now
        session.add(PaperLedgerEntry(
            id=str(uuid4()), account_id=account_id,
            idempotency_key=f"cash-dividend:{application_id}",
            event_type="corporate_action", reference_id=application_id,
            amount=gross_amount, balance_after=account.cash_balance, created_at=now))
        tax_withheld = _post_dividend_tax_allocations(
            session, account=account, allocations=allocations, now=now)
        session.commit()
    return {"event_id": event_id, "status": "applied", "application_id": application_id,
            "eligible_quantity": eligible_quantity, "gross_amount": str(gross_amount),
            "cash_per_share": str(cash_per_share),
            "payment_date": contract["payment_date"].isoformat(),
            "tax_policy": contract["tax_policy"], "tax_withheld": str(tax_withheld),
            "tax_allocations": len(allocations)}


def subscribe_confirmed_rights_issue(
    event_id: str, *, account_id: str, quantity: int, as_of_date: date,
) -> dict:
    """Debit only an explicit subscription; never invent or credit an allotment."""
    if type(as_of_date) is not date:
        raise CorporateActionContractError("as_of_date 必须是纯 date")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
        raise CorporateActionContractError("认购数量必须是正整数")
    if not isinstance(account_id, str) or not account_id.strip() or len(account_id) > 36:
        raise CorporateActionContractError("account_id 无效")
    contract = get_confirmed_rights_issue_contract(event_id)
    if not contract["subscription_start_date"] <= as_of_date <= contract["subscription_end_date"]:
        raise CorporateActionContractError("当前日期不在已确认的配股认购窗口内")
    canonical = json.dumps({
        "event_id": contract["event_id"], "code": contract["code"],
        "record_date": contract["record_date"].isoformat(),
        "subscription_start_date": contract["subscription_start_date"].isoformat(),
        "subscription_end_date": contract["subscription_end_date"].isoformat(),
        "new_shares_listing_date": contract["new_shares_listing_date"].isoformat(),
        "ratio": str(contract["rights_shares_per_10_existing_shares"]),
        "price": str(contract["subscription_price_cny"]),
        "document_sha256": contract["document_sha256"],
        "facts": {k: {"fact_id": v["fact_id"], "review_id": v["review_id"], "value": v["value"]}
                  for k, v in sorted(contract["facts"].items())},
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    contract_sha256 = sha256(canonical.encode("utf-8")).hexdigest()
    ratio = contract["rights_shares_per_10_existing_shares"]
    price = contract["subscription_price_cny"]
    from decimal import ROUND_HALF_UP
    with SessionLocal() as session:
        session.execute(
            select(StockPublicEvent).where(StockPublicEvent.id == event_id).with_for_update()
        ).scalar_one()
        account = session.execute(
            select(PaperAccount).where(PaperAccount.id == account_id).with_for_update()
        ).scalar_one_or_none()
        if account is None:
            raise LookupError("模拟账户不存在")
        existing = session.execute(select(PaperRightsIssueSubscription).where(
            PaperRightsIssueSubscription.account_id == account_id,
            PaperRightsIssueSubscription.event_id == event_id,
        ).with_for_update()).scalar_one_or_none()
        if existing is not None:
            if existing.contract_sha256 != contract_sha256 or existing.document_sha256 != contract["document_sha256"]:
                raise CorporateActionContractError("已提交配股认购的确认事实发生变化，拒绝覆盖历史认购")
            if existing.subscribed_quantity != quantity:
                raise CorporateActionContractError("该账户已提交不同数量的配股认购，不允许重复改写")
            return {
                "event_id": event_id, "status": existing.status,
                "subscription_id": existing.id, "subscribed_quantity": existing.subscribed_quantity,
                "unsubscribed_quantity": existing.unsubscribed_quantity,
                "subscription_amount": str(existing.subscription_amount),
                "allotment": "awaiting_confirmed_result",
            }
        fills = session.execute(select(PaperFill.side, PaperFill.quantity).where(
            PaperFill.account_id == account_id, PaperFill.code == contract["code"],
            PaperFill.trade_date <= contract["record_date"],
        )).all()
        prior = session.execute(select(PaperCorporateActionApplication.entitlement_quantity).where(
            PaperCorporateActionApplication.account_id == account_id,
            PaperCorporateActionApplication.code == contract["code"],
            PaperCorporateActionApplication.effective_date <= contract["record_date"],
        )).scalars().all()
        eligible_shares = sum(int(q) if side == "buy" else -int(q) for side, q in fills)
        eligible_shares += sum(int(q) for q in prior)
        if eligible_shares <= 0:
            raise CorporateActionContractError("登记日没有可确认的配股权益持仓")
        exact_entitlement = Decimal(eligible_shares) * ratio / Decimal("10")
        if exact_entitlement != exact_entitlement.to_integral_value():
            raise CorporateActionContractError("配股权益数量产生非整数股，缺少已批准的零股处理规则，拒绝认购")
        entitled_quantity = int(exact_entitlement)
        if quantity > entitled_quantity:
            raise CorporateActionContractError("认购数量超过登记日已确认配股权益")
        amount = (price * quantity).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        amount = amount.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        if amount <= 0:
            raise CorporateActionContractError("配股认购金额无效")
        available_cash = Decimal(str(account.cash_balance)) - Decimal(str(account.reserved_cash))
        if available_cash < amount:
            raise CorporateActionContractError("可用资金不足，拒绝配股认购；不得透支或占用订单预留资金")
        now, subscription_id = now_shanghai_naive(), str(uuid4())
        account.cash_balance = (Decimal(str(account.cash_balance)) - amount).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
        account.version += 1
        account.updated_at = now
        session.add(PaperRightsIssueSubscription(
            id=subscription_id, account_id=account_id, event_id=event_id,
            code=contract["code"], record_date=contract["record_date"],
            subscription_start_date=contract["subscription_start_date"],
            subscription_end_date=contract["subscription_end_date"],
            new_shares_listing_date=contract["new_shares_listing_date"],
            entitled_quantity=entitled_quantity, subscribed_quantity=quantity,
            unsubscribed_quantity=entitled_quantity - quantity,
            subscription_price=price, subscription_amount=amount,
            status="pending_allotment", document_sha256=contract["document_sha256"],
            contract_sha256=contract_sha256, created_at=now,
        ))
        session.add(PaperLedgerEntry(
            id=str(uuid4()), account_id=account_id,
            idempotency_key=f"rights-subscription:{subscription_id}",
            event_type="corporate_action", reference_id=subscription_id,
            amount=-amount, balance_after=account.cash_balance, created_at=now,
        ))
        session.commit()
    return {
        "event_id": event_id, "status": "pending_allotment",
        "subscription_id": subscription_id, "entitled_quantity": entitled_quantity,
        "subscribed_quantity": quantity, "unsubscribed_quantity": entitled_quantity - quantity,
        "subscription_price": str(price), "subscription_amount": str(amount),
        "new_shares_listing_date": contract["new_shares_listing_date"].isoformat(),
        "allotment": "awaiting_confirmed_result",
    }


def settle_confirmed_rights_issue_allotment(event_id: str, *, account_id: str, as_of_date: date) -> dict:
    """Settle a rights subscription only from a current manually confirmed allotment fact."""
    if type(as_of_date) is not date:
        raise CorporateActionContractError("as_of_date 必须是纯 date")
    if not isinstance(account_id, str) or not account_id.strip() or len(account_id) > 36:
        raise CorporateActionContractError("account_id 无效")
    contract = get_confirmed_rights_issue_contract(event_id)
    event, facts, provenance = _load_confirmed_action_facts(
        event_id, "rights_issue", {"actual_allotted_quantity"}
    )
    fact = facts["actual_allotted_quantity"]
    if fact["unit"] != "share" or fact["basis"] != "total_quantity":
        raise CorporateActionContractError("实际配售数量必须是 share/total_quantity")
    try:
        value = Decimal(fact["value"])
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise CorporateActionContractError("实际配售数量无效") from exc
    if not value.is_finite() or value < 0 or value != value.to_integral_value():
        raise CorporateActionContractError("实际配售数量必须是非负整数")
    allotted = int(value)
    if as_of_date < contract["new_shares_listing_date"]:
        raise CorporateActionContractError("新增股份上市日之前不得入账配售股份")
    from decimal import ROUND_HALF_UP
    with SessionLocal() as session:
        session.execute(select(StockPublicEvent).where(
            StockPublicEvent.id == event_id
        ).with_for_update()).scalar_one()
        account = session.execute(select(PaperAccount).where(
            PaperAccount.id == account_id
        ).with_for_update()).scalar_one_or_none()
        if account is None:
            raise LookupError("模拟账户不存在")
        sub = session.execute(select(PaperRightsIssueSubscription).where(
            PaperRightsIssueSubscription.account_id == account_id,
            PaperRightsIssueSubscription.event_id == event_id,
        ).with_for_update()).scalar_one_or_none()
        if sub is None:
            raise LookupError("本人账户不存在该事件的配股认购记录")
        if sub.code != event.code or allotted > sub.subscribed_quantity:
            raise CorporateActionContractError("实际配售证券或数量与本人认购记录不匹配")
        if sub.status != "pending_allotment":
            if (sub.allotment_fact_id != fact["fact_id"]
                    or sub.allotment_review_id != fact["review_id"]
                    or sub.allotment_document_sha256 != provenance[1]
                    or sub.allotted_quantity != allotted):
                raise CorporateActionContractError("已结算配售事实发生变化，拒绝覆盖历史结算")
            return {"event_id": event_id, "status": sub.status,
                    "subscription_id": sub.id, "allotted_quantity": sub.allotted_quantity,
                    "refund_amount": str(sub.refund_amount), "waived_quantity": sub.waived_quantity}
        later_fill = session.execute(select(PaperFill.id).where(
            PaperFill.account_id == account_id,
            PaperFill.code == sub.code,
            PaperFill.trade_date >= contract["new_shares_listing_date"],
        ).limit(1)).first()
        if later_fill is not None:
            raise CorporateActionContractError("新增股份上市日后已有成交，拒绝迟到配售补录以免重写持仓和 T+1 历史")
        allotted_cost = (contract["subscription_price_cny"] * allotted).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        refund = (sub.subscription_amount - allotted_cost).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
        if refund < 0:
            raise CorporateActionContractError("确认配售金额超过已扣认购款，拒绝结算")
        now = now_shanghai_naive()
        if allotted:
            position = session.execute(select(PaperPosition).where(
                PaperPosition.account_id == account_id,
                PaperPosition.code == sub.code,
            ).with_for_update()).scalar_one_or_none()
            if position is None:
                position = PaperPosition(
                    account_id=account_id, code=sub.code, quantity=0,
                    sellable_quantity=0, average_cost=Decimal("0"),
                    version=1, updated_at=now,
                )
                session.add(position)
            old_qty = int(position.quantity)
            new_qty = old_qty + allotted
            old_cost = Decimal(str(position.average_cost)) * old_qty
            new_cost = old_cost + allotted_cost
            position.quantity = new_qty
            position.sellable_quantity = int(position.sellable_quantity) + allotted
            position.average_cost = (new_cost / Decimal(new_qty)).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP
            )
            position.version += 1
            position.updated_at = now
        if refund:
            account.cash_balance = (Decimal(str(account.cash_balance)) + refund).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP
            )
            session.add(PaperLedgerEntry(
                id=str(uuid4()), account_id=account_id,
                idempotency_key=f"rights-refund:{sub.id}",
                event_type="corporate_action", reference_id=sub.id,
                amount=refund, balance_after=account.cash_balance, created_at=now,
            ))
        account.version += 1
        account.updated_at = now
        sub.allotted_quantity = allotted
        sub.refund_amount = refund
        sub.waived_quantity = sub.unsubscribed_quantity
        sub.allotment_fact_id = fact["fact_id"]
        sub.allotment_review_id = fact["review_id"]
        sub.allotment_document_sha256 = provenance[1]
        sub.settled_at = now
        sub.status = ("not_allotted" if allotted == 0 else
                      "allotted" if allotted == sub.subscribed_quantity else
                      "partially_allotted")
        session.commit()
    return {"event_id": event_id, "status": sub.status,
            "subscription_id": sub.id, "allotted_quantity": allotted,
            "subscribed_quantity": sub.subscribed_quantity,
            "waived_quantity": sub.waived_quantity, "refund_amount": str(refund),
            "new_shares_listing_date": contract["new_shares_listing_date"].isoformat(),
            "allotment_fact_id": fact["fact_id"]}
