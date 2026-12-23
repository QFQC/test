"""Free public CNINFO announcement provider.

This is an explicitly invoked ingestion service. It does not register or start
scheduler jobs. CNINFO's web query endpoint is public but not a versioned SLA
API; callers must respect its published terms, rate limits and access controls.
"""
from __future__ import annotations

import argparse
import hashlib
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
import json
import os
import re
import time
import uuid
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPCookieProcessor, HTTPRedirectHandler
from http.cookiejar import CookieJar
from zoneinfo import ZoneInfo

from ashare.data.public_events_service import upsert_public_events
from ashare.data.stock_service import normalize_stock_code
from sqlalchemy import select

from ashare.database import SessionLocal, StockPublicEvent, StockPublicEventScan, now_shanghai_naive

SEARCH_PAGE = "https://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search"
TOP_SEARCH = "https://www.cninfo.com.cn/new/information/topSearch/query"
ANNOUNCEMENT_QUERY = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
STATIC_BASE = "https://static.cninfo.com.cn/"
SOURCE = "cninfo_public"
MAX_PAGE_SIZE = 30
MAX_PAGES = 20
QUERY_DEFINITION_VERSION = "cninfo-public-announcement-v1"
MIN_REQUEST_INTERVAL_SECONDS = 0.6
USER_AGENT = "StockResearch/1.0 (public disclosure retrieval)"


def _opener():
    return build_opener(HTTPCookieProcessor(CookieJar()))


def _request_json(opener, url: str, *, data: bytes | None = None, content_type: str = "application/x-www-form-urlencoded; charset=UTF-8"):
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": SEARCH_PAGE,
        "Origin": "https://www.cninfo.com.cn",
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
    }
    if data is not None:
        headers["Content-Type"] = content_type
    request = Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with opener.open(request, timeout=20) as response:
        if response.status != 200:
            raise RuntimeError(f"CNINFO HTTP 状态异常：{response.status}")
        raw = response.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError("CNINFO 响应超过 8 MiB 安全限制")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("CNINFO 返回内容不是有效 UTF-8 JSON") from exc
    if not isinstance(value, (dict, list)):
        raise ValueError("CNINFO 返回结构不是 JSON 对象或数组")
    return value


def _resolve_org_id(opener, code: str) -> str:
    payload = json.dumps({"keyWord": code, "maxSecNum": 10, "maxListNum": 10}).encode("utf-8")
    data = _request_json(opener, TOP_SEARCH, data=payload, content_type="application/json; charset=UTF-8")
    candidates = data if isinstance(data, list) else (data.get("stockList") or data.get("data") or [])
    if not isinstance(candidates, list):
        raise ValueError("CNINFO 股票检索返回结构异常")
    matches = [
        row for row in candidates
        if isinstance(row, dict) and str(row.get("code") or "").strip() == code
    ]
    if len(matches) != 1:
        raise ValueError("CNINFO 未能唯一解析该股票的 orgId；拒绝猜测证券标识")
    org_id = str(matches[0].get("orgId") or "").strip()
    if not org_id or len(org_id) > 32:
        raise ValueError("CNINFO 返回的 orgId 无效")
    return org_id


def _published_at(value) -> datetime:
    try:
        if type(value) is int:
            milliseconds = value
        elif isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
            milliseconds = int(value.strip())
        else:
            raise ValueError
        if milliseconds <= 0:
            raise ValueError
        return datetime.fromtimestamp(milliseconds / 1000, tz=ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        raise ValueError("CNINFO 公告发布时间必须是有效的正整数毫秒时间戳") from exc


def _event_type(title: str) -> str:
    value = title.lower()
    rules = (
        (("分红", "派息", "利润分配", "现金红利"), "dividend"),
        (("送股", "转增"), "bonus_issue"),
        (("配股",), "rights_issue"),
        (("拆股", "股份拆细"), "split"),
        (("并股", "股份合并"), "consolidation"),
        (("停牌",), "suspension"),
        (("复牌",), "resumption"),
        (("退市", "终止上市"), "delisting"),
        (("监管", "纪律处分", "行政处罚", "立案调查"), "regulatory"),
        (("风险提示", "异常波动", "严重异常波动", "st风险"), "risk_notice"),
    )
    for keywords, event_type in rules:
        if any(keyword in value for keyword in keywords):
            return event_type
    return "announcement"


MAX_PDF_BYTES = 12 * 1024 * 1024
MAX_PDF_PAGES = 30
MAX_EXTRACTED_CHARS = 120000


def _validate_cninfo_pdf_url(value: str, *, label: str = "CNINFO PDF 地址") -> None:
    """Reject unsafe URL components, including encoded/double-encoded traversal."""
    if not isinstance(value, str) or not value or any(ord(char) < 0x20 for char in value):
        raise ValueError(f"{label}无效")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "static.cninfo.com.cn"
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or parsed.query
        or parsed.fragment
        or not parsed.path.lower().endswith(".pdf")
    ):
        raise ValueError(f"{label}不符合官方 HTTPS PDF 约束")
    decoded_path = parsed.path
    for _ in range(4):
        if (
            "\\" in decoded_path
            or any(part in {".", ".."} for part in decoded_path.split("/"))
            or any(ord(char) < 0x20 for char in decoded_path)
            or "?" in decoded_path
            or "#" in decoded_path
        ):
            raise ValueError(f"{label}包含不安全路径")
        next_path = unquote(decoded_path)
        if next_path == decoded_path:
            break
        decoded_path = next_path
    else:
        raise ValueError(f"{label}编码层数异常")


