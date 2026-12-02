"""Tests for the real _send and _send_batch, which every other test stubs out. Nothing reaches
Resend."""

import logging
from typing import Any
from unittest.mock import AsyncMock

import pytest
import resend
from resend.exceptions import RateLimitError

from app.core.config import Settings
from app.services import email_service


@pytest.fixture(autouse=True)
def mock_send_email():
    """Overrides the conftest stub so these tests exercise the real _send and _send_batch."""
    return None


@pytest.fixture
def use_settings(monkeypatch):
    def apply(**overrides: Any) -> Settings:
        values: dict[str, Any] = {
            "app_env": "development",
            "resend_api_key": "test-key",
            "api_key": "test-key",
            **overrides,
        }
        settings = Settings(_env_file=None, **values)
        monkeypatch.setattr(email_service, "get_settings", lambda: settings)
        return settings

    return apply


@pytest.fixture
def resend_send(monkeypatch):
    mock = AsyncMock()
    monkeypatch.setattr(resend.Emails, "send_async", mock)
    return mock


def test_resend_has_async_http_client():
    # Without the resend[async] extra this is None and every send fails. httpx
    # once reached production only as a test dependency, so tests passed anyway.
    assert resend.default_async_http_client is not None


async def test_send_with_key_calls_resend(use_settings, resend_send):
    use_settings()

    await email_service._send("v@example.com", "Subject", "Text", "<p>Html</p>")

    params = resend_send.call_args.args[0]
    assert params["to"] == "v@example.com"
    assert params["subject"] == "Subject"
    assert params["text"] == "Text"
    assert params["html"] == "<p>Html</p>"


def _rate_limited(error_type: str = "rate_limit_exceeded", headers=None):
    return RateLimitError(
        message="Too many requests", error_type=error_type, code=429, headers=headers
    )


@pytest.fixture
def no_retry_delay(monkeypatch):
    monkeypatch.setattr(email_service, "_retry_delay", lambda error, attempt: 0)


async def test_rate_limited_send_is_retried_until_it_succeeds(
    use_settings, resend_send, no_retry_delay
):
    use_settings()
    resend_send.side_effect = [_rate_limited(), _rate_limited(), {"id": "sent"}]

    await email_service._send("v@example.com", "s", "t", "h")

    assert resend_send.call_count == 3


async def test_persistent_rate_limit_fails_after_the_last_attempt(
    use_settings, resend_send, no_retry_delay
):
    use_settings()
    resend_send.side_effect = _rate_limited()

    with pytest.raises(RateLimitError):
        await email_service._send("v@example.com", "s", "t", "h")

    assert resend_send.call_count == email_service._RATE_LIMIT_ATTEMPTS


async def test_quota_exceeded_is_not_retried(use_settings, resend_send, no_retry_delay):
    use_settings()
    resend_send.side_effect = _rate_limited("daily_quota_exceeded")

    with pytest.raises(RateLimitError):
        await email_service._send("v@example.com", "s", "t", "h")

    assert resend_send.call_count == 1


@pytest.fixture
def resend_batch(monkeypatch):
    mock = AsyncMock(return_value={"data": []})
    monkeypatch.setattr(resend.Batch, "send_async", mock)
    return mock


def _messages(*recipients: str) -> list[tuple[str, str, str, str]]:
    return [(to, "s", "t", "h") for to in recipients]


async def test_batch_sends_in_chunks_of_100_and_reports_rejected_emails(use_settings, resend_batch):
    use_settings()
    recipients = [f"v{i}@example.com" for i in range(150)]
    resend_batch.side_effect = [
        {"data": [], "errors": [{"index": 3, "message": "Invalid `to` field"}]},
        {"data": []},
    ]

    sent = await email_service._send_batch(_messages(*recipients))

    chunks = [call.args[0] for call in resend_batch.call_args_list]
    assert [len(chunk) for chunk in chunks] == [100, 50]
    assert chunks[1][0]["to"] == "v100@example.com"
    assert resend_batch.call_args.args[1] == {"batch_validation": "permissive"}
    assert sent == [i != 3 for i in range(150)]


async def test_a_failed_chunk_fails_only_its_emails(use_settings, resend_batch, no_retry_delay):
    use_settings()
    recipients = [f"v{i}@example.com" for i in range(101)]
    resend_batch.side_effect = [_rate_limited("daily_quota_exceeded"), {"data": []}]

    sent = await email_service._send_batch(_messages(*recipients))

    assert sent == [False] * 100 + [True]


async def test_rate_limited_batch_is_retried(use_settings, resend_batch, no_retry_delay):
    use_settings()
    resend_batch.side_effect = [_rate_limited(), {"data": []}]

    assert await email_service._send_batch(_messages("v@example.com")) == [True]
    assert resend_batch.call_count == 2


async def test_batch_logs_nexus_dev_instead_of_sending_it(use_settings, resend_batch, caplog):
    use_settings()

    with caplog.at_level(logging.WARNING, logger="app.services.email_service"):
        sent = await email_service._send_batch(_messages("user1@nexus.dev", "v@example.com"))

    assert sent == [True, True]
    assert [p["to"] for p in resend_batch.call_args.args[0]] == ["v@example.com"]
    assert "user1@nexus.dev" in caplog.text


