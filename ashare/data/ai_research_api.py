"""Owner-scoped, evidence-grounded AI research draft API."""
from __future__ import annotations

import json
import uuid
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

    @router.post("/draft")
    def create_research_draft(
        payload: ResearchAssistantRequest,
        user: dict | None = Depends(user_dependency),
    ):
        _owner(user)
        evidence = [item.model_dump(mode="json") for item in payload.evidence]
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
        allowed_refs = {item.ref_id for item in payload.evidence}
        for claim in parsed.claims:
            if not set(claim.evidence_refs).issubset(allowed_refs):
                raise HTTPException(status_code=502, detail="AI 引用了本次研究上下文之外的证据，已拒绝结果")
            if claim.category in {"fact", "calculation"} and not claim.evidence_refs:
                raise HTTPException(status_code=502, detail="AI 的事实或计算结论缺少证据引用，已拒绝结果")
        return {
            "code": payload.code.strip().lower(),
            "task_type": payload.task_type,
            "title": parsed.title,
            "summary": parsed.summary,
            "claims": [claim.model_dump() for claim in parsed.claims],
            "limitations": parsed.limitations,
            "evidence": [
                {key: item[key] for key in ("ref_id", "label", "source", "observed_at")}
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
        evidence_by_ref = {item.ref_id: item for item in payload.evidence}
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
        lines.extend(["", "## 证据索引"])
        for ref_id, item in evidence_by_ref.items():
            lines.append(
                f"- {ref_id}：{item.label}；来源={item.source}；"
                f"观察时间={item.observed_at}"
            )
        if report.limitations:
            lines.extend(["", "## 局限"])
            lines.extend(f"- {item}" for item in report.limitations)
        lines.extend([
            "", "> AI 生成草稿；证据由用户提供，未在保存接口独立核验。"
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
                  (id,owner_id,code,title,body,tags_json,evidence_json,is_archived,created_at,updated_at)
                VALUES (:id,:owner,:code,:title,:body,:tags,:evidence,0,:now,:now)
            """), {
                "id": note_id, "owner": owner, "code": code,
                "title": report.title.strip(), "body": body,
                "tags": json.dumps(tags, ensure_ascii=False),
                "evidence": json.dumps([], ensure_ascii=False), "now": now,
            })
            session.commit()
        return {
            "id": note_id, "code": code, "title": report.title.strip(),
            "status": "saved", "evidence_ref_count": len(evidence_by_ref),
        }

    return router
