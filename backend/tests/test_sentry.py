import logging

import pytest
import sentry_sdk
from fastapi import FastAPI, Form
from fastapi.testclient import TestClient
from sentry_sdk.transport import Transport
from sqlalchemy import create_engine, text

from app.main import _init_sentry


class _CapturingTransport(Transport):
    def __init__(self, options=None):
        super().__init__(options)
        self.envelopes = []

    def capture_envelope(self, envelope):
        self.envelopes.append(envelope)

    def sent(self) -> str:
        return "".join(e.serialize().decode() for e in self.envelopes)


@pytest.fixture
def transport():
    transport = _CapturingTransport()
    _init_sentry("https://key@example.invalid/1", 1.0, transport=transport)
    yield transport
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(None)


def test_failed_request_sends_no_user_data(transport):
    # Built at runtime so that the source lines Sentry attaches to a stack trace don't contain them.
    secrets = {
        name: "-".join(["canary", name])
        for name in ("user", "password", "auth", "cookie", "query", "ip", "cfip", "sql")
    }
    engine = create_engine("sqlite://")
    app = FastAPI()

    @app.post("/login")
    def login(username: str = Form(), password: str = Form()):
        with engine.connect() as connection:
            connection.execute(text("SELECT :value"), {"value": secrets["sql"]})
        raise RuntimeError("boom")

    TestClient(app, raise_server_exceptions=False).post(
        f"/login?token={secrets['query']}",
        data={"username": secrets["user"], "password": secrets["password"]},
        headers={
            "Authorization": f"Bearer {secrets['auth']}",
            "Cookie": f"s={secrets['cookie']}",
            "X-Forwarded-For": secrets["ip"],
            "CF-Connecting-IP": secrets["cfip"],
        },
    )
    sentry_sdk.flush()

    sent = transport.sent()
    assert "boom" in sent
    assert '"type":"span"' in sent
    assert [name for name, value in secrets.items() if value in sent] == []


def test_logged_errors_are_reported(transport):
    logging.getLogger("app.test").error("email failed for user_id=%s", 7)
    sentry_sdk.flush()

    assert "email failed for user_id=" in transport.sent()