class _CNINFOPDFRedirectHandler(HTTPRedirectHandler):
    """Validate every redirect target before urllib performs the next request."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            _validate_cninfo_pdf_url(redirected.full_url, label="CNINFO PDF 重定向地址")
        return redirected


def extract_cninfo_evidence_candidates(pages: list[dict]) -> list[dict]:
    """Find literal date/amount/percentage strings with page-local evidence.

    These are unclassified source-text candidates, not verified financial facts.
    Values are deliberately returned verbatim and never persisted.
    """
    patterns = (
        ("date", re.compile(r"20\d{2}年\d{1,2}月\d{1,2}日|20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?")),
        ("amount_or_share_count", re.compile(r"(?<![\d])\d[\d,，]*(?:\.\d+)?\s*(?:亿元|万元|元|亿股|万股|股)")),
        ("percentage", re.compile(r"(?<![\d])\d+(?:\.\d+)?\s*[%％]")),
    )
    candidates = []
    seen = set()
    for page in pages:
        page_number = page.get("page_number")
        source_text = page.get("text") or ""
        for candidate_type, pattern in patterns:
            for match in pattern.finditer(source_text):
                start, end = match.span()
                raw_value = match.group(0)
                identity = (page_number, candidate_type, start, end, raw_value)
                if identity in seen:
                    continue
                seen.add(identity)
                candidates.append({
                    "candidate_type": candidate_type,
                    "raw_value": raw_value,
                    "page_number": page_number,
                    "character_start": start,
                    "character_end": end,
                    "evidence_quote": source_text[max(0, start - 48):min(len(source_text), end + 48)],
                    "page_text_sha256": page.get("text_sha256") or hashlib.sha256(source_text.encode("utf-8")).hexdigest(),
                    "evidence_quote_sha256": hashlib.sha256(
                        source_text[max(0, start - 48):min(len(source_text), end + 48)].encode("utf-8")
                    ).hexdigest(),
                    "verification_status": "unverified_source_text",
                    "semantic_interpretation": None,
                })
    return candidates


STRUCTURED_FACT_PATTERNS = (
    ("record_date", re.compile(r"(?:股权登记日|股东登记日)\s*[:：]?\s*(?P<value>20\d{2}年\d{1,2}月\d{1,2}日|20\d{2}[-/.]\d{1,2}[-/.]\d{1,2})")),
    ("ex_dividend_date", re.compile(r"(?:除权除息日|除息日|除权日)\s*[:：]?\s*(?P<value>20\d{2}年\d{1,2}月\d{1,2}日|20\d{2}[-/.]\d{1,2}[-/.]\d{1,2})")),
    ("payment_date", re.compile(r"(?:现金红利发放日|红利发放日|派息日)\s*[:：]?\s*(?P<value>20\d{2}年\d{1,2}月\d{1,2}日|20\d{2}[-/.]\d{1,2}[-/.]\d{1,2})")),
    ("implementation_date", re.compile(r"(?:实施日期|实施日|生效日期|生效日)\s*[:：]?\s*(?P<value>20\d{2}年\d{1,2}月\d{1,2}日|20\d{2}[-/.]\d{1,2}[-/.]\d{1,2})")),
    ("subscription_start_date", re.compile(r"(?:配股缴款开始日|认购开始日|缴款起始日|认购起始日)\\s*[:：]?\\s*(?P<value>20\\d{2}年\\d{1,2}月\\d{1,2}日|20\\d{2}[-/.]\\d{1,2}[-/.]\\d{1,2})")),
    ("subscription_end_date", re.compile(r"(?:配股缴款截止日|配股缴款结束日|认购截止日|缴款截止日|认购结束日)\\s*[:：]?\\s*(?P<value>20\\d{2}年\\d{1,2}月\\d{1,2}日|20\\d{2}[-/.]\\d{1,2}[-/.]\\d{1,2})")),
    ("new_shares_listing_date", re.compile(r"(?:新增股份上市日|新增股份上市日期|上市流通日)\s*[:：]?\s*(?P<value>20\d{2}年\d{1,2}月\d{1,2}日|20\d{2}[-/.]\d{1,2}[-/.]\d{1,2})")),
    ("cash_dividend_per_10_shares", re.compile(r"每\s*10\s*股.{0,24}?(?:派发|派送|现金分红|派息).{0,12}?(?P<value>\d[\d,，]*(?:\.\d+)?)\s*元")),
    ("cash_dividend_per_share", re.compile(r"每股.{0,24}?(?:派发|派送|现金红利|派息).{0,12}?(?P<value>\d[\d,，]*(?:\.\d+)?)\s*元")),
    ("bonus_shares_per_10_shares", re.compile(r"每\s*10\s*股.{0,16}?送(?:红股)?\s*(?P<value>\d+(?:\.\d+)?)\s*股")),
    ("capitalization_shares_per_10_shares", re.compile(r"每\s*10\s*股.{0,16}?转增\s*(?P<value>\d+(?:\.\d+)?)\s*股")),
    ("rights_shares_per_10_shares", re.compile(r"每\s*10\s*股.{0,16}?配售\s*(?P<value>\d+(?:\.\d+)?)\s*股")),
    ("rights_issue_price_per_share", re.compile(r"配股价格(?:为|：|:)?\s*(?P<value>\d+(?:\.\d+)?)\s*元\s*/\s*股")),
    ("actual_allotted_quantity", re.compile(r"(?:实际配售数量|实际获配数量|最终获配数量|获配股数|实际配售股数)\s*[:：]?\s*(?P<value>[\d,，]+)\s*股")),
)


def _normalize_corporate_action_fact(field_name: str, raw_value: str) -> dict:
    """Normalize recognized values without asserting that they are true."""
    date_fields = {"record_date", "ex_dividend_date", "payment_date", "implementation_date", "subscription_start_date", "subscription_end_date", "new_shares_listing_date"}
    units = {
        "cash_dividend_per_10_shares": ("CNY", "per_10_shares"),
        "cash_dividend_per_share": ("CNY", "per_share"),
        "bonus_shares_per_10_shares": ("share", "per_10_shares"),
        "capitalization_shares_per_10_shares": ("share", "per_10_shares"),
        "rights_shares_per_10_shares": ("share", "per_10_shares"),
        "rights_issue_price_per_share": ("CNY_per_share", "per_share"),
        "actual_allotted_quantity": ("share", "total_quantity"),
    }
    if field_name in date_fields:
        candidate = raw_value.strip().replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-").replace(".", "-")
        try:
            parts = candidate.split("-")
            if len(parts) != 3:
                raise ValueError("invalid date candidate")
            normalized = date(*(int(part) for part in parts)).isoformat()
        except (TypeError, ValueError):
            return {"normalized_value": None, "unit": "date", "basis": None, "normalization_status": "invalid_date_candidate"}
        return {"normalized_value": normalized, "unit": "date", "basis": None, "normalization_status": "normalized_unverified"}
    unit, basis = units.get(field_name, (None, None))
    if unit is None:
        return {"normalized_value": None, "unit": None, "basis": None, "normalization_status": "unsupported_field"}
    try:
        value = Decimal(raw_value.replace(",", "").replace("，", "").strip())
    except (InvalidOperation, AttributeError):
        return {"normalized_value": None, "unit": unit, "basis": basis, "normalization_status": "invalid_numeric_candidate"}
    if not value.is_finite() or value < 0:
        return {"normalized_value": None, "unit": unit, "basis": basis, "normalization_status": "invalid_numeric_candidate"}
    return {"normalized_value": format(value, "f"), "unit": unit, "basis": basis, "normalization_status": "normalized_unverified"}

def extract_cninfo_structured_facts(
    *,
    title: str | None,
    pages: list[dict],
    source_event_id: str | None = None,
    source_url: str | None = None,
    document_url: str | None = None,
) -> dict:
    """Return unverified, page-located corporate-action fact candidates in memory."""
    page_texts = [
        (page.get("page_number"), page.get("text") or "", page.get("text_sha256"))
        for page in pages
    ]
    combined_text = "\n".join(text for _, text, _ in page_texts)
    classification_text = (title or "") + "\n" + combined_text
    event_type = _event_type(title or "") if title else "announcement"
    classification_candidates = []
    for keywords, candidate_type in (
        (("分红", "派息", "利润分配", "现金红利"), "dividend"),
        (("送股", "转增"), "bonus_issue"),
        (("配股",), "rights_issue"),
        (("拆股", "股份拆细"), "split"),
        (("并股", "股份合并"), "consolidation"),
        (("停牌",), "suspension"),
        (("复牌",), "resumption"),
        (("退市", "终止上市"), "delisting"),
    ):
        for keyword in keywords:
            position = classification_text.find(keyword)
            if position >= 0:
                classification_candidates.append({
                    "event_type": candidate_type,
                    "matched_keyword": keyword,
                    "verification_status": "unverified_source_text",
                })
                break

    facts = []
    seen = set()
    for page_number, page_text, page_digest in page_texts:
        for field_name, pattern in STRUCTURED_FACT_PATTERNS:
            for match in pattern.finditer(page_text):
                start, end = match.span()
                value_start, value_end = match.span("value")
                raw_value = match.group("value")
                identity = (page_number, field_name, start, end, raw_value)
                if identity in seen:
                    continue
                seen.add(identity)
                quote_start = max(0, start - 72)
                quote_end = min(len(page_text), end + 72)
                quote = page_text[quote_start:quote_end]
                facts.append({
                    "field_name": field_name,
                    "raw_value": raw_value,
                    "matched_text": match.group(0),
                    "page_number": page_number,
                    "character_start": start,
                    "character_end": end,
                    "value_character_start": value_start,
                    "value_character_end": value_end,
                    "evidence_quote": quote,
                    "page_text_sha256": page_digest or hashlib.sha256(page_text.encode("utf-8")).hexdigest(),
                    "evidence_quote_sha256": hashlib.sha256(quote.encode("utf-8")).hexdigest(),
                    "verification_status": "unverified_source_text",
                    "semantic_interpretation": None,
                    **_normalize_corporate_action_fact(field_name, raw_value),
                })

    by_field = {}
    for fact in facts:
        comparable_value = fact.get("normalized_value") or fact["raw_value"]
        by_field.setdefault(fact["field_name"], set()).add(comparable_value)
    conflicts = {
        field_name: sorted(values)
        for field_name, values in by_field.items()
        if len(values) > 1
    }
    unique_event_types = sorted({item["event_type"] for item in classification_candidates})
    if not combined_text.strip():
        status = "no_embedded_text"
    elif conflicts:
        status = "conflicting_candidates"
    elif facts:
        status = "candidate_facts_extracted"
    else:
        status = "no_structured_facts"
    return {
        "source": SOURCE,
        "source_event_id": source_event_id,
        "title": title,
        "source_url": source_url,
        "document_url": document_url,
        "title_event_type_candidate": event_type,
        "event_type_candidates": classification_candidates,
        "event_type_multiple_candidates": len(unique_event_types) > 1,
        "event_type_classification_status": (
            "multiple_candidate_types_review" if len(unique_event_types) > 1
            else "single_candidate_type" if unique_event_types
            else "unclassified"
        ),
        "structured_fact_status": status,
        "fact_candidates": facts,
        "fact_candidate_count": len(facts),
        "field_conflicts": conflicts,
        "requires_human_review": bool(facts or conflicts or classification_candidates),
        "verification_status": "unverified_source_text",
        "normalization_schema": "cninfo-corporate-action-facts-v1",
        "normalized_fact_count": sum(1 for item in facts if item.get("normalization_status") == "normalized_unverified"),
        "persistence": "memory_only",
        "note": "字段仅为公告文本中的模式匹配候选，保留页码/字符偏移/原文片段与 SHA-256；不解析为已确认事实，不写数据库或本地文件。多个不同值仅标记冲突，不能自动选择新值或覆盖旧值。",
    }


def extract_cninfo_pdf_text(document_url: str, *, max_pages: int = MAX_PDF_PAGES, title: str | None = None, source_event_id: str | None = None, source_url: str | None = None) -> dict:
    """Extract bounded text from an official CNINFO PDF entirely in memory.

    The original PDF is never written to disk or persisted in the database.
    Extraction is explicitly invoked and does not change event verification.
    """
    _validate_cninfo_pdf_url(document_url, label="待解析 PDF 地址")
    if type(max_pages) is not int or not 1 <= max_pages <= MAX_PDF_PAGES:
        raise ValueError("PDF 最大解析页数必须在 1 至 30 之间")
    document_fetch_started_at = now_shanghai_naive()
    opener = build_opener(HTTPCookieProcessor(CookieJar()), _CNINFOPDFRedirectHandler())
    request = Request(
        document_url,
        headers={"User-Agent": USER_AGENT, "Referer": SEARCH_PAGE, "Accept": "application/pdf"},
    )
    with opener.open(request, timeout=30) as response:
        _validate_cninfo_pdf_url(response.geturl(), label="CNINFO PDF 重定向地址")
        content_type = (response.headers.get("Content-Type") or "").lower()
        if "pdf" not in content_type and not document_url.lower().endswith(".pdf"):
            raise ValueError("官方响应未声明 PDF 内容类型")
        declared_length = response.headers.get("Content-Length")
        if declared_length:
            try:
                if int(declared_length) > MAX_PDF_BYTES:
                    raise ValueError("CNINFO PDF 超过 12 MiB 内存解析限制")
            except ValueError as exc:
                if "超过" in str(exc):
                    raise
                raise ValueError("CNINFO PDF Content-Length 无效") from exc
        raw = response.read(MAX_PDF_BYTES + 1)
        document_fetched_at = now_shanghai_naive()
    if len(raw) > MAX_PDF_BYTES:
        raise ValueError("CNINFO PDF 超过 12 MiB 内存解析限制")
    if not raw.startswith(b"%PDF-"):
        raise ValueError("CNINFO 返回内容不是有效 PDF 文件头")
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError("缺少 pypdf 依赖；请安装 requirements.txt 中的 PDF 解析依赖") from exc
    try:
        reader = PdfReader(BytesIO(raw), strict=False)
        if reader.is_encrypted:
            raise ValueError("加密 PDF 不自动尝试破解或提取")
        total_pages = len(reader.pages)
        selected_pages = min(total_pages, max_pages)
        chunks = []
        page_records = []
        used_characters = 0
        for index in range(selected_pages):
            separator_length = 2 if chunks else 0
            remaining = max(0, MAX_EXTRACTED_CHARS - used_characters - separator_length)
            if remaining <= 0:
                break
            page_text = (reader.pages[index].extract_text() or "")[:remaining]
            chunks.append(page_text)
            page_records.append({
                "page_number": index + 1,
                "text": page_text,
                "text_sha256": hashlib.sha256(page_text.encode("utf-8")).hexdigest(),
            })
            used_characters += separator_length + len(page_text)
            if used_characters >= MAX_EXTRACTED_CHARS:
                break
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("CNINFO PDF 文本解析失败；不执行 OCR 或伪造内容") from exc
    text = "\n\n".join(chunks)
    candidates = extract_cninfo_evidence_candidates(page_records)
    candidate_counts = {
        kind: sum(1 for item in candidates if item["candidate_type"] == kind)
        for kind in ("date", "amount_or_share_count", "percentage")
    }
    extraction_status = (
        "no_embedded_text" if not text.strip()
        else "truncated" if total_pages > len(page_records) or len(text) >= MAX_EXTRACTED_CHARS
        else "text_extracted"
    )
    structured_facts = extract_cninfo_structured_facts(
        title=title,
        pages=page_records,
        source_event_id=source_event_id,
        source_url=source_url,
        document_url=document_url,
    )
    return {
        "document_url": document_url,
        "document_fetch_started_at": document_fetch_started_at.isoformat(),
        "document_fetched_at": document_fetched_at.isoformat(),
        "structured_facts": structured_facts,
        "document_sha256": hashlib.sha256(raw).hexdigest(),
        "extracted_text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "extractor": "pypdf",
        "extractor_evidence_schema": "cninfo-text-evidence-v1",
        "page_count": total_pages,
        "pages_extracted": len(page_records),
        "text_characters": len(text),
        "text_extraction_status": extraction_status,
        "evidence_candidate_counts": candidate_counts,
        "pages": page_records,
        "evidence_candidates": candidates,
        "text_truncated": extraction_status == "truncated",
        "ocr_performed": False,
        "persistence": "memory_only",
        "text": text,
        "note": "仅提取 PDF 内嵌文本；扫描图片型 PDF 不执行 OCR。原 PDF 与提取文本均未写入数据库或本地文件；内容仍需人工/独立证据核验。",
    }


def _deduplicate_provider_rows(rows: list[dict]) -> list[dict]:
    """Collapse repeated page results while rejecting conflicting source identities."""
    unique = {}
    for row in rows:
        identity = (row["source_event_id"], row["code"])
        existing = unique.get(identity)
        if existing is None:
            unique[identity] = row
            continue
        comparable_existing = {
            key: value for key, value in existing.items()
            if key not in {"available_at", "collected_at"}
        }
        comparable_row = {
            key: value for key, value in row.items()
            if key not in {"available_at", "collected_at"}
        }
        if comparable_existing != comparable_row:
            raise ValueError("CNINFO 分页返回相同公告 ID 但内容不一致；拒绝猜测或覆盖")
        # Retain the earliest observation if the same immutable event appears
        # on more than one page during a single scan.
        if row["collected_at"] < existing["collected_at"]:
            unique[identity] = row
    return list(unique.values())


def _preserve_first_seen_availability(rows: list[dict]) -> None:
    """Keep immutable first-observed timestamps for previously ingested events."""
    if not rows:
        return
    identities = [(row["source_event_id"], row["code"]) for row in rows]\n    source_event_ids = sorted({item[0] for item in identities})\n    codes = sorted({item[1] for item in identities})
    session = SessionLocal()
    try:
        existing = session.scalars(
            select(StockPublicEvent).where(
                StockPublicEvent.source == SOURCE,
                StockPublicEvent.source_event_id.in_(source_event_ids),\n                StockPublicEvent.code.in_(codes),
            )
        ).all()
        first_seen = {(item.source_event_id, item.code): item.available_at for item in existing}
        for row in rows:
            original = first_seen.get((row["source_event_id"], row["code"]))
            if original is not None:
                row["available_at"] = original
    finally:
        session.close()



def _persist_scan_manifest(
    *,
    code: str,
    start_date: date,
    end_date: date,
    started_at: datetime,
    finished_at: datetime,
    reported_total_pages: int | None,
    pages_scanned: int,
    page_size: int,
    max_pages: int,
    fetched_count: int,
    saved_count: int,
    page_scan_complete: bool,
    page_response_digests: list[str],
    query_parameters: dict | None = None,
    scan_status: str | None = None,
    failure_stage: str | None = None,
    failure_type: str | None = None,
    session=None,
) -> str:
    scope = {
        "source": SOURCE,
        "code": code,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "page_size": page_size,
        "max_pages": max_pages,
        "query_parameters": query_parameters or {},
    }
    query_parameters_json = json.dumps(
        query_parameters or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    scope_sha256 = hashlib.sha256(
        json.dumps(scope, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    response_sha256 = hashlib.sha256(
        "".join(page_response_digests).encode("ascii")
    ).hexdigest()
    scan_id = str(uuid.uuid4())
    owns_session = session is None
    db = session or SessionLocal()
    try:
        db.add(StockPublicEventScan(
            id=scan_id,
            source=SOURCE,
            code=code,
            requested_start_date=start_date,
            requested_end_date=end_date,
            started_at=started_at,
            finished_at=finished_at,
            reported_total_pages=reported_total_pages,
            pages_scanned=pages_scanned,
            page_size=page_size,
            max_pages=max_pages,
            fetched_count=fetched_count,
            saved_count=saved_count,
            page_scan_status=scan_status or ("complete" if page_scan_complete else "partial"),
            failure_stage=failure_stage,
            failure_type=failure_type,
            query_scope_sha256=scope_sha256,
            page_response_sha256=response_sha256,
            page_response_digests_json=json.dumps(page_response_digests, separators=(",", ":")),
            query_parameters_json=query_parameters_json,
        ))
        if owns_session:
            db.commit()
        return scan_id
    except Exception:
        if owns_session:
            db.rollback()
        raise
    finally:
        if owns_session:
            db.close()

def fetch_cninfo_stock_announcements(
    code: str,
    start_date: date,
    end_date: date,
    *,
    page_size: int = MAX_PAGE_SIZE,
    max_pages: int = MAX_PAGES,
    persist: bool = True,
    extract_pdf_text: bool = False,
    pdf_max_pages: int = MAX_PDF_PAGES,
) -> dict:
    """Fetch one security's public CNINFO announcements and persist provenance."""
    normalized = normalize_stock_code(code)
    stock_code = normalized[-6:]
    if type(start_date) is not date or type(end_date) is not date or start_date > end_date:
        raise ValueError("公告日期范围无效")
    if end_date > now_shanghai_naive().date():
        raise ValueError("公告查询结束日期不能晚于今天")
    if type(page_size) is not int or not 1 <= page_size <= MAX_PAGE_SIZE:
        raise ValueError("page_size 必须在 1 至 30 之间")
    if type(max_pages) is not int or not 1 <= max_pages <= MAX_PAGES:
        raise ValueError("max_pages 必须在 1 至 20 之间")

    scan_started_at = now_shanghai_naive()
    page_response_digests: list[str] = []
    query_parameters = {
        "query_definition_version": QUERY_DEFINITION_VERSION,
        "endpoint": ANNOUNCEMENT_QUERY,
        "requested_code": normalized,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "page_size": page_size,
        "max_pages": max_pages,
    }
    stage = "bootstrap"
    rows: list[dict] = []
    total_pages: int | None = None
    pages_scanned = 0
    session = SessionLocal() if persist else None
    try:
        opener = _opener()
        # Bootstrap a first-party cookie before calling the query endpoint.
        opener.open(Request(SEARCH_PAGE, headers={"User-Agent": USER_AGENT}), timeout=20).close()
        stage = "security_resolution"
        org_id = _resolve_org_id(opener, stock_code)
        column = "sse" if normalized.startswith("sh") else "bse" if normalized.startswith("bj") else "szse"
        query_parameters.update({
            "column": column,
            "tabName": "fulltext",
            "plate": "",
            "stock": f"{stock_code},{org_id}",
            "searchkey": "",
            "secid": "",
            "category": "",
            "trade": "",
            "isHLtitle": "true",
        })

        for page in range(1, max_pages + 1):
            params = {
                "pageNum": str(page),
                "pageSize": str(page_size),
                "column": column,
                "tabName": "fulltext",
                "plate": "",
                "stock": f"{stock_code},{org_id}",
                "searchkey": "",
                "secid": "",
                "category": "",
                "trade": "",
                "seDate": f"{start_date.isoformat()}~{end_date.isoformat()}",
                "sortName": "",
                "sortType": "",
                "isHLtitle": "true",
            }
            stage = "page_request"
            result = _request_json(opener, ANNOUNCEMENT_QUERY, data=urlencode(params).encode("utf-8"))
            # Fingerprint every successfully decoded JSON response before validating
            # its shape, so malformed top-level payloads still count as received pages.
            page_response_digests.append(hashlib.sha256(
                json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest())
            pages_scanned = page
            stage = "response_validation"
            if not isinstance(result, dict):
                raise ValueError("CNINFO 公告查询返回结构异常")
            announcements = result.get("announcements")
            if not isinstance(announcements, list):
                raise ValueError("CNINFO 公告响应缺少 announcements 列表")
            raw_total_pages = result.get("totalpages")
            if raw_total_pages is None:
                reported_total_pages = None
            else:
                if type(raw_total_pages) is int:
                    reported_total_pages = raw_total_pages
                elif isinstance(raw_total_pages, str) and re.fullmatch(r"[0-9]+", raw_total_pages.strip()):
                    reported_total_pages = int(raw_total_pages.strip())
                else:
                    raise ValueError("CNINFO totalpages 必须是非负整数或数字字符串")
                if reported_total_pages < 0:
                    raise ValueError("CNINFO totalpages 不能为负数")
            if page == 1:
                total_pages = reported_total_pages
            elif reported_total_pages != total_pages:
                raise ValueError("CNINFO 分页期间 totalpages 发生变化；拒绝将不稳定扫描标记为完整")
            if total_pages == 0 and announcements:
                raise ValueError("CNINFO totalpages 为 0 但仍返回公告记录")
            for item in announcements:
                if not isinstance(item, dict):
                    raise ValueError("CNINFO 公告记录格式异常")
                returned_code = str(item.get("secCode") or "").strip()
                if returned_code != stock_code:
                    raise ValueError("CNINFO 返回了非请求股票的公告")
                announcement_id = str(item.get("announcementId") or "").strip()
                title = str(item.get("announcementTitle") or "").strip()
                if not announcement_id or not title:
                    raise ValueError("CNINFO 公告缺少唯一 ID 或标题")
                published_at = _published_at(item.get("announcementTime"))
                if not start_date <= published_at.date() <= end_date:
                    raise ValueError("CNINFO 公告发布时间超出请求日期范围")
                announcement_day = published_at.date().isoformat()
                detail_url = (
                    "https://www.cninfo.com.cn/new/disclosure/detail?"
                    + urlencode({
                        "stockCode": stock_code,
                        "announcementId": announcement_id,
                        "orgId": org_id,
                        "announcementTime": announcement_day,
                    })
                )
                adjunct = str(item.get("adjunctUrl") or "").strip().lstrip("/")
                document_url = STATIC_BASE + adjunct if adjunct else None
                if document_url:
                    _validate_cninfo_pdf_url(document_url, label="CNINFO 公告附件地址")
                # Capture observation time while processing this response item;
                # do not defer collected_at until the complete pagination batch is
                # assembled and persisted.
                first_observed_at = now_shanghai_naive()
                rows.append({
                    "source": SOURCE,
                    "source_event_id": announcement_id,
                    "code": normalized,
                    "event_type": _event_type(title),
                    "title": title,
                    "published_at": published_at,
                    # This is the actual first-observed time of this response, not a
                    # reconstructed historical availability timestamp.
                    "available_at": first_observed_at,
                    "collected_at": first_observed_at,
                    "effective_at": None,
                    "source_url": detail_url,
                    "payload": {
                        "document_url": document_url,
                        "issuer_name": str(item.get("secName") or ""),
                        "issuer_org_id": org_id,
                        "announcement_time_raw": str(item.get("announcementTime") or ""),
                        "adjunct_type": str(item.get("adjunctType") or ""),
                        "provider": "CNINFO public web disclosure query",
                    },
                })
            if not announcements or (total_pages is not None and page >= total_pages):
                break
            if page < max_pages:
                time.sleep(MIN_REQUEST_INTERVAL_SECONDS)

        complete_pages = bool(
            total_pages is not None
            and total_pages <= max_pages
            and pages_scanned >= total_pages
        )
        stage = "event_persistence"
        rows = _deduplicate_provider_rows(rows)
        if persist and rows:
            _preserve_first_seen_availability(rows)
        saved = upsert_public_events(rows, session=session) if persist and rows else 0
        scan_finished_at = now_shanghai_naive()
        stage = "manifest_persistence"
        scan_manifest_id = _persist_scan_manifest(
            code=normalized, start_date=start_date, end_date=end_date,
            started_at=scan_started_at, finished_at=scan_finished_at,
            reported_total_pages=total_pages, pages_scanned=pages_scanned,
            page_size=page_size, max_pages=max_pages, fetched_count=len(rows),
            saved_count=saved, page_scan_complete=complete_pages,
            page_response_digests=page_response_digests,
            query_parameters=query_parameters,
            session=session,
        ) if persist else None
        if persist:
            session.commit()

    except Exception as scan_error:
        if session is not None:
            session.rollback()
        if persist:
            try:
                _persist_scan_manifest(
                    code=normalized, start_date=start_date, end_date=end_date,
                    started_at=scan_started_at, finished_at=now_shanghai_naive(),
                    reported_total_pages=total_pages if "total_pages" in locals() else None,
                    pages_scanned=pages_scanned if "pages_scanned" in locals() else 0,
                    page_size=page_size, max_pages=max_pages,
                    fetched_count=len(rows) if "rows" in locals() else 0,
                    saved_count=0, page_scan_complete=False,
                    page_response_digests=page_response_digests,
                    query_parameters=query_parameters,
                    scan_status="failed", failure_stage=stage,
                    failure_type=type(scan_error).__name__,
                )
            except Exception as manifest_error:
                raise scan_error from manifest_error
        raise
    finally:
        if session is not None:
            session.close()

    pdf_extractions = []
    if extract_pdf_text:
        for row in rows:
            document_url = row.get("payload", {}).get("document_url")
            if not document_url:
                continue
            try:
                extracted = extract_cninfo_pdf_text(
                    document_url, max_pages=pdf_max_pages, title=row["title"],
                    source_event_id=row["source_event_id"], source_url=row["source_url"],
                )
                # Text is returned to the explicit caller only; it is not added
                # to rows/payload and therefore cannot be persisted by this flow.
                pdf_extractions.append({
                    "source_event_id": row["source_event_id"],
                    "title": row["title"],
                    **extracted,
                })
            except (ValueError, RuntimeError, OSError) as exc:
                pdf_extractions.append({
                    "source_event_id": row["source_event_id"],
                    "title": row["title"],
                    "document_url": document_url,
                    "error": str(exc),
                    "persistence": "none",
                })
    return {
        "source": SOURCE,
        "code": normalized,
        "requested_period": [start_date.isoformat(), end_date.isoformat()],
        "fetched": len(rows),
        "saved": saved,
        "reported_total_pages": total_pages,
        "pages_scanned": pages_scanned,
        "pages_limit": max_pages,
        "page_scan_complete": complete_pages,
        "scan_manifest_id": scan_manifest_id,
        "coverage_status": "unattested",
        "coverage_complete": False,
        "pdf_extractions": pdf_extractions,
        "note": "接口分页扫描完成不等于官方公告覆盖完整；历史 available_at 不回填，事件质量保持 unverified。PDF 解析仅在显式参数开启时执行，文本只在内存中处理并返回调用者，不持久化；扫描图片 PDF 不执行 OCR。",
    }


def main():
    parser = argparse.ArgumentParser(description="显式采集单只股票的 CNINFO 公开公告")
    parser.add_argument("--code", required=True, help="股票代码，例如 sh600519 或 600519")
    parser.add_argument("--start-date", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end-date", required=True, help="YYYY-MM-DD")
    parser.add_argument("--max-pages", type=int, default=MAX_PAGES)
    parser.add_argument("--extract-pdf-text", action="store_true", help="显式提取官方 PDF 内嵌文本；仅内存处理，不落地")
    parser.add_argument("--pdf-max-pages", type=int, default=MAX_PDF_PAGES, help="每份 PDF 最多解析页数，1 至 30")
    args = parser.parse_args()
    result = fetch_cninfo_stock_announcements(
        args.code, date.fromisoformat(args.start_date), date.fromisoformat(args.end_date),
        max_pages=args.max_pages,
        extract_pdf_text=args.extract_pdf_text,
        pdf_max_pages=args.pdf_max_pages,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
