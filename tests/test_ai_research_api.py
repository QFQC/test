import json

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from ashare.data import ai_research_api as api


def _payload():
    return api.ResearchAssistantRequest(
        code="sh600000",
        task_type="financial_interpretation",
        question="解释提供的财务数据，不要补充未提供的事实。",
        evidence=[{
            "ref_id": "fin-2026-q3",
            "label": "三季报摘要",
            "source": "user_supplied",
            "observed_at": "2026-10-30T18:00:00+08:00",
            "content": "营业收入 100 亿元，同比增加 5%。",
        }],
    )


def _endpoints():
    router = api.build_router(lambda: {"id": "owner-a", "role": "user"})
    return {(route.path, method): route.endpoint
            for route in router.routes for method in (route.methods or set())}


def test_ai_assistant_requires_unique_evidence_refs():
    data = _payload().model_dump()
    data["evidence"].append(data["evidence"][0])
    with pytest.raises(ValidationError, match="不得重复"):
        api.ResearchAssistantRequest(**data)


def test_ai_assistant_provider_status_is_owner_scoped_and_non_secret(monkeypatch):
    monkeypatch.setattr(api, "provider_status", lambda: {
        "configured": True, "provider": "openai-compatible", "model": "safe-model",
    })
    endpoint = _endpoints()[("/api/v1/research/assistant/provider-status", "GET")]
    assert endpoint(user={"id": "owner-a"})["configured"] is True
    with pytest.raises(HTTPException) as missing:
        endpoint(user=None)
    assert missing.value.status_code == 401


def test_ai_assistant_returns_grounded_draft_and_only_input_evidence(monkeypatch):
    response = {
        "title": "财务数据解读",
        "summary": "营业收入同比增加 5%。",
        "claims": [{
            "category": "fact",
            "statement": "营业收入同比增加 5%。",
            "evidence_refs": ["fin-2026-q3"],
        }, {
            "category": "inference",
            "statement": "收入呈现温和增长迹象，但单期数据不足以确认趋势。",
            "evidence_refs": ["fin-2026-q3"],
        }],
        "limitations": ["未提供利润、现金流及同行业对比数据。"],
    }
    monkeypatch.setattr(api, "generate_chat_completion", lambda *args, **kwargs: {
        "content": json.dumps(response, ensure_ascii=False),
        "model": "safe-model",
        "usage": {"total_tokens": 123},
    })
    endpoint = _endpoints()[("/api/v1/research/assistant/draft", "POST")]
    result = endpoint(_payload(), user={"id": "owner-a"})
    assert result["status"] == "draft_unverified"
    assert result["claims"][0]["evidence_refs"] == ["fin-2026-q3"]
    assert result["evidence"][0]["ref_id"] == "fin-2026-q3"
    assert "未独立核验" in result["notice"]


@pytest.mark.parametrize("claim", [
    {
        "category": "fact", "statement": "没有证据的事实。",
        "evidence_refs": [],
    },
    {
        "category": "calculation", "statement": "虚构计算。",
        "evidence_refs": ["unknown-ref"],
    },
])
def test_ai_assistant_rejects_unsupported_claims(monkeypatch, claim):
    response = {
        "title": "无效报告", "summary": "内容",
        "claims": [claim], "limitations": [],
    }
    monkeypatch.setattr(api, "generate_chat_completion", lambda *args, **kwargs: {
        "content": json.dumps(response), "model": "safe-model", "usage": {},
    })
    endpoint = _endpoints()[("/api/v1/research/assistant/draft", "POST")]
    with pytest.raises(HTTPException) as rejected:
        endpoint(_payload(), user={"id": "owner-a"})
    assert rejected.value.status_code == 502


def test_ai_assistant_rejects_invalid_model_output(monkeypatch):
    monkeypatch.setattr(api, "generate_chat_completion", lambda *args, **kwargs: {
        "content": "not-json", "model": "safe-model", "usage": {},
    })
    endpoint = _endpoints()[("/api/v1/research/assistant/draft", "POST")]
    with pytest.raises(HTTPException) as rejected:
        endpoint(_payload(), user={"id": "owner-a"})
    assert rejected.value.status_code == 502


def test_ai_research_draft_can_be_saved_as_owner_scoped_note(monkeypatch):
    class Result:
        def scalar_one_or_none(self):
            return "owner-a"

    class FakeSession:
        def __init__(self):
            self.statements = []
            self.committed = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement, params=None):
            self.statements.append((str(statement), params or {}))
            return Result()

        def commit(self):
            self.committed = True

    fake = FakeSession()
    monkeypatch.setattr(api, "SessionLocal", lambda: fake)
    endpoint = _endpoints()[("/api/v1/research/assistant/save-note", "POST")]
    payload = api.ResearchDraftSaveRequest(
        code="sh600000",
        report={
            "title": "AI 财务研究草稿",
            "summary": "收入同比增长 5%。",
            "claims": [{
                "category": "fact",
                "statement": "营业收入同比增加 5%。",
                "evidence_refs": ["fin-2026-q3"],
            }],
            "limitations": ["未提供现金流数据。"],
        },
        evidence=_payload().evidence,
    )
    result = endpoint(payload, user={"id": "owner-a"})
    assert result["status"] == "saved"
    assert result["evidence_ref_count"] == 1
    assert fake.committed is True
    insert = next(params for statement, params in fake.statements
                  if "INSERT INTO stock_research_notes" in statement)
    assert insert["owner"] == "owner-a"
    assert insert["code"] == "sh600000"
    assert "fin-2026-q3" in insert["body"]
    assert "未提供现金流数据" in insert["body"]


def test_ai_research_note_save_rejects_foreign_evidence_reference():
    with pytest.raises(ValidationError, match="之外的证据"):
        api.ResearchDraftSaveRequest(
            code="sh600000",
            report={
                "title": "报告", "summary": "摘要",
                "claims": [{
                    "category": "fact", "statement": "未支持的事实",
                    "evidence_refs": ["not-provided"],
                }],
                "limitations": [],
            },
            evidence=_payload().evidence,
        )


def test_ai_research_note_save_requires_authenticated_owner():
    endpoint = _endpoints()[("/api/v1/research/assistant/save-note", "POST")]
    payload = api.ResearchDraftSaveRequest(
        code="sh600000",
        report={
            "title": "报告", "summary": "摘要",
            "claims": [{
                "category": "fact", "statement": "有证据的事实",
                "evidence_refs": ["fin-2026-q3"],
            }],
            "limitations": [],
        },
        evidence=_payload().evidence,
    )
    with pytest.raises(HTTPException) as rejected:
        endpoint(payload, user=None)
    assert rejected.value.status_code == 401
