import smtplib
import ssl

import pytest

from app.core.config import settings
from app.services.auth import EmailDeliveryError, send_email


class _FakeClient:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.started_tls = False
        self.logged_in = False
        self.sent = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def starttls(self, *, context):
        self.started_tls = True
        assert isinstance(context, ssl.SSLContext)

    def login(self, username, password):
        self.logged_in = (username, password)

    def send_message(self, message):
        self.sent = message


def _smtp_settings(monkeypatch, port: int, starttls: bool):
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.org")
    monkeypatch.setattr(settings, "smtp_port", port)
    monkeypatch.setattr(settings, "smtp_username", "mailer@example.org")
    monkeypatch.setattr(settings, "smtp_password", "server-only-secret")
    monkeypatch.setattr(settings, "smtp_from", "mailer@example.org")
    monkeypatch.setattr(settings, "smtp_starttls", starttls)


def test_smtp_ssl_is_used_for_port_465(monkeypatch):
    _smtp_settings(monkeypatch, 465, False)
    client = _FakeClient()
    def ssl_factory(*args, **kwargs):
        client.args = args
        client.kwargs = kwargs
        return client

    monkeypatch.setattr("app.services.auth.smtplib.SMTP_SSL", ssl_factory)
    assert send_email("recipient@example.org", "subject", "body") is True
    assert client.args[:2] == ("smtp.example.org", 465)
    assert isinstance(client.kwargs["context"], ssl.SSLContext)
    assert client.started_tls is False
    assert client.logged_in == ("mailer@example.org", "server-only-secret")
    assert client.sent["To"] == "recipient@example.org"


def test_starttls_is_used_for_port_587(monkeypatch):
    _smtp_settings(monkeypatch, 587, True)
    client = _FakeClient()
    def starttls_factory(*args, **kwargs):
        client.args = args
        client.kwargs = kwargs
        return client

    monkeypatch.setattr("app.services.auth.smtplib.SMTP", starttls_factory)
    assert send_email("recipient@example.org", "subject", "body") is True
    assert client.args == ("smtp.example.org", 587)
    assert client.started_tls is True
    assert client.sent["Subject"] == "subject"


def test_unencrypted_smtp_is_rejected(monkeypatch):
    _smtp_settings(monkeypatch, 25, False)
    with pytest.raises(EmailDeliveryError) as error:
        send_email("recipient@example.org", "subject", "body")
    assert error.value.code == "unencrypted_not_allowed"


def test_smtp_authentication_error_is_classified(monkeypatch):
    _smtp_settings(monkeypatch, 465, False)

    def fail(*args, **kwargs):
        raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    monkeypatch.setattr("app.services.auth.smtplib.SMTP_SSL", fail)
    with pytest.raises(EmailDeliveryError) as error:
        send_email("recipient@example.org", "subject", "body")
    assert error.value.code == "authentication_failed"
    assert "授权码" in error.value.user_message
