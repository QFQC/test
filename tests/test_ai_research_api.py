import json

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from ashare.data import ai_research_api as api



@pytest.fixture
def seed_ai_stock(reset_global_test_database):
    from ashare.database import SessionLocal, Stock

    with SessionLocal() as session, session.begin():
        session.add(Stock(
            code="sh600000", name="浦发银行", market="sh",
            listing_status="listed", source="test",
        ))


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


def test_ai_assistant_returns_grounded_draft_and_only_input_evidence(monkeypatch, seed_ai_stock):
    response = {
        "title": "财务数据解读",
        "summary": "营业收入同比增加 5%。",
        "claims": [{
            "category": "inference",
            "statement": "用户提供的三季报摘要称营业收入同比增加 5%，尚未独立核验。",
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
def test_ai_assistant_rejects_unsupported_claims(monkeypatch, claim, seed_ai_stock):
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


def test_ai_assistant_rejects_invalid_model_output(monkeypatch, seed_ai_stock):
    monkeypatch.setattr(api, "generate_chat_completion", lambda *args, **kwargs: {
        "content": "not-json", "model": "safe-model", "usage": {},
    })
    endpoint = _endpoints()[("/api/v1/research/assistant/draft", "POST")]
    with pytest.raises(HTTPException) as rejected:
        endpoint(_payload(), user={"id": "owner-a"})
    assert rejected.value.status_code == 502


def test_ai_research_draft_can_be_saved_as_owner_scoped_note(monkeypatch):
    class Result:
        def __init__(self, *, mapping=None, rows=None, scalar="owner-a"):
            self.mapping = mapping
            self.rows = rows or []
            self.scalar = scalar

        def mappings(self):
            return self

        def one_or_none(self):
            return self.mapping

        def all(self):
            return self.rows

        def scalar_one_or_none(self):
            return self.scalar

    class FakeSession:
        def __init__(self):
            self.statements = []
            self.committed = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement, params=None):
            sql = str(statement)
            self.statements.append((sql, params or {}))
            if "FROM stocks WHERE code=:code" in sql:
                return Result(mapping={
                    "code": "sh600000", "name": "浦发银行", "market": "sh",
                    "industry": "银行", "listing_status": "listed",
                    "source": "test", "updated_at": None,
                })
            if "FROM daily_bars" in sql or "FROM financial_statement_snapshots" in sql:
                return Result(rows=[])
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
                "category": "inference",
                "statement": "用户提供材料称营业收入同比增加 5%，尚未独立核验。",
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
    persisted_evidence = json.loads(insert["evidence"])
    assert persisted_evidence[0]["ref_id"] == "fin-2026-q3"
    assert persisted_evidence[0]["content"] == _payload().evidence[0].content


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
                "category": "inference", "statement": "用户提供材料称有此信息，尚未独立核验",
                "evidence_refs": ["fin-2026-q3"],
            }],
            "limitations": [],
        },
        evidence=_payload().evidence,
    )
    with pytest.raises(HTTPException) as rejected:
        endpoint(payload, user=None)
    assert rejected.value.status_code == 401


def test_ai_context_uses_quality_passed_raw_bars_and_pit_financial_snapshots(reset_global_test_database):
    from datetime import date, datetime, timedelta
    from ashare.database import (
        DataQuality, DailyBar, FinancialStatementSnapshot, SessionLocal, Stock,
    )

    today = date.today()
    cutoff = today - timedelta(days=1)
    with SessionLocal() as session, session.begin():
        session.add(Stock(
            code="sh600000", name="浦发银行", market="sh", industry="银行",
            listing_status="listed", source="security_master",
            updated_at=datetime.combine(cutoff, datetime.min.time()),
        ))
        session.add_all([
            DailyBar(
                code="sh600000", trade_date=cutoff,
                open=10, high=11, low=9, close=10.5, volume=1000, amount=10500,
                source="trusted_vendor", adjust_type="none",
                quality_status="passed", collected_at=datetime.combine(cutoff, datetime.min.time()),
            ),
            # Adjusted bars are intentionally excluded from execution-price evidence.
            DailyBar(
                code="sh600000", trade_date=cutoff,
                open=20, high=21, low=19, close=20.5, volume=1000, amount=20500,
                source="trusted_vendor", adjust_type="qfq",
                quality_status="passed", collected_at=datetime.combine(cutoff, datetime.min.time()),
            ),
        ])
        session.add(DataQuality(
            code="sh600000", trade_date=cutoff, source="trusted_vendor",
            adjust_type="none", quality_status="passed",
        ))
        session.add_all([
            FinancialStatementSnapshot(
                code="sh600000", report_period=cutoff - timedelta(days=90),
                ann_date=cutoff, source="trusted_financial",
                roe=8.5, debt_to_assets=0.62,
            ),
            FinancialStatementSnapshot(
                code="sh600000", report_period=today,
                ann_date=today, source="trusted_financial",
                roe=99.0, debt_to_assets=0.1,
            ),
        ])

    endpoint = _endpoints()[("/api/v1/research/assistant/context/{code}", "GET")]
    result = endpoint("sh600000", as_of=cutoff, user={"id": "owner-a"})
    refs = [item["ref_id"] for item in result["evidence"]]
    assert result["status"] == "available"
    assert any(ref.startswith("bar:sh600000:") for ref in refs)
    assert any(ref.startswith("financial:sh600000:") for ref in refs)
    assert all(cutoff.isoformat() in ref for ref in refs if ref.startswith(("bar:", "financial:")))
    assert not any("qfq" in ref for ref in refs)
    assert "announcement_summary" in result["unsupported_task_types"]


