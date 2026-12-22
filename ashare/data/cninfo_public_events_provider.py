"""Free public CNINFO announcement provider.

This is an explicitly invoked ingestion service. It does not register or start
scheduler jobs. CNINFO's web query endpoint is public but not a versioned SLA
API; callers must respect its published terms, rate limits and access controls.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
import json
import os
import time
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPCookieProcessor
from http.cookiejar import CookieJar
from zoneinfo import ZoneInfo

from ashare.data.public_events_service import upsert_public_events
from ashare.data.stock_service import normalize_stock_code
from ashare.database import now_shanghai_naive

SEARCH_PAGE = "https://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search"
TOP_SEARCH = "https://www.cninfo.com.cn/new/information/topSearch/query"
ANNOUNCEMENT_QUERY = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
STATIC_BASE = "https://static.cninfo.com.cn/"
SOURCE = "cninfo_public"
MAX_PAGE_SIZE = 30
MAX_PAGES = 20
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
        milliseconds = int(value)
        if milliseconds <= 0:
            raise ValueError
        return datetime.fromtimestamp(milliseconds / 1000, tz=ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        raise ValueError("CNINFO 公告发布时间无效") from exc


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


def fetch_cninfo_stock_announcements(
    code: str,
    start_date: date,
    end_date: date,
    *,
    page_size: int = MAX_PAGE_SIZE,
    max_pages: int = MAX_PAGES,
    persist: bool = True,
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

    opener = _opener()
    # Bootstrap a first-party cookie before calling the query endpoint.
    opener.open(Request(SEARCH_PAGE, headers={"User-Agent": USER_AGENT}), timeout=20).close()
    org_id = _resolve_org_id(opener, stock_code)
    column = "sse" if normalized.startswith("sh") else "bse" if normalized.startswith("bj") else "szse"
    rows: list[dict] = []
    total_pages = 0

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
        result = _request_json(opener, ANNOUNCEMENT_QUERY, data=urlencode(params).encode("utf-8"))
        if not isinstance(result, dict):
            raise ValueError("CNINFO 公告查询返回结构异常")
        announcements = result.get("announcements")
        if not isinstance(announcements, list):
            raise ValueError("CNINFO 公告响应缺少 announcements 列表")
        total_pages = int(result.get("totalpages") or 0)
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
                "https://www.cninfo.com.cn/new/disclosure/detail"
                f"?stockCode={stock_code}&announcementId={announcement_id}"
                f"&orgId={org_id}&announcementTime={announcement_day}"
            )
            adjunct = str(item.get("adjunctUrl") or "").strip().lstrip("/")
            document_url = STATIC_BASE + adjunct if adjunct else None
            if document_url and not document_url.startswith(STATIC_BASE):
                raise ValueError("CNINFO PDF 地址不在官方静态文件域名")
            rows.append({
                "source": SOURCE,
                "source_event_id": announcement_id,
                "code": normalized,
                "event_type": _event_type(title),
                "title": title[:300],
                "published_at": published_at,
                # This is the actual first-observed time of this response, not a
                # reconstructed historical availability timestamp.
                "available_at": now_shanghai_naive(),
                "effective_at": None,
                "source_url": detail_url,
                "payload": {
                    "document_url": document_url,
                    "issuer_name": str(item.get("secName") or "")[:100],
                    "issuer_org_id": org_id,
                    "announcement_time_raw": str(item.get("announcementTime") or ""),
                    "adjunct_type": str(item.get("adjunctType") or "")[:40],
                    "provider": "CNINFO public web disclosure query",
                },
            })
        if not announcements or (total_pages and page >= total_pages):
            break
        if page < max_pages:
            time.sleep(MIN_REQUEST_INTERVAL_SECONDS)

    complete_pages = bool(total_pages and total_pages <= max_pages)
    saved = upsert_public_events(rows) if persist and rows else 0
    return {
        "source": SOURCE,
        "code": normalized,
        "requested_period": [start_date.isoformat(), end_date.isoformat()],
        "fetched": len(rows),
        "saved": saved,
        "reported_total_pages": total_pages,
        "pages_limit": max_pages,
        "page_scan_complete": complete_pages,
        "coverage_status": "unattested",
        "coverage_complete": False,
        "note": "接口分页扫描完成不等于官方公告覆盖完整；历史 available_at 不回填，事件质量保持 unverified。",
    }


def main():
    parser = argparse.ArgumentParser(description="显式采集单只股票的 CNINFO 公开公告")
    parser.add_argument("--code", required=True, help="股票代码，例如 sh600519 或 600519")
    parser.add_argument("--start-date", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end-date", required=True, help="YYYY-MM-DD")
    parser.add_argument("--max-pages", type=int, default=MAX_PAGES)
    args = parser.parse_args()
    result = fetch_cninfo_stock_announcements(
        args.code, date.fromisoformat(args.start_date), date.fromisoformat(args.end_date),
        max_pages=args.max_pages,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
