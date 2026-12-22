"""Owner-scoped, evidence-grounded AI research draft API."""
from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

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

    return router
