import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.config import settings
from app.database import get_db
from app.models import PasswordResetToken
from app.routers import auth, password_reset
from app.routers.auth import get_current_user

from .utils import TestingSessionLocal, app, client, engine, override_get_current_user, override_get_db

app.dependency_overrides[get_db] = override_get_db

FORGOT = "/api/v1/auth/forgot-password"
RESET = "/api/v1/auth/reset-password"


@pytest.fixture(autouse=True)
def _clean_tokens(monkeypatch):
    monkeypatch.setattr(settings, "APP_BASE_URL", "https://golf.example.com")
    yield
    with engine.connect() as con:
        con.execute(text("DELETE FROM password_reset_tokens;"))
        con.commit()


@pytest.fixture
def reset_emails(monkeypatch):
    sent = []
    monkeypatch.setattr(password_reset, "_send_reset_email", lambda **kwargs: sent.append(kwargs))
    return sent


@pytest.fixture
def changed_emails(monkeypatch):
    sent = []
    monkeypatch.setattr(password_reset, "_send_password_changed_email", lambda **kwargs: sent.append(kwargs))
    return sent


def _forgot(email, ip):
    # A different IP each time keeps the per-IP limit out of the way.
    return client.post(FORGOT, json={"email": email}, headers={"X-Forwarded-For": ip})


