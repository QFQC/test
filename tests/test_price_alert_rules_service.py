from datetime import date
from decimal import Decimal

from ashare.data import price_alert_rules_service as service


class _Result:
    def __init__(self, *, rows=None, rowcount=0, one=None):
        self._rows = rows or []
        self.rowcount = rowcount
        self.lastrowid = 44 if rowcount == 1 else None
        self._one = one

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def one_or_none(self):
        return self._one

    def scalar_one_or_none(self):
        return self._one


class _Session:
    def __init__(self, *, close, insert_rowcount=1, direction="above", delivery_receipt=True):
        self.close = close
        self.insert_rowcount = insert_rowcount
        self.delivery_receipt = delivery_receipt
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append((sql, params or {}))
        if "SELECT id,owner_id,code,direction,target_price,source" in sql:
            return _Result(rows=[{
                "id": 7,
                "owner_id": "user-1",
                "code": "sh600000",
                "direction": direction,
                "target_price": Decimal("10"),
                "source": "baostock",
            }])
        if "SELECT b.trade_date,b.close" in sql:
            return _Result(one={
                "trade_date": date(2026, 12, 21),
                "close": self.close,
            })
        if "INSERT IGNORE INTO stock_price_alert_events" in sql:
            return _Result(rowcount=self.insert_rowcount)
        if "SELECT id FROM stock_price_alert_events" in sql:
            return _Result(one=44)
        if "SELECT id,status FROM stock_price_alert_deliveries" in sql:
            receipt = {"id": 55, "status": "delivered"} if self.delivery_receipt else None
            return _Result(one=receipt)
        return _Result(rowcount=1)

    def commit(self):
        return None


def test_price_alert_evaluation_fails_closed_on_invalid_market_price(monkeypatch):
    session = _Session(close=Decimal("NaN"))
    monkeypatch.setattr(service, "SessionLocal", lambda: session)

    result = service.evaluate_price_alert_rules(owner_id="user-1")

    assert result["evaluated_rules"] == 1
    assert session.statements[0][1]["owner"] == "user-1"
    assert result["unavailable_rule_ids"] == [7]
    assert result["triggered"] == []
    assert not any("INSERT IGNORE" in sql for sql, _ in session.statements)


def test_price_alert_evaluation_does_not_report_duplicate_event_as_new(monkeypatch):
    session = _Session(close=Decimal("11"), insert_rowcount=0)
    monkeypatch.setattr(service, "SessionLocal", lambda: session)

    result = service.evaluate_price_alert_rules(owner_id="user-1")

    assert result["evaluated_rules"] == 1
    assert result["triggered"] == []
    assert result["unavailable_rule_ids"] == []
    assert any("INSERT IGNORE INTO stock_price_alert_events" in sql for sql, _ in session.statements)
    lookup = [(sql, params) for sql, params in session.statements
              if "SELECT id FROM stock_price_alert_events" in sql]
    assert len(lookup) == 1
    assert lookup[0][1] == {
        "rule": 7, "owner": "user-1", "code": "sh600000",
        "trade_date": date(2026, 12, 21),
    }
    delivery = [(sql, params) for sql, params in session.statements
                if "INSERT IGNORE INTO stock_price_alert_deliveries" in sql]
    assert len(delivery) == 1
    assert delivery[0][1]["event"] == 44



def test_price_alert_evaluation_fails_closed_on_invalid_persisted_direction(monkeypatch):
    session = _Session(close=Decimal("11"), direction="sideways")
    monkeypatch.setattr(service, "SessionLocal", lambda: session)

    result = service.evaluate_price_alert_rules(owner_id="user-1")

    assert result["evaluated_rules"] == 1
    assert result["unavailable_rule_ids"] == [7]
    assert result["triggered"] == []
    assert not any("SELECT b.trade_date,b.close" in sql for sql, _ in session.statements)
    assert not any("INSERT IGNORE" in sql for sql, _ in session.statements)


