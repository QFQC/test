from ashare.auth.security import hash_password, issue_session_token, session_expiry, verify_password

def test_password_hash_round_trip():
    encoded = hash_password("correct horse battery staple")
    assert encoded != "correct horse battery staple"
    assert verify_password("correct horse battery staple", encoded)
    assert not verify_password("incorrect password", encoded)

def test_session_token_and_expiry():
    token = issue_session_token()
    assert len(token) >= 40
    expiry = session_expiry(hours=12)
    assert expiry.tzinfo is not None

def test_password_length_validation():
    try:
        hash_password("short")
    except ValueError:
        pass
    else:
        raise AssertionError("short password should be rejected")



def test_password_verifier_rejects_unbounded_iteration_metadata():
    import base64
    salt = base64.urlsafe_b64encode(b"0123456789abcdef").decode()
    digest = base64.urlsafe_b64encode(b"x" * 32).decode()
    encoded = "pbkdf2_sha256$999999999999$" + salt + "$" + digest
    assert not verify_password("correct horse battery staple", encoded)
