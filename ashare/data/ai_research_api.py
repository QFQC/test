"""Owner-scoped, evidence-grounded AI research draft API."""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from zoneinfo import ZoneInfo
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import text

from ashare.database import SessionLocal, now_shanghai_naive

from ashare.ai_research_provider import (
    AIResearchProviderError,
    generate_chat_completion,
    provider_status,
)


TaskType = Literal[
    "stock_summary", "financial_interpretation", "announcement_summary",
    "strategy_ideas", "risk_checklist",
]


class ResearchEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ref_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$")
    label: str = Field(min_length=1, max_length=160)
    source: str = Field(min_length=1, max_length=80)
    observed_at: str = Field(min_length=1, max_length=40)
    content: str = Field(min_length=1, max_length=6000)
    verification_status: Literal["system_persisted", "user_supplied_unverified"] = "user_supplied_unverified"


class ResearchAssistantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=8, max_length=10)
    task_type: TaskType
    question: str = Field(min_length=1, max_length=3000)
    evidence: list[ResearchEvidence] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_request(self):
        code = self.code.strip().lower()
        if not (len(code) == 8 and code.startswith(("sh", "sz", "bj"))
                and code[2:].isdigit()):
            raise ValueError("股票代码格式无效")
        if not self.question.strip():
            raise ValueError("研究问题不能仅包含空白字符")
        refs = [item.ref_id for item in self.evidence]
        if len(refs) != len(set(refs)):
            raise ValueError("证据 ref_id 不得重复")
        return self


class ResearchClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Literal["fact", "calculation", "inference", "recommendation"]
    statement: str = Field(min_length=1, max_length=3000)
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)


class ResearchAssistantOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(min_length=1, max_length=5000)
    claims: list[ResearchClaim] = Field(min_length=1, max_length=60)
    limitations: list[str] = Field(default_factory=list, max_length=30)


class ResearchDraftSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=8, max_length=10)
    report: ResearchAssistantOutput
    evidence: list[ResearchEvidence] = Field(min_length=1, max_length=20)
    strategy_id: str | None = Field(default=None, max_length=36, pattern=r"^[0-9a-fA-F-]{36}$")

    @model_validator(mode="after")
    def validate_references(self):
        code = self.code.strip().lower()
        if not (len(code) == 8 and code.startswith(("sh", "sz", "bj"))
                and code[2:].isdigit()):
            raise ValueError("股票代码格式无效")
        allowed_refs = {item.ref_id for item in self.evidence}
        if len(allowed_refs) != len(self.evidence):
            raise ValueError("证据 ref_id 不得重复")
        for claim in self.report.claims:
            if not set(claim.evidence_refs).issubset(allowed_refs):
                raise ValueError("报告引用了研究上下文之外的证据")
            if claim.category in {"fact", "calculation"} and not claim.evidence_refs:
                raise ValueError("事实或计算结论必须引用证据")
        return self


def _verified_evidence(code: str, evidence_items: list[ResearchEvidence],
                        user: dict | None, context_loader) -> list[dict]:
    """Verify system refs against a fresh server snapshot; mark custom evidence unverified."""
    context = context_loader(code=code, user=user)
    trusted = {item["ref_id"]: item for item in context.get("evidence", [])}
    normalized = []
    for item in evidence_items:
        candidate = item.model_dump(mode="json")
        ref_id = candidate["ref_id"]
        if ref_id in trusted:
            source_item = trusted[ref_id]
            for key in ("label", "source", "observed_at", "content"):
                if candidate[key] != source_item[key]:
                    raise HTTPException(status_code=422, detail="系统证据内容或来源元数据与服务端快照不一致，请重新加载证据")
            candidate["verification_status"] = "system_persisted"
        elif ref_id.startswith(("stock:", "bar:", "financial:")):
            raise HTTPException(status_code=422, detail="系统证据引用不存在或已过期，请重新加载研究上下文")
        else:
            candidate["verification_status"] = "user_supplied_unverified"
        normalized.append(candidate)
    return normalized


def _owner(user: dict | None) -> str:
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="AI 研究助手需要登录账户")
    return str(user["id"])


def _system_prompt(task_type: str) -> str:
    return (
        "你是证券研究辅助工具，不是投资顾问。只根据用户提供的证据内容回答；"
        "不得补造行情、财务指标、公告内容、来源、时间或计算结果。"
        "证据没有覆盖的事项必须放入 limitations。"
        "只返回 JSON 对象，字段为 title、summary、claims、limitations。"
        "claims 每项包含 category（fact/calculation/inference/recommendation）、"
        "statement、evidence_refs。事实和计算必须至少引用一个证据 ref_id；"
        "推断和建议必须明确表达不确定性，不得伪装成事实。"
        "evidence_refs 只能使用输入中存在的 ref_id。"
        "策略思路和风险清单是研究假设，不构成买卖指令。"
        f"本次任务类型：{task_type}。"
    )