def test_new_price_alert_persists_in_app_delivery_receipt_atomically(monkeypatch):
    session = _Session(close=Decimal("11"), insert_rowcount=1)
    monkeypatch.setattr(service, "SessionLocal", lambda: session)

    result = service.evaluate_price_alert_rules(owner_id="user-1")

    assert result["triggered"] == [{
        "event_id": 44,
        "rule_id": 7,
        "owner_id": "user-1",
        "code": "sh600000",
        "trade_date": "2026-12-21",
        "observed_price": "11",
        "target_price": "10",
        "direction": "above",
        "delivery_channel": "in_app",
        "delivery_status": "delivered",
    }]
    delivery = [
        (sql, params) for sql, params in session.statements
        if "INSERT IGNORE INTO stock_price_alert_deliveries" in sql
    ]
    assert len(delivery) == 1
    assert delivery[0][1]["event"] == 44
    assert delivery[0][1]["owner"] == "user-1"
    assert "VALUES (:event,:owner,'in_app','delivered',1,:now,:now,:now)" in delivery[0][0]



def test_price_alert_evaluation_locks_active_rules_before_market_checks(monkeypatch):
    session = _Session(close=Decimal("11"))
    monkeypatch.setattr(service, "SessionLocal", lambda: session)

    service.evaluate_price_alert_rules(owner_id="user-1")

    rule_query = next(sql for sql, _ in session.statements
                      if "SELECT id,owner_id,code,direction,target_price,source" in sql)
    assert "FOR UPDATE" in rule_query


def test_price_alert_uses_only_point_in_time_bar_and_latest_quality_record(monkeypatch):
    from datetime import datetime

    session = _Session(close=Decimal("11"))
    monkeypatch.setattr(service, "SessionLocal", lambda: session)
    monkeypatch.setattr(service, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 10, 0))

    service.evaluate_price_alert_rules(owner_id="user-1")

    sql, params = next(
        (sql, params) for sql, params in session.statements
        if "SELECT b.trade_date,b.close" in sql
    )
    assert "b.trade_date<=:as_of_date" in sql\n    assert "SELECT COUNT(*) FROM daily_bars duplicate_bar" in sql\n        assert "duplicate_bar.trade_date=b.trade_date" in sql
    assert "x.trade_date<=:as_of_date" in sql
    assert "q.checked_at<=:as_of_timestamp" in sql
    assert "q2.checked_at<=:as_of_timestamp" in sql
    assert "q2.checked_at>q.checked_at" in sql
    assert "q2.id>q.id" in sql
    assert params["as_of_date"] == datetime(2026, 12, 22, 10, 0).date()
    assert params["as_of_timestamp"] == datetime(2026, 12, 22, 10, 0)


def test_price_alert_evaluation_fails_closed_on_non_finite_target_price(monkeypatch):
    session = _Session(close=Decimal("11"))
    original_execute = session.execute

    def execute(statement, params=None):
        result = original_execute(statement, params)
        if "SELECT id,owner_id,code,direction,target_price,source" in str(statement):
            result._rows[0]["target_price"] = Decimal("Infinity")
        return result

    session.execute = execute
    monkeypatch.setattr(service, "SessionLocal", lambda: session)

    result = service.evaluate_price_alert_rules(owner_id="user-1")

    assert result["unavailable_rule_ids"] == [7]
    assert result["triggered"] == []
    assert not any("INSERT IGNORE" in sql for sql, _ in session.statements)


def test_price_alert_does_not_report_triggered_when_delivery_receipt_is_missing(monkeypatch):
    session = _Session(close=Decimal("11"), delivery_receipt=False)
    monkeypatch.setattr(service, "SessionLocal", lambda: session)

    result = service.evaluate_price_alert_rules(owner_id="user-1")

    assert result["triggered"] == []
    assert result["unavailable_rule_ids"] == [7]
    assert any(
        "SELECT id,status FROM stock_price_alert_deliveries" in sql
        for sql, _ in session.statements
    )
