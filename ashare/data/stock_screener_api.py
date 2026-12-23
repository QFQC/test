"""PIT- and quality-gated V1.3.0 stock screener."""
from __future__ import annotations

import json
import math
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, exists, func, or_, text

from ashare.database import DataQuality, DailyBar, DailyPriceLimit, FinancialStatementSnapshot, SessionLocal, Stock, now_shanghai_naive
from ashare.data.screener_conditions import build_condition_expression, normalize_condition_tree


class SavedScanCopyPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)


class SavedScanPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    criteria: dict = Field(default_factory=dict)


def _scan_owner(user):
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="保存选股条件需要登录账户")
    return str(user["id"])


def _normalize_scan_criteria(criteria):
    if not isinstance(criteria, dict):
        raise HTTPException(status_code=422, detail="选股条件必须是 JSON 对象")
    allowed = {
        "source", "adjust_type", "market", "industry", "min_price", "max_price",
        "min_pct_chg", "max_pct_chg", "min_turnover", "max_turnover",
        "min_pe", "max_pe", "min_pb", "max_pb", "min_roe",
        "min_revenue_growth", "min_profit_growth", "max_debt_ratio",
        "logic", "exclude_st", "limit", "condition_groups",
    }
    unknown = sorted(set(criteria) - allowed)
    if unknown:
        raise HTTPException(status_code=422, detail="存在不支持的筛选字段：" + ", ".join(unknown))
    for key in ("source", "adjust_type", "market", "industry"):
        if key in criteria and not isinstance(criteria[key], str):
            raise HTTPException(status_code=422, detail=f"{key} 必须是字符串")
    if "source" in criteria and not 1 <= len(criteria["source"].strip()) <= 30:
        raise HTTPException(status_code=422, detail="source 长度必须为 1 至 30")
    if criteria.get("adjust_type", "qfq") not in {"qfq", "hfq", "none"}:
        raise HTTPException(status_code=422, detail="adjust_type 仅支持 qfq/hfq/none")
    if criteria.get("market") not in (None, "", "sh", "sz", "bj"):
        raise HTTPException(status_code=422, detail="market 仅支持 sh/sz/bj")
    if criteria.get("logic", "and") not in {"and", "or"}:
        raise HTTPException(status_code=422, detail="logic 仅支持 and/or")
    if "exclude_st" in criteria and not isinstance(criteria["exclude_st"], bool):
        raise HTTPException(status_code=422, detail="exclude_st 必须是布尔值")
    if "limit" in criteria and (
        isinstance(criteria["limit"], bool) or not isinstance(criteria["limit"], int)
        or not 1 <= criteria["limit"] <= 200
    ):
        raise HTTPException(status_code=422, detail="limit 必须是 1 至 200 的整数")
    numeric_ranges = {
        "min_price": (0, None), "max_price": (0, None),
        "min_pct_chg": (-100, 1000), "max_pct_chg": (-100, 1000),
        "min_turnover": (0, None), "max_turnover": (0, None),
        "min_pe": (0, None), "max_pe": (0, None),
        "min_pb": (0, None), "max_pb": (0, None),
        "min_roe": (-1000, 1000), "min_revenue_growth": (-10000, 100000),
        "min_profit_growth": (-10000, 100000), "max_debt_ratio": (0, 1000),
    }
    for key, (minimum, maximum) in numeric_ranges.items():
        if key not in criteria:
            continue
        value = criteria[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise HTTPException(status_code=422, detail=f"{key} 必须是有限数值")
        if minimum is not None and (value < minimum or (key in {"min_price", "max_price"} and value == 0)):
            raise HTTPException(status_code=422, detail=f"{key} 超出允许范围")
        if maximum is not None and value > maximum:
            raise HTTPException(status_code=422, detail=f"{key} 超出允许范围")
    for lower, upper, label in (
        ("min_price", "max_price", "价格"),
        ("min_pct_chg", "max_pct_chg", "涨跌幅"),
        ("min_turnover", "max_turnover", "换手率"),
        ("min_pe", "max_pe", "市盈率"),
        ("min_pb", "max_pb", "市净率"),
    ):
        if lower in criteria and upper in criteria and criteria[lower] > criteria[upper]:
            raise HTTPException(status_code=422, detail=f"{label}下限不能大于上限")
    normalized_criteria = dict(criteria)
    if "condition_groups" in criteria:
        normalized_criteria["condition_groups"] = json.loads(
            normalize_condition_tree(criteria["condition_groups"])
        )
    try:
        encoded = json.dumps(normalized_criteria, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="选股条件必须是有限且可序列化的 JSON") from exc
    if len(encoded.encode("utf-8")) > 16384:
        raise HTTPException(status_code=422, detail="保存的选股条件不能超过 16 KB")
    return encoded




def build_router(user_dependency) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/research",
        tags=["research-screener"],
        dependencies=[Depends(user_dependency)],
    )

    @router.get("/screener/saved")
    def list_saved_scans(user=Depends(user_dependency)):
        owner = _scan_owner(user)
        with SessionLocal() as session:
            rows = session.execute(text("""
                SELECT id,name,criteria_json,created_at,updated_at
                FROM stock_saved_scans WHERE owner_id=:owner
                ORDER BY updated_at DESC,id
            """), {"owner": owner}).mappings().all()
        return {"items": [{
            **dict(row),
            "criteria": json.loads(row["criteria_json"])
                if isinstance(row["criteria_json"], str) else row["criteria_json"],
        } for row in rows]}

    @router.post("/screener/saved", status_code=201)
    def create_saved_scan(payload: SavedScanPayload, user=Depends(user_dependency)):
        owner = _scan_owner(user)
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=422, detail="选股方案名称不能为空")
        criteria_json = _normalize_scan_criteria(payload.criteria)
        scan_id = str(uuid.uuid4())
        now = now_shanghai_naive()
        with SessionLocal() as session:
            lock_suffix = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
            if session.execute(text("SELECT id FROM app_users WHERE id=:owner" + lock_suffix),
                               {"owner": owner}).scalar_one_or_none() is None:
                raise HTTPException(status_code=401, detail="登录账户不存在或已失效")
            count = session.execute(text("""
                SELECT COUNT(*) FROM stock_saved_scans WHERE owner_id=:owner
            """), {"owner": owner}).scalar_one()
            if int(count) >= 100:
                raise HTTPException(status_code=409, detail="每个账户最多保存 100 个选股方案")
            duplicate = session.execute(text("""
                SELECT id FROM stock_saved_scans
                WHERE owner_id=:owner AND LOWER(name)=LOWER(:name)
            """), {"owner": owner, "name": name}).scalar_one_or_none()
            if duplicate is not None:
                raise HTTPException(status_code=409, detail="同一账户下方案名称已存在")
            session.execute(text("""
                INSERT INTO stock_saved_scans
                  (id,owner_id,name,criteria_json,created_at,updated_at)
                VALUES (:id,:owner,:name,:criteria,:now,:now)
            """), {"id": scan_id, "owner": owner, "name": name,
                   "criteria": criteria_json, "now": now})
            session.commit()
        return {"id": scan_id, "name": name, "criteria": json.loads(criteria_json),
                "created_at": now, "updated_at": now}

    @router.patch("/screener/saved/{scan_id}")
    def update_saved_scan(scan_id: str, payload: SavedScanPayload, user=Depends(user_dependency)):
        owner = _scan_owner(user)
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=422, detail="选股方案名称不能为空")
        criteria_json = _normalize_scan_criteria(payload.criteria)
        now = now_shanghai_naive()
        with SessionLocal() as session:
            duplicate = session.execute(text("""
                SELECT id FROM stock_saved_scans
                WHERE owner_id=:owner AND LOWER(name)=LOWER(:name) AND id<>:id
            """), {"owner": owner, "name": name, "id": scan_id}).scalar_one_or_none()
            if duplicate is not None:
                raise HTTPException(status_code=409, detail="同一账户下方案名称已存在")
            changed = session.execute(text("""
                UPDATE stock_saved_scans SET name=:name,criteria_json=:criteria,updated_at=:now
                WHERE id=:id AND owner_id=:owner
            """), {"name": name, "criteria": criteria_json, "now": now,
                   "id": scan_id, "owner": owner})
            if changed.rowcount != 1:
                raise HTTPException(status_code=404, detail="保存的选股方案不存在")
            session.commit()
        return {"id": scan_id, "name": name, "criteria": json.loads(criteria_json),
                "updated_at": now}

    @router.post("/screener/saved/{scan_id}/copy", status_code=201)
    def copy_saved_scan(scan_id: str, payload: SavedScanCopyPayload, user=Depends(user_dependency)):
        owner = _scan_owner(user)
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=422, detail="复制后的方案名称不能为空")
        scan_id_new = str(uuid.uuid4())
        now = now_shanghai_naive()
        with SessionLocal() as session:
            lock_suffix = " FOR UPDATE" if session.get_bind().dialect.name == "mysql" else ""
            source = session.execute(text("""
                SELECT criteria_json FROM stock_saved_scans
                WHERE id=:id AND owner_id=:owner
            """ + lock_suffix), {"id": scan_id, "owner": owner}).scalar_one_or_none()
            if source is None:
                raise HTTPException(status_code=404, detail="保存的选股方案不存在")
            count = session.execute(text("""
                SELECT COUNT(*) FROM stock_saved_scans WHERE owner_id=:owner
            """), {"owner": owner}).scalar_one()
            if int(count) >= 100:
                raise HTTPException(status_code=409, detail="每个账户最多保存 100 个选股方案")
            duplicate = session.execute(text("""
                SELECT id FROM stock_saved_scans
                WHERE owner_id=:owner AND LOWER(name)=LOWER(:name)
            """), {"owner": owner, "name": name}).scalar_one_or_none()
            if duplicate is not None:
                raise HTTPException(status_code=409, detail="同一账户下方案名称已存在")
            session.execute(text("""
                INSERT INTO stock_saved_scans
                  (id,owner_id,name,criteria_json,created_at,updated_at)
                VALUES (:id,:owner,:name,:criteria,:now,:now)
            """), {"id": scan_id_new, "owner": owner, "name": name,
                   "criteria": source, "now": now})
            session.commit()
        criteria = json.loads(source) if isinstance(source, str) else source
        return {"id": scan_id_new, "name": name, "criteria": criteria,
                "created_at": now, "updated_at": now}

    @router.delete("/screener/saved/{scan_id}")
    def delete_saved_scan(scan_id: str, user=Depends(user_dependency)):
        owner = _scan_owner(user)
        with SessionLocal() as session:
            changed = session.execute(text("""
                DELETE FROM stock_saved_scans WHERE id=:id AND owner_id=:owner
            """), {"id": scan_id, "owner": owner})
            session.commit()
            if changed.rowcount != 1:
                raise HTTPException(status_code=404, detail="保存的选股方案不存在")
        return {"deleted": True, "id": scan_id}

    @router.get("/screener/history")
    def list_screener_history(
        limit: int = Query(default=20, ge=1, le=100),
        user=Depends(user_dependency),
    ):
        owner = _scan_owner(user)
        with SessionLocal() as session:
            rows = session.execute(text("""
                SELECT id, scanned_at, source, adjust_type, criteria_json,
                       result_count, matched_codes_json, quality_policy, financial_pit_policy
                FROM stock_screener_runs
                WHERE owner_id=:owner
                ORDER BY scanned_at DESC,id DESC
                LIMIT :limit
            """), {"owner": owner, "limit": limit}).mappings().all()
        return {"items": [{
            **dict(row),
            "criteria": json.loads(row["criteria_json"])
                if isinstance(row["criteria_json"], str) else row["criteria_json"],
            "matched_codes": json.loads(row["matched_codes_json"])
                if isinstance(row["matched_codes_json"], str) else row["matched_codes_json"],
        } for row in rows]}

    @router.get("/screener/history/{run_id}")
    def get_screener_history_detail(run_id: str, user=Depends(user_dependency)):
        owner = _scan_owner(user)
        with SessionLocal() as session:
            row = session.execute(text("""
                SELECT id, scanned_at, source, adjust_type, criteria_json,
                       result_count, matched_codes_json, quality_policy, financial_pit_policy
                FROM stock_screener_runs
                WHERE id=:id AND owner_id=:owner
            """), {"id": run_id, "owner": owner}).mappings().one_or_none()
            if row is None:
                raise HTTPException(status_code=404, detail="扫描历史不存在")
            result_rows = session.execute(text("""
                SELECT ordinal, result_json
                FROM stock_screener_run_results
                WHERE run_id=:id AND owner_id=:owner
                ORDER BY ordinal
            """), {"id": run_id, "owner": owner}).mappings().all()
        results = [
            json.loads(item["result_json"])
                if isinstance(item["result_json"], str) else item["result_json"]
            for item in result_rows
        ]
        matched_codes = json.loads(row["matched_codes_json"]) \
            if isinstance(row["matched_codes_json"], str) else row["matched_codes_json"]
        snapshot_codes = [item.get("code") for item in results if isinstance(item, dict)]
        if (
            len(results) != int(row["result_count"])
            or len(snapshot_codes) != len(results)
            or snapshot_codes != matched_codes
        ):
            raise HTTPException(status_code=409, detail="历史结果快照不完整或校验不一致，拒绝返回")
        return {
            **dict(row),
            "criteria": json.loads(row["criteria_json"])
                if isinstance(row["criteria_json"], str) else row["criteria_json"],
            "matched_codes": matched_codes,
            "results": results,
            "data_range": {
                "first_matched_trade_date": min((item["trade_date"] for item in results if item.get("trade_date")), default=None),
                "last_matched_trade_date": max((item["trade_date"] for item in results if item.get("trade_date")), default=None),
                "basis": "matched_result_rows_only",
            },
        }

    @router.get("/screener/fields")
    def list_screener_fields(user=Depends(user_dependency)):
        _scan_owner(user)
        fields = [
            {"field":"close","label":"收盘价","category":"技术","unit":"CNY/股","source":"DailyBar.close；请求指定行情源/复权口径","period":"最新质量通过日线","availability":"仅限匹配行情质量通过的股票/交易日"},
            {"field":"pct_chg","label":"涨跌幅","category":"技术","unit":"%","source":"DailyBar.pct_chg；请求指定行情源/复权口径","period":"最新质量通过日线","availability":"仅限匹配行情质量通过的股票/交易日"},
            {"field":"turn","label":"换手率（交易活跃度）","category":"资金","unit":"%","source":"DailyBar.turn","period":"最新质量通过日线","availability":"缺失值不参与数值比较"},
            {"field":"pe_ttm","label":"市盈率 PE(TTM)","category":"基本面","unit":"倍","source":"DailyBar.pe_ttm","period":"最新质量通过日线快照","availability":"缺失值不参与数值比较"},
            {"field":"pb_mrq","label":"市净率 PB(MRQ)","category":"基本面","unit":"倍","source":"DailyBar.pb_mrq","period":"最新质量通过日线快照","availability":"缺失值不参与数值比较"},
            {"field":"roe","label":"净资产收益率 ROE","category":"基本面","unit":"%","source":"FinancialStatementSnapshot；baostock_financial/tushare_fina_indicator","period":"最新报告期；公告日期必须严格早于所选行情交易日","availability":"无符合 PIT 公告日期的财务快照时不命中"},
            {"field":"revenue_growth","label":"营收同比增长","category":"基本面","unit":"%","source":"FinancialStatementSnapshot；baostock_financial/tushare_fina_indicator","period":"最新报告期；公告日期必须严格早于所选行情交易日","availability":"无符合 PIT 公告日期的财务快照时不命中"},
            {"field":"profit_growth","label":"净利润同比增长","category":"基本面","unit":"%","source":"FinancialStatementSnapshot；baostock_financial/tushare_fina_indicator","period":"最新报告期；公告日期必须严格早于所选行情交易日","availability":"无符合 PIT 公告日期的财务快照时不命中"},
            {"field":"debt_to_assets","label":"资产负债率","category":"基本面","unit":"%","source":"FinancialStatementSnapshot；baostock_financial/tushare_fina_indicator","period":"最新报告期；公告日期必须严格早于所选行情交易日","availability":"无符合 PIT 公告日期的财务快照时不命中"},
            {"field":"market","label":"市场","category":"市场","unit":"sh/sz/bj","source":"Stock.market 股票主数据","period":"当前主数据快照","availability":"当前主数据字段，不具备历史 PIT"},
            {"field":"industry","label":"行业","category":"市场","unit":"文本","source":"Stock.industry 股票主数据","period":"当前主数据快照","availability":"当前主数据字段，不具备历史 PIT"},
        ]
        return {"items": fields, "numeric_fields": [item["field"] for item in fields if item["unit"] not in {"sh/sz/bj","文本"}],
                "condition_limits": {"max_depth": 4, "max_conditions": 40, "max_children_per_group": 20},
                "risk_filters": [
                    {"field":"listing_status","required_value":"listed","label":"仅上市证券","reason":"非上市/退市/状态未知标的不进入结果"},
                    {"field":"tradestatus","required_value":1,"label":"仅正常交易","reason":"停牌或交易状态未知标的不进入结果"},
                    {"field":"is_st","required_value":0,"label":"排除 ST","reason":"ST 标的不进入结果；该规则不可关闭"},
                    {"field":"daily_price_limits.security_status","required_value":["active","no_limit"],"label":"排除退市/停牌/未知状态","reason":"仅允许同一交易日存在 active/no_limit 且无冲突来源状态；缺失、suspended、delisted 或 unknown 均排除"},
                ]}

    @router.get("/screener")
    def screen_research_universe(
        source: str = Query(default="baostock", min_length=1, max_length=30),
        adjust_type: str = Query(default="qfq", pattern="^(qfq|hfq|none)$"),
        market: str | None = Query(default=None, pattern="^(sh|sz|bj)$"),
        industry: str | None = Query(default=None, max_length=50),
        min_price: float | None = Query(default=None, gt=0),
        max_price: float | None = Query(default=None, gt=0),
        min_pct_chg: float | None = Query(default=None, ge=-100, le=1000),
        max_pct_chg: float | None = Query(default=None, ge=-100, le=1000),
        min_turnover: float | None = Query(default=None, ge=0),
        max_turnover: float | None = Query(default=None, ge=0),
        min_pe: float | None = Query(default=None, ge=0),
        max_pe: float | None = Query(default=None, ge=0),
        min_pb: float | None = Query(default=None, ge=0),
        max_pb: float | None = Query(default=None, ge=0),
        min_roe: float | None = Query(default=None, ge=-1000, le=1000),
        min_revenue_growth: float | None = Query(default=None, ge=-10000, le=100000),
        min_profit_growth: float | None = Query(default=None, ge=-10000, le=100000),
        max_debt_ratio: float | None = Query(default=None, gt=0, le=1000),
        logic: str = Query(default="and", pattern="^(and|or)$"),
        condition_groups: str | None = Query(default=None, max_length=16384),
        exclude_st: bool = True,
        limit: int = Query(default=100, ge=1, le=200),
        user=Depends(user_dependency),
    ):
        owner = _scan_owner(user)
        ranges = (
            (min_price, max_price, "价格"),
            (min_pct_chg, max_pct_chg, "涨跌幅"),
            (min_turnover, max_turnover, "换手率"),
            (min_pe, max_pe, "市盈率"),
            (min_pb, max_pb, "市净率"),
        )
        for lower, upper, label in ranges:
            if lower is not None and upper is not None and lower > upper:
                raise HTTPException(status_code=422, detail=f"{label}下限不能大于上限")

        parsed_condition_groups = None
        if condition_groups is not None:
            try:
                parsed_condition_groups = json.loads(condition_groups)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="condition_groups 必须是合法 JSON") from exc
            parsed_condition_groups = json.loads(normalize_condition_tree(parsed_condition_groups))

        session = SessionLocal()
        try:
            passed = session.query(DataQuality.id).filter(
                DataQuality.code == DailyBar.code,
                DataQuality.trade_date == DailyBar.trade_date,
                DataQuality.source == DailyBar.source,
                DataQuality.adjust_type == DailyBar.adjust_type,
                DataQuality.quality_status == "passed",
            ).exists()
            non_passed = session.query(DataQuality.id).filter(
                DataQuality.code == DailyBar.code,
                DataQuality.trade_date == DailyBar.trade_date,
                DataQuality.source == DailyBar.source,
                DataQuality.adjust_type == DailyBar.adjust_type,
                DataQuality.quality_status != "passed",
            ).exists()
            latest = session.query(
                DailyBar.code.label("code"),
                func.max(DailyBar.trade_date).label("trade_date"),
            ).filter(
                DailyBar.source == source,
                DailyBar.adjust_type == adjust_type,
                passed,
                ~non_passed,
            ).group_by(DailyBar.code).subquery()

            financial = session.query(
                FinancialStatementSnapshot.code.label("code"),
                FinancialStatementSnapshot.report_period.label("report_period"),
                FinancialStatementSnapshot.ann_date.label("ann_date"),
                FinancialStatementSnapshot.roe.label("roe"),
                FinancialStatementSnapshot.revenue_growth.label("revenue_growth"),
                FinancialStatementSnapshot.profit_growth.label("profit_growth"),
                FinancialStatementSnapshot.debt_to_assets.label("debt_to_assets"),
                func.row_number().over(
                    partition_by=FinancialStatementSnapshot.code,
                    order_by=(
                        FinancialStatementSnapshot.report_period.desc(),
                        FinancialStatementSnapshot.ann_date.desc(),
                        FinancialStatementSnapshot.source.asc(),
                    ),
                ).label("row_number"),
            ).join(
                latest, latest.c.code == FinancialStatementSnapshot.code,
            ).filter(
                FinancialStatementSnapshot.source.in_(
                    ["baostock_financial", "tushare_fina_indicator"]
                ),
                # Date-only announcement records are conservatively excluded
                # on the trade date itself to avoid same-day look-ahead.
                FinancialStatementSnapshot.ann_date < latest.c.trade_date,
            ).subquery()

            query = session.query(
                DailyBar, Stock.name, Stock.market, Stock.industry,
                financial.c.report_period, financial.c.ann_date,
                financial.c.roe, financial.c.revenue_growth,
                financial.c.profit_growth, financial.c.debt_to_assets,
            ).join(
                latest,
                and_(
                    latest.c.code == DailyBar.code,
                    latest.c.trade_date == DailyBar.trade_date,
                ),
            ).join(
                Stock, Stock.code == DailyBar.code,
            ).outerjoin(
                financial,
                and_(
                    financial.c.code == DailyBar.code,
                    financial.c.row_number == 1,
                ),
            ).filter(
                DailyBar.source == source,
                DailyBar.adjust_type == adjust_type,
            )
            conditions = []
            if market:
                conditions.append(Stock.market == market)
            if industry:
                conditions.append(Stock.industry.like(f"%{industry.strip()}%"))
            for column, lower, upper in (
                (DailyBar.close, min_price, max_price),
                (DailyBar.pct_chg, min_pct_chg, max_pct_chg),
                (DailyBar.turn, min_turnover, max_turnover),
                (DailyBar.pe_ttm, min_pe, max_pe),
                (DailyBar.pb_mrq, min_pb, max_pb),
            ):
                bounds = []
                if lower is not None:
                    bounds.append(column >= lower)
                if upper is not None:
                    bounds.append(column <= upper)
                if bounds:
                    # A single metric range remains conjunctive under OR mode.
                    conditions.append(and_(*bounds))
            if min_roe is not None:
                conditions.append(financial.c.roe >= min_roe)
            if min_revenue_growth is not None:
                conditions.append(financial.c.revenue_growth >= min_revenue_growth)
            if min_profit_growth is not None:
                conditions.append(financial.c.profit_growth >= min_profit_growth)
            if max_debt_ratio is not None:
                conditions.append(financial.c.debt_to_assets <= max_debt_ratio)
            if parsed_condition_groups is not None:
                condition_columns = {
                    "close": DailyBar.close, "pct_chg": DailyBar.pct_chg,
                    "turn": DailyBar.turn, "pe_ttm": DailyBar.pe_ttm,
                    "pb_mrq": DailyBar.pb_mrq, "market": Stock.market,
                    "industry": Stock.industry, "roe": financial.c.roe,
                    "revenue_growth": financial.c.revenue_growth,
                    "profit_growth": financial.c.profit_growth,
                    "debt_to_assets": financial.c.debt_to_assets,
                }
                conditions.append(build_condition_expression(
                    parsed_condition_groups, condition_columns,
                ))
            if conditions:
                query = query.filter(
                    or_(*conditions) if logic == "or" else and_(*conditions)
                )
            # Tradability and risk exclusions are unconditional hard gates; they cannot
            # be weakened by OR conditions or a client-supplied exclude_st=false.
            limit_identity = and_(
                DailyPriceLimit.code == DailyBar.code,
                DailyPriceLimit.trade_date == DailyBar.trade_date,
            )
            allowed_limit_status = DailyPriceLimit.security_status.in_(("active", "no_limit"))
            query = query.filter(
                Stock.listing_status == "listed",
                DailyBar.tradestatus == 1,
                DailyBar.is_st == 0,
                exists().where(and_(limit_identity, allowed_limit_status)),
                ~exists().where(and_(limit_identity, ~allowed_limit_status)),
            )

            rows = query.order_by(
                DailyBar.pct_chg.desc().nullslast(), DailyBar.code.asc()
            ).limit(limit).all()
            quality_policy = "latest bar requires explicit passed quality and no non-passed audit record"
            financial_pit_policy = "announcement date must be strictly earlier than each stock's selected trade date"
            items = [{
                    "code": bar.code,
                    "name": name,
                    "market": stock_market,
                    "industry": stock_industry,
                    "trade_date": bar.trade_date.isoformat(),
                    "close": bar.close,
                    "pct_chg": bar.pct_chg,
                    "turnover": bar.turn,
                    "pe_ttm": bar.pe_ttm,
                    "pb_mrq": bar.pb_mrq,
                    "is_st": bar.is_st,
                    "quality_status": "passed",
                    "fundamental_report_period": report_period.isoformat() if report_period else None,
                    "fundamental_ann_date": ann_date.isoformat() if ann_date else None,
                    "roe": roe,
                    "revenue_growth": revenue_growth,
                    "profit_growth": profit_growth,
                    "debt_to_assets": debt_to_assets,
                } for (
                    bar, name, stock_market, stock_industry, report_period,
                    ann_date, roe, revenue_growth, profit_growth, debt_to_assets,
                ) in rows]
            result_dates = sorted({item["trade_date"] for item in items if item.get("trade_date")})
            criteria = {
                "source": source, "adjust_type": adjust_type, "market": market,
                "industry": industry, "min_price": min_price, "max_price": max_price,
                "min_pct_chg": min_pct_chg, "max_pct_chg": max_pct_chg,
                "min_turnover": min_turnover, "max_turnover": max_turnover,
                "min_pe": min_pe, "max_pe": max_pe, "min_pb": min_pb, "max_pb": max_pb,
                "min_roe": min_roe, "min_revenue_growth": min_revenue_growth,
                "min_profit_growth": min_profit_growth, "max_debt_ratio": max_debt_ratio,
                "logic": logic, "exclude_st": True, "limit": limit,
            }
            if parsed_condition_groups is not None:
                criteria["condition_groups"] = parsed_condition_groups
            criteria_json = json.dumps(criteria, ensure_ascii=False, sort_keys=True,
                                       separators=(",", ":"), allow_nan=False)
            run_id = str(uuid.uuid4())
            scanned_at = now_shanghai_naive()
            session.execute(text("""
                INSERT INTO stock_screener_runs
                  (id,owner_id,scanned_at,source,adjust_type,criteria_json,
                   result_count,matched_codes_json,quality_policy,financial_pit_policy)
                VALUES (:id,:owner,:scanned_at,:source,:adjust_type,:criteria,
                        :result_count,:codes,:quality_policy,:pit_policy)
            """), {
                "id": run_id, "owner": owner, "scanned_at": scanned_at,
                "source": source, "adjust_type": adjust_type,
                "criteria": criteria_json, "result_count": len(items),
                "codes": json.dumps([item["code"] for item in items], ensure_ascii=False),
                "quality_policy": quality_policy, "pit_policy": financial_pit_policy,
            })
            for ordinal, item in enumerate(items):
                session.execute(text("""
                    INSERT INTO stock_screener_run_results
                      (run_id,owner_id,ordinal,code,result_json)
                    VALUES (:run_id,:owner,:ordinal,:code,:result_json)
                """), {
                    "run_id": run_id, "owner": owner, "ordinal": ordinal,
                    "code": item["code"],
                    "result_json": json.dumps(
                        jsonable_encoder(item), ensure_ascii=False, sort_keys=True,
                        separators=(",", ":"), allow_nan=False,
                    ),
                })
            session.commit()
            return {
                "run_id": run_id, "scanned_at": scanned_at.isoformat(),
                "source": source, "adjust_type": adjust_type,
                "quality_policy": quality_policy,
                "financial_pit_policy": financial_pit_policy,
                "condition_logic": logic, "condition_groups": parsed_condition_groups,
                "scan_status": "completed",
                "data_range": {"first_matched_trade_date": result_dates[0] if result_dates else None,
                               "last_matched_trade_date": result_dates[-1] if result_dates else None,
                               "basis": "matched_result_rows_only"},
                "risk_filter_policy": "listing_status=listed AND tradestatus=1 AND is_st=0 AND daily_price_limit.security_status in (active,no_limit) with no conflicting provider status; missing/unknown/suspended/delisted/ST rows are excluded unconditionally",
                "items": items,
            }
        finally:
            session.close()

    return router
