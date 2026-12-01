import logging
import sys

from app.main import DISCORD_RECONNECT, QuietReconnects


def _record(msg: str, args: tuple, exc: Exception) -> logging.LogRecord:
    try:
        raise exc
    except Exception:
        info = sys.exc_info()
    return logging.LogRecord("discord.client", logging.ERROR, __file__, 1, msg, args, info)


def test_a_gateway_reconnect_is_one_warning_line():
    exc = OSError("Cannot connect to host gateway.discord.gg:443 [getaddrinfo failed]")
    record = _record(DISCORD_RECONNECT, (0.39,), exc)
    assert QuietReconnects().filter(record)
    assert (record.levelno, record.levelname, record.exc_info) == (logging.WARNING, "WARNING", None)
    assert logging.Formatter().format(record) == (
        "Lost the Discord gateway connection (OSError: Cannot connect to host "
        "gateway.discord.gg:443 [getaddrinfo failed]); reconnecting in 0.39s"
    )


def test_a_reason_without_a_message_names_the_exception():
    record = _record(DISCORD_RECONNECT, (1.5,), TimeoutError())
    QuietReconnects().filter(record)
    assert record.getMessage() == (
        "Lost the Discord gateway connection (TimeoutError); reconnecting in 1.50s"
    )


def test_other_errors_keep_their_traceback():
    record = _record("Something else broke", (), ValueError("bad"))
    assert QuietReconnects().filter(record)
    assert record.levelno == logging.ERROR
    assert "Traceback" in logging.Formatter().format(record)