def test_ai_context_fails_closed_without_explicit_quality_pass(reset_global_test_database):
    from datetime import date, datetime, timedelta
    from ashare.database import DailyBar, SessionLocal, Stock

    today = date.today()
    cutoff = today - timedelta(days=1)
    with SessionLocal() as session, session.begin():
        session.add(Stock(
            code="sh600000", name="浦发银行", market="sh", industry="银行",
            listing_status="listed", source="security_master",
            updated_at=datetime.combine(cutoff, datetime.min.time()),
        ))
        session.add(DailyBar(
            code="sh600000", trade_date=cutoff,
            open=10, high=11, low=9, close=10.5, volume=1000, amount=10500,
            source="trusted_vendor", adjust_type="none",
            quality_status="passed",
        ))

    endpoint = _endpoints()[("/api/v1/research/assistant/context/{code}", "GET")]
    result = endpoint("sh600000", as_of=cutoff, user={"id": "owner-a"})
    assert result["status"] == "limited"
    assert not any(item["ref_id"].startswith("bar:") for item in result["evidence"])
    assert any("质量通过" in item for item in result["data_gaps"])


def test_ai_context_rejects_future_cutoff_and_requires_owner():
    from datetime import date, timedelta
    from ashare.database import now_shanghai_naive

    endpoint = _endpoints()[("/api/v1/research/assistant/context/{code}", "GET")]
    with pytest.raises(HTTPException) as future:
        endpoint("sh600000", as_of=now_shanghai_naive().date() + timedelta(days=1), user={"id": "owner-a"})
    assert future.value.status_code == 422
    with pytest.raises(HTTPException) as anonymous:
        endpoint("sh600000", user=None)
    assert anonymous.value.status_code == 401


def test_ai_context_caps_combined_evidence_to_draft_request_limit():
    from datetime import date

    endpoint = _endpoints()[("/api/v1/research/assistant/context/{code}", "GET")]
    with pytest.raises(HTTPException) as rejected:
        endpoint(
            "sh600000", as_of=date.today(),
            market_bar_limit=10, financial_limit=10,
            user={"id": "owner-a"},
        )
    assert rejected.value.status_code == 422


def test_ai_context_uses_latest_quality_check_after_historical_failure(reset_global_test_database):
    from datetime import date, datetime, timedelta
    from ashare.database import DataQuality, DailyBar, SessionLocal, Stock

    today = date.today()
    cutoff = today - timedelta(days=1)
    observed = datetime.combine(cutoff, datetime.min.time())
    with SessionLocal() as session, session.begin():
        session.add(Stock(
            code="sh600000", name="浦发银行", market="sh", industry="银行",
            listing_status="listed", source="security_master", updated_at=observed,
        ))
        session.add(DailyBar(
            code="sh600000", trade_date=cutoff, open=10, high=11, low=9,
            close=10.5, volume=1000, amount=10500, source="trusted_vendor",
            adjust_type="none", quality_status="passed", collected_at=observed,
        ))
        session.add_all([
            DataQuality(
                code="sh600000", trade_date=cutoff, source="trusted_vendor",
                adjust_type="none", quality_status="failed",
                checked_at=observed + timedelta(hours=1),
            ),
            DataQuality(
                code="sh600000", trade_date=cutoff, source="trusted_vendor",
                adjust_type="none", quality_status="passed",
                checked_at=observed + timedelta(hours=2),
            ),
        ])

    endpoint = _endpoints()[("/api/v1/research/assistant/context/{code}", "GET")]
    result = endpoint("sh600000", as_of=cutoff, user={"id": "owner-a"})
    assert result["status"] == "available"
    assert any(item["ref_id"].startswith("bar:sh600000:") for item in result["evidence"])
