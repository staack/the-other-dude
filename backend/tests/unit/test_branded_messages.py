from unittest.mock import AsyncMock

import pytest

from app.services import email_service, notification_service
from app.services.email_templates import render_email


@pytest.mark.parametrize("state", ["firing", "resolved", "flapping"])
async def test_notification_preserves_zero_and_escapes_device_names(monkeypatch, state):
    send = AsyncMock()
    monkeypatch.setattr(email_service, "send_email", send)
    monkeypatch.setattr(
        notification_service, "_delivery_address", AsyncMock(return_value="127.0.0.1")
    )
    await notification_service._send_email(
        {"to_address": "ops@example.com"},
        {"rule_name": "Load < 1", "status": state, "current_value": 0, "value": 88},
        "<north> & south",
    )
    _, subject, html, plain, _ = send.await_args.args
    assert state.upper() in subject and state.upper() in html
    assert "Load &lt; 1" in html and "&lt;north&gt; &amp; south" in html
    assert ">0</td>" in html and "Value: 0" in plain
    assert "prefers-color-scheme: dark" in html and "href=" not in html


async def test_password_reset_and_smtp_test_have_plain_text_fallbacks(monkeypatch):
    from app.routers import auth, settings

    send = AsyncMock()
    config = email_service.SMTPConfig(host="localhost", port=587)
    monkeypatch.setattr(email_service, "send_email", send)
    monkeypatch.setattr(settings, "get_smtp_config", AsyncMock(return_value=config))
    await auth._send_reset_email("ops@example.com", "example-token")
    _, _, html, plain, _ = send.await_args.args
    assert "/reset-password?token=example-token" in html and "example-token" in plain
    assert html.count("href=") == 1
    await email_service.send_test_email("ops@example.com", config)
    _, _, html, plain, _ = send.await_args.args
    assert "Email delivery test" in html and "SMTP" in plain and "href=" not in html


def test_html_values_are_text_and_never_create_external_resources():
    page = render_email("<img src=x>", "<script>", intro="Hotel & Co")
    assert "Hotel &amp; Co" in page
    assert "<img" not in page and "<script" not in page
    assert "http://" not in page and "https://" not in page
