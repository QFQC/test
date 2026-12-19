from types import SimpleNamespace

from ashare import web


def test_collect_task_list_redacts_raw_error_message(monkeypatch):
    secret = "provider token=private /srv/stock/ashare.db SQL payload"
    row = SimpleNamespace(
        id=42,
        task_type="daily_bars",
        source="baostock",
        status="failed",
        total_count=1,
        success_count=0,
        failed_count=1,
        last_code="sh600000",
        started_at=None,
        finished_at=None,
        error_message=secret,
    )

    class Query:
        def filter(self, *args, **kwargs):
            return self

        def order_by(self, *args, **kwargs):
            return self

        def limit(self, value):
            return self

        def all(self):
            return [row]

    class Session:
        def query(self, model):
            assert model is web.CollectTask
            return Query()

        def close(self):
            pass

    monkeypatch.setattr(web, "SessionLocal", lambda: Session())
    result = web.list_collect_tasks()

    assert result["items"][0]["has_error"] is True
    assert result["items"][0]["error_message"] == "error details redacted"
    assert secret not in repr(result)