def build_router(user_dependency) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/research/assistant",
        tags=["ai-research-assistant"],
        dependencies=[Depends(user_dependency)],
    )

    @router.get("/provider-status")
    def get_provider_status(user: dict | None = Depends(user_dependency)):
        _owner(user)
        # Never expose provider URL, API key, or environment values.
        return provider_status()

    @router.post("/provider-check")
    def check_provider_connection(user: dict | None = Depends(user_dependency)):
        _owner(user)
        try:
            generated = generate_chat_completion(
                [{"role": "user", "content": '只返回 JSON：{"status":"ok"}'}],
                max_tokens=128,
            )
        except AIResearchProviderError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        try:
            result = json.loads(generated["content"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=502, detail="AI 提供方已响应，但返回格式未通过连接检查") from None
        if not isinstance(result, dict) or result.get("status") != "ok":
            raise HTTPException(status_code=502, detail="AI 提供方响应未通过连接检查")
        return {"reachable": True, "provider": "openai-compatible",
                "model": generated["model"], "message": "AI 提供方连接成功；未保存任何研究内容。"}

    @router.get("/context/{code}")
    def get_research_context(
        code: str,
        as_of: date | None = None,
        market_bar_limit: int = 5,
        financial_limit: int = 10,
        user: dict | None = Depends(user_dependency),
    ):
        """Assemble only persisted, time-bounded system evidence for AI research."""
        _owner(user)
        normalized_code = code.strip().lower()
        if not (len(normalized_code) == 8
                and normalized_code.startswith(("sh", "sz", "bj"))
                and normalized_code[2:].isdigit()):
            raise HTTPException(status_code=422, detail="股票代码格式无效")
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        cutoff = as_of or today
        if cutoff > today:
            raise HTTPException(status_code=422, detail="研究时点不能晚于当前日期")
        if (isinstance(market_bar_limit, bool) or not isinstance(market_bar_limit, int)
                or not 1 <= market_bar_limit <= 20):
            raise HTTPException(status_code=422, detail="行情证据条数必须在 1 至 20 之间")
        if (isinstance(financial_limit, bool) or not isinstance(financial_limit, int)
                or not 1 <= financial_limit <= 20):
            raise HTTPException(status_code=422, detail="财务证据条数必须在 1 至 20 之间")
        if market_bar_limit + financial_limit > 19:
            raise HTTPException(
                status_code=422,
                detail="行情与财务证据总数不能超过 19 条（另含 1 条股票主数据）",
            )

        with SessionLocal() as session:
            stock = session.execute(text("""
                SELECT code,name,market,industry,listing_status,source,updated_at
                FROM stocks WHERE code=:code
            """), {"code": normalized_code}).mappings().one_or_none()
            if stock is None:
                raise HTTPException(status_code=404, detail="股票不在系统股票主数据中")

            bars = session.execute(text("""
                SELECT b.trade_date,b.open,b.high,b.low,b.close,b.volume,b.amount,
                       b.pct_chg,b.pe_ttm,b.pb_mrq,b.is_st,b.source,b.adjust_type,
                       b.collected_at
                FROM daily_bars b
                WHERE b.code=:code AND b.trade_date<=:as_of
                  AND b.adjust_type='none' AND b.quality_status='passed'
                  AND EXISTS (
                    SELECT 1 FROM data_quality q
                    WHERE q.code=b.code AND q.trade_date=b.trade_date
                      AND q.source=b.source AND q.adjust_type=b.adjust_type
                      AND q.id = (
                        SELECT q2.id FROM data_quality q2
                        WHERE q2.code=b.code AND q2.trade_date=b.trade_date
                          AND q2.source=b.source AND q2.adjust_type=b.adjust_type
                        ORDER BY q2.checked_at DESC, q2.id DESC
                        LIMIT 1
                      )
                      AND q.quality_status='passed'
                  )
                ORDER BY b.trade_date DESC,b.collected_at DESC,b.id DESC
                LIMIT :limit
            """), {
                "code": normalized_code, "as_of": cutoff,
                "limit": market_bar_limit,
            }).mappings().all()

            financial = session.execute(text("""
                SELECT report_period,ann_date,source,roe,debt_to_assets,
                       revenue_growth,profit_growth,gross_margin,current_ratio,
                       quick_ratio,operating_cashflow_to_revenue,eps,bps,
                       total_revenue,net_profit_parent,total_assets,total_liabilities,
                       collected_at
                FROM financial_statement_snapshots
                WHERE code=:code AND ann_date<=:as_of AND report_period<=:as_of
                ORDER BY ann_date DESC,report_period DESC,source
                LIMIT :limit
            """), {
                "code": normalized_code, "as_of": cutoff,
                "limit": financial_limit,
            }).mappings().all()

        def json_value(value):
            return value.isoformat() if hasattr(value, "isoformat") else value

        evidence = [{
            "ref_id": f"stock:{normalized_code}",
            "label": f"{stock['name']} 股票主数据",
            "source": stock["source"] or "stocks",
            # Stock master timestamps may be absent in imported legacy rows.
            # Preserve that uncertainty explicitly instead of emitting null into
            # the evidence contract (which requires a non-empty provenance field).
            "observed_at": json_value(stock["updated_at"]) or "not_recorded",
            "content": json.dumps({
                key: json_value(stock[key]) for key in
                ("code","name","market","industry","listing_status","source","updated_at")
            }, ensure_ascii=False, default=str),
        }]
        for row in bars:
            trade_day = json_value(row["trade_date"])
            source = str(row["source"])
            adjust = str(row["adjust_type"])
            evidence.append({
                "ref_id": f"bar:{normalized_code}:{trade_day}:{source}:{adjust}",
                "label": f"{trade_day} 质量通过日线行情（不复权）",
                "source": source,
                "observed_at": json_value(row["collected_at"]) or trade_day,
                "content": json.dumps({
                    key: json_value(row[key]) for key in (
                        "trade_date","open","high","low","close","volume","amount",
                        "pct_chg","pe_ttm","pb_mrq","is_st","source","adjust_type",
                        "collected_at",
                    )
                }, ensure_ascii=False, default=str),
            })
        for row in financial:
            report_period = json_value(row["report_period"])
            ann_date = json_value(row["ann_date"])
            source = str(row["source"])
            evidence.append({
                "ref_id": f"financial:{normalized_code}:{report_period}:{ann_date}:{source}",
                "label": f"{report_period} 财务快照（公告可用日 {ann_date}）",
                "source": source,
                "observed_at": ann_date,
                "content": json.dumps({
                    key: json_value(row[key]) for key in (
                        "report_period","ann_date","source","roe","debt_to_assets",
                        "revenue_growth","profit_growth","gross_margin","current_ratio",
                        "quick_ratio","operating_cashflow_to_revenue","eps","bps",
                        "total_revenue","net_profit_parent","total_assets",
                        "total_liabilities","collected_at",
                    )
                }, ensure_ascii=False, default=str),
            })
        gaps = []
        if not bars:
            gaps.append("没有找到该研究时点之前同时满足行情质量通过与质量记录通过的未复权日线；未提供行情证据。")
        if not financial:
            gaps.append("没有找到公告可用日不晚于研究时点的财务快照；未提供财务证据。")
        gaps.append("系统当前没有公告/公司行为原始记录表；announcement_summary 任务不能由此上下文支持。")
        return {
            "code": normalized_code,
            "as_of": cutoff.isoformat(),
            "status": "available" if len(evidence) > 1 else "limited",
            "evidence": evidence,
            "data_gaps": gaps,
            "supported_task_types": [
                "stock_summary","financial_interpretation","strategy_ideas","risk_checklist",
            ],
            "unsupported_task_types": ["announcement_summary"],
            "notice": "只包含系统已持久化的股票主数据、质量通过的不复权日线和按公告可用日筛选的财务快照；不包含公告原文或未验证数据。",
        }

    @router.post("/draft")
    def create_research_draft(
        payload: ResearchAssistantRequest,
        user: dict | None = Depends(user_dependency),
    ):
        _owner(user)
        evidence = _verified_evidence(payload.code.strip().lower(), payload.evidence, user, get_research_context)
        messages = [
            {"role": "system", "content": _system_prompt(payload.task_type)},
            {"role": "user", "content": json.dumps({
                "stock_code": payload.code.strip().lower(),
                "question": payload.question.strip(),
                "evidence": evidence,
            }, ensure_ascii=False)},
        ]
        try:
            generated = generate_chat_completion(messages, max_tokens=3000)
        except AIResearchProviderError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        try:
            parsed = ResearchAssistantOutput.model_validate_json(generated["content"])
        except (ValidationError, ValueError):
            raise HTTPException(status_code=502, detail="AI 返回内容不符合研究报告结构，已拒绝保存或展示") from None
        allowed_refs = {item["ref_id"] for item in evidence}
        evidence_trust = {item["ref_id"]: item["verification_status"] for item in evidence}
        for claim in parsed.claims:
            if not set(claim.evidence_refs).issubset(allowed_refs):
                raise HTTPException(status_code=502, detail="AI 引用了本次研究上下文之外的证据，已拒绝结果")
            if claim.category in {"fact", "calculation"} and not claim.evidence_refs:
                raise HTTPException(status_code=502, detail="AI 的事实或计算结论缺少证据引用，已拒绝结果")
            if claim.category in {"fact", "calculation"} and any(
                evidence_trust.get(ref) != "system_persisted" for ref in claim.evidence_refs
            ):
                raise HTTPException(status_code=502, detail="事实或计算结论引用了未独立核验的用户材料，已拒绝结果")
        return {
            "code": payload.code.strip().lower(),
            "task_type": payload.task_type,
            "title": parsed.title,
            "summary": parsed.summary,
            "claims": [claim.model_dump() for claim in parsed.claims],
            "limitations": parsed.limitations,
            "evidence": [
                {key: item[key] for key in ("ref_id", "label", "source", "observed_at", "verification_status")}
                for item in evidence
            ],
            "provider": "openai-compatible",
            "model": generated["model"],
            "usage": generated.get("usage", {}),
            "status": "draft_unverified",
            "notice": "AI 草稿；证据由用户提供且未在此接口独立核验。请复核后再保存为研究笔记。",
        }

    @router.post("/save-note", status_code=201)
    def save_research_draft_as_note(
        payload: ResearchDraftSaveRequest,
        user: dict | None = Depends(user_dependency),
    ):
        owner = _owner(user)
        code = payload.code.strip().lower()
        report = payload.report
        verified_evidence = _verified_evidence(code, payload.evidence, user, get_research_context)
        evidence_by_ref = {item["ref_id"]: item for item in verified_evidence}
        evidence_trust = {item["ref_id"]: item["verification_status"] for item in verified_evidence}
        for claim in report.claims:
            if claim.category in {"fact", "calculation"} and any(
                evidence_trust.get(ref) != "system_persisted" for ref in claim.evidence_refs
            ):
                raise HTTPException(status_code=422, detail="事实或计算结论不能仅依赖未独立核验的用户材料")
        strategy = None
        if payload.strategy_id:
            with SessionLocal() as session:
                strategy = session.execute(text("""
                    SELECT id,name FROM stock_strategy_definitions
                    WHERE id=:id AND owner_id=:owner AND is_archived=0
                """), {"id": payload.strategy_id, "owner": owner}).mappings().one_or_none()
            if strategy is None:
                raise HTTPException(status_code=404, detail="本人策略不存在或已归档")
        lines = [
            f"# {report.title.strip()}",
            "",
            report.summary.strip(),
            "",
            "## 研究结论",
        ]
        for claim in report.claims:
            refs = "、".join(claim.evidence_refs) if claim.evidence_refs else "无"
            lines.append(f"- [{claim.category}] {claim.statement.strip()}（证据：{refs}）")
        if strategy:
            lines.extend(["", "## 关联策略", f"- {strategy['name']}（{strategy['id']}）"])
        lines.extend(["", "## 证据索引"])
        for ref_id, item in evidence_by_ref.items():
            lines.append(
                f"- {ref_id}：{item['label']}；来源={item['source']}；"
                f"观察时间={item['observed_at']}；"
                f"核验状态={item['verification_status']}"
            )
        if report.limitations:
            lines.extend(["", "## 局限"])
            lines.extend(f"- {item}" for item in report.limitations)
        lines.extend([
            "", "> AI 生成草稿；系统证据已与当前持久化快照核对，用户自带证据未独立核验。"
        ])
        body = "\n".join(lines)
        if len(body) > 20000:
            raise HTTPException(status_code=422, detail="研究报告超过笔记正文长度限制")
        note_id = str(uuid.uuid4())
        now = now_shanghai_naive()
        tags = ["AI研究草稿"]
        with SessionLocal() as session:
            if session.execute(text(
                "SELECT id FROM app_users WHERE id=:owner"
            ), {"owner": owner}).scalar_one_or_none() is None:
                raise HTTPException(status_code=401, detail="登录账户不存在或已失效")
            if session.execute(text(
                "SELECT code FROM stocks WHERE code=:code"
            ), {"code": code}).scalar_one_or_none() is None:
                raise HTTPException(status_code=404, detail="股票不在系统股票主数据中")
            session.execute(text("""
                INSERT INTO stock_research_notes
                  (id,owner_id,code,strategy_id,title,body,tags_json,evidence_json,is_archived,created_at,updated_at)
                VALUES (:id,:owner,:code,:strategy_id,:title,:body,:tags,:evidence,0,:now,:now)
            """), {
                "id": note_id, "owner": owner, "code": code,
                "strategy_id": strategy["id"] if strategy else None,
                "title": report.title.strip(), "body": body,
                "tags": json.dumps(tags, ensure_ascii=False),
                "evidence": json.dumps(verified_evidence, ensure_ascii=False, separators=(",", ":")), "now": now,
            })
            session.commit()
        return {
            "id": note_id, "code": code, "title": report.title.strip(),
            "status": "saved", "strategy_id": strategy["id"] if strategy else None,
            "evidence_ref_count": len(evidence_by_ref),
        }

    return router
