from ashare.auth.security import hash_password, verify_password
from ashare.auth.service import register_user, login_user, get_session_user, revoke_session


def test_password_hashing_is_salted_and_verified():
    first = hash_password("correct horse battery staple")
    second = hash_password("correct horse battery staple")
    assert first != second
    assert verify_password("correct horse battery staple", first)
    assert not verify_password("wrong password", first)


def test_bad_password_verification_fails_closed():
    assert not verify_password("anything", "not-a-valid-hash")
