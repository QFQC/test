from datetime import date
from decimal import Decimal

from ashare.data import price_alert_rules_service as service


class _Result:
    def __init__(self, *, rows=None, rowcount=0, one=None, lastrowid=1):
        self._rows = rows or []
        self.rowcount = rowcount
        self.lastrowid = lastrowid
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
    def __init__(self, *, close, insert_rowcount=1, update_rowcount=1, direction="above", bar_count=1):
        self.close = close
        self.insert_rowcount = insert_rowcount
        self.update_rowcount = update_rowcount
        self.direction = direction
        self.bar_count = bar_count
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
                "direction": self.direction,
                "target_price": Decimal("10"),
                "source": "baostock",
            }])
        if "SELECT b.trade_date,b.close" in sql:
            return _Result(one={
                "trade_date": date(2026, 12, 21),
                "close": self.close,
                "matching_bar_count": self.bar_count,
            })
        if "UPDATE stock_price_alert_rules" in sql:
            return _Result(rowcount=self.update_rowcount)
        if "INSERT IGNORE INTO stock_price_alert_events" in sql:
            return _Result(rowcount=self.insert_rowcount)
        if "SELECT id FROM stock_price_alert_events" in sql:
            return _Result(rowcount=1, one=99)
        if "SELECT id,status FROM stock_price_alert_deliveries" in sql:
            return _Result(one={"id": 100, "status": "delivered"})
        return _Result(rowcount=1)

    def commit(self):
        return None



def test_price_alert_evaluation_fails_closed_on_duplicate_market_bars(monkeypatch):
    session = _Session(close=Decimal("11"), bar_count=2)
    monkeypatch.setattr(service, "SessionLocal", lambda: session)

    result = service.evaluate_price_alert_rules(owner_id="user-1")

    assert result["evaluated_rules"] == 1
    assert result["unavailable_rule_ids"] == [7]
    assert result["triggered"] == []
    assert not any("UPDATE stock_price_alert_rules" in sql for sql, _ in session.statements)
    assert not any("INSERT IGNORE INTO stock_price_alert_events" in sql for sql, _ in session.statements)
    bar_sql, _ = next(
        (sql, params) for sql, params in session.statements
        if "SELECT b.trade_date,b.close" in sql
    )
    assert "COUNT(*) FROM daily_bars duplicate_bar" in bar_sql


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



def test_price_alert_evaluation_fails_closed_on_invalid_persisted_direction(monkeypatch):
    session = _Session(close=Decimal("11"), direction="sideways")
    monkeypatch.setattr(service, "SessionLocal", lambda: session)

    result = service.evaluate_price_alert_rules(owner_id="user-1")

    assert result["evaluated_rules"] == 1
    assert result["unavailable_rule_ids"] == [7]
    assert result["triggered"] == []
    assert not any("INSERT IGNORE" in sql for sql, _ in session.statements)


def test_price_alert_evaluation_excludes_future_dated_market_bars(monkeypatch):
    from datetime import datetime

    session = _Session(close=Decimal("11"))
    monkeypatch.setattr(service, "SessionLocal", lambda: session)
    monkeypatch.setattr(service, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 9, 30))

    service.evaluate_price_alert_rules(owner_id="user-1")

    bar_sql, params = next((sql, params) for sql, params in session.statements if "SELECT b.trade_date,b.close" in sql)
    assert "b.trade_date<=:as_of_date" in bar_sql
    assert "x.trade_date<=:as_of_date" in bar_sql
    assert params["as_of_date"] == date(2026, 12, 22)


def test_price_alert_uses_latest_quality_record_for_market_evidence(monkeypatch):
    session = _Session(close=Decimal("11"))
    monkeypatch.setattr(service, "SessionLocal", lambda: session)

    service.evaluate_price_alert_rules(owner_id="user-1")

    bar_sql, _ = next(
        (sql, params) for sql, params in session.statements
        if "SELECT b.trade_date,b.close" in sql
    )
    assert "q.id=(SELECT q2.id FROM data_quality q2" in bar_sql
    assert "ORDER BY q2.checked_at DESC,q2.id DESC LIMIT 1" in bar_sql


def test_price_alert_does_not_emit_event_if_rule_was_deactivated_concurrently(monkeypatch):
    session = _Session(close=Decimal("11"), update_rowcount=0)
    monkeypatch.setattr(service, "SessionLocal", lambda: session)

    result = service.evaluate_price_alert_rules(owner_id="user-1")

    assert result["evaluated_rules"] == 1
    assert result["triggered"] == []
    assert not any("INSERT IGNORE INTO stock_price_alert_events" in sql for sql, _ in session.statements)
    update_sql, params = next(
        (sql, params) for sql, params in session.statements
        if "UPDATE stock_price_alert_rules" in sql
    )
    assert "AND is_active=1" in update_sql
    assert params["owner"] == "user-1"

def test_price_alert_update_is_bound_to_the_evaluated_rule_snapshot(monkeypatch):
    session = _Session(close=Decimal("11"))
    monkeypatch.setattr(service, "SessionLocal", lambda: session)

    service.evaluate_price_alert_rules(owner_id="user-1")

    update_sql, params = next(
        (sql, params) for sql, params in session.statements
        if "UPDATE stock_price_alert_rules" in sql
    )
    assert "AND code=:code AND direction=:direction" in update_sql
    assert "AND target_price=:target AND source=:source" in update_sql
    assert params["code"] == "sh600000"
    assert params["direction"] == "above"
    assert params["target"] == Decimal("10")
    assert params["source"] == "baostock"

