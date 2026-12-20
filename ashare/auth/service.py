"""Database-backed account and session operations.

Requires the V1.2.0 app_users, app_sessions and password_reset_tokens tables from the MySQL init SQL.
Session tokens are stored only as SHA-256 digests.
"""
from __future__ import annotations
import hashlib
import re
import uuid
from datetime import datetime, timezone
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from ashare.database import SessionLocal
from ashare.auth.security import hash_password, verify_password, issue_session_token, session_expiry


def register_user(*, email: str, username: str, password: str) -> dict:
    email = email.strip().lower()
    username = username.strip().lower()
    if len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ValueError("请输入有效邮箱")
    if not username or len(username) > 64:
        raise ValueError("用户名长度必须为 1–64 个字符")
    user_id = str(uuid.uuid4())
    session = SessionLocal()
    try:
        session.execute(text("""INSERT INTO app_users
            (id,email,username,password_hash,role,is_active,failed_login_count)
            VALUES (:id,:email,:username,:password_hash,'user',1,0)"""),
            {"id":user_id,"email":email,"username":username,"password_hash":hash_password(password)})
        session.commit()
        return {"id":user_id,"email":email,"username":username,"role":"user"}
    except IntegrityError as exc:
        session.rollback()
        raise ValueError("邮箱或用户名已注册") from exc
    finally:
        session.close()


def login_user(*, account: str, password: str) -> tuple[dict, str, datetime] | None:
    session = SessionLocal()
    try:
        row = session.execute(text("""SELECT id,email,username,password_hash,role,is_active,
            failed_login_count,locked_until FROM app_users
            WHERE email=:account OR username=:account LIMIT 1"""), {"account":account.strip().lower()}).mappings().first()
        if row is None or not row["is_active"]:
            return None
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if row["locked_until"] is not None and row["locked_until"] > now:
            return None
        if not verify_password(password, row["password_hash"]):
            session.execute(text("""UPDATE app_users
                SET failed_login_count=failed_login_count+1,
                    locked_until=CASE
                        WHEN failed_login_count+1 >= 5 THEN DATE_ADD(UTC_TIMESTAMP(6), INTERVAL 15 MINUTE)
                        ELSE locked_until END
                WHERE id=:id"""), {"id": row["id"]})
            session.commit()
            return None
        session.execute(text("UPDATE app_users SET failed_login_count=0, locked_until=NULL WHERE id=:id"), {"id":row["id"]})
        token = issue_session_token()
        expiry = session_expiry(hours=24)
        session.execute(text("""INSERT INTO app_sessions(id,user_id,token_hash,expires_at)
            VALUES (:id,:user_id,:token_hash,:expires_at)"""),
            {"id":str(uuid.uuid4()),"user_id":row["id"],"token_hash":hashlib.sha256(token.encode()).hexdigest(),
             "expires_at":expiry.replace(tzinfo=None)})
        session.commit()
        return ({"id":row["id"],"email":row["email"],"username":row["username"],"role":row["role"]}, token, expiry)
    finally:
        session.close()


def get_session_user(token: str) -> dict | None:
    if not token: return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    session = SessionLocal()
    try:
        row = session.execute(text("""SELECT u.id,u.email,u.username,u.role
            FROM app_sessions s JOIN app_users u ON u.id=s.user_id
            WHERE s.token_hash=:digest AND s.revoked_at IS NULL
              AND s.expires_at > UTC_TIMESTAMP(6) AND u.is_active=1"""),
            {"digest":digest}).mappings().first()
        return dict(row) if row else None
    finally:
        session.close()


def revoke_session(token: str) -> None:
    if not token: return
    digest = hashlib.sha256(token.encode()).hexdigest()
    session = SessionLocal()
    try:
        session.execute(text("UPDATE app_sessions SET revoked_at=UTC_TIMESTAMP(6) WHERE token_hash=:digest AND revoked_at IS NULL"), {"digest":digest})
        session.commit()
    finally:
        session.close()



def change_user_password(*, user_id: str, current_password: str, new_password: str, current_token: str) -> bool:
    """Change a user's password and revoke every other active session."""
    if not isinstance(current_token, str) or not current_token:
        raise ValueError("当前会话无效")
    # Validate the new password before opening a write transaction.
    new_hash = hash_password(new_password)
    session = SessionLocal()
    try:
        row = session.execute(text("SELECT password_hash FROM app_users WHERE id=:id AND is_active=1"), {"id": user_id}).mappings().first()
        if row is None or not verify_password(current_password, row["password_hash"]):
            return False
        session.execute(text("UPDATE app_users SET password_hash=:password_hash, failed_login_count=0, locked_until=NULL WHERE id=:id"),
                        {"password_hash": new_hash, "id": user_id})
        current_digest = hashlib.sha256(current_token.encode()).hexdigest()
        session.execute(text("""UPDATE app_sessions SET revoked_at=UTC_TIMESTAMP(6)
            WHERE user_id=:user_id AND token_hash<>:current_digest AND revoked_at IS NULL"""),
                        {"user_id": user_id, "current_digest": current_digest})
        session.commit()
        return True
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def claim_paper_account(*, account_id: str, user_id: str) -> None:
    session = SessionLocal()
    try:
        session.execute(text("""INSERT INTO app_user_paper_accounts(user_id,account_id)
            VALUES (:user_id,:account_id)"""), {"user_id":user_id,"account_id":account_id})
        session.commit()
    finally:
        session.close()


def assert_paper_account_access(*, account_id: str, user_id: str) -> bool:
    session = SessionLocal()
    try:
        found = session.execute(text("""SELECT 1 FROM app_user_paper_accounts
            WHERE user_id=:user_id AND account_id=:account_id LIMIT 1"""),
            {"user_id":user_id,"account_id":account_id}).first()
        return found is not None
    finally:
        session.close()


