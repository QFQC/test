from ashare.auth import service


class _Result:
    def __init__(self, row=None):
        self.row = row

    def mappings(self):
        return self

    def first(self):
        return self.row


class _Session:
    def __init__(self, *, admin=None, target=None):
        self.admin = admin
        self.target = target
        self.statements = []
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append((sql, params or {}))
        if "SELECT role,is_active FROM app_users" in sql:
            return _Result(self.admin)
        if "SELECT id,username,email FROM app_users" in sql:
            return _Result(self.target)
        return _Result()

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def test_admin_reset_sets_password_revokes_sessions_and_clears_legacy_tokens(monkeypatch):
    session = _Session(
        admin={"role": "admin", "is_active": 1},
        target={"id": "user-1", "username": "alice", "email": "alice@example.test"},
    )
    monkeypatch.setattr(service, "SessionLocal", lambda: session)
    monkeypatch.setattr(service, "hash_password", lambda value: "hashed:" + value)

    result = service.admin_reset_user_password(
        admin_user_id="admin-1",
        target_account="Alice",
        temporary_password="temporary-password-123",
    )

    assert result == {
        "id": "user-1", "username": "alice", "email": "alice@example.test",
    }
    statements = "\n".join(sql for sql, _ in session.statements)
    assert "UPDATE app_users" in statements
    assert "failed_login_count=0" in statements
    assert "UPDATE app_sessions" in statements
    assert "revoked_at=UTC_TIMESTAMP(6)" in statements
    assert "DELETE FROM password_reset_tokens" in statements
    assert session.committed and session.closed
    assert not session.rolled_back


def test_admin_reset_rejects_non_admin_and_does_not_change_password(monkeypatch):
    session = _Session(admin={"role": "user", "is_active": 1})
    monkeypatch.setattr(service, "SessionLocal", lambda: session)
    monkeypatch.setattr(service, "hash_password", lambda value: "hashed")

    import pytest
    with pytest.raises(PermissionError):
        service.admin_reset_user_password(
            admin_user_id="user-1",
            target_account="alice",
            temporary_password="temporary-password-123",
        )

    assert not any("UPDATE app_users" in sql for sql, _ in session.statements)
    assert session.rolled_back and session.closed


def test_admin_reset_rejects_self_reset_and_unknown_target(monkeypatch):
    import pytest

    same_user = _Session(
        admin={"role": "admin", "is_active": 1},
        target={"id": "admin-1", "username": "root", "email": "root@example.test"},
    )
    monkeypatch.setattr(service, "SessionLocal", lambda: same_user)
    with pytest.raises(ValueError, match="不能"):
        service.admin_reset_user_password(
            admin_user_id="admin-1",
            target_account="root",
            temporary_password="temporary-password-123",
        )

    missing = _Session(admin={"role": "admin", "is_active": 1}, target=None)
    monkeypatch.setattr(service, "SessionLocal", lambda: missing)
    with pytest.raises(LookupError):
        service.admin_reset_user_password(
            admin_user_id="admin-1",
            target_account="missing",
            temporary_password="temporary-password-123",
        )