def test_retry_delay_honors_retry_after():
    delay = email_service._retry_delay(_rate_limited(headers={"Retry-After": "3"}), attempt=1)
    assert 3 <= delay < 4


def test_retry_delay_backs_off_without_retry_after():
    assert 1 <= email_service._retry_delay(_rate_limited(), attempt=1) < 2
    assert 4 <= email_service._retry_delay(_rate_limited(), attempt=3) < 5


@pytest.mark.parametrize("app_env", ["development", "preview", "test"])
async def test_nexus_dev_logged_not_sent_outside_production(
    use_settings, resend_send, caplog, app_env
):
    use_settings(app_env=app_env)

    with caplog.at_level(logging.WARNING, logger="app.services.email_service"):
        await email_service._send("User1@Nexus.Dev", "Subject", "Your code: 123456", "<p></p>")

    resend_send.assert_not_called()
    assert "Your code: 123456" in caplog.text


async def test_nexus_dev_sent_in_production(use_settings, resend_send):
    use_settings(app_env="production", oauth_state_secret="secret")

    await email_service._send("user1@nexus.dev", "Subject", "Text", "<p></p>")

    resend_send.assert_called_once()


@pytest.mark.parametrize(
    "send",
    [
        email_service.send_sign_in_code_email,
        email_service.send_sign_up_code_email,
        email_service.send_step_up_code_email,
    ],
)
async def test_code_emails_show_the_code_in_both_versions(monkeypatch, send):
    capture = AsyncMock()
    monkeypatch.setattr(email_service, "_send", capture)

    await send("v@example.com", "042917")

    _, subject, text, html = capture.call_args.args
    assert "Your code: 042917" in text
    assert "042917" in html
    assert "042917" not in subject
    assert "If the button doesn't work" not in html


async def test_unconfigured_in_development_logs_body_and_skips(use_settings, resend_send, caplog):
    use_settings(resend_api_key="")

    with caplog.at_level(logging.WARNING, logger="app.services.email_service"):
        await email_service._send(
            "v@example.com",
            "Verify your email on NEXUS",
            "Verify: https://nexus.example/verify?token=abc",
            "<p></p>",
        )

    resend_send.assert_not_called()
    assert "Verify your email on NEXUS" in caplog.text
    assert "https://nexus.example/verify?token=abc" in caplog.text


async def test_unconfigured_in_preview_skips_without_body(use_settings, resend_send, caplog):
    use_settings(app_env="preview", resend_api_key="")

    with caplog.at_level(logging.WARNING, logger="app.services.email_service"):
        await email_service._send(
            "v@example.com",
            "Verify your email on NEXUS",
            "Verify: https://nexus.example/verify?token=abc",
            "<p></p>",
        )

    resend_send.assert_not_called()
    assert "Verify your email on NEXUS" in caplog.text
    assert "token=abc" not in caplog.text


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


@pytest.fixture
def captured(monkeypatch):
    mock = AsyncMock()
    monkeypatch.setattr(email_service, "_send", mock)
    return mock


async def test_values_are_escaped_in_html(captured):
    name = '<a href="https://evil.example">Verify here</a>'

    await email_service.send_invite_email("v@example.com", name, "https://nexus.example/j", [])

    to, subject, text, html = captured.call_args.args
    assert '<a href="https://evil.example">' not in html
    assert "&lt;a href=&quot;https://evil.example&quot;&gt;" in html
    assert name in subject
    assert name in text


async def test_plain_text_carries_the_whole_message(captured):
    await email_service.send_password_reset_email("v@example.com", "tok123")

    text = captured.call_args.args[2]
    assert "Reset your password" in text
    assert "Choose a new password to regain access." in text
    assert "/reset-password?token=tok123" in text
    assert "This link expires in 1 hour." in text


async def test_bold_and_footer_render_in_both_versions(captured):
    await email_service.send_password_changed_notice("v@example.com")

    _, _, text, html = captured.call_args.args
    assert "<b>If you made this change, no action is needed.</b>" in html
    assert "**" not in html
    assert "**" not in text
    assert "If you made this change, no action is needed." in text
    assert 'href="mailto:support@nexus.socalscioly.org"' in html
    assert "contact support by emailing support@nexus.socalscioly.org" in text


async def test_email_change_notice_says_when_the_undo_link_expires(captured):
    await email_service.send_email_change_requested_notice(
        "old@example.com", "new@example.com", "t"
    )

    assert "This link expires in 24 hours." in captured.call_args.args[2]


async def test_asterisks_in_a_value_stay_literal(captured):
    await email_service.send_invite_email(
        "v@example.com", "**Big** Invitational", "https://nexus.example/j", []
    )

    _, subject, text, html = captured.call_args.args
    assert "<b>" not in html
    assert "**Big** Invitational" in html
    assert "**Big** Invitational" in text
    assert "**Big** Invitational" in subject
    assert "501(c)(3)" in html
    assert "501(c)(3)" in text