def list_user_paper_account_ids(*, user_id: str, limit: int = 100) -> list[str]:
    session = SessionLocal()
    try:
        rows = session.execute(text("""SELECT account_id FROM app_user_paper_accounts
            WHERE user_id=:user_id ORDER BY created_at DESC LIMIT :limit"""),
            {"user_id":user_id,"limit":limit}).scalars().all()
        return list(rows)
    finally:
        session.close()



def request_password_reset(*, email: str) -> tuple[str, str, datetime] | None:
    """Create a single-use reset token; caller is responsible for email delivery."""
    import secrets
    from datetime import timedelta

    normalized = email.strip().lower()
    if not normalized or len(normalized) > 254:
        return None
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(minutes=30)
    session = SessionLocal()
    try:
        row = session.execute(
            text("SELECT id FROM app_users WHERE email=:email AND is_active=1"),
            {"email": normalized},
        ).scalar_one_or_none()
        if row is None:
            return None
        recent = session.execute(text("""SELECT 1 FROM password_reset_tokens
            WHERE user_id=:user_id AND created_at > UTC_TIMESTAMP(6) - INTERVAL 60 SECOND
            LIMIT 1"""), {"user_id": row}).first()
        if recent is not None:
            return None
        session.execute(
            text("DELETE FROM password_reset_tokens WHERE user_id=:user_id OR expires_at < UTC_TIMESTAMP(6) OR used_at IS NOT NULL"),
            {"user_id": row},
        )
        session.execute(
            text("""INSERT INTO password_reset_tokens(id,user_id,token_hash,expires_at)
                VALUES (:id,:user_id,:token_hash,:expires_at)"""),
            {"id": str(uuid.uuid4()), "user_id": row,
             "token_hash": hashlib.sha256(token.encode()).hexdigest(),
             "expires_at": expires.replace(tzinfo=None)},
        )
        session.commit()
        return normalized, token, expires
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def reset_user_password(*, token: str, new_password: str) -> bool:
    if not isinstance(token, str) or len(token) < 32:
        return False
    digest = hashlib.sha256(token.encode()).hexdigest()
    session = SessionLocal()
    try:
        valid = session.execute(text("""SELECT 1 FROM password_reset_tokens
            WHERE token_hash=:digest AND used_at IS NULL AND expires_at > UTC_TIMESTAMP(6)
            LIMIT 1"""), {"digest": digest}).first()
        if valid is None:
            return False
        password_hash = hash_password(new_password)
        row = session.execute(text("""SELECT user_id FROM password_reset_tokens
            WHERE token_hash=:digest AND used_at IS NULL AND expires_at > UTC_TIMESTAMP(6)
            LIMIT 1 FOR UPDATE"""), {"digest": digest}).mappings().first()
        if row is None:
            return False
        session.execute(text("""UPDATE app_users SET password_hash=:password_hash,
            failed_login_count=0,locked_until=NULL WHERE id=:user_id"""),
            {"password_hash": password_hash, "user_id": row["user_id"]})
        session.execute(text("""UPDATE app_sessions SET revoked_at=UTC_TIMESTAMP(6)
            WHERE user_id=:user_id AND revoked_at IS NULL"""), {"user_id": row["user_id"]})
        session.execute(text("""UPDATE password_reset_tokens SET used_at=UTC_TIMESTAMP(6)
            WHERE token_hash=:digest"""), {"digest": digest})
        session.commit()
        return True
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()



def revoke_password_reset_token(*, token: str) -> None:
    digest = hashlib.sha256(token.encode()).hexdigest()
    session = SessionLocal()
    try:
        session.execute(text("DELETE FROM password_reset_tokens WHERE token_hash=:digest"), {"digest": digest})
        session.commit()
    finally:
        session.close()

def admin_reset_user_password(*, admin_user_id: str, target_account: str, temporary_password: str) -> dict:
    """Reset an account password only when the acting account is an active admin."""
    if not isinstance(target_account, str) or not target_account.strip():
        raise ValueError("目标账号不能为空")
    normalized = target_account.strip().lower()
    session = SessionLocal()
    try:
        admin = session.execute(
            text("SELECT role,is_active FROM app_users WHERE id=:id"),
            {"id": admin_user_id},
        ).mappings().first()
        if admin is None or not admin["is_active"] or admin["role"] != "admin":
            raise PermissionError("需要有效的管理员账户")
        target = session.execute(
            text("SELECT id,username,email FROM app_users WHERE (username=:account OR email=:account) AND is_active=1 LIMIT 1"),
            {"account": normalized},
        ).mappings().first()
        if target is None:
            raise LookupError("目标用户不存在或已停用")
        if target["id"] == admin_user_id:
            raise ValueError("管理员不能通过此接口重置自己的密码，请使用修改密码功能")
        new_hash = hash_password(temporary_password)
        session.execute(
            text("""UPDATE app_users
                SET password_hash=:password_hash, failed_login_count=0, locked_until=NULL
                WHERE id=:user_id"""),
            {"password_hash": new_hash, "user_id": target["id"]},
        )
        session.execute(
            text("""UPDATE app_sessions SET revoked_at=UTC_TIMESTAMP(6)
                WHERE user_id=:user_id AND revoked_at IS NULL"""),
            {"user_id": target["id"]},
        )
        session.execute(
            text("DELETE FROM password_reset_tokens WHERE user_id=:user_id"),
            {"user_id": target["id"]},
        )
        session.commit()
        return {"id": target["id"], "username": target["username"], "email": target["email"]}
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