def _add_token(user_id, raw_token):
    db = TestingSessionLocal()
    db.add(
        PasswordResetToken(
            user_id=user_id,
            token_hash=hashlib.sha256(raw_token.encode()).hexdigest(),
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
    )
    db.commit()
    db.close()


def test_reset_link_carries_token_in_fragment(test_user, reset_emails):
    assert _forgot(test_user.email, "10.0.0.1").status_code == 200

    url = reset_emails[0]["reset_url"]
    assert url.startswith("https://golf.example.com/reset-password#token=")
    assert "?" not in url


def test_reset_emails_are_limited_per_address_across_ips(test_user, reset_emails):
    emails = [test_user.email, test_user.email.upper(), test_user.email, test_user.email]
    responses = [_forgot(email, f"10.0.0.{i}") for i, email in enumerate(emails)]

    assert len(reset_emails) == 3
    # The limited request looks exactly like the others.
    assert {(r.status_code, r.text) for r in responses} == {(200, responses[0].text)}


def test_limited_request_keeps_last_link_working(test_user, reset_emails, changed_emails):
    for i in range(4):
        _forgot(test_user.email, f"10.0.0.{i}")
    token = reset_emails[-1]["reset_url"].split("#token=")[1]

    response = client.post(RESET, json={"token": token, "new_password": "a-new-password-123"})

    assert response.status_code == 200


def test_successful_reset_sends_password_changed_email(test_user, changed_emails):
    _add_token(test_user.id, "good-token")

    response = client.post(RESET, json={"token": "good-token", "new_password": "a-new-password-123"})

    assert response.status_code == 200
    assert changed_emails == [{"to_email": test_user.email, "to_name": test_user.first_name}]


def test_failed_reset_sends_no_email(test_user, changed_emails):
    response = client.post(RESET, json={"token": "wrong-token", "new_password": "a-new-password-123"})

    assert response.status_code == 400
    assert changed_emails == []


@pytest.mark.parametrize("base_url", ["https://golf.example.com", ""])
def test_password_changed_email_contents(monkeypatch, base_url):
    sent = []

    class FakeClient:
        def __init__(self, token):
            pass

        def send(self, mail):
            sent.append(mail)

    monkeypatch.setattr(settings, "APP_BASE_URL", base_url)
    monkeypatch.setattr(settings, "MAILTRAP_API_KEY", "test-key")
    monkeypatch.setattr(password_reset.mt, "MailtrapClient", FakeClient)

    password_reset._send_password_changed_email(to_email="a@example.com", to_name="<b>Al</b>")

    assert "<b>Al</b>" not in sent[0].html
    for body in (sent[0].text, sent[0].html):
        assert "reset your password right away" in body
        assert ("/forgot-password" in body) == bool(base_url)


@pytest.fixture
def signed_in(monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, get_current_user, override_get_current_user)


def test_profile_password_change_sends_email(test_user, signed_in, changed_emails):
    response = client.put("/api/v1/user/password", json={"password": "password", "new_password": "a-new-password-123"})

    assert response.status_code == 204
    assert changed_emails == [{"to_email": test_user.email, "to_name": test_user.first_name}]


def test_wrong_current_password_sends_no_email(test_user, signed_in, changed_emails):
    response = client.put("/api/v1/user/password", json={"password": "wrong", "new_password": "a-new-password-123"})

    assert response.status_code == 401
    assert changed_emails == []


def test_admin_password_reset_emails_the_account_owner(test_user, signed_in, changed_emails):
    response = client.patch(f"/api/v1/admin/users/{test_user.id}/password", json={"new_password": "a-new-password-123"})

    assert response.status_code == 200
    assert changed_emails == [{"to_email": test_user.email, "to_name": test_user.first_name}]


@pytest.mark.parametrize("username", ["georgetest", "nobody-by-this-name"])
def test_login_checks_a_password_hash_whether_or_not_user_exists(test_user, monkeypatch, username):
    checked = []
    real_verify = auth.verify_password
    monkeypatch.setattr(auth, "verify_password", lambda p, h: checked.append(h) or real_verify(p, h))
    db = TestingSessionLocal()

    assert auth.authenticate_user(username, "wrong_password", db) is False
    assert len(checked) == 1
    db.close()


@pytest.mark.parametrize(
    "change_password",
    [
        lambda: client.put(
            "/api/v1/user/password", json={"password": "password", "new_password": "a-new-password-123"}
        ),
        lambda: client.patch("/api/v1/admin/users/1/password", json={"new_password": "a-new-password-123"}),
    ],
    ids=["profile", "admin"],
)
def test_password_change_cancels_outstanding_reset_link(test_user, signed_in, changed_emails, change_password):
    _add_token(test_user.id, "old-link")
    assert change_password().is_success

    response = client.post(RESET, json={"token": "old-link", "new_password": "attacker-password-123"})

    assert response.status_code == 400


def test_password_changed_emails_are_limited_per_address(test_user, signed_in, changed_emails):
    for i in range(7):
        response = client.patch(
            f"/api/v1/admin/users/{test_user.id}/password", json={"new_password": f"a-new-password-{i}"}
        )
        # The password change itself is never refused.
        assert response.status_code == 200

    assert len(changed_emails) == 5


@pytest.mark.parametrize("sender", ["_send_reset_email", "_send_password_changed_email"])
def test_mail_network_error_is_logged_not_raised(monkeypatch, caplog, sender):
    def fail(**kwargs):
        raise ConnectionError("mail server unreachable")

    monkeypatch.setattr(password_reset, sender, fail)

    if sender == "_send_reset_email":
        password_reset._send_reset_email_background(1, "a@example.com", "Al", "https://x/reset-password#token=secret")
    else:
        password_reset._send_password_changed_email_background(1, "a@example.com", "Al")

    assert "mail server unreachable" in caplog.text
    assert "secret" not in caplog.text


def test_unregistered_address_gets_same_response_over_the_limit(reset_emails):
    responses = [_forgot("nobody@example.com", f"10.0.0.{i}") for i in range(4)]

    assert {(r.status_code, r.text) for r in responses} == {(200, responses[0].text)}
    assert reset_emails == []


def test_inactive_user_login_still_checks_a_password_hash(test_user, monkeypatch):
    db = TestingSessionLocal()
    user = db.merge(test_user)
    user.is_active = False
    db.commit()
    checked = []
    monkeypatch.setattr(auth, "verify_password", lambda p, h: checked.append(h) or True)

    assert auth.authenticate_user(test_user.username, "password", db) is False
    assert len(checked) == 1
    db.close()
