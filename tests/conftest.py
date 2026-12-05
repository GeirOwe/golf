import sys
from pathlib import Path

import pytest
from flask import session as flask_session
from flask.testing import FlaskClient
from flask_wtf.csrf import generate_csrf

_TESTS = str(Path(__file__).resolve().parent)
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)


class CSRFClient(FlaskClient):
    """Send the session CSRF token unless the call passes csrf=False."""

    def post(self, *args, **kwargs):
        if kwargs.pop("csrf", True):
            self._inject_csrf(kwargs)
        return super().post(*args, **kwargs)

    def _inject_csrf(self, kwargs):
        token = self._signed_csrf()
        if kwargs.get("json") is not None:
            self._header(kwargs, token)
            return
        data = kwargs.get("data")
        if isinstance(data, dict):
            copied = dict(data)
            copied.setdefault("csrf_token", token)
            kwargs["data"] = copied
            return
        if data is None:
            kwargs["data"] = {"csrf_token": token}
            return
        self._header(kwargs, token)

    def _header(self, kwargs, token):
        headers = dict(kwargs.get("headers") or {})
        headers.setdefault("X-CSRFToken", token)
        kwargs["headers"] = headers

    def _signed_csrf(self):
        with self.session_transaction() as sess:
            stored = dict(sess)
        with self.application.test_request_context("/"):
            flask_session.update(stored)
            token = generate_csrf()
            stored = dict(flask_session)
        with self.session_transaction() as sess:
            sess.update(stored)
        return token


@pytest.fixture(autouse=True)
def _use_csrf_client():
    from app import app

    app.test_client_class = CSRFClient
